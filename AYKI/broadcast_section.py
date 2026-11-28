import time

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import (
    QCheckBox,
    QGridLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from PyQt6.QtCore import Qt


class BroadcastSection(QWidget):
    def __init__(self, state, event_bus, parent=None, show_panels: bool = True):
        super().__init__(parent)
        self.state = state
        self.event_bus = event_bus
        self._last_incoming_change_ms = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(8)

        row = QGridLayout()
        row.setHorizontalSpacing(8)
        row.setVerticalSpacing(6)
        self.ip_edit = QLineEdit(state.broadcast_ip)
        self.port_edit = QLineEdit(str(state.broadcast_port))
        self.test_ip_edit = QLineEdit(state.test_ip)
        self.test_port_edit = QLineEdit(str(state.test_port if state.test_port > 0 else ""))
        self.broadcast_toggle = QCheckBox("Broadcast")
        self.broadcast_toggle.setText("Broadcast ALWAYS ON")
        self.broadcast_toggle.setChecked(True)
        self.broadcast_toggle.setEnabled(False)

        self.port_edit.setMaximumWidth(100)
        self.test_port_edit.setMaximumWidth(100)

        row.addWidget(QLabel("IP"), 0, 0); row.addWidget(self.ip_edit, 0, 1)
        row.addWidget(QLabel("Port"), 0, 2); row.addWidget(self.port_edit, 0, 3)
        row.addWidget(QLabel("Test IP"), 1, 0); row.addWidget(self.test_ip_edit, 1, 1)
        row.addWidget(QLabel("Test Port"), 1, 2); row.addWidget(self.test_port_edit, 1, 3)
        row.addWidget(self.broadcast_toggle, 0, 4)
        root.addLayout(row)

        if show_panels:
            panels = QSplitter(Qt.Orientation.Horizontal)
            json_box, self.json_out = self._make_panel("JSON OUT")
            qr_box, self.last_qr = self._make_panel("LAST QR PARAM")
            incoming_box, self.incoming = self._make_panel("INCOMING COMMS")
            self.incoming.setStyleSheet("border: 2px solid #ef476f;")
            panels.addWidget(json_box)
            panels.addWidget(qr_box)
            panels.addWidget(incoming_box)
            panels.setSizes([360, 320, 360])
            panels.setMinimumHeight(390)
            root.addWidget(panels)

        self.broadcast_toggle.stateChanged.connect(self._on_value_changed)
        for widget in [self.ip_edit, self.port_edit, self.test_ip_edit, self.test_port_edit]:
            widget.editingFinished.connect(self._on_value_changed)

        if show_panels:
            self.event_bus.outgoing_json_text.connect(self.json_out.setPlainText)
            self.event_bus.incoming_comms_text.connect(self._set_incoming)
            self.event_bus.qr_saved.connect(lambda d: self.last_qr.setPlainText(str(d)))

        if show_panels:
            self.health_timer = QTimer(self)
            self.health_timer.setInterval(1500)
            self.health_timer.timeout.connect(self._health_tick)
            self.health_timer.start()

    def _make_panel(self, title: str):
        box = QGroupBox(title)
        layout = QVBoxLayout(box)
        text = QTextEdit()
        text.setMinimumHeight(360)
        text.setReadOnly(True)
        layout.addWidget(text)
        box.setLayout(layout)
        return box, text

    def _set_incoming(self, text: str) -> None:
        self.incoming.setPlainText(text)
        self._last_incoming_change_ms = int(time.time() * 1000)

    def _health_tick(self) -> None:
        now = int(time.time() * 1000)
        healthy = (now - self._last_incoming_change_ms) <= 1500
        color = "#7bd389" if healthy else "#ef476f"
        self.incoming.setStyleSheet(f"border: 2px solid {color};")

    def _sync_state(self) -> None:
        self.state.broadcast_active = True
        self.state.broadcast_ip = self.ip_edit.text().strip() or "127.0.0.1"
        self.state.broadcast_port = int(self.port_edit.text().strip() or "37003")
        self.state.test_ip = self.test_ip_edit.text().strip()
        self.state.test_port = int(self.test_port_edit.text().strip() or "0")

        self.event_bus.state_changed.emit("broadcast")

    def _on_value_changed(self, *args) -> None:
        self._sync_state()

