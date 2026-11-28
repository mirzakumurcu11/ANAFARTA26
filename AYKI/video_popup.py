"""Popup window that hosts the shared VideoDisplayWidget.

The Control window opens this when the user wants the video in its own
window instead of embedded in MAP+. Only one of MAP+ / popup hosts the
video at a time — the widget itself is reparented.
"""
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QCloseEvent
from PyQt6.QtWidgets import QMainWindow, QVBoxLayout, QWidget


class VideoPopupWindow(QMainWindow):
    """Standalone window for the video display."""

    closed = pyqtSignal()

    def __init__(self, display_widget: QWidget, parent=None):
        super().__init__(parent)
        self.setWindowTitle("ANAFARTA VIDEO")
        self.resize(960, 540)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)

        self._display = display_widget
        central = QWidget(self)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(0)
        # display_widget C++ nesnesi önceki popup kapatması sırasında
        # cascade ile silinmiş olabilir. addWidget o zaman RuntimeError
        # fırlatır — bu durumda widget zaten ölüdür, popup boş açılır.
        try:
            layout.addWidget(display_widget)
        except RuntimeError:
            pass  # wrapped C/C++ object already deleted
        self.setCentralWidget(central)

    def closeEvent(self, ev: QCloseEvent) -> None:
        # Don't actually delete — the controller will reparent the
        # display back to the embedded slot. Just hide and notify.
        self.closed.emit()
        ev.accept()
