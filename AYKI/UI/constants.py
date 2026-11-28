"""
AYKI UI — single-source-of-truth constants.

Never import from this module with ``*`` — always import individual names.
The few callables (``_border``, ``_app_root``) are prefixed ``_`` and
evaluated at module level for brevity.
"""

from __future__ import annotations

import os
import logging

_log = logging.getLogger(__name__)

# ═══════════════════════════════════════════════════════════════════════════════
#  Colour palette  (valid CSS *property: value;* snippets)
# ═══════════════════════════════════════════════════════════════════════════════

C_BG     = "background-color: #000000;"   # root / content / menu-body
C_BAR    = "background-color: #1A1A1A;"   # top-bar / left-rail / menu-header
C_ACTIVE = "background-color: #000000;"   # active rail-button
C_BORDER = "#353535"                      # structural border colour
C_TRANSP = "background: transparent;"     # transparent overlay

# ═══════════════════════════════════════════════════════════════════════════════
#  Typography  (CSS fragments — use as  f"{FONT_BODY_BOLD} color: #fff;")
# ═══════════════════════════════════════════════════════════════════════════════

FONT_FAMILY = "\"Inter\", system-ui, -apple-system, sans-serif"

S_SM   = 8     # small   — labels, captions
S_BODY = 10    # body    — controls, readouts
S_H1   = 12    # heading — titles

FONT_SM        = f"font-family: {FONT_FAMILY}; font-size: {S_SM}pt; font-weight: 500;"
FONT_SM_BOLD   = f"font-family: {FONT_FAMILY}; font-size: {S_SM}pt; font-weight: 700;"
FONT_BODY      = f"font-family: {FONT_FAMILY}; font-size: {S_BODY}pt; font-weight: 500;"
FONT_BODY_BOLD = f"font-family: {FONT_FAMILY}; font-size: {S_BODY}pt; font-weight: 700;"
FONT_H1        = f"font-family: {FONT_FAMILY}; font-size: {S_H1}pt; font-weight: 500;"
FONT_H1_BOLD   = f"font-family: {FONT_FAMILY}; font-size: {S_H1}pt; font-weight: 700;"

# ── CSS fragments (border helpers) ──────────────────────────────────────────
# Use as:  f"{C_BAR} {BORDER_RIGHT}"
S_BORDER = 1   # px — MUST precede _border() calls

def _border(edge: str) -> str:
    """Return ``border-{edge}: {S_BORDER}px solid {C_BORDER};``."""
    return f"border-{edge}: {S_BORDER}px solid {C_BORDER};"

BORDER_BOTTOM = _border("bottom")
BORDER_RIGHT  = _border("right")
BORDER_TOP    = _border("top")
BORDER_LEFT   = _border("left")
BORDER_ALL    = f"border: {S_BORDER}px solid {C_BORDER};"

# ═══════════════════════════════════════════════════════════════════════════════
#  Geometry  (pixels — everything is integer)
# ═══════════════════════════════════════════════════════════════════════════════

S_RAIL_W       = 45    # left icon rail width
S_TOPBAR_H     = 45    # top bar height
S_MENU_HEAD_H  = 30    # left-menu header height
S_GAP          = 7     # spacing around menu
S_SPLIT_HANDLE = 4     # splitter handle width

# ═══════════════════════════════════════════════════════════════════════════════
#  Icon sizes
# ═══════════════════════════════════════════════════════════════════════════════

S_RAIL_ICON_CELL = 45   # rail-button cell (w×h, square)
S_RAIL_ICON_PIX  = 30   # pixmap scaled into rail button
S_BACK_CELL      = 30   # back-button cell
S_BACK_PIX       = 25   # back-logo pixmap

S_TOPBAR_LOGO   = "anafarta_logo.png"
S_TOPBAR_LOGO_W = 45   # logo cell width
S_TOPBAR_LOGO_H = 45    # logo cell height (= S_TOPBAR_H)
S_TOPBAR_LOGO_P = 35    # pixmap max dimension inside cell

# ═══════════════════════════════════════════════════════════════════════════════
#  Asset roots
# ═══════════════════════════════════════════════════════════════════════════════

def _app_root() -> str:
    """Absolute path to project root (two levels up from *this* file)."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

APP_ROOT = _app_root()
IMG      = os.path.join(APP_ROOT, "images", "logos")

# ═══════════════════════════════════════════════════════════════════════════════
#  Rail button mapping  (single source of truth for ids / assets / titles)
# ═══════════════════════════════════════════════════════════════════════════════

RAIL_LOCK = "lock"
RAIL_DIVE = "dive"
RAIL_HSS  = "hss"

RAIL_IDS: tuple[str, ...] = (RAIL_LOCK, RAIL_DIVE, RAIL_HSS)

RAIL_ASSETS: dict[str, str] = {
    RAIL_LOCK: "lock_logo.png",
    RAIL_DIVE: "dive_logo.png",
    RAIL_HSS:  "hss_logo.png",
}

RAIL_TITLES: dict[str, str] = {
    RAIL_LOCK: "KİLİTLENME",
    RAIL_DIVE: "QR DALIŞ",
    RAIL_HSS:  "HSS KAÇIŞ",
}
