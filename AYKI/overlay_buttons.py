from PyQt6.QtWidgets import QWidget, QPushButton, QHBoxLayout


class OverlayButtons(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("overlayButtons")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        self.controls_btn = QPushButton("Controls")
        self.controls_btn.setObjectName("mapOverlayBtn")
        self.controls_btn.setMinimumHeight(33)
        self.controls_btn.setMinimumWidth(90)
        self.autopan_btn = QPushButton("AutoPan: ON")
        self.autopan_btn.setObjectName("mapOverlayBtn")
        self.autopan_btn.setCheckable(True)
        self.autopan_btn.setChecked(True)
        self.autopan_btn.setMinimumHeight(33)
        self.autopan_btn.setMinimumWidth(128)

        layout.addWidget(self.controls_btn)
        layout.addWidget(self.autopan_btn)

    def set_autopan_text(self, enabled: bool) -> None:
        self.autopan_btn.setText("AutoPan: ON" if enabled else "AutoPan: OFF")

