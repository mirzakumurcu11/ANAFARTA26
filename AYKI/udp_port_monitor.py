#!/usr/bin/env python3
"""Compact GUI UDP monitor with column-based live updates."""

from __future__ import annotations

import datetime as dt
import json
import socket
import sys
from dataclasses import dataclass
from typing import Dict

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import (
    QApplication,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

POLL_INTERVAL_MS = 33  # ~30 Hz
MAX_BYTES = 65535

PORTS = {
    37003: "QT -> YKI",
    37004: "YKI -> QT",
    37005: "MP -> QT (OWN)",
    38004: "QT -> MP",
}


@dataclass
class PortState:
    port: int
    label: str
    enabled: bool = True
    sock: socket.socket | None = None
    last_from: str = "-"
    last_time: str = "-"
    last_text: str = "No packet yet."


class PortColumn(QWidget):
    def __init__(self, state: PortState, parent=None):
        super().__init__(parent)
        self.state = state

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        header = QHBoxLayout()
        self.title = QLabel(f"{state.port} | {state.label}")
        self.toggle = QPushButton("ON")
        self.toggle.setCheckable(True)
        self.toggle.setChecked(True)
        self.toggle.setFixedWidth(67)
        header.addWidget(self.title, 1)
        header.addWidget(self.toggle)

        meta = QGridLayout()
        self.from_lbl = QLabel("From: -")
        self.time_lbl = QLabel("Time: -")
        meta.addWidget(self.from_lbl, 0, 0)
        meta.addWidget(self.time_lbl, 1, 0)

        self.payload = QTextEdit()
        self.payload.setReadOnly(True)
        self.payload.setMinimumHeight(280)
        self.payload.setPlainText(state.last_text)

        root.addLayout(header)
        root.addLayout(meta)
        root.addWidget(self.payload, 1)

        self.toggle.clicked.connect(self._on_toggle)
        self._sync_toggle_style()

    def _on_toggle(self) -> None:
        self.state.enabled = self.toggle.isChecked()
        self.toggle.setText("ON" if self.state.enabled else "OFF")
        self._sync_toggle_style()

    def _sync_toggle_style(self) -> None:
        self.toggle.setStyleSheet(
            "font-weight: 800; color: #7bd389; border: 2px solid #7bd389;"
            if self.state.enabled
            else "font-weight: 800; color: #ef476f; border: 2px solid #ef476f;"
        )

    def render(self) -> None:
        self.from_lbl.setText(f"From: {self.state.last_from}")
        self.time_lbl.setText(f"Time: {self.state.last_time}")

        vs = self.payload.verticalScrollBar()
        hs = self.payload.horizontalScrollBar()
        v = vs.value()
        h = hs.value()
        self.payload.setPlainText(self.state.last_text)
        vs.setValue(v)
        hs.setValue(h)


class UdpPortMonitor(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("UDP Port Monitor")
        self.resize(1280, 420)

        self.states: Dict[int, PortState] = {p: PortState(port=p, label=l) for p, l in PORTS.items()}
        self.columns: Dict[int, PortColumn] = {}

        root = QHBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(10)

        for port in PORTS:
            col = PortColumn(self.states[port], self)
            self.columns[port] = col
            root.addWidget(col, 1)

        self._open_all()

        self.timer = QTimer(self)
        self.timer.setInterval(POLL_INTERVAL_MS)
        self.timer.timeout.connect(self._tick)
        self.timer.start()

    def _open_socket(self, port: int) -> socket.socket | None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("0.0.0.0", port))
            sock.setblocking(False)
            return sock
        except OSError as ex:
            sock.close()
            self.states[port].last_text = f"Bind failed: {ex}"
            self.states[port].last_time = dt.datetime.now().strftime("%H:%M:%S.%f")[:-3]
            return None

    def _open_all(self) -> None:
        for port, state in self.states.items():
            state.sock = self._open_socket(port)
            self.columns[port].render()

    def _tick(self) -> None:
        now = dt.datetime.now().strftime("%H:%M:%S.%f")[:-3]

        for port, state in self.states.items():
            if not state.enabled or state.sock is None:
                continue

            got = False
            while True:
                try:
                    raw, remote = state.sock.recvfrom(MAX_BYTES)
                except BlockingIOError:
                    break
                except OSError as ex:
                    state.last_text = f"Read failed: {ex}"
                    state.last_time = now
                    got = True
                    break

                text = raw.decode("utf-8", errors="replace").strip()
                if not text:
                    text = "<empty payload>"
                else:
                    try:
                        text = json.dumps(json.loads(text), indent=2, ensure_ascii=True)
                    except Exception:
                        pass

                state.last_from = f"{remote[0]}:{remote[1]}"
                state.last_time = now
                state.last_text = text
                got = True

            if got:
                self.columns[port].render()

    def closeEvent(self, event) -> None:
        self.timer.stop()
        for state in self.states.values():
            if state.sock is None:
                continue
            try:
                state.sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                state.sock.close()
            except Exception:
                pass
            state.sock = None
        super().closeEvent(event)


def main() -> int:
    app = QApplication(sys.argv)
    w = UdpPortMonitor()
    w.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
