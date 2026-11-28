"""
Placeholder pages for the LeftMenu QStackedWidget.

Each factory returns a ``QWidget`` whose ``"rid"`` Qt-property matches
the rail-id it belongs to.  The page content is intentionally minimal —
replace with real widgets in follow-up work.
"""

from __future__ import annotations

from PyQt6.QtWidgets import QWidget, QLabel, QVBoxLayout
from PyQt6.QtCore import Qt

from UI.constants import C_BORDER, FONT_H1_BOLD


# ── Internal builder ────────────────────────────────────────────────────────

def _page(rid: str, label: str, accent: str) -> QWidget:
    """Return a plain placeholder page with *rid* set."""
    w = QWidget()
    w.setProperty("rid", rid)
    w.setStyleSheet(f"background-color: {C_BORDER};")
    w.setLayout(QVBoxLayout())
    w.layout().setContentsMargins(0, 0, 0, 0)

    lbl = QLabel(label)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setStyleSheet(f"{FONT_H1_BOLD} color: {accent}; background: transparent;")
    w.layout().addWidget(lbl)
    return w


# ── Public factories ────────────────────────────────────────────────────────

def build_lock_page() -> QWidget:
    return _page("lock", "KİLİTLENME\n(YOLO)", "#7bd389")


def build_dive_page() -> QWidget:
    return _page("dive", "QR DALI\u015e\n(Mod 2)", "#60a5fa")


def build_hss_page() -> QWidget:
    return _page("hss", "HSS KA\u00c7I\u015e\n(Mod 3)", "#f4a261")
