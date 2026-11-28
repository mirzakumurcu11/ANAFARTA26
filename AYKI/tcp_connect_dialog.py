"""
YKI TCP bağlantı durumu popup'ları.

Kullanım:
    # Açılış popup'ı
    dlg = TcpConnectDialog.startup_popup(parent)
    dlg.exec()  # sadece çarpı ile kapanır

    # Kopma popup'ı
    dlg = TcpConnectDialog.disconnect_popup(parent, reconnect_callback)
    dlg.show()  # non-modal, yeniden bağlan tuşu var
"""

from __future__ import annotations

from typing import Callable, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ui_scale import scale, scale_pt


class TcpConnectDialog(QDialog):
    """YKI TCP bağlantı popup'ı — iki modu var:
    1) Açılış: sadece çarpı (X) ile kapanır
    2) Kopma: Yeniden Bağlan tuşu + çarpı pasif"""

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        title: str = "YKI TCP",
        message: str = "",
        reconnect_cb: Optional[Callable[[], None]] = None,
        button_text: str = "Yeniden Bağlan",
    ) -> None:
        super().__init__(parent)
        self._reconnect_cb = reconnect_cb
        self._button_text = button_text

        self.setWindowTitle(title)
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.CustomizeWindowHint
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowCloseButtonHint
        )

        self.setMinimumWidth(scale(360))
        self.setModal(False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(scale(20), scale(16), scale(20), scale(16))
        layout.setSpacing(scale(12))

        # Mesaj
        self._msg = QLabel(message)
        self._msg.setWordWrap(True)
        self._msg.setStyleSheet(
            f"font-size:{scale_pt(10)}pt;color:#e0e0e0;background:transparent;"
        )
        layout.addWidget(self._msg)

        # Butonlar
        btn_row = QHBoxLayout()
        btn_row.addStretch()

        if reconnect_cb is not None:
            # Kopma modu: Yeniden Bağlan + çarpıdan kapanma engelli
            reconnect_btn = QPushButton(self._button_text)
            reconnect_btn.setFixedSize(scale(120), scale(32))
            reconnect_btn.setStyleSheet(
                "QPushButton{"
                f"font-size:{scale_pt(9)}pt;font-weight:700;"
                "color:#fff;background:#0d3d5c;border:2px solid #e9c46a;border-radius:0px;padding:2px 8px;"
                "}"
                "QPushButton:hover{background:#124a6e;}"
            )
            reconnect_btn.clicked.connect(self._on_reconnect)
            btn_row.addWidget(reconnect_btn)
        else:
            # Açılış modu: sadece Tamam (çarpı ile aynı)
            ok_btn = QPushButton("Tamam")
            ok_btn.setFixedSize(scale(80), scale(32))
            ok_btn.setStyleSheet(
                "QPushButton{"
                f"font-size:{scale_pt(9)}pt;font-weight:700;"
                "color:#e0e0e0;background:#333;border:1px solid #555;border-radius:4px;"
                "}"
                "QPushButton:hover{background:#444;}"
            )
            ok_btn.clicked.connect(self.accept)
            btn_row.addWidget(ok_btn)

        layout.addLayout(btn_row)

        self.setStyleSheet(
            "QDialog{background:#1a1a1e;border:1px solid #444;border-radius:8px;}"
        )

    def _on_reconnect(self) -> None:
        if self._reconnect_cb:
            self._reconnect_cb()
            self.accept()

    @staticmethod
    def disconnect_popup(
        parent: Optional[QWidget] = None,
        reconnect_cb: Optional[Callable[[], None]] = None,
    ) -> TcpConnectDialog:
        return TcpConnectDialog(
            parent,
            title="YKI TCP — Bağlantı Koptu",
            message=(
                "YKI (Jetson) TCP bağlantısı koptu!\n\n"
                "Yeniden bağlanmak için aşağıdaki tuşa basın."
            ),
            reconnect_cb=reconnect_cb,
        )
