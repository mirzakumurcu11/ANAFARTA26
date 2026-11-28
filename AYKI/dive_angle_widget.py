"""Dive-angle indicator — compact pitch indicator for the video side panel.

Shows the aircraft pitch angle as a simple arc with pointer.
Designed to match the other overlay widgets (wind/heading/throttle/altitude).
Green = level, red = steep dive.

**Crash safety**: every public entry point catches RuntimeError (C++ object
already deleted).  NaN / ±inf values are silently clamped to 0.  The
QPainter is always properly ended via try/finally so a broken paint never
leaks resources.
"""

from __future__ import annotations

import math

from PyQt6.QtCore import Qt, QPointF, QRectF
from PyQt6.QtGui import (
    QColor,
    QFont,
    QPainter,
    QPen,
)
from PyQt6.QtWidgets import QWidget

from app_fonts import UI_FONT_FAMILY


def _safe_float(value: float, default: float = 0.0) -> float:
    """Return *value* clamped to *default* if it is NaN or ±inf."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(v) or math.isinf(v):
        return default
    return v


class DiveAngleWidget(QWidget):
    """Compact pitch/dive angle indicator — shows aircraft pitch in degrees.

    - Green arc: safe pitch range
    - Red pointer: current pitch angle
    - Text readout: "−35°" style below the arc
    """

    _C_BG       = QColor(9, 9, 11, 210)
    _C_BORDER   = QColor("#3f3f46")
    _C_NEUTRAL  = QColor("#7bd389")   # green — level/safe
    _C_DIVE     = QColor("#ef4444")   # red   — steep dive
    _C_MUTED    = QColor("#a1a1aa")
    _C_ARC_BG   = QColor("#27272a")

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pitch: float = 0.0  # degrees, + = nose up, - = dive

        self.setFixedSize(140, 120)
        self.setStyleSheet(
            "background: rgba(9,9,11,210); border: 1px solid #3f3f46;")

        self._font_val = QFont(UI_FONT_FAMILY, 18, QFont.Weight.Bold)
        self._font_lbl = QFont(UI_FONT_FAMILY, 8, QFont.Weight.Bold)

    # ── Public API ────────────────────────────────────────────────────────

    def update_state(self, pitch_deg: float) -> None:
        """Call with own.pitch in degrees (+ = nose up, - = diving).

        NaN / ±inf are silently clamped to 0 so downstream math and
        QPainter calls never see invalid floats.
        """
        try:
            self._pitch = _safe_float(pitch_deg, 0.0)
        except RuntimeError:
            return  # C++ object already deleted — nothing to update
        try:
            self.update()
        except RuntimeError:
            pass  # widget already destroyed between _safe_float and update

    # ── Paint ─────────────────────────────────────────────────────────────

    def paintEvent(self, _event) -> None:
        """C++ may call paintEvent after the Python wrapper is partially
        torn down; catch RuntimeError so the application keeps running."""
        try:
            self._do_paint()
        except RuntimeError:
            pass  # widget deleted mid-paint
        except Exception:
            # Any other error during paint must NOT crash the whole app.
            pass

    def _do_paint(self) -> None:
        w = self.width()
        h = self.height()
        if w <= 0 or h <= 0:
            return  # zero-size widget — nothing to paint

        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)

            cx = w / 2.0
            cy = h * 0.55   # centre slightly above middle (room for text below)

            arc_r = 40.0     # arc radius
            arc_span = 90    # degrees total span (±45°)

            # ── Background + border ──────────────────────────────────
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._C_BG)
            painter.drawRect(self.rect())
            painter.setPen(QPen(self._C_BORDER, 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(0.5, 0.5, w - 1, h - 1))

            # ── Title ────────────────────────────────────────────────
            painter.setFont(self._font_lbl)
            painter.setPen(self._C_MUTED)
            painter.drawText(QRectF(0, 4, w, 14),
                             Qt.AlignmentFlag.AlignCenter, "DALIŞ")

            # ── Arc background ───────────────────────────────────────
            painter.setPen(QPen(self._C_ARC_BG, 6,
                                Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            start_angle = (90 + arc_span / 2) * 16
            span_angle = -arc_span * 16
            painter.drawArc(QRectF(cx - arc_r, cy - arc_r,
                                   arc_r * 2, arc_r * 2),
                            int(start_angle), int(span_angle))

            # ── Tick marks every 15° ─────────────────────────────────
            painter.setPen(QPen(self._C_MUTED, 1))
            for deg in range(-45, 46, 15):
                rad = math.radians(90 - deg)  # Qt: 0=3 o'clock
                inner_r = arc_r - 8
                outer_r = arc_r + 2
                ix1 = cx + inner_r * math.cos(rad)
                iy1 = cy - inner_r * math.sin(rad)
                ix2 = cx + outer_r * math.cos(rad)
                iy2 = cy - outer_r * math.sin(rad)
                painter.drawLine(QPointF(ix1, iy1), QPointF(ix2, iy2))

            # ── Tick labels ──────────────────────────────────────────
            painter.setFont(self._font_lbl)
            lbl_r = arc_r + 16
            for deg in (-45, -30, -15, 0, 15, 30, 45):
                rad = math.radians(90 - deg)
                lx = cx + lbl_r * math.cos(rad)
                ly = cy - lbl_r * math.sin(rad)
                painter.setPen(self._C_MUTED)
                painter.drawText(QRectF(lx - 14, ly - 8, 28, 16),
                                 Qt.AlignmentFlag.AlignCenter, f"{abs(deg)}")

            # ── Current pitch pointer (colour blends green→red) ──────
            pitch = max(-45.0, min(45.0, self._pitch))
            pointer_rad = math.radians(90 - pitch)
            px = cx + arc_r * math.cos(pointer_rad)
            py = cy - arc_r * math.sin(pointer_rad)

            ratio = abs(pitch) / 45.0
            r = int(self._C_NEUTRAL.red()   * (1.0 - ratio) +
                    self._C_DIVE.red()   * ratio)
            g = int(self._C_NEUTRAL.green() * (1.0 - ratio) +
                    self._C_DIVE.green() * ratio)
            b = int(self._C_NEUTRAL.blue()  * (1.0 - ratio) +
                    self._C_DIVE.blue()  * ratio)
            ptr_color = QColor(
                max(0, min(255, r)),
                max(0, min(255, g)),
                max(0, min(255, b)),
            )

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(ptr_color)
            painter.drawEllipse(QPointF(px, py), 5, 5)

            # ── Value readout ────────────────────────────────────────
            painter.setFont(self._font_val)
            painter.setPen(ptr_color)
            painter.drawText(QRectF(0, int(cy + arc_r + 2), w, 28),
                             Qt.AlignmentFlag.AlignCenter, f"{pitch:+.0f}°")
        finally:
            # Always end the painter — even if draw calls threw, the
            # underlying C++ paint device must be released cleanly.
            try:
                painter.end()
            except RuntimeError:
                pass
