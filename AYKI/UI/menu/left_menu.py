"""
LeftMenu — resizable slide-out panel.

Structure
---------
┌──────────────────────┐
│ ← back  │  Title     │  header (30 px, #141414, borders top/left/right)
├──────────────────────┤
│                      │
│   QStackedWidget     │  body (stretch, #000000)
│   (pages by rail-id) │
│                      │
└──────────────────────┘

Pages are registered via ``add_page()`` and identified by a Qt property
``"rid"`` set on each page widget.
"""

from __future__ import annotations

import os
import logging
from typing import Optional, Dict

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel,
    QStackedWidget,
)
from PyQt6.QtCore import Qt, pyqtSignal

from UI.constants import (
    S_MENU_HEAD_H, S_BACK_CELL, S_BACK_PIX, S_BORDER,
    C_BAR, C_BORDER, C_TRANSP,
    BORDER_TOP, BORDER_LEFT, BORDER_RIGHT, BORDER_BOTTOM,
    RAIL_TITLES, IMG,
    FONT_SM_BOLD, FONT_H1,
)
from UI.helpers import box, pixmap_label

_log = logging.getLogger(__name__)


class LeftMenu(QWidget):
    """Resizable left-side panel with header + stacked body."""

    close_requested = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMinimumWidth(120)
        self._title: Optional[str] = None

        # ── Outer layout ───────────────────────────────────────────────
        self.setLayout(QVBoxLayout())
        self.layout().setContentsMargins(0, 0, 0, 0)
        self.layout().setSpacing(0)

        # ── Header ─────────────────────────────────────────────────────
        self._title_label = QLabel("")
        self._title_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._title_label.setStyleSheet(
            f"{C_BAR} {FONT_H1} color: #a1a1aa; padding-left: 4px;"
        )

        header = box(
            f"{C_BAR} {BORDER_TOP} {BORDER_LEFT} {BORDER_RIGHT} {BORDER_BOTTOM}",
            QHBoxLayout,
        )
        header.setFixedHeight(S_MENU_HEAD_H)

        # back button
        back_btn = QPushButton()
        back_btn.setFixedSize(S_BACK_CELL, S_BACK_CELL)
        back_btn.setFlat(True)
        back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        back_btn.setStyleSheet(f"{C_TRANSP} border: none;")

        back_icon = pixmap_label(
            os.path.join(IMG, "back_logo.png"),
            S_BACK_PIX, S_BACK_PIX, S_BACK_CELL, S_BACK_CELL,
            fallback="\u2190",
        )
        back_icon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        back_icon.setParent(back_btn)
        back_btn.clicked.connect(self._on_close)

        header.layout().addWidget(back_btn)
        header.layout().addWidget(self._title_label, stretch=1)
        self.layout().addWidget(header)

        # ── Body (stacked pages) ───────────────────────────────────────
        self._stack = QStackedWidget()
        self._stack.setStyleSheet(
            f"background-color: {C_BORDER};"
            f" border-left: {S_BORDER}px solid {C_BORDER};"
            f" border-right: {S_BORDER}px solid {C_BORDER};"
            f" border-bottom: {S_BORDER}px solid {C_BORDER};"
        )
        self.layout().addWidget(self._stack, stretch=1)

    # ── Public ──────────────────────────────────────────────────────────

    def add_page(self, rid: str, page: QWidget) -> None:
        """Register *page* identified by its ``"rid"`` property."""
        page.setProperty("rid", rid)
        self._stack.addWidget(page)

    def show_page(self, rid: str) -> None:
        """Switch the body to the page whose ``"rid"`` property matches."""
        for i in range(self._stack.count()):
            widget = self._stack.widget(i)
            if widget is not None and widget.property("rid") == rid:
                self._stack.setCurrentIndex(i)
                self._title_label.setText(RAIL_TITLES.get(rid, rid))
                self._title = rid
                return
        _log.warning("LeftMenu: no page registered for rid=%r", rid)

    def hide_panel(self) -> None:
        self.hide()
        self._title = None

    def show_panel(self, rid: str) -> None:
        self.show_page(rid)
        self.show()

    # ── Internal ────────────────────────────────────────────────────────

    def _on_close(self) -> None:
        """Back button clicked — emit signal (slot‑safe)."""
        try:
            self.close_requested.emit()
        except Exception:
            _log.exception("Error emitting close_requested")
