"""Wind indicator — placed above altitude + throttle widgets.

Top area: square with north-up, fixed aircraft PNG at centre.
  - Blue arrow: absolute wind direction (rotating compass needle)
  - Red arrow: wind relative to aircraft (from edge toward centre)
Bottom strip: wind dir (°) and speed (m/s) text.
"""

from __future__ import annotations

import math, os

from PyQt6.QtCore import Qt, QPointF, QRectF
from PyQt6.QtGui import (
    QColor,
    QFont,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
)
from PyQt6.QtWidgets import QWidget

from app_fonts import UI_FONT_FAMILY


_IMG_DIR = os.path.join(os.path.dirname(__file__), "images")
_PLANE_TOP_PATH = os.path.join(_IMG_DIR, "plane-topdown.png")


class WindWidget(QWidget):
    """Shows wind direction (absolute + relative) and speed above altitude/throttle."""

    # ── Colours ──────────────────────────────────────────────────────
    _C_BG       = QColor(9, 9, 11, 210)
    _C_BORDER   = QColor("#3f3f46")
    _C_WIND_ABS = QColor("#3b82f6")   # blue — absolute wind
    _C_WIND_REL = QColor("#ef4444")   # red  — relative wind
    _C_TEXT     = QColor("#e9c46a")
    _C_MUTED    = QColor("#a1a1aa")
    _C_CIRCLE   = QColor("#ffffff")

    def __init__(self, parent=None):
        super().__init__(parent)
        self._wind_dir: float = 0.0    # deg (meteorological)
        self._wind_spd: float = 0.0    # m/s
        self._heading: float = 0.0     # own aircraft heading

        self.setFixedSize(157, 190)

        # ── Load aircraft top-down PNG ───────────────────────────────
        self._plane_top: QPixmap | None = None
        self._plane_top_size = 36
        if os.path.isfile(_PLANE_TOP_PATH):
            pix = QPixmap(_PLANE_TOP_PATH)
            if not pix.isNull():
                self._plane_top = pix.scaledToWidth(
                    self._plane_top_size,
                    Qt.TransformationMode.SmoothTransformation,
                )

        self._font_big = QFont(UI_FONT_FAMILY, 10)
        self._font_big.setWeight(800)
        self._font_sm = QFont(UI_FONT_FAMILY, 8)
        self._font_sm.setWeight(700)

    # ── Public API ────────────────────────────────────────────────────────

    def update_state(self, wind_dir: float, wind_spd: float, heading: float) -> None:
        """Call with wind direction (deg), speed (m/s), and own heading (deg)."""
        self._wind_dir = wind_dir % 360.0
        self._wind_spd = wind_spd
        self._heading = heading % 360.0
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

        # ── Layout: circle area matches heading widget (margin=14, radius=64.5) ──
        margin = 14
        circle_size = min(w, h - 24) - margin * 2  # 24 = text area below
        cx = w / 2.0
        cy = (h - 24) / 2.0  # centre of the upper area (above text)
        radius = circle_size / 2.0
        arrow_len = radius - 10  # arrow almost touches circle edge

        # ── Background + border ──────────────────────────────────────
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._C_BG)
        painter.drawRect(self.rect())
        painter.setPen(QPen(self._C_BORDER, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(QRectF(0.5, 0.5, w - 1, h - 1))

        # ── Compass rose circle ─────────────────────────────────────
        painter.setPen(QPen(self._C_CIRCLE, 1.2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), radius, radius)

        # ── Tick marks every 30° ────────────────────────────────────
        painter.setPen(QPen(self._C_CIRCLE, 1.2))
        for deg in range(0, 360, 30):
            rad = math.radians(deg)
            inner_r = radius - 6
            outer_r = radius - 1
            ix1 = cx + inner_r * math.sin(rad)
            iy1 = cy - inner_r * math.cos(rad)
            ix2 = cx + outer_r * math.sin(rad)
            iy2 = cy - outer_r * math.cos(rad)
            painter.drawLine(QPointF(ix1, iy1), QPointF(ix2, iy2))

        # ── Cardinal direction labels ────────────────────────────────
        painter.setFont(self._font_sm)
        painter.setPen(self._C_MUTED)
        lr = radius + 4
        painter.drawText(QRectF(cx - 10, cy - lr - 10, 20, 12),
                         Qt.AlignmentFlag.AlignCenter, "N")
        painter.drawText(QRectF(cx - 10, cy + lr - 2, 20, 12),
                         Qt.AlignmentFlag.AlignCenter, "S")
        painter.drawText(QRectF(cx + lr - 6, cy - 6, 16, 12),
                         Qt.AlignmentFlag.AlignCenter, "E")
        painter.drawText(QRectF(cx - lr - 10, cy - 6, 16, 12),
                         Qt.AlignmentFlag.AlignLeft, "W")

        # ── Absolute wind arrow (blue) — rotating compass needle ─────
        # Wind direction is meteorological (where wind comes FROM).
        # Arrow points where wind BLOWS TO (wind_dir + 180°).
        if self._wind_spd > 0.05:
            blow_rad = math.radians(self._wind_dir + 180.0)
            start_x = cx + 14 * math.sin(blow_rad)
            start_y = cy - 14 * math.cos(blow_rad)
            end_x = cx + arrow_len * math.sin(blow_rad)
            end_y = cy - arrow_len * math.cos(blow_rad)
            self._draw_arrow(painter, start_x, start_y, end_x, end_y,
                             self._C_WIND_ABS, 7.0, 2.0)

        # ── Relative wind arrow (red) — from edge toward centre ──────
        if self._wind_spd > 0.05:
            rel_deg = (self._wind_dir - self._heading) % 360.0
            rel_rad = math.radians(rel_deg)
            edge_x = cx + arrow_len * math.sin(rel_rad)
            edge_y = cy - arrow_len * math.cos(rel_rad)
            tip_r = 14 + self._plane_top_size / 2
            tip_x = cx + tip_r * math.sin(rel_rad)
            tip_y = cy - tip_r * math.cos(rel_rad)
            self._draw_arrow(painter, edge_x, edge_y, tip_x, tip_y,
                             self._C_WIND_REL, 6.0, 1.8)

        # ── Fixed aircraft PNG at centre (north-up, does not rotate) ──
        if self._plane_top is not None and not self._plane_top.isNull():
            pw = self._plane_top.width()
            ph = self._plane_top.height()
            painter.drawPixmap(
                QPointF(cx - pw / 2.0, cy - ph / 2.0),
                self._plane_top,
            )
        else:
            # Fallback: simple triangle pointing north
            ac_size = 12
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#e9c46a"))
            ac_tri = QPolygonF([
                QPointF(cx, cy - ac_size),
                QPointF(cx - ac_size * 0.5, cy + ac_size * 0.5),
                QPointF(cx + ac_size * 0.5, cy + ac_size * 0.5),
            ])
            painter.drawPolygon(ac_tri)

        # ── Bottom text strip: wind dir + speed ──────────────────────
        text_y = cy + radius + 2
        painter.setFont(self._font_big)
        if self._wind_spd > 0.05:
            painter.setPen(self._C_TEXT)
            txt = f"{self._wind_dir:.0f}°  {self._wind_spd:.1f} m/s"
        else:
            painter.setPen(self._C_MUTED)
            txt = "--°  -- m/s"
        painter.drawText(QRectF(4, text_y, w - 8, h - text_y),
                         Qt.AlignmentFlag.AlignCenter, txt)

        painter.end()

    # ── Arrow helper ──────────────────────────────────────────────────────

    def _draw_arrow(self, p: QPainter, x1: float, y1: float,
                    x2: float, y2: float, color: QColor,
                    head_w: float, line_w: float) -> None:
        """Draw an arrow from (x1,y1) to (x2,y2) with a triangular head."""
        dx = x2 - x1
        dy = y2 - y1
        length = math.hypot(dx, dy)
        if length < 1:
            return
        ux = dx / length
        uy = dy / length

        # Shaft
        shaft_end_x = x2 - ux * head_w * 2
        shaft_end_y = y2 - uy * head_w * 2
        p.setPen(QPen(color, line_w))
        p.drawLine(QPointF(x1, y1), QPointF(shaft_end_x, shaft_end_y))

        # Arrowhead
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        head = QPolygonF([
            QPointF(x2, y2),
            QPointF(shaft_end_x - uy * head_w, shaft_end_y + ux * head_w),
            QPointF(shaft_end_x + uy * head_w, shaft_end_y - ux * head_w),
        ])
        p.drawPolygon(head)
