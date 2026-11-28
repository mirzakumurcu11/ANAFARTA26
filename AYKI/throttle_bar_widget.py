"""Throttle bar indicator — thin vertical bar to the left of the altitude widget.

Blue (0 %) → red (100 %) gradient background.  A horizontal indicator line
moves up/down with the current throttle percentage, and the percentage value
is drawn to the left of the indicator.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, QPointF, QRectF
from PyQt6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPen,
)
from PyQt6.QtWidgets import QWidget

from app_fonts import UI_FONT_FAMILY


class ThrottleBarWidget(QWidget):
    """A thin vertical bar showing throttle %, placed left of the altitude widget."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._throttle_pct: float = 0.0

        self.setFixedSize(50, 325)  # same height as AltitudeSideWidget

        self._font = QFont(UI_FONT_FAMILY, 10)
        self._font.setWeight(800)

    # ── Public API ────────────────────────────────────────────────────────

    def update_state(self, throttle_pct: float) -> None:
        """Call with own.throttle (0-100 %)."""
        self._throttle_pct = max(0.0, min(100.0, throttle_pct))
        try:
            self.update()
        except RuntimeError:
            pass

    # ── Paint ─────────────────────────────────────────────────────────────

    def paintEvent(self, _event) -> None:
        try:
            self._do_paint()
        except RuntimeError:
            pass  # widget deleted mid-paint

    def _do_paint(self) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = self.width()
        h = self.height()

        bar_left = 28    # text area: 0..26, bar starts at 28
        bar_right = w - 2
        bar_w = bar_right - bar_left

        # ── Solid black background (full bar) ────────────────────────
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#000000"))
        painter.drawRect(QRectF(bar_left, 0, bar_w, h))

        # ── Gradient fill only below current throttle level ──────────
        t = self._throttle_pct / 100.0
        indicator_y = h * (1.0 - t)  # 0% at bottom, 100% at top
        if t > 0.001:
            grad = QLinearGradient(bar_left, h, bar_left, 0)
            grad.setColorAt(0.0, QColor("#3b82f6"))   # blue  — 0 %
            grad.setColorAt(0.5, QColor("#22c55e"))   # green — 50 %
            grad.setColorAt(1.0, QColor("#ef4444"))   # red   — 100 %
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(grad)
            painter.drawRect(QRectF(bar_left, indicator_y, bar_w, h - indicator_y))

        # ── Border ────────────────────────────────────────────────────
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#3f3f46"), 1))
        painter.drawRect(QRectF(bar_left, 0, bar_w, h))

        # ── Throttle indicator line ───────────────────────────────────
        pen_ind = QPen(QColor("#ffffff"), 2.5)
        painter.setPen(pen_ind)
        margin = 2
        painter.drawLine(
            QPointF(bar_left - margin, indicator_y),
            QPointF(bar_right + margin, indicator_y),
        )

        # Small triangle at left tip
        tri_sz = 4
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#ffffff"))
        from PyQt6.QtGui import QPolygonF
        tri = QPolygonF([
            QPointF(bar_left - margin, indicator_y),
            QPointF(bar_left - margin - tri_sz, indicator_y - tri_sz * 0.6),
            QPointF(bar_left - margin - tri_sz, indicator_y + tri_sz * 0.6),
        ])
        painter.drawPolygon(tri)

        # ── Percentage text (left of indicator) ──────────────────────
        painter.setFont(self._font)
        painter.setPen(QColor("#ffffff"))
        txt = f"{self._throttle_pct:.0f}%"
        txt_w = bar_left - 2   # 26px — fits "100%" in 10pt bold
        txt_h = 14
        txt_y = indicator_y - txt_h / 2
        # Keep text within bounds
        if txt_y < 0:
            txt_y = 0
        elif txt_y + txt_h > h:
            txt_y = h - txt_h
        painter.drawText(
            QRectF(2, txt_y, txt_w, txt_h),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            txt,
        )

        painter.end()
