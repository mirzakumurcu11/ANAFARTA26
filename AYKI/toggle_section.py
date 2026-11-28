from PyQt6.QtCore import QEasingCurve, QPropertyAnimation, pyqtSignal
from PyQt6.QtWidgets import QGraphicsOpacityEffect, QGridLayout, QLabel, QPushButton, QWidget

from mode_manager import MODE_HSS, MODE_LOCK, MODE_QR, set_mode_enabled


class ToggleSection(QWidget):
    hss_script_clicked = pyqtSignal()
    qr_params_clicked = pyqtSignal()

    def __init__(self, state, event_bus, parent=None):
        super().__init__(parent)
        self.state = state
        self.event_bus = event_bus

        layout = QGridLayout(self)
        self._row = 0

        self.hss_btn, self.hss_lbl = self._add_toggle_row(layout, "HSS", state.hss_visible)
        self.hss_script_btn = QPushButton("HSS Script")
        layout.addWidget(self.hss_script_btn, self._row - 1, 2)
        self.hss_script_btn.clicked.connect(self.hss_script_clicked.emit)

        self.lock_btn, self.lock_lbl = self._add_toggle_row(layout, "Lock", state.lock_enabled)
        self.enemies_btn, self.enemies_lbl = self._add_toggle_row(layout, "Enemies", state.enemies_visible)

        self.qr_btn, self.qr_lbl = self._add_toggle_row(layout, "QR", state.qr_mode)
        self.qr_params_btn = QPushButton("QR Parameters")
        layout.addWidget(self.qr_params_btn, self._row - 1, 2)
        self.qr_params_btn.clicked.connect(self.qr_params_clicked.emit)

        self._animations = []
        self._syncing_ui = False

        self._normalize_initial_modes()

        self.hss_btn.clicked.connect(lambda: self._toggle_mode(MODE_HSS, self.hss_btn.isChecked()))
        self.lock_btn.clicked.connect(lambda: self._toggle_mode(MODE_LOCK, self.lock_btn.isChecked()))
        self.enemies_btn.clicked.connect(self._toggle_enemies)
        self.qr_btn.clicked.connect(lambda: self._toggle_mode(MODE_QR, self.qr_btn.isChecked()))

        self._sync_buttons()

    def _normalize_initial_modes(self) -> None:
        if self.state.qr_mode:
            set_mode_enabled(self.state, MODE_QR, True)
            return
        if self.state.hss_visible:
            set_mode_enabled(self.state, MODE_HSS, True)
            return
        if self.state.lock_enabled:
            set_mode_enabled(self.state, MODE_LOCK, True)

    def _add_toggle_row(self, layout, title: str, initial: bool):
        btn = QPushButton(title)
        btn.setCheckable(True)
        btn.setChecked(initial)
        lbl = QLabel("ON" if initial else "OFF")
        lbl.setStyleSheet("color: #7bd389;" if initial else "color: #ef476f;")
        layout.addWidget(btn, self._row, 0)
        layout.addWidget(lbl, self._row, 1)
        self._row += 1
        return btn, lbl

    def _set_label(self, lbl: QLabel, value: bool) -> None:
        lbl.setText("ON" if value else "OFF")
        lbl.setStyleSheet("color: #7bd389;" if value else "color: #ef476f;")

    def _sync_buttons(self) -> None:
        self._syncing_ui = True
        self.lock_btn.setChecked(bool(self.state.lock_enabled))
        self.enemies_btn.setChecked(bool(self.state.enemies_visible))
        self.qr_btn.setChecked(bool(self.state.qr_mode))
        self.hss_btn.setChecked(bool(self.state.hss_visible))

        self._set_label(self.lock_lbl, bool(self.state.lock_enabled))
        self._set_label(self.enemies_lbl, bool(self.state.enemies_visible))
        self._set_label(self.qr_lbl, bool(self.state.qr_mode))
        self._set_label(self.hss_lbl, bool(self.state.hss_visible))
        self._syncing_ui = False

    def _toggle_enemies(self) -> None:
        if self._syncing_ui:
            return
        self.state.enemies_visible = bool(self.enemies_btn.isChecked())
        self._set_label(self.enemies_lbl, bool(self.state.enemies_visible))
        self.event_bus.state_changed.emit("enemies_visible")

    def _animate_off(self, btn: QPushButton, lbl: QLabel) -> None:
        if btn.isChecked():
            return

        for widget in (btn, lbl):
            effect = widget.graphicsEffect()
            if not isinstance(effect, QGraphicsOpacityEffect):
                effect = QGraphicsOpacityEffect(widget)
                widget.setGraphicsEffect(effect)

            anim = QPropertyAnimation(effect, b"opacity", self)
            anim.setDuration(180)
            anim.setStartValue(1.0)
            anim.setKeyValueAt(0.5, 0.45)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.Type.InOutQuad)
            anim.finished.connect(lambda a=anim: self._animations.remove(a) if a in self._animations else None)
            self._animations.append(anim)
            anim.start()

    def _toggle_mode(self, mode: str, enabled: bool) -> None:
        if self._syncing_ui:
            return

        before = {
            MODE_LOCK: bool(self.state.lock_enabled),
            MODE_QR: bool(self.state.qr_mode),
            MODE_HSS: bool(self.state.hss_visible),
        }

        set_mode_enabled(self.state, mode, enabled)
        self._sync_buttons()

        after = {
            MODE_LOCK: bool(self.state.lock_enabled),
            MODE_QR: bool(self.state.qr_mode),
            MODE_HSS: bool(self.state.hss_visible),
        }
        pairs = {
            MODE_LOCK: (self.lock_btn, self.lock_lbl),
            MODE_QR: (self.qr_btn, self.qr_lbl),
            MODE_HSS: (self.hss_btn, self.hss_lbl),
        }

        for key, was_on in before.items():
            if was_on and not after[key]:
                btn, lbl = pairs[key]
                self._animate_off(btn, lbl)

        self.event_bus.state_changed.emit("modes")

