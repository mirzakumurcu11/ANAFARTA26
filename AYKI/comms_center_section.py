import json
import time
from typing import Optional

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import QGroupBox, QSplitter, QTextEdit, QVBoxLayout, QWidget


class CommsCenterSection(QWidget):
    def __init__(self, event_bus, parent=None):
        super().__init__(parent)
        self.event_bus = event_bus
        self._last_yki_change_ms = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        self.json_out_box, self.json_out_text = self._make_panel("JSON OUT")
        self.yki_json_box, self.yki_json_text = self._make_collapsible_panel("YKI JSON IN")
        self.mp_json_box, self.mp_json_text = self._make_collapsible_panel("MP JSON IN")

        self.json_out_text.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        self.json_out_text.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.json_out_text.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        for txt in [self.yki_json_text, self.mp_json_text]:
            txt.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
            txt.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            txt.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        self.yki_json_text.setStyleSheet("border: 2px solid #ef476f;")

        right_side = QWidget()
        right_layout = QVBoxLayout(right_side)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(10)
        right_layout.addWidget(self.yki_json_box)
        right_layout.addWidget(self.mp_json_box)

        self.top_split = QSplitter(Qt.Orientation.Horizontal)
        self.top_split.setChildrenCollapsible(False)
        self.top_split.addWidget(self.json_out_box)
        self.top_split.addWidget(right_side)
        self.top_split.setStretchFactor(0, 1)
        self.top_split.setStretchFactor(1, 1)
        self.top_split.setSizes([420, 420])

        root.addWidget(self.top_split, 1)

        # ── Throttled text updates (max ~2 Hz to avoid UI freeze) ──
        self._pending_json_out: Optional[str] = None
        self._pending_yki: Optional[str] = None
        self._pending_mp: Optional[str] = None
        self.event_bus.outgoing_json_text.connect(self._buffer_json_out)
        self.event_bus.yki_json_in_text.connect(self._buffer_yki)
        self.event_bus.mp_json_in_text.connect(self._buffer_mp)

        self._text_flush_timer = QTimer(self)
        self._text_flush_timer.setInterval(500)  # 2 Hz
        self._text_flush_timer.timeout.connect(self._flush_text_buffers)
        self._text_flush_timer.start()

        self.health_timer = QTimer(self)
        self.health_timer.setInterval(1500)
        self.health_timer.timeout.connect(self._health_tick)
        self.health_timer.start()

    def _make_panel(self, title: str):
        box = QGroupBox(title)
        layout = QVBoxLayout(box)
        text = QTextEdit()
        text.setMinimumHeight(120)
        text.setReadOnly(True)
        layout.addWidget(text)
        return box, text

    def _make_collapsible_panel(self, title: str):
        box = QGroupBox(title)
        box.setCheckable(True)
        box.setChecked(True)
        layout = QVBoxLayout(box)
        layout.setContentsMargins(10, 10, 10, 10)
        text = QTextEdit()
        text.setMinimumHeight(100)
        text.setReadOnly(True)
        layout.addWidget(text)
        text.setVisible(True)
        box.toggled.connect(text.setVisible)
        return box, text

    def _set_text_preserve_scroll(self, editor: QTextEdit, text: str) -> None:
        if editor.toPlainText() == text:
            return

        vbar = editor.verticalScrollBar()
        hbar = editor.horizontalScrollBar()

        old_v = vbar.value()
        old_h = hbar.value()
        at_bottom = old_v >= (vbar.maximum() - 2)
        at_right = old_h >= (hbar.maximum() - 2)

        editor.setPlainText(text)

        if at_bottom:
            vbar.setValue(vbar.maximum())
        else:
            vbar.setValue(min(old_v, vbar.maximum()))

        if at_right:
            hbar.setValue(hbar.maximum())
        else:
            hbar.setValue(min(old_h, hbar.maximum()))

    # ── Buffered (throttled) text setters ────────────────────────────
    def _buffer_json_out(self, text: str) -> None:
        self._pending_json_out = text

    def _buffer_yki(self, text: str) -> None:
        self._pending_yki = text
        self._last_yki_change_ms = int(time.time() * 1000)

    def _buffer_mp(self, text: str) -> None:
        self._pending_mp = text

    def _flush_text_buffers(self) -> None:
        """Flush all buffered QTextEdit updates at once (called by timer)."""
        if self._pending_json_out is not None:
            self._set_text_preserve_scroll(self.json_out_text, self._pending_json_out)
            self._pending_json_out = None
        if self._pending_yki is not None:
            self._set_text_preserve_scroll(self.yki_json_text, self._pending_yki)
            self._update_yki_border(self._pending_yki)
            self._pending_yki = None
        if self._pending_mp is not None:
            self._set_text_preserve_scroll(self.mp_json_text, self._pending_mp)
            self._pending_mp = None

    def _update_yki_border(self, text: str) -> None:
        has_enemy = False
        try:
            payload = json.loads(text.split("\n", 1)[-1] if "\n" in text else text)
            root = payload.get("data", payload) if isinstance(payload, dict) else {}
            konum = root.get("konumBilgileri", []) if isinstance(root, dict) else []
            has_enemy = isinstance(konum, list) and len(konum) > 0
        except Exception:
            pass
        color = "#7bd389" if has_enemy else "#ef476f"
        self.yki_json_text.setStyleSheet(f"border: 2px solid {color};")

    def _health_tick(self) -> None:
        now = int(time.time() * 1000)
        healthy = (now - self._last_yki_change_ms) <= 1500
        color = "#7bd389" if healthy else "#ef476f"
        if not healthy:
            self.yki_json_text.setStyleSheet(f"border: 2px solid {color};")
