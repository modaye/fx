"""
FX 注册码签发/校验图形界面（开发者工具）。

启动::

    uv run fx-license-gui
"""

from __future__ import annotations

import sys
from datetime import date

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QApplication,
    QDateEdit,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from fx_license.codec import issue_license_code, validate_license_code
from fx_license.device import device_fingerprint
from fx_license.styles import apply_license_tool_stylesheet


def _normalize_device_id(text: str) -> str:
    return text.strip().upper().replace(" ", "").replace("-", "")


class _IssueTab(QWidget):
    """签发注册码。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 8, 4, 4)

        hint = QLabel(
            "输入用户提供的设备码（32 位十六进制），选择到期日后签发。"
            "将生成的 FX1-... 注册码复制给用户。"
        )
        hint.setObjectName("licenseIssuerHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        card = QFrame()
        card.setObjectName("licenseCard")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(20, 12, 20, 16)
        form = QFormLayout()
        form.setSpacing(12)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        device_row = QHBoxLayout()
        self._device = QLineEdit()
        self._device.setObjectName("licenseDeviceEdit")
        self._device.setPlaceholderText("32 位设备码")
        self._device.setClearButtonEnabled(True)
        device_row.addWidget(self._device, 1)
        local_btn = QPushButton("填入本机")
        local_btn.setProperty("licenseSecondary", True)
        local_btn.setToolTip("将当前电脑的设备码填入（用于本机测试）")
        local_btn.clicked.connect(self._fill_local_device)
        device_row.addWidget(local_btn)
        paste_btn = QPushButton("粘贴")
        paste_btn.setProperty("licenseSecondary", True)
        paste_btn.clicked.connect(self._paste_device)
        device_row.addWidget(paste_btn)
        form.addRow("设备码", device_row)

        self._expires = QDateEdit()
        self._expires.setCalendarPopup(True)
        self._expires.setDisplayFormat("yyyy-MM-dd")
        self._expires.setDate(QDate.currentDate().addYears(1))
        form.addRow("到期日", self._expires)
        card_lay.addLayout(form)
        layout.addWidget(card)

        issue_btn = QPushButton("签发注册码")
        issue_btn.setProperty("primary", True)
        issue_btn.clicked.connect(self._on_issue)
        layout.addWidget(issue_btn, alignment=Qt.AlignmentFlag.AlignHCenter)

        out_box = QGroupBox("注册码")
        out_box.setObjectName("licenseOutputGroup")
        out_lay = QVBoxLayout(out_box)
        self._output = QTextEdit()
        self._output.setObjectName("licenseOutput")
        self._output.setReadOnly(True)
        self._output.setPlaceholderText("签发结果将显示在这里")
        self._output.setMaximumHeight(100)
        out_lay.addWidget(self._output)
        copy_row = QHBoxLayout()
        copy_btn = QPushButton("复制注册码")
        copy_btn.setProperty("licenseSecondary", True)
        copy_btn.clicked.connect(self._copy_code)
        copy_row.addStretch()
        copy_row.addWidget(copy_btn)
        out_lay.addLayout(copy_row)
        layout.addWidget(out_box)
        layout.addStretch()

    def _fill_local_device(self) -> None:
        self._device.setText(device_fingerprint())

    def _paste_device(self) -> None:
        clip = QGuiApplication.clipboard().text().strip()
        if clip:
            self._device.setText(_normalize_device_id(clip))

    def _on_issue(self) -> None:
        device = _normalize_device_id(self._device.text())
        if len(device) != 32:
            QMessageBox.warning(self, "设备码", "设备码须为 32 位十六进制字符。")
            return
        qd = self._expires.date()
        expires = date(qd.year(), qd.month(), qd.day())
        if expires < date.today():
            QMessageBox.warning(self, "到期日", "到期日不能早于今天。")
            return
        try:
            code = issue_license_code(device, expires)
        except ValueError as e:
            QMessageBox.warning(self, "签发失败", str(e))
            return
        self._output.setPlainText(code)
        QMessageBox.information(
            self,
            "签发成功",
            f"已为设备 {device[:8]}… 签发，到期 {expires.isoformat()}。\n请点击「复制注册码」发给用户。",
        )

    def _copy_code(self) -> None:
        text = self._output.toPlainText().strip()
        if not text:
            QMessageBox.information(self, "复制", "尚无注册码可复制，请先签发。")
            return
        QGuiApplication.clipboard().setText(text)
        QMessageBox.information(self, "已复制", "注册码已复制到剪贴板。")


class _VerifyTab(QWidget):
    """校验注册码（测试用）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 8, 4, 4)

        hint = QLabel("粘贴注册码与设备码，检查是否有效（与 FX 客户端校验逻辑一致）。")
        hint.setObjectName("licenseIssuerHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        card = QFrame()
        card.setObjectName("licenseCard")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(20, 12, 20, 16)
        form = QFormLayout()
        form.setSpacing(12)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self._code = QTextEdit()
        self._code.setObjectName("licenseCodeEdit")
        self._code.setPlaceholderText("FX1-...")
        self._code.setMaximumHeight(88)
        form.addRow("注册码", self._code)

        device_row = QHBoxLayout()
        self._device = QLineEdit()
        self._device.setObjectName("licenseDeviceEdit")
        self._device.setPlaceholderText("留空则使用本机设备码")
        self._device.setClearButtonEnabled(True)
        device_row.addWidget(self._device, 1)
        local_btn = QPushButton("本机")
        local_btn.setProperty("licenseSecondary", True)
        local_btn.clicked.connect(lambda: self._device.setText(device_fingerprint()))
        device_row.addWidget(local_btn)
        form.addRow("设备码", device_row)
        card_lay.addLayout(form)
        layout.addWidget(card)

        verify_btn = QPushButton("校验")
        verify_btn.setProperty("primary", True)
        verify_btn.clicked.connect(self._on_verify)
        layout.addWidget(verify_btn, alignment=Qt.AlignmentFlag.AlignHCenter)

        self._result = QLabel("—")
        self._result.setWordWrap(True)
        self._result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self._result)
        layout.addStretch()

    def _on_verify(self) -> None:
        code = self._code.toPlainText().strip()
        if not code:
            QMessageBox.warning(self, "校验", "请输入注册码。")
            return
        device_raw = _normalize_device_id(self._device.text())
        device_id = device_raw if device_raw else None
        if device_id is not None and len(device_id) != 32:
            QMessageBox.warning(self, "设备码", "设备码须为 32 位或留空。")
            return
        result = validate_license_code(code, device_id=device_id)
        if result.ok:
            self._result.setObjectName("licenseVerifyOk")
            self._result.setText(f"✓ {result.message}")
        else:
            self._result.setObjectName("licenseVerifyFail")
            self._result.setText(f"✗ {result.message}")
        self._result.style().unpolish(self._result)
        self._result.style().polish(self._result)


class LicenseIssuerWindow(QMainWindow):
    """注册码签发工具主窗口。"""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("LicenseIssuerWindow")
        self.setWindowTitle("FX 注册码签发工具")
        self.setMinimumSize(560, 480)
        central = QWidget()
        lay = QVBoxLayout(central)
        lay.setContentsMargins(20, 16, 20, 16)

        header = QFrame()
        header.setObjectName("licenseHeader")
        header_lay = QVBoxLayout(header)
        header_lay.setContentsMargins(0, 0, 0, 0)
        title = QLabel("注册码签发工具")
        title.setObjectName("licenseTitle")
        subtitle = QLabel("License Issuer")
        subtitle.setObjectName("licenseSubtitle")
        header_lay.addWidget(title)
        header_lay.addWidget(subtitle)
        lay.addWidget(header)

        tabs = QTabWidget()
        tabs.addTab(_IssueTab(), "签发")
        tabs.addTab(_VerifyTab(), "校验")
        lay.addWidget(tabs, 1)
        self.setCentralWidget(central)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("FX License Issuer")
    apply_license_tool_stylesheet(app)
    win = LicenseIssuerWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
