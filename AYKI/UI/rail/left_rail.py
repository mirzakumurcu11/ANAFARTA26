"""
LeftRail — 45 px vertical icon bar with three mode buttons.

Behaviour
--------
* Click a button → activate it (black background), de-activate the others,
  emit ``clicked(rid)``.
* Re-click the active button → de-activate all, emit ``clicked("")``.
* Slots are wrapped in try/except so a single misbehaving handler cannot
  corrupt the Qt event loop.
"""

from __future__ import annotations

import os
import logging
from typing import Optional, Dict

from PyQt6.QtWidgets import QWidget, QVBoxLayout, QPushButton
from PyQt6.QtCore import Qt, pyqtSignal

from UI.constants import (
    S_RAIL_ICON_CELL, S_RAIL_ICON_PIX,
    C_ACTIVE, C_TRANSP,
    RAIL_IDS, RAIL_ASSETS, IMG,
)
from UI.helpers import pixmap_label

_log = logging.getLogger(__name__)


class LeftRail(QWidget):
    """45 px wide left icon rail — pure container, styling from parent."""

    clicked = pyqtSignal(str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._buttons: Dict[str, QPushButton] = {}
        self._active: Optional[str] = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.setAlignment(Qt.AlignmentFlag.AlignTop)

        for rid in RAIL_IDS:
            btn = self._make_button(rid)
            self._buttons[rid] = btn
            lay.addWidget(btn)

    # ── Factory ──────────────────────────────────────────────────────────

    def _make_button(self, rid: str) -> QPushButton:
        path = os.path.join(IMG, RAIL_ASSETS.get(rid, ""))

        btn = QPushButton(self)
        btn.setFixedSize(45, S_RAIL_ICON_CELL)
        btn.setFlat(True)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)

        # Icon overlay (transparent to mouse so button receives clicks)
        icon = pixmap_label(
            path, S_RAIL_ICON_PIX, S_RAIL_ICON_PIX,
            S_RAIL_ICON_CELL, S_RAIL_ICON_CELL,
            fallback=rid.upper(),
        )
        icon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        icon.setParent(btn)

        btn.clicked.connect(lambda *, r=rid: self._on_click(r))
        self._restyle(btn, False)
        return btn

    # ── Click handler (wrapped) ─────────────────────────────────────────

    def _on_click(self, rid: str) -> None:
        """Handle button click — toggle active state."""
        try:
            if self._active == rid:
                self._set_active(None)
            else:
                self._set_active(rid)
            self.clicked.emit(self._active or "")
        except Exception:
            _log.exception("Unhandled error in LeftRail click handler")

    # ── Public API ──────────────────────────────────────────────────────

    def set_active(self, rid: Optional[str]) -> None:
        """Programmatically activate *rid* (or ``None`` to clear)."""
        self._set_active(rid)

    # ── Internal state ──────────────────────────────────────────────────

    def _set_active(self, rid: Optional[str]) -> None:
        """Update visual state, silently (no signal)."""
        for r, btn in self._buttons.items():
            try:
                self._restyle(btn, r == rid)
            except RuntimeError:
                pass  # button's C++ object already destroyed
        self._active = rid

    # ── Style helper ────────────────────────────────────────────────────

    def _restyle(self, btn: QPushButton, active: bool) -> None:
        """Apply active / inactive stylesheet."""
        if active:
            btn.setStyleSheet(f"{C_ACTIVE} border: none;")
        else:
            btn.setStyleSheet(f"{C_TRANSP} border: none;")
