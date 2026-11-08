"""应用程序单实例守卫（禁止多开）。

使用 ``QSharedMemory`` 判定是否已有实例，并用 ``QLocalServer`` /
``QLocalSocket`` 通知首实例激活窗口。适用于开发运行与 PyInstaller 打包后的
``fx.exe``。

调试时可设置环境变量 ``FX_ALLOW_MULTI=1`` 临时允许多开。
"""

from __future__ import annotations

import os

from PySide6.QtCore import QObject, QSharedMemory, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication
from loguru import logger

# 共享内存 / 本地套接字共用名（勿轻易改名，否则旧进程与新版本无法互识）
_SINGLE_INSTANCE_KEY = "FX.VirtualFileWorkspace.SingleInstance"
_ACTIVATE_PAYLOAD = b"ACTIVATE\n"
_CONNECT_TIMEOUT_MS = 1000
_WRITE_TIMEOUT_MS = 1000


def multi_instance_allowed() -> bool:
    """是否允许本进程与其它实例并存（调试旁路）。"""
    raw = (os.environ.get("FX_ALLOW_MULTI") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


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

        if not self._shm.create(1):
            logger.info("检测到已有 FX 实例，尝试激活并退出本进程")
            self._notify_running_instance()
            return False

        self._start_server()
        logger.debug("本进程成为 FX 单实例主进程 key={}", self._key)
        return True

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

    def _notify_running_instance(self) -> None:
        sock = QLocalSocket()
        sock.connectToServer(self._key)
        if not sock.waitForConnected(_CONNECT_TIMEOUT_MS):
            logger.warning(
                "无法连接已有实例（可能正在启动或已退出）: {}",
                sock.errorString(),
            )
            return
        n = sock.write(_ACTIVATE_PAYLOAD)
        sock.flush()
        if n <= 0:
            logger.warning("向已有实例写入激活消息失败: {}", sock.errorString())
        else:
            # 不强制 waitForBytesWritten：同线程事件泵场景下可能超时，但数据通常已入队
            sock.waitForBytesWritten(200)
        sock.disconnectFromServer()
        if sock.state() != QLocalSocket.LocalSocketState.UnconnectedState:
            sock.waitForDisconnected(200)


__all__ = [
    "SingleInstanceGuard",
    "multi_instance_allowed",
]
