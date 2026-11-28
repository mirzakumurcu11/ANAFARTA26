"""Heading comparison compass — own vs enemy vs target heading.

Square widget, circular dial.
  - Compass ring ROTATES with own heading (N/S/E/W rotate)
  - Own heading arrow: always points STRAIGHT UP (white, fixed)
  - Target heading arrow: yellow, relative to rotating compass
  - Enemy heading arrow: red, relative to rotating compass
"""

from __future__ import annotations

import math

from PyQt6.QtCore import Qt, QPointF, QRectF
from PyQt6.QtGui import (
    QColor,
    QFont,
    QPainter,
    QPen,
    QPolygonF,
)
from PyQt6.QtWidgets import QWidget


class HeadingWidget(QWidget):
    """Heading comparison: own (white up), target (yellow), enemy (red)."""

    _C_BG       = QColor(9, 9, 11, 210)
    _C_BORDER   = QColor("#3f3f46")
    _C_OWN      = QColor("#ffffff")   # white — own heading (fixed up)
    _C_TARGET   = QColor("#f4a261")   # orange/yellow — target heading
    _C_ENEMY    = QColor("#ef4444")   # red   — enemy heading
    _C_TEXT     = QColor("#e9c46a")
    _C_MUTED    = QColor("#a1a1aa")
    _C_CIRCLE   = QColor("#ffffff")

    def __init__(self, parent=None):
        super().__init__(parent)
        self._own_heading: float = 0.0
        self._enemy_heading: float = 0.0
        self._target_heading: float = 0.0
        self._has_enemy: bool = False
        self._has_target: bool = False

        self.setFixedSize(157, 157)
        self.setStyleSheet(
            "background: rgba(9,9,11,210); border: 1px solid #3f3f46;")

        self._font_sm = QFont("Segoe UI", 8)
        self._font_sm.setWeight(700)

    # ── Public API ────────────────────────────────────────────────────────

    def update_state(self, own_heading: float,
                     enemy_heading: float = 0.0,
                     has_enemy: bool = False,
                     target_heading: float = 0.0,
                     has_target: bool = False) -> None:
        self._own_heading = own_heading % 360.0
        self._enemy_heading = enemy_heading % 360.0
        self._has_enemy = has_enemy
        self._target_heading = target_heading % 360.0
        self._has_target = has_target
        try:
            self.update()
        except RuntimeError:
            pass

    # ── Paint ─────────────────────────────────────────────────────────────

    def paintEvent(self, _event) -> None:
        try:
            self._do_paint()
        except RuntimeError:
            pass

    def _do_paint(self) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = self.width()
        h = self.height()
        margin = 14
        size = min(w, h) - margin * 2
        cx = w / 2.0
        cy = h / 2.0
        radius = size / 2.0

        # ── Background + border ──────────────────────────────────────
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._C_BG)
        painter.drawRect(self.rect())
        painter.setPen(QPen(self._C_BORDER, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(QRectF(0.5, 0.5, w - 1, h - 1))

        # Compass ring rotation: own heading → rotate opposite so
        # "north" on compass points to actual north, and own arrow
        # (always drawn UP) shows own heading correctly.
        compass_angle = self._own_heading

        # ── Circle ───────────────────────────────────────────────────
        painter.setPen(QPen(self._C_CIRCLE, 1.2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), radius, radius)

        # ── Tick marks every 30° (rotated with compass) ──────────────
        painter.setPen(QPen(self._C_CIRCLE, 1.2))
        for deg in range(0, 360, 30):
            display_deg = deg - compass_angle
            rad = math.radians(display_deg)
            inner_r = radius - 6
            outer_r = radius - 1
            ix1 = cx + inner_r * math.sin(rad)
            iy1 = cy - inner_r * math.cos(rad)
            ix2 = cx + outer_r * math.sin(rad)
            iy2 = cy - outer_r * math.cos(rad)
            painter.drawLine(QPointF(ix1, iy1), QPointF(ix2, iy2))

        # ── Cardinal labels (N,S,E,W) rotated with compass ───────────
        painter.setFont(self._font_sm)
        lr = radius + 4
        for card_deg, label in [(0, "N"), (90, "E"), (180, "S"), (270, "W")]:
            display_deg = card_deg - compass_angle
            rad = math.radians(display_deg)
            lx = cx + lr * math.sin(rad)
            ly = cy - lr * math.cos(rad)
            painter.setPen(self._C_MUTED)
            painter.drawText(QRectF(lx - 10, ly - 6, 20, 12),
                             Qt.AlignmentFlag.AlignCenter, label)

        # ── Own heading arrow (white) — ALWAYS pointed UP ────────────
        self._draw_up_arrow(painter, cx, cy, radius,
                            self._C_OWN, 2.5, 8)

        # ── Target heading arrow (yellow) — compass-relative ─────────
        if self._has_target:
            rel_target = (self._target_heading - compass_angle) % 360.0
            self._draw_diameter_arrow(painter, cx, cy, radius,
                                      rel_target, self._C_TARGET, 2.0, 7)

        # ── Enemy heading arrow (red) — compass-relative ─────────────
        if self._has_enemy:
            rel_enemy = (self._enemy_heading - compass_angle) % 360.0
            self._draw_diameter_arrow(painter, cx, cy, radius,
                                      rel_enemy, self._C_ENEMY, 2.0, 7)

        painter.end()

    def _draw_up_arrow(self, p, cx, cy, radius, color, line_w, head_w):
        """Draw arrow pointing STRAIGHT UP (own heading, fixed)."""
        tip_x = cx
        tip_y = cy - (radius - 2)
        tail_x = cx
        tail_y = cy + (radius - 2)

        shaft_end_x = cx
        shaft_end_y = tip_y + head_w * 2

        p.setPen(QPen(color, line_w))
        p.drawLine(QPointF(tail_x, tail_y),
                   QPointF(shaft_end_x, shaft_end_y))

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        head = QPolygonF([
            QPointF(tip_x, tip_y),
            QPointF(shaft_end_x - head_w, shaft_end_y),
            QPointF(shaft_end_x + head_w, shaft_end_y),
        ])
        p.drawPolygon(head)

    def _draw_diameter_arrow(self, p, cx, cy, radius,
                              heading, color, line_w, head_w):
        """Draw full-diameter arrow. heading 0° = UP."""
        rad = math.radians(heading)
        dx = math.sin(rad)
        dy = -math.cos(rad)

        tip_x = cx + (radius - 2) * dx
        tip_y = cy + (radius - 2) * dy
        tail_x = cx - (radius - 2) * dx
        tail_y = cy - (radius - 2) * dy

        shaft_end_x = tip_x - dx * head_w * 2
        shaft_end_y = tip_y - dy * head_w * 2

        p.setPen(QPen(color, line_w))
        p.drawLine(QPointF(tail_x, tail_y),
                   QPointF(shaft_end_x, shaft_end_y))

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        head = QPolygonF([
            QPointF(tip_x, tip_y),
            QPointF(shaft_end_x - dy * head_w,
                    shaft_end_y + dx * head_w),
            QPointF(shaft_end_x + dy * head_w,
                    shaft_end_y - dx * head_w),
        ])
        p.drawPolygon(head)

