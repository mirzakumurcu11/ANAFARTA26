"""Altitude side-view indicator — plane-side.png moving vertically with altitude.

Shows a side-view aircraft icon that moves up/down between 0 m (ground)
and 80 m (max), with a dotted altitude line and colour-coded readout.
Green at high altitude → red near the ground.
"""

from __future__ import annotations

import os
import math
from typing import Optional

from PyQt6.QtCore import Qt, QPointF, QRectF
from PyQt6.QtGui import (
    QColor,
    QFont,
    QPainter,
    QPen,
    QPixmap,
    QTransform,
)
from PyQt6.QtWidgets import QWidget

from app_fonts import UI_FONT_FAMILY


# ── Path to the side-view plane image ─────────────────────────────────────
_IMG_DIR = os.path.join(os.path.dirname(__file__), "images")
_PLANE_SIDE_PATH = os.path.join(_IMG_DIR, "plane-side.png")

# ── Colour endpoints for the altitude line / text ─────────────────────────
_COLOR_GROUND = QColor("#ff3f3f")   # red  — 0 m
_COLOR_CEIL   = QColor("#7bd389")   # green — ≥80 m


def _interp_color(alt_m: float, max_alt: float = 80.0) -> QColor:
    """Linear colour blend between red (0 m) and green (max_alt m)."""
    t = max(0.0, min(1.0, alt_m / max_alt))  # clamp 0→1
    r = int(_COLOR_GROUND.red()   * (1.0 - t) + _COLOR_CEIL.red()   * t)
    g = int(_COLOR_GROUND.green() * (1.0 - t) + _COLOR_CEIL.green() * t)
    b = int(_COLOR_GROUND.blue()  * (1.0 - t) + _COLOR_CEIL.blue()  * t)
    return QColor(r, g, b)


class AltitudeSideWidget(QWidget):
    """A compact square-ish overlay showing aircraft altitude from the side.

    The widget is designed to be placed as a child of the map WebEngineView
    (like the top-bar and mode-overlay), positioned at the bottom-left corner
    above the mode bar.

    Call ``update_state(alt_m, pitch_deg)`` from the telemetry refresh loop.
    """

    MAX_ALT = 120.0        # metres — aircraft stays at top beyond this

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._alt_m: float = 0.0
        self._pitch_deg: float = 0.0
        self._target_alt: float = 0.0  # MAVLink target altitude

        # ── Enemy (intikal edilen düşman) state ─────────────────────
        self._enemy_alt: float = 0.0
        self._enemy_pitch: float = 0.0
        self._has_enemy: bool = False

        # ── Load & pre-scale the side-view plane image ────────────────
        self._plane_size = 48   # rendered width (height scales with aspect)
        self._scaled_plane: Optional[QPixmap] = None
        self._plane_ph = 24     # fallback height if image missing
        if os.path.isfile(_PLANE_SIDE_PATH):
            pix = QPixmap(_PLANE_SIDE_PATH)
            if not pix.isNull():
                self._scaled_plane = pix.scaledToWidth(
                    self._plane_size,
                    Qt.TransformationMode.SmoothTransformation,
                )
                self._plane_ph = self._scaled_plane.height()

        # ── Enemy plane image (same PNG, smaller, red-tinted, for background) ──
        self._enemy_plane_size = 36
        self._scaled_enemy_plane: Optional[QPixmap] = None
        self._enemy_plane_ph = 18
        if os.path.isfile(_PLANE_SIDE_PATH):
            pix2 = QPixmap(_PLANE_SIDE_PATH)
            if not pix2.isNull():
                scaled = pix2.scaledToWidth(
                    self._enemy_plane_size,
                    Qt.TransformationMode.SmoothTransformation,
                )
                # Red-tint: draw onto a red-filled canvas with SourceIn
                red_pix = QPixmap(scaled.size())
                red_pix.fill(Qt.GlobalColor.transparent)
                rp = QPainter(red_pix)
                rp.drawPixmap(0, 0, scaled)
                rp.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
                rp.fillRect(red_pix.rect(), QColor("#ff3f3f"))
                rp.end()
                self._scaled_enemy_plane = red_pix
                self._enemy_plane_ph = red_pix.height()

        # ── Fixed widget size ─────────────────────────────────────────
        self.setFixedSize(130, 325)
        self.setStyleSheet("background: rgba(9,9,11,210); border: 1px solid #3f3f46;")

        # ── Font for altitude readout ─────────────────────────────────
        self._font = QFont(UI_FONT_FAMILY, 9)
        self._font.setWeight(700)
        self._font_big = QFont(UI_FONT_FAMILY, 11)
        self._font_big.setWeight(800)

    # ── Public API ────────────────────────────────────────────────────────

    def update_state(self, alt_m: float, pitch_deg: float, target_alt: float = 0.0,
                     enemy_alt: float = 0.0, enemy_pitch: float = 0.0,
                     has_enemy: bool = False) -> None:
        """Call this periodically with own-aircraft altitude, pitch & target altitude.

        Optionally pass enemy (intikal edilen düşman) altitude & pitch to show
        it as a background layer behind own aircraft.
        """
        self._alt_m = alt_m
        self._pitch_deg = pitch_deg
        self._target_alt = target_alt
        self._enemy_alt = enemy_alt
        self._enemy_pitch = enemy_pitch
        self._has_enemy = has_enemy
        try:
            self.update()  # schedule repaint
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

        # ── Layout constants ──────────────────────────────────────────
        pad_top = 30
        pad_bottom = 28          # room for "0 m" ground label
        pad_side = 12
        scale_top = pad_top
        scale_bottom = h - pad_bottom
        scale_height = scale_bottom - scale_top

        # Plane icon stays near the CENTER
        plane_x = w * 0.52                 # slightly right of true centre

        # Altitude dotted-line + text follow the plane horizontally
        line_x = plane_x                     # line drops from plane centre
        text_x = plane_x + 10                # altitude text just right of the line

        # ── Scaled plane pixmap for position calculations ─────────────
        plane_ph = self._plane_ph

        # ── Clamped altitude for display ──────────────────────────────
        alt_clamped = max(0.0, min(self._alt_m, self.MAX_ALT))
        t_alt = alt_clamped / self.MAX_ALT  # 0 (bottom) → 1 (top)

        # Plane Y: bottom of plane sits on ground at alt=0,
        #          top of plane reaches scale_top at alt≥MAX_ALT.
        travel = max(0.0, scale_height - plane_ph)
        plane_center_y = scale_bottom - plane_ph / 2.0 - t_alt * travel

        # ── Altitude line colour (green→red) ─────────────────────────
        line_color = _interp_color(alt_clamped, self.MAX_ALT)

        # ── Draw transparent black background + border ────────────────
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(9, 9, 11, 210))
        painter.drawRect(self.rect())
        painter.setPen(QPen(QColor("#3f3f46"), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(QRectF(0.5, 0.5, w - 1, h - 1))

        # ── Draw dotted altitude line from ground to aircraft ────────
        pen_dot = QPen(line_color, 2.0, Qt.PenStyle.DotLine)
        painter.setPen(pen_dot)
        painter.drawLine(
            QPointF(line_x, scale_bottom),
            QPointF(line_x, plane_center_y),
        )

        # ── Ground baseline ───────────────────────────────────────────
        pen_ground = QPen(QColor("#71717a"), 1.5)
        painter.setPen(pen_ground)
        painter.drawLine(
            QPointF(pad_side, scale_bottom),
            QPointF(w - pad_side, scale_bottom),
        )

        # ── Ground altitude label "0 m" ──────────────────────────────
        painter.setFont(self._font)
        painter.setPen(QColor("#a1a1aa"))
        painter.drawText(
            QRectF(0, scale_bottom + 2, w, pad_bottom - 6),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
            "0 m",
        )

        # ── Target altitude (mor, ölçek üzerinde hareketli, max 80m'de clamp) ──
        if self._target_alt > 0.1:
            tgt_clamped = max(0.0, min(self._target_alt, self.MAX_ALT))
            tgt_t = tgt_clamped / self.MAX_ALT
            tgt_y = scale_bottom - tgt_t * scale_height
            tgt_color = QColor("#c084fc")  # mor
            # Hedef çizgisi
            pen_tgt = QPen(tgt_color, 2.0, Qt.PenStyle.DashLine)
            painter.setPen(pen_tgt)
            painter.drawLine(QPointF(pad_side, tgt_y), QPointF(w - pad_side, tgt_y))
            # Hedef etiketi
            painter.setFont(self._font_big)
            painter.setPen(tgt_color)
            lbl = f"{self._target_alt:.0f}"
            painter.drawText(
                QRectF(pad_side, tgt_y - 22, w - pad_side * 2, 20),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
                lbl,
            )

        # ── Current altitude text (left of the line, vertically midway) ─
        painter.setFont(self._font_big)
        painter.setPen(line_color)
        text_y = (plane_center_y + scale_bottom) / 2.0 - 10
        alt_text = f"{self._alt_m:.0f} m"
        painter.drawText(
            QRectF(text_x, text_y, 46, 20),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            alt_text,
        )

        # ── Draw the side-view plane ──────────────────────────────────
        if self._scaled_plane is not None:
            pw = self._scaled_plane.width()
            ph = plane_ph

            painter.save()
            painter.translate(plane_x, plane_center_y)
            painter.rotate(-self._pitch_deg)  # Qt: positive = clockwise
            painter.drawPixmap(
                QPointF(-pw / 2.0, -ph / 2.0),
                self._scaled_plane,
            )
            painter.restore()
        else:
            # Fallback: simple triangle
            painter.save()
            painter.translate(plane_x, plane_center_y)
            painter.rotate(-self._pitch_deg)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#ff3f3f"))
            # Simple right-pointing triangle
            from PyQt6.QtGui import QPolygonF
            s = 12
            tri = QPolygonF([
                QPointF(s, 0),
                QPointF(-s / 2, -s / 2),
                QPointF(-s / 2, s / 2),
            ])
            painter.drawPolygon(tri)
            painter.restore()

        # ── ENEMY plane (intikal edilen düşman) — ön layer, kırmızı ──
        if self._has_enemy and self._scaled_enemy_plane is not None:
            enemy_alt_clamped = max(0.0, min(self._enemy_alt, self.MAX_ALT))
            enemy_t = enemy_alt_clamped / self.MAX_ALT
            enemy_ph = self._enemy_plane_ph
            enemy_travel = max(0.0, scale_height - enemy_ph)
            enemy_center_y = scale_bottom - enemy_ph / 2.0 - enemy_t * enemy_travel

            painter.save()
            painter.translate(plane_x, enemy_center_y)
            painter.rotate(-self._enemy_pitch)
            epw = self._scaled_enemy_plane.width()
            painter.drawPixmap(
                QPointF(-epw / 2.0, -enemy_ph / 2.0),
                self._scaled_enemy_plane,
            )
            painter.restore()

        painter.end()
