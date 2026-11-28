from PyQt6.QtWidgets import (
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

GREEN_BTN = (
    "QPushButton {"
    " font-weight: 700; font-size: 9pt;"
    " color: #ffffff; background: #0d3d1f;"
    " border: 2px solid #7bd389; padding: 2px 6px;"
    "}"
)
GRAY_BTN = (
    "QPushButton {"
    " font-weight: 700; font-size: 9pt;"
    " color: #a1a1aa; background: #18181b;"
    " border: 2px solid #3f3f46; padding: 2px 6px;"
    "}"
)


class EnemySection(QWidget):
    def __init__(self, state, event_bus, parent=None):
        super().__init__(parent)
        self.state = state
        self.event_bus = event_bus

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)

        # ── Tüm form: Speed Mode + Cone geometry aynı QFormLayout ──────────
        form_widget = QWidget()
        layout = QFormLayout(form_widget)

        # Speed Mode satırı
        btn_row = QHBoxLayout()
        btn_row.setSpacing(4)
        self._locked_btn = QPushButton("LOCKED")
        self._locked_btn.setFixedWidth(90)
        self._locked_btn.clicked.connect(lambda: self._on_speed_clicked(1))
        btn_row.addWidget(self._locked_btn)

        self._unlocked_btn = QPushButton("UNLOCKED")
        self._unlocked_btn.setFixedWidth(90)
        self._unlocked_btn.clicked.connect(lambda: self._on_speed_clicked(0))
        btn_row.addWidget(self._unlocked_btn)
        btn_row.addStretch()
        layout.addRow("Speed Mode", btn_row)

        # ── Ayırıcı çubuk ─────────────────────────────────────────
        sep2 = QWidget()
        sep2.setFixedHeight(3)
        sep2.setStyleSheet("background: #4ade80; border: none;")
        layout.addRow(sep2)
        layout.addRow(QWidget(), QWidget())  # 1x boşluk

        # Cone geometry
        self.length = QDoubleSpinBox()
        self.length.setRange(10.0, 2000.0)
        self.length.setValue(state.cone_length)

        self.fov = QDoubleSpinBox()
        self.fov.setRange(10.0, 180.0)
        self.fov.setSingleStep(0.1)
        self.fov.setValue(state.cone_fov)

        self.back = QDoubleSpinBox()
        self.back.setRange(0.0, 200.0)
        self.back.setValue(state.cone_back)

        self.trail = QDoubleSpinBox()
        self.trail.setRange(0.0, 60.0)
        self.trail.setValue(state.trail_seconds)

        layout.addRow("", QWidget())  # Speed Mode ile Length arası 2x boşluk
        layout.addRow("", QWidget())
        layout.addRow("Length", self.length)
        layout.addRow("FOV", self.fov)
        layout.addRow("Back", self.back)
        layout.addRow("Trail", self.trail)

        root.addWidget(form_widget)
        root.addStretch()

        # ── Wire up ─────────────────────────────────────────────────────────
        self.length.valueChanged.connect(self._save)
        self.fov.valueChanged.connect(self._save)
        self.back.valueChanged.connect(self._save)
        self.trail.valueChanged.connect(self._save)

        self._refresh_speed_btns()

    def _save(self):
        self.state.cone_length = float(self.length.value())
        self.state.cone_fov = float(self.fov.value())
        self.state.cone_back = float(self.back.value())
        self.state.trail_seconds = float(self.trail.value())
        self.event_bus.state_changed.emit("cone")

    # ── SPEED MODE ──────────────────────────────────────────────────────────
    def _on_speed_clicked(self, mode: int) -> None:
        self.state.intikal_speed_mode = int(mode)
        self._refresh_speed_btns()
        self.event_bus.state_changed.emit("intikal")

    def _refresh_speed_btns(self) -> None:
        cur = int(self.state.intikal_speed_mode)
        self._locked_btn.setStyleSheet(GREEN_BTN if cur == 1 else GRAY_BTN)
        self._unlocked_btn.setStyleSheet(GREEN_BTN if cur == 0 else GRAY_BTN)
