"""
AYKI UI — 16:9 main window.

Wiring
------
    TopBar
    Body (QHBoxLayout)
     ├── LeftRail      (45 px, fixed)
     └── QSplitter     (resizable)
          ├── LeftMenu  (start hidden, opens on rail click)
          └── QWidget   (right content — placeholder black)

Slots are wrapped so a single exception cannot poison the Qt event loop.
"""

from __future__ import annotations

import os
import logging
from typing import Optional

from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QSplitter,
)
from PyQt6.QtCore import Qt

from UI.constants import (
    C_BG, C_BAR, C_BORDER,
    S_TOPBAR_H, S_RAIL_W, S_GAP, S_SPLIT_HANDLE,
    BORDER_BOTTOM, BORDER_RIGHT,
    S_TOPBAR_LOGO, S_TOPBAR_LOGO_W, S_TOPBAR_LOGO_H, S_TOPBAR_LOGO_P,
    IMG,
)
from UI.helpers import box, setup_fonts, pixmap_label
from UI.rail.left_rail import LeftRail
from UI.menu.left_menu import LeftMenu
from UI.pages import build_lock_page, build_dive_page, build_hss_page

_log = logging.getLogger(__name__)


class AykiWindow(QMainWindow):
    """Main AYKI‑UI window (16:9)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        setup_fonts()
        self.setWindowTitle("AYKI UI")
        self.resize(1280, 720)
        self._menu_visible = False

        # ── Root ──────────────────────────────────────────────────────
        root = box(C_BG, QVBoxLayout)
        self.setCentralWidget(root)

        root.layout().addWidget(self._build_top_bar())
        root.layout().addWidget(_sep(), stretch=0)
        root.layout().addWidget(self._build_body(), stretch=1)

    # ── Top bar ──────────────────────────────────────────────────────────

    def _build_top_bar(self) -> QWidget:
        bar = box(f"{C_BAR}", QHBoxLayout)
        bar.setFixedHeight(S_TOPBAR_H)

        logo = pixmap_label(
            os.path.join(IMG, S_TOPBAR_LOGO),
            S_TOPBAR_LOGO_P, S_TOPBAR_LOGO_H,
            S_TOPBAR_LOGO_W, S_TOPBAR_LOGO_H,
            fallback="ANAFARTA",
        )
        bar.layout().addWidget(logo)
        bar.layout().addStretch(1)
        return bar

    # ── Body ────────────────────────────────────────────────────────────

    def _build_body(self) -> QWidget:
        row = box(C_BG, QHBoxLayout)

        # Left rail (fixed 45px) — wrapper 47px = 45 content + 2px right border
        rail_wrap = box(f"{C_BAR} {BORDER_RIGHT}")
        rail_wrap.setFixedWidth(S_RAIL_W + 2)
        self._rail = LeftRail()
        self._rail.clicked.connect(self._on_rail_clicked)
        rail_wrap.setLayout(QVBoxLayout())
        rail_wrap.layout().setContentsMargins(0, 0, 0, 0)
        rail_wrap.layout().setSpacing(0)
        rail_wrap.layout().addWidget(self._rail)
        row.layout().addWidget(rail_wrap)

        # Content area right of rail with gaps
        content = box(C_BG, QVBoxLayout)
        content.layout().addSpacing(S_GAP)

        # Inner horizontal row: left gap | menu splitter | right stretch
        inner = box(C_BG, QHBoxLayout)
        inner.layout().addSpacing(S_GAP)

        # Menu (resizable) + right placeholder
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setHandleWidth(0)
        split.setStyleSheet(
            f"QSplitter::handle {{ background: {C_BORDER}; }}"
        )
        split.setChildrenCollapsible(False)

        self._menu = LeftMenu()
        self._menu.close_requested.connect(self._on_close_menu)
        _add_pages_to_menu(self._menu)
        self._menu.hide()
        split.addWidget(self._menu)

        # Right content placeholder
        right = box(C_BG)
        split.addWidget(right)
        split.setSizes([0, 9999])

        inner.layout().addWidget(split, stretch=1)
        content.layout().addWidget(inner, stretch=1)
        content.layout().addSpacing(S_GAP)

        row.layout().addWidget(content, stretch=1)
        return row

    # ── Slot handlers (wrapped) ────────────────────────────────────────

    def _on_rail_clicked(self, rid: str) -> None:
        """Rail button clicked."""
        try:
            if not rid:
                self._close_menu()
                return
            self._menu.show_panel(rid)
            self._menu_visible = True
        except Exception:
            _log.exception("Error handling rail click rid=%r", rid)

    def _on_close_menu(self) -> None:
        """Back button or re-click closes the menu."""
        try:
            self._close_menu()
        except Exception:
            _log.exception("Error handling close_menu")

    # ── Helpers ─────────────────────────────────────────────────────────

    def _close_menu(self) -> None:
        self._menu.hide_panel()
        self._rail.set_active(None)
        self._menu_visible = False


def _sep() -> QWidget:
    """1px separator line (#353535)."""
    line = QWidget()
    line.setFixedHeight(1)
    line.setStyleSheet(f"background-color: {C_BORDER};")
    return line


# ═══════════════════════════════════════════════════════════════════════════════
#  Page registration (call once at init)
# ═══════════════════════════════════════════════════════════════════════════════

def _add_pages_to_menu(menu: LeftMenu) -> None:
    """Register all placeholder pages with *menu*."""
    for rid, builder in [
        ("lock", build_lock_page),
        ("dive", build_dive_page),
        ("hss",  build_hss_page),
    ]:
        try:
            menu.add_page(rid, builder())
        except Exception:
            _log.exception("Failed to build page for rid=%r", rid)

