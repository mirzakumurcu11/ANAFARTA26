"""
Quick Actions Section — Set Mode, Change Speed, Change Alt, Arm/Disarm.

Uses event_bus.mp_command_send → UDP → C# AnafartaOverlay.cs (safe Task.Run + PortLock pattern).
"""
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

# ArduPlane flight modes (from ArduPilot ParameterMetaData)
ARDUPILOT_MODES = [
    "MANUAL", "CIRCLE", "STABILIZE", "TRAINING", "ACRO",
    "FBWA", "FBWB", "CRUISE", "AUTOTUNE", "AUTO",
    "RTL", "LOITER", "TAKEOFF", "AVOID_ADSB", "GUIDED",
    "INITIALISING", "QSTABILIZE", "QHOVER", "QLOITER",
    "QLAND", "QRTL", "QAUTOTUNE", "QACRO", "THERMAL",
]

GREEN_BTN = (
    "QPushButton {"
    " font-weight: 700; font-size: 8pt;"
    " color: #ffffff; background: #0d3d1f;"
    " border: 1px solid #7bd389; padding: 2px 4px;"
    "}"
    "QPushButton:hover { background: #14522a; }"
)
RED_BTN = (
    "QPushButton {"
    " font-weight: 700; font-size: 9pt;"
    " color: #ffffff; background: #3d0c0c;"
    " border: 1px solid #ff4a4a; padding: 4px 8px;"
    "}"
    "QPushButton:hover { background: #5c1212; }"
)
GRAY_BTN = (
    "QPushButton {"
    " font-weight: 700; font-size: 8pt;"
    " color: #a1a1aa; background: #18181b;"
    " border: 1px solid #3f3f46; padding: 2px 4px;"
    "}"
    "QPushButton:hover { background: #27272a; }"
)

LABEL_STYLE = (
    "color: #e0e0e0; font-size: 9pt; font-weight: 600;"
    " background: transparent; border: none;"
)
INPUT_STYLE = (
    "color: #fafafa; background: #0d0f14;"
    " border: 1px solid #3f3f46;"
    " font-size: 9pt; font-weight: 600; padding: 2px 4px;"
)
COMBO_STYLE = (
    "QComboBox {"
    " color: #fafafa; background: #0d0f14;"
    " border: 1px solid #3f3f46;"
    " font-size: 9pt; font-weight: 600; padding: 2px 4px;"
    "}"
    "QComboBox::drop-down { border: none; width: 16px; }"
    "QComboBox QAbstractItemView {"
    " color: #fafafa; background: #18181b;"
    " selection-background-color: #27272a;"
    "}"
)


class QuickActionsSection(QWidget):
    """Safe Quick Actions — all go through mp_command_send → UDP → C#."""

    def __init__(self, event_bus, parent=None):
        super().__init__(parent)
        self._event_bus = event_bus
        self._armed = False  # local tracking (actual state from MP)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)

        # ── 1. Set Mode ───────────────────────────────────────────────
        mode_row = QHBoxLayout()
        mode_row.setSpacing(6)
        mode_lbl = QLabel("Mode")
        mode_lbl.setStyleSheet(LABEL_STYLE)
        mode_lbl.setFixedWidth(55)
        mode_row.addWidget(mode_lbl)

        self._mode_combo = QComboBox()
        self._mode_combo.addItems(ARDUPILOT_MODES)
        self._mode_combo.setCurrentText("AUTO")
        self._mode_combo.setStyleSheet(COMBO_STYLE)
        mode_row.addWidget(self._mode_combo, 1)

        self._mode_btn = QPushButton("SET")
        self._mode_btn.setFixedWidth(42)
        self._mode_btn.setStyleSheet(GREEN_BTN)
        self._mode_btn.clicked.connect(self._on_set_mode)
        mode_row.addWidget(self._mode_btn)
        root.addLayout(mode_row)

        # ── 2. Change Speed ───────────────────────────────────────────
        spd_row = QHBoxLayout()
        spd_row.setSpacing(6)
        spd_lbl = QLabel("Speed")
        spd_lbl.setStyleSheet(LABEL_STYLE)
        spd_lbl.setFixedWidth(55)
        spd_row.addWidget(spd_lbl)

        self._speed_spin = QDoubleSpinBox()
        self._speed_spin.setRange(5.0, 50.0)
        self._speed_spin.setSingleStep(1.0)
        self._speed_spin.setValue(18.0)
        self._speed_spin.setSuffix(" m/s")
        self._speed_spin.setStyleSheet(INPUT_STYLE)
        spd_row.addWidget(self._speed_spin, 1)

        self._speed_btn = QPushButton("SET")
        self._speed_btn.setFixedWidth(42)
        self._speed_btn.setStyleSheet(GREEN_BTN)
        self._speed_btn.clicked.connect(self._on_set_speed)
        spd_row.addWidget(self._speed_btn)
        root.addLayout(spd_row)

        # ── 3. Change Altitude ────────────────────────────────────────
        alt_row = QHBoxLayout()
        alt_row.setSpacing(6)
        alt_lbl = QLabel("Alt")
        alt_lbl.setStyleSheet(LABEL_STYLE)
        alt_lbl.setFixedWidth(55)
        alt_row.addWidget(alt_lbl)

        self._alt_spin = QSpinBox()
        self._alt_spin.setRange(0, 5000)
        self._alt_spin.setSingleStep(10)
        self._alt_spin.setValue(100)
        self._alt_spin.setSuffix(" m")
        self._alt_spin.setStyleSheet(INPUT_STYLE)
        alt_row.addWidget(self._alt_spin, 1)

        self._alt_btn = QPushButton("SET")
        self._alt_btn.setFixedWidth(42)
        self._alt_btn.setStyleSheet(GREEN_BTN)
        self._alt_btn.clicked.connect(self._on_set_alt)
        alt_row.addWidget(self._alt_btn)
        root.addLayout(alt_row)

        # ── 4. Arm / Disarm ───────────────────────────────────────────
        arm_row = QHBoxLayout()
        arm_row.setSpacing(6)
        arm_lbl = QLabel("Motor")
        arm_lbl.setStyleSheet(LABEL_STYLE)
        arm_lbl.setFixedWidth(55)
        arm_row.addWidget(arm_lbl)

        self._arm_btn = QPushButton("ARM")
        self._arm_btn.setFixedWidth(80)
        self._arm_btn.setStyleSheet(RED_BTN)
        self._arm_btn.clicked.connect(self._on_arm_toggle)
        arm_row.addWidget(self._arm_btn)

        self._arm_status = QLabel("DISARMED")
        self._arm_status.setStyleSheet(
            "color: #a1a1aa; font-size: 8pt; font-weight: 700;"
            " background: transparent;"
        )
        arm_row.addWidget(self._arm_status)
        arm_row.addStretch()
        root.addLayout(arm_row)

    # ── Public ───────────────────────────────────────────────────────
    def set_armed_state(self, armed: bool) -> None:
        """Called from telemetry to keep UI in sync."""
        self._armed = bool(armed)
        if self._armed:
            self._arm_btn.setText("DISARM")
            self._arm_status.setText("ARMED")
            self._arm_status.setStyleSheet("color: #ff4a4a; font-size: 8pt; font-weight: 700; background: transparent;")
        else:
            self._arm_btn.setText("ARM")
            self._arm_status.setText("DISARMED")
            self._arm_status.setStyleSheet("color: #a1a1aa; font-size: 8pt; font-weight: 700; background: transparent;")

    # ── Handlers ─────────────────────────────────────────────────────
    def _on_set_mode(self) -> None:
        mode = self._mode_combo.currentText().strip()
        if not mode:
            return
        self._event_bus.mp_command_send.emit({"command": "set_mode", "mode": mode})

    def _on_set_speed(self) -> None:
        speed = self._speed_spin.value()
        self._event_bus.mp_command_send.emit({"command": "change_speed", "speed": speed})

    def _on_set_alt(self) -> None:
        alt = self._alt_spin.value()
        self._event_bus.mp_command_send.emit({"command": "change_alt", "alt": float(alt)})

    def _on_arm_toggle(self) -> None:
        if self._armed:
            self._event_bus.mp_command_send.emit({"command": "disarm"})
        else:
            self._event_bus.mp_command_send.emit({"command": "arm"})
