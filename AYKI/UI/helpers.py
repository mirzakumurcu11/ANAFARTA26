"""
Zero-boilerplate helpers for AYKI UI widgets.

Public API
----------
box(style, layout_cls=None)  → QWidget  with zero margins/spacing
pixmap_label(path, …)        → QLabel   with a scaled QPixmap (or fallback)
"""

from __future__ import annotations

import os
import logging
from typing import Optional, Union

from PyQt6.QtWidgets import QWidget, QLabel, QLayout, QApplication
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPixmap, QFont

_log = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════════════════════════
#  Widget factories
# ═══════════════════════════════════════════════════════════════════════════════

def box(style: str, layout_cls: Optional[type[QLayout]] = None) -> QWidget:
    """Create a zero-margin/spacing widget with an optional layout.

    Parameters
    ----------
    style:
        Valid Qt stylesheet string  (e.g. ``"background-color: #000;"``).
    layout_cls:
        If provided, a fresh layout of this type is installed with
        ``contentsMargins = (0,0,0,0)`` and ``spacing = 0``.
    """
    w = QWidget()
    w.setStyleSheet(style)
    if layout_cls is not None:
        lay = layout_cls()
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        w.setLayout(lay)
    return w


def pixmap_label(
    path: str,
    pix_w: int,
    pix_h: int,
    cell_w: int,
    cell_h: int,
    *,
    fallback: str = "?",
) -> QLabel:
    """Return a QLabel displaying a smoothly-scaled pixmap, or fallback text.

    If the file is missing / corrupted / unreadable a *fallback* string is
    shown instead — the helper **never** raises.
    """
    lbl = QLabel()
    lbl.setFixedSize(cell_w, cell_h)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setStyleSheet("background: transparent;")

    pix = _safe_pixmap(path)
    if pix is not None:
        try:
            pix = pix.scaled(
                pix_w, pix_h,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            lbl.setPixmap(pix)
        except Exception:
            _log.exception("Pixmap scale failed: %s", path)
            lbl.setText(fallback)
    else:
        lbl.setText(fallback)

    return lbl


# ═══════════════════════════════════════════════════════════════════════════════
#  Font rendering
# ═══════════════════════════════════════════════════════════════════════════════

def setup_fonts() -> None:
    """Apply subpixel antialiasing to the application font.

    Call once after ``QApplication`` is created.
    """
    app = QApplication.instance()
    if app is None:
        return
    font = QFont()
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    font.setStyleStrategy(
        QFont.StyleStrategy.PreferAntialias
        | QFont.StyleStrategy.PreferQuality
    )
    app.setFont(font)


# ═══════════════════════════════════════════════════════════════════════════════
#  Internal
# ═══════════════════════════════════════════════════════════════════════════════

def _safe_pixmap(path: str) -> Optional[QPixmap]:
    """Load a QPixmap, returning ``None`` on *any* failure.

    Sanity-checks:
    * file exists
    * Qt can decode the image (``isNull()``)
    * unexpected exceptions are caught and logged
    """
    try:
        if not os.path.isfile(path):
            _log.warning("Asset not found: %s", path)
            return None
        pix = QPixmap(path)
        if pix.isNull():
            _log.warning("Could not decode image: %s", path)
            return None
        return pix
    except Exception:
        _log.exception("Unexpected error loading asset: %s", path)
        return None

