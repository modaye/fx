"""应用程序单实例守卫（禁止多开）。

使用 ``QSharedMemory`` 判定是否已有实例，并用 ``QLocalServer`` /
``QLocalSocket`` 通知首实例激活窗口。适用于开发运行与 PyInstaller 打包后的
``fx.exe``。

共享内存中写入持有者 PID：若段残留但进程已不存在，或无法连接激活套接字，
则自动清锁并接管，避免「界面永远打不开」。

调试时可设置环境变量 ``FX_ALLOW_MULTI=1`` 临时允许多开。
"""

from __future__ import annotations

import os
import struct

from PySide6.QtCore import QObject, QSharedMemory, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication
from loguru import logger

# 共享内存 / 本地套接字共用名（勿轻易改名，否则旧进程与新版本无法互识）
_SINGLE_INSTANCE_KEY = "FX.VirtualFileWorkspace.SingleInstance"
_ACTIVATE_PAYLOAD = b"ACTIVATE\n"
_CONNECT_TIMEOUT_MS = 1000
_WRITE_TIMEOUT_MS = 1000
#: 共享内存布局：小端 int64 PID（兼容旧 1 字节段时按「未知 PID」处理）
_SHM_SIZE = 8
_PID_STRUCT = struct.Struct("<q")


def multi_instance_allowed() -> bool:
    """是否允许本进程与其它实例并存（调试旁路）。"""
    raw = (os.environ.get("FX_ALLOW_MULTI") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _pid_alive(pid: int) -> bool:
    """本机是否仍存在该 PID（不保证是 FX，仅作残留锁判定）。"""
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        if os.name == "nt":
            import ctypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if handle:
                kernel32.CloseHandle(handle)
                return True
            return False
        os.kill(pid, 0)
        return True
    except OSError:
        return False
    except Exception:  # noqa: BLE001
        return False


class SingleInstanceGuard(QObject):
    """
    单实例守卫：首实例持有共享内存并监听激活请求；次实例通知后应退出。

    典型用法::

        guard = SingleInstanceGuard(app)
        if not guard.ensure_primary():
            sys.exit(0)
        guard.activated.connect(main_window.bring_to_front)
    """

    activated = Signal()
    """另一进程请求将本实例窗口置于前台时发出。"""

    def __init__(
        self,
        app: QApplication,
        *,
        key: str = _SINGLE_INSTANCE_KEY,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent if parent is not None else app)
        self._key = key
        self._shm = QSharedMemory(key, self)
        self._server: QLocalServer | None = None

    def ensure_primary(self) -> bool:
        """
        尝试成为首实例。

        Returns:
            ``True``：本进程应继续启动；
            ``False``：已成功通知正在运行的实例（或通知失败），调用方应立即退出。
        """
        if multi_instance_allowed():
            logger.info("FX_ALLOW_MULTI 已启用，跳过单实例检查")
            return True

        # 清理异常退出残留的共享内存段，避免误判「已有实例」
        if self._shm.attach():
            self._shm.detach()

        if self._try_become_primary():
            return True

        owner_pid = self._read_owner_pid()
        logger.info(
            "检测到已有 FX 实例 pid={}，尝试激活并退出本进程",
            owner_pid if owner_pid else "?",
        )

        # 持有者进程已不存在 → 僵尸锁
        if owner_pid is not None and not _pid_alive(owner_pid):
            logger.warning("单实例持有者 PID {} 已退出，清除残留锁", owner_pid)
            return self._steal_stale_lock()

        if self._notify_running_instance():
            return False

        # 套接字无响应：进程可能卡死或仅残留段
        if owner_pid is None or not _pid_alive(owner_pid):
            logger.warning("无法激活且无有效持有者，清除残留单实例锁后重试")
            return self._steal_stale_lock()

        logger.error(
            "已有 FX 进程 pid={} 无响应激活请求。请结束该进程后重试，"
            "或设置环境变量 FX_ALLOW_MULTI=1 临时绕过。",
            owner_pid,
        )
        return False

    def _try_become_primary(self) -> bool:
        if not self._shm.create(_SHM_SIZE):
            return False
        self._write_owner_pid(os.getpid())
        self._start_server()
        if self._server is None:
            logger.error("单实例本地服务未能监听，放弃主实例身份")
            if self._shm.isAttached():
                self._shm.detach()
            return False
        logger.debug("本进程成为 FX 单实例主进程 key={} pid={}", self._key, os.getpid())
        return True

    def _steal_stale_lock(self) -> bool:
        """清除残留共享内存 / 本地套接字后重新成为主实例。"""
        if self._shm.isAttached():
            self._shm.detach()
        elif self._shm.attach():
            self._shm.detach()
        QLocalServer.removeServer(self._key)
        self._shm = QSharedMemory(self._key, self)
        if not self._try_become_primary():
            logger.error(
                "清除残留锁后仍无法成为主实例: {}",
                self._shm.errorString(),
            )
            return False
        logger.info("已清除僵尸单实例锁，本进程成为主实例 pid={}", os.getpid())
        return True

    def _write_owner_pid(self, pid: int) -> None:
        if not self._shm.isAttached():
            return
        self._shm.lock()
        try:
            raw = memoryview(self._shm.data())
            payload = _PID_STRUCT.pack(int(pid))
            raw[: _PID_STRUCT.size] = payload
        finally:
            self._shm.unlock()

    def _read_owner_pid(self) -> int | None:
        probe = QSharedMemory(self._key)
        if not probe.attach():
            return None
        try:
            probe.lock()
            try:
                data = bytes(probe.data()[: _PID_STRUCT.size])
            finally:
                probe.unlock()
        finally:
            probe.detach()
        if len(data) < _PID_STRUCT.size:
            return None
        try:
            pid = int(_PID_STRUCT.unpack(data)[0])
        except struct.error:
            return None
        return pid if pid > 0 else None

    def _start_server(self) -> None:
        server = QLocalServer(self)
        QLocalServer.removeServer(self._key)
        if not server.listen(self._key):
            logger.warning(
                "单实例本地服务监听失败: {}",
                server.errorString(),
            )
            return
        server.newConnection.connect(self._on_new_connection)
        self._server = server

    def _on_new_connection(self) -> None:
        if self._server is None:
            return
        while self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            if sock is None:
                continue
            # 勿在此同步 waitForReadyRead：次实例可能仍卡在 waitForConnected，会死锁
            sock.readyRead.connect(lambda s=sock: self._on_socket_ready(s))
            sock.disconnected.connect(sock.deleteLater)

    def _on_socket_ready(self, sock: QLocalSocket) -> None:
        if sock.bytesAvailable() <= 0:
            return
        data = bytes(sock.readAll())
        sock.disconnectFromServer()
        normalized = data.replace(b"\r\n", b"\n")
        if _ACTIVATE_PAYLOAD.strip() in normalized or normalized.strip() == _ACTIVATE_PAYLOAD.strip():
            logger.debug("收到次实例激活请求")
            self.activated.emit()

    def _notify_running_instance(self) -> bool:
        """通知已运行实例置前。成功写入激活消息返回 ``True``，否则 ``False``。"""
        sock = QLocalSocket()
        sock.connectToServer(self._key)
        if not sock.waitForConnected(_CONNECT_TIMEOUT_MS):
            logger.warning(
                "无法连接已有实例（可能正在启动或已退出）: {}",
                sock.errorString(),
            )
            return False
        n = sock.write(_ACTIVATE_PAYLOAD)
        sock.flush()
        if n <= 0:
            logger.warning("向已有实例写入激活消息失败: {}", sock.errorString())
            sock.disconnectFromServer()
            return False
        # 不强制 waitForBytesWritten：同线程事件泵场景下可能超时，但数据通常已入队
        sock.waitForBytesWritten(200)
        sock.disconnectFromServer()
        if sock.state() != QLocalSocket.LocalSocketState.UnconnectedState:
            sock.waitForDisconnected(200)
        return True


__all__ = [
    "SingleInstanceGuard",
    "multi_instance_allowed",
]
