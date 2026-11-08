"""FX 注册码激活对话框（未授权启动时展示设备码）。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from fx.license_gate import (
    activate_license_code,
    current_license_status,
    device_fingerprint,
    skip_license_check,
)


class LicenseActivationDialog(QDialog):
    """
    展示本机设备码供用户复制给开发者；输入注册码后激活。

    ``run()`` 返回是否已成功激活（含原先已有效的情况由门禁在外部处理）。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.activated = False
        self.setObjectName("LicenseActivationDialog")
        self.setWindowTitle("FX 产品注册")
        self.setMinimumWidth(560)
        self.setModal(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 24)
        root.setSpacing(0)

        header = QFrame()
        header.setObjectName("licenseHeader")
        header_lay = QVBoxLayout(header)
        header_lay.setContentsMargins(0, 0, 0, 0)
        title = QLabel("FX 产品注册")
        title.setObjectName("licenseTitle")
        subtitle = QLabel("Product Activation")
        subtitle.setObjectName("licenseSubtitle")
        header_lay.addWidget(title)
        header_lay.addWidget(subtitle)
        root.addWidget(header)

        hint = QLabel(
            "本软件需要注册码方可使用。请将下方「设备码」完整复制并发送给开发者，"
            "获取注册码后粘贴到下方并点击「激活」。注册码与当前设备绑定，并设有有效期限。"
        )
        hint.setObjectName("licenseHint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        card = QFrame()
        card.setObjectName("licenseCard")
        form_outer = QVBoxLayout(card)
        form_outer.setContentsMargins(20, 12, 20, 16)
        form = QFormLayout()
        form.setSpacing(12)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        device_row = QHBoxLayout()
        self._device_edit = QLineEdit(device_fingerprint())
        self._device_edit.setObjectName("licenseDeviceEdit")
        self._device_edit.setReadOnly(True)
        device_row.addWidget(self._device_edit, 1)
        copy_btn = QPushButton("复制设备码")
        copy_btn.setProperty("licenseSecondary", True)
        copy_btn.clicked.connect(self._copy_device_id)
        device_row.addWidget(copy_btn)
        form.addRow("设备码", device_row)

        self._code_edit = QTextEdit()
        self._code_edit.setObjectName("licenseCodeEdit")
        self._code_edit.setPlaceholderText("请粘贴开发者提供的 FX1-... 注册码")
        self._code_edit.setMaximumHeight(96)
        form.addRow("注册码", self._code_edit)
        form_outer.addLayout(form)
        root.addWidget(card)

        root.addSpacing(20)

        btn_row = QHBoxLayout()
        btn_row.setObjectName("licenseButtonRow")
        btn_row.addStretch()
        exit_btn = QPushButton("退出")
        exit_btn.setProperty("licenseGhost", True)
        exit_btn.clicked.connect(self.reject)
        activate_btn = QPushButton("激活")
        activate_btn.setProperty("primary", True)
        activate_btn.setDefault(True)
        activate_btn.clicked.connect(self._on_activate)
        btn_row.addWidget(exit_btn)
        btn_row.addWidget(activate_btn)
        root.addLayout(btn_row)

    def _copy_device_id(self) -> None:
        text = self._device_edit.text().strip()
        QGuiApplication.clipboard().setText(text)
        QMessageBox.information(self, "已复制", "设备码已复制到剪贴板。")

    def _on_activate(self) -> None:
        code = self._code_edit.toPlainText().strip()
        if not code:
            QMessageBox.warning(self, "注册码", "请输入注册码。")
            return
        result = activate_license_code(code)
        if not result.ok:
            QMessageBox.warning(self, "激活失败", result.message)
            return
        self.activated = True
        QMessageBox.information(self, "激活成功", result.message)
        self.accept()

    def run(self) -> int:
        """模态显示；返回 ``QDialog.DialogCode``。"""
        return int(self.exec())


def ensure_license_for_startup() -> bool:
    """
    启动门禁：已激活且有效则 ``True``；否则弹出激活对话框。

    用户取消或校验失败时返回 ``False``（调用方应退出进程）。
    """
    if skip_license_check():
        return True
    if current_license_status().ok:
        return True
    dlg = LicenseActivationDialog()
    return dlg.run() == int(QDialog.DialogCode.Accepted) and dlg.activated


__all__ = ["LicenseActivationDialog", "ensure_license_for_startup"]
