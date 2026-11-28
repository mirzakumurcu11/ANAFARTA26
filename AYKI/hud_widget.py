"""Mission Planner HUD — redesigned layout.

Layout:
  Top: heading tape, xtrack+turn rate
  Left tape: speed (50% height, centered), AS/GS/Batt below
  Right tape: altitude (50% height, centered), Mode/WP below
  Center: sky/ground, pitch ladder, roll indicator, red aircraft
  Top-right: signal bars + clock
  Bottom row: PreArm | VIB EKF | GPS
  Bottom 30%: message area (critical red messages + feed)
"""

from __future__ import annotations

import math, time
from collections import deque
from typing import Deque, Optional, Tuple

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import (
    QBrush, QColor, QFont, QLinearGradient, QPainter, QPen, QAction,
)
from PyQt6.QtWidgets import QWidget, QMenu, QInputDialog

from app_state import AppState
from data_types import OwnAircraft
from event_bus import EventBus
from hud_constants import *
from hud_icons import HudIcons
from ui_scale import scale

def _wrap(angle: float) -> float: return angle % 360.0


class HUDWidget(QWidget):
    def __init__(self, state: AppState, event_bus: EventBus, parent=None):
        super().__init__(parent)
        self.state = state; self.event_bus = event_bus
        self._own: OwnAircraft = OwnAircraft()  # always non-None, shows defaults until telemetry arrives
        self._had_telemetry = False; self._link_ok = True  # assume OK until link_changed(False) arrives
        self._d_roll = 0.0; self._d_pitch = 0.0; self._d_heading = 0.0
        self._messages: Deque[Tuple[float, int, str]] = deque(maxlen=32)
        self._mode_changed_at = 0.0
        self._wp_changed_at = 0.0; self._last_wp_no = 0
        self._armed_timer = 0.0; self._status_last = False
        self._font_cache = {}
        self._cell_count = 0  # right-click ile ayarlanir
        self.setMinimumSize(scale(300), scale(220))
        self.setStyleSheet(f"background-color: {C_BLACK.name()};")
        # WA_OpaquePaintEvent: HUD her pikseli kendi boyar — Qt'nin arka plan
        # temizlemesine gerek yok. Windows'ta bazı GPU sürücülerinde paint
        # event'lerin düşmesini engeller (siyah ekran sorunu).
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setMouseTracking(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)
        self.event_bus.own_aircraft_updated.connect(self._on_own)
        self.event_bus.link_changed.connect(self._on_link)
        self.event_bus.statustext.connect(self._on_statustext)
        self.event_bus.interface_log.connect(self._on_statustext)
        self._timer = QTimer(self); self._timer.setInterval(50)  # 20 Hz — mesaj temizliği
        self._timer.timeout.connect(self._tick); self._timer.start()
        self._last_paint = 0.0  # repaint throttle
        self._dirty = True      # veri değişti, repaint gerekli

    def stop(self):
        self._timer.stop()
        for s in ["own_aircraft_updated","link_changed","statustext","interface_log"]:
            try: getattr(self.event_bus,s).disconnect()
            except: pass

    def _on_context_menu(self, pos):
        menu = QMenu(self)
        cell_menu = menu.addMenu("Cell Count")
        for n in range(0, 13):
            act = QAction(str(n) if n > 0 else "Auto", self)
            act.setCheckable(True)
            act.setChecked(self._cell_count == n)
            act.triggered.connect(lambda checked, v=n: self._set_cell_count(v))
            cell_menu.addAction(act)
        menu.addSeparator()
        # Battery voltage range (for % calculation)
        volt_menu = menu.addMenu("Bat Volt Range")
        presets = [
            ("4S  (14.0 - 16.8)", 14.0, 16.8),
            ("6S  (21.0 - 25.2)", 21.0, 25.2),
            ("8S  (28.0 - 33.6)", 28.0, 33.6),
            ("10S (35.0 - 42.0)", 35.0, 42.0),
            ("12S (42.0 - 50.4)", 42.0, 50.4),
        ]
        for label, vmin, vmax in presets:
            act = QAction(label, self)
            act.triggered.connect(lambda checked, mn=vmin, mx=vmax: self._set_bat_range(mn, mx))
            volt_menu.addAction(act)
        volt_menu.addSeparator()
        act_custom = QAction("Custom...", self)
        act_custom.triggered.connect(self._set_bat_range_custom)
        volt_menu.addAction(act_custom)
        menu.exec(self.mapToGlobal(pos))

    def _set_cell_count(self, n):
        self._cell_count = n

    def _set_bat_range(self, vmin, vmax):
        self.state.battery_voltage_min = vmin
        self.state.battery_voltage_max = vmax

    def _set_bat_range_custom(self):
        vmin, ok1 = QInputDialog.getDouble(self, "Bat Volt Min", "Min voltage (empty):",
                                            self.state.battery_voltage_min, 0.0, 100.0, 1)
        if not ok1:
            return
        vmax, ok2 = QInputDialog.getDouble(self, "Bat Volt Max", "Max voltage (full):",
                                            self.state.battery_voltage_max, vmin + 0.1, 100.0, 1)
        if ok2:
            self.state.battery_voltage_min = vmin
            self.state.battery_voltage_max = vmax

    def _on_own(self, own):
        prev = self._own.mode if self._own else ""
        self._own = own; self._had_telemetry = True
        if own.mode and own.mode != prev: self._mode_changed_at = time.time()
        if own.wp_no != self._last_wp_no:
            self._wp_changed_at = time.time()
            self._last_wp_no = own.wp_no
        self._d_roll = own.roll
        self._d_pitch = own.pitch
        self._d_heading = _wrap(own.heading or own.yaw)
        self._dirty = True  # throttled repaint — _tick halleder

    def _on_link(self, ok):
        if not ok and self._had_telemetry: self._link_lost_at = time.time()
        self._link_ok = ok
        self.update()
    def _on_statustext(self, sev, txt):
        # HUD'da yalnızca uyarı/kritik gösterilir: kırmızı (sev 0-3) ve sarı (4-5).
        # Normal bilgi/debug (6-7, açık mavi/gri) HUD'a düşmez.
        sev = int(sev)
        if sev > 5:
            return
        self._messages.append((time.time(), sev, str(txt)))
        self.update()

    def _tick(self):
        now = time.time()
        # Mesaj temizliği
        while self._messages and now - self._messages[0][0] > 10.0: self._messages.popleft()
        # Throttled repaint: en fazla ~33 fps (30ms aralık)
        if self._dirty and now - self._last_paint > 0.030:
            self._last_paint = now
            self._dirty = False
            self.update()

    def _font(self, mp_px, bold=False):
        px = max(6, int(mp_px * max(self.height(), 100) / REF_H))
        k = (px, bold)
        if k not in self._font_cache:
            f = QFont(FONT_FAMILY_MP, px); f.setStyleHint(QFont.StyleHint.SansSerif)
            if bold: f.setWeight(700)
            self._font_cache[k] = f
        return self._font_cache[k]

    def _s(self, v: float) -> float:
        """Widget-height-relative scale factor — same REF_H ratio as `_font()`,
        so pen widths and fixed pixel geometry offsets stay visually
        consistent with text size across all HUD widget sizes/resolutions."""
        return v * max(self.height(), 100) / REF_H

    # ══════════════════════════════════════════════════════════════════
    def paintEvent(self, _):
        p = QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        if w < 40 or h < 40: p.end(); return
        p.fillRect(self.rect(), C_BLACK)
        own = self._own

        _roll = self._d_roll if own else 0.0
        _pitch = self._d_pitch if own else 0.0
        _heading = self._d_heading if own else 0.0
        if own and (math.isnan(own.roll) or math.isnan(own.pitch)): _roll = _pitch = 0.0

        # ── Layout ──────────────────────────────────────────────────
        head_h      = int(h / 14.0)
        tape_w      = int(w * 0.10)
        bottom_row_h = int(h * 0.04)
        prearm_h    = int(h * 0.025)

        fly_top = head_h
        fly_bot = h - bottom_row_h - prearm_h
        fly_h   = fly_bot - fly_top

        # Tapes: 60% of fly_h, centered vertically
        tape_h  = int(fly_h * 0.60)
        tape_y  = fly_top + (fly_h - tape_h) // 2

        head_rect   = QRectF(0, 0, w, head_h)
        hrz_rect    = QRectF(tape_w, fly_top, w - 2*tape_w, fly_h)
        speed_rect  = QRectF(0, tape_y, tape_w, tape_h)
        alt_rect    = QRectF(w - tape_w, tape_y, tape_w, tape_h)
        bottom_rect = QRectF(0, fly_bot + prearm_h, w, bottom_row_h)
        prearm_rect = QRectF(0, fly_bot, w, prearm_h)

        # ── Drawing order ───────────────────────────────────────────

        # 1. Sky/Ground
        self._sky_ground(p, hrz_rect, _roll, _pitch)

        # 2. Pitch ladder
        p.save(); p.setClipRect(QRectF(0, fly_top, w, fly_h))
        self._pitch_ladder(p, hrz_rect, _roll, _pitch)
        p.restore()

        # 3. Roll indicator
        self._roll_indicator(p, _roll)

        # 4. Aircraft (red, solid)
        self._aircraft(p)

        # 5. FPV
        if own.AOA != 0 or own.SSA != 0:
            self._fpv(p, hrz_rect, own)

        # 6. Heading tape
        self._heading_tape(p, head_rect, _heading, own)

        # 7. XTrack + Turn rate
        self._xtrack(p, head_rect, own)

        # 8. Speed tape (left)
        self._speed_tape(p, speed_rect, own)

        # 9. Altitude tape + VSI (right)
        self._alt_tape(p, alt_rect, own)
        self._vsi(p, alt_rect, own)
        # 9c. VSI vertical bar (below altitude tape, right side)
        self._vsi_bar(p, alt_rect, own)

        # 10. Signal bars + clock (top-right, above alt tape)
        self._signal_info(p, alt_rect, own)

        # 11. AS/GS + Battery below speed tape
        self._speed_info(p, speed_rect, own)

        # 12. Mode + WP below altitude tape
        self._alt_info(p, alt_rect, own)

        # 13. ARMED/DISARMED/SAFE/FAILSAFE (center overlay)
        self._banners(p, own)

        # 14. AOA/SSA gauge
        if own.AOA != 0: self._aoa_gauge(p, own)

        # 15. PreArm status (above bottom row)
        self._prearm_status(p, prearm_rect, own)

        # 16. Bottom row: VIB EKF | GPS
        self._bottom_status(p, bottom_rect, own)

        # 16b. Center-screen warning/status message (Mission-Planner style)
        self._center_message(p)

        # 17. NO LINK overlay — always show when not linked (including initial state)
        if not self._link_ok: self._no_link(p)

        p.end()

    # ══════════════════════════════════════════════════════════════════
    # 1. SKY / GROUND
    # ══════════════════════════════════════════════════════════════════
    def _sky_ground(self, p, rect, roll, pitch):
        cx, cy = rect.center().x(), rect.center().y()
        w, h = rect.width(), rect.height(); hw, hh = w/2, h/2
        p.save(); p.translate(cx, cy); p.rotate(-roll)
        epd = -h / 65.0; po = -pitch * epd
        sr = QRectF(-hw*2, -hh*2, w*2, hh*2 + po)
        if sr.height() > 0:
            g = QLinearGradient(sr.topLeft(), sr.bottomLeft())
            g.setColorAt(0.0, C_SKY_TOP); g.setColorAt(1.0, C_SKY_HOR); p.fillRect(sr, g)
        gr = QRectF(-hw*2, po, w*2, hh*2 - po)
        if gr.height() > 0:
            g = QLinearGradient(gr.topLeft(), gr.bottomLeft())
            g.setColorAt(0.0, C_GND_HOR); g.setColorAt(1.0, C_GND_BOT); p.fillRect(gr, g)
        p.setPen(QPen(C_HUD, self._s(2.0)))
        p.drawLine(QPointF(-hw*2, po), QPointF(hw*2, po))
        p.restore()

    # ══════════════════════════════════════════════════════════════════
    # 2. PITCH LADDER — bold numbers
    # ══════════════════════════════════════════════════════════════════
    def _pitch_ladder(self, p, rect, roll, pitch):
        cx, cy = rect.center().x(), rect.center().y()
        w, h = rect.width(), rect.height()
        epd = -h / 65.0; po = -pitch * epd
        ls, ll = w/14.0, w/10.0
        fp = self._font(9, True)  # bold
        p.save(); p.translate(cx, cy); p.rotate(-roll)
        for a in range(-90, 91, 5):
            if a < pitch - 29 or a > pitch + 20: continue
            y = po + a * epd
            if a % 10 == 0:
                p.setPen(QPen(C_TARGET if a == 0 else C_HUD, self._s(2.5 if a == 0 else 2.0)))
                p.drawLine(QPointF(-ll, y), QPointF(ll, y))
                p.setFont(fp); p.setPen(C_HUD)
                p.drawText(QRectF(-ll - self._s(50), y - self._s(10), self._s(45), self._s(20)), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, str(abs(a)))
            else:
                p.setPen(QPen(C_HUD, self._s(1.2)))
                p.drawLine(QPointF(-ls, y), QPointF(ls, y))
        p.restore()

    # ══════════════════════════════════════════════════════════════════
    # 3. ROLL INDICATOR — bold numbers +1pt
    # ══════════════════════════════════════════════════════════════════
    def _roll_indicator(self, p, roll):
        cx, cy = self.width()/2, self.height()/2
        h = self.height()
        ll = h / 66.0; extra = h / 15.0 * 4.9; lle = ll + 2
        p.save(); p.translate(cx, cy)
        pts = [QPointF(0, -lle*2 - extra), QPointF(-lle, -lle - extra), QPointF(lle, -lle - extra)]
        p.setPen(QPen(C_RED, self._s(3 if abs(roll) > 45 else 2))); p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolygon(pts); p.restore()
        for a in [-60, -45, -30, -20, -10, 0, 10, 20, 30, 45, 60]:
            p.save(); p.translate(cx, cy); p.rotate(a - roll)
            p.setPen(QPen(C_HUD, self._s(1.5)))
            p.drawLine(QPointF(0, -ll*3 - extra), QPointF(0, -ll*3 - extra - ll))
            if a % 30 == 0:
                p.setFont(self._font(10, True)); p.setPen(C_HUD)  # bold +1pt
                p.drawText(QRectF(-self._s(12), -ll*8 - extra + self._s(8), self._s(24), self._s(14)), Qt.AlignmentFlag.AlignCenter, str(abs(a)))
            p.restore()
        p.save(); p.translate(cx, cy)
        r = ll * 3 + extra
        p.setPen(QPen(C_HUD, self._s(1.8))); p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(-r, -r, r*2, r*2), int(30 + roll) * 16, 120 * 16)
        p.restore()

    # ══════════════════════════════════════════════════════════════════
    # 4. AIRCRAFT — red, solid (not transparent)
    # ══════════════════════════════════════════════════════════════════
    def _aircraft(self, p):
        cx, cy = self.width()/2, self.height()/2
        w, h = self.width(), self.height(); hw, hh = w/2, h/2
        p.save(); p.translate(cx, cy)
        cl, cr = -hw/2, hw/2
        pen = QPen(C_RED, self._s(3.5)); p.setPen(pen)
        p.drawLine(QPointF(cl - hw/5, 0), QPointF(cl, 0))
        p.drawLine(QPointF(cr, 0), QPointF(cr + hw/5, 0))
        p.drawLine(QPointF(-self._s(1), 0), QPointF(cr - hw/3, hh/9))
        p.drawLine(QPointF(self._s(1), 0), QPointF(cl + hw/3, hh/9))
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(QBrush(C_RED))
        p.drawEllipse(QPointF(0, 0), self._s(3), self._s(3))
        p.restore()

    # ══════════════════════════════════════════════════════════════════
    # 5. FPV
    # ══════════════════════════════════════════════════════════════════
    def _fpv(self, p, rect, own):
        cx, cy = rect.center().x(), rect.center().y()
        h = rect.height(); hw = rect.width()/2
        epd = -h / 65.0
        ox, oy = -own.SSA * epd, -own.AOA * epd
        fcx, fcy = cx + ox, cy + oy; r = hw / 40.0
        p.setPen(QPen(C_RED, self._s(2.0))); p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(fcx, fcy), r, r)
        p.drawLine(QPointF(fcx - r*2, fcy), QPointF(fcx - r, fcy))
        p.drawLine(QPointF(fcx + r, fcy), QPointF(fcx + r*2, fcy))
        p.drawLine(QPointF(fcx, fcy - r*2), QPointF(fcx, fcy - r))

    # ══════════════════════════════════════════════════════════════════
    # 6. HEADING TAPE
    # ══════════════════════════════════════════════════════════════════
    def _heading_tape(self, p, rect, heading, own):
        w, h = rect.width(), rect.height()
        p.fillRect(rect, QColor(0, 0, 0, 180))
        p.setPen(QPen(C_HUD, self._s(1.2)))
        p.drawLine(QPointF(self._s(5), h-self._s(3)), QPointF(w-self._s(5), h-self._s(3)))
        space = (w - self._s(10)) / 120.0; start = round(heading - 60)
        th = own.target_heading; gc = own.ground_course
        fh = self._font(9)
        if th < start:
            p.setPen(QPen(C_TARGET, self._s(5))); p.drawLine(QPointF(self._s(5), h), QPointF(self._s(5), 0))
        if th > heading + 60:
            p.setPen(QPen(C_TARGET, self._s(5))); p.drawLine(QPointF(self._s(5) + space*60, h), QPointF(self._s(5) + space*60, 0))
        for a in range(int(start)-5, int(heading+66)):
            am = (a + 360) % 360; x = self._s(5) + space*(a - start)
            if am == int(th) % 360 and th != 0:
                p.setPen(QPen(C_TARGET, self._s(5))); p.drawLine(QPointF(x, h), QPointF(x, 0))
            if am == int(gc) % 360 and gc != 0:
                p.setPen(QPen(C_COURSE, self._s(5))); p.drawLine(QPointF(x, h), QPointF(x, 0))
            if a % 15 == 0:
                p.setPen(QPen(C_HUD, self._s(1.5))); p.drawLine(QPointF(x, h-self._s(4)), QPointF(x, h-self._s(12)))
                p.setFont(fh); p.setPen(C_HUD)
                lbl = HDG_LABELS.get(am, str(am//10))
                p.drawText(QRectF(x-self._s(18), self._s(2), self._s(36), h-self._s(14)), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom, lbl)
            elif a % 5 == 0:
                p.setPen(QPen(C_HUD, self._s(1))); p.drawLine(QPointF(x, h-self._s(4)), QPointF(x, h-self._s(8)))
        cx = w/2; bw = self._s(30)
        p.fillRect(QRectF(cx - bw, 0, bw*2, h), C_WHITE_SOFT)
        p.setFont(self._font(13, True)); p.setPen(C_BLACK)
        p.drawText(QRectF(cx-self._s(25), 0, self._s(50), h), Qt.AlignmentFlag.AlignCenter, f"{heading:.0f}")

    # ══════════════════════════════════════════════════════════════════
    # 7. XTRACK + TURN RATE
    # ══════════════════════════════════════════════════════════════════
    def _xtrack(self, p, head_rect, own):
        w, h = self.width(), self.height()
        mx = max(-40.0, min(40.0, own.xtrack_error))
        xtspace = w / 10.0 / 3.0; loc = mx / 20.0 * xtspace
        bx, by = w / 10.0, head_rect.bottom() + self._s(5); bh = h / 10.0; pad = self._s(3.0)
        # XTrack marker — thicker, fully opaque green/purple
        p.setPen(QPen(C_TARGET_DIM if abs(mx) == 40 else C_TARGET, self._s(4)))
        p.drawLine(QPointF(bx + loc, by), QPointF(bx + loc, by + bh))
        # Center and scale lines — thicker HUD white
        p.setPen(QPen(C_HUD, self._s(2.5)))
        p.drawLine(QPointF(bx, by), QPointF(bx, by + bh))
        for off in [-xtspace*2, -xtspace, xtspace, xtspace*2]:
            p.drawLine(QPointF(bx+off, by+pad), QPointF(bx+off, by+bh-pad))
        ty = by + bh + self._s(10); tl = bx - xtspace*2 - xtspace/2; tr_x = bx + xtspace*2 - xtspace/2 + xtspace
        p.setPen(QPen(C_HUD, self._s(4)))
        for rx in [tl, bx - xtspace/2, bx + xtspace*2 - xtspace/2]:
            p.drawLine(QPointF(rx, ty), QPointF(rx + xtspace, ty))
        mt = max(-6.0, min(6.0, own.turn_rate)); tw_x = tr_x - tl
        tloc = mt / 12.0 * tw_x
        tc = C_TARGET_DIM if abs(mt) == 6 else C_TARGET
        p.setPen(QPen(tc, self._s(4)))
        p.drawLine(QPointF(bx + tloc - xtspace/2, ty+self._s(3)), QPointF(bx + tloc + xtspace/2, ty+self._s(3)))
        p.drawLine(QPointF(bx + tloc, ty+self._s(3)), QPointF(bx + tloc, ty+self._s(10)))

    # ══════════════════════════════════════════════════════════════════
    # 8. SPEED TAPE — tighter scale, more numbers visible, negative ok
    # ══════════════════════════════════════════════════════════════════
    def _speed_tape(self, p, rect, own):
        cx, cy = rect.center().x(), rect.center().y(); rh = rect.height()
        p.fillRect(rect, QColor(0, 0, 0, 140))
        p.setPen(QPen(C_HUD, self._s(1))); p.drawRect(rect)
        spd = own.airspeed if own.airspeed != 0 else own.groundspeed
        vr = 30; space = rh / vr; ts = own.target_speed
        p.save(); p.translate(0, cy); p.setClipRect(QRectF(rect.left(), -rh/2, rect.width(), rh))
        st = spd - vr/2
        # Off-scale target marker — target BELOW visible: bottom edge
        if st > ts and ts != 0:
            p.setPen(QPen(C_TARGET_DIM, self._s(8)))
            p.drawLine(QPointF(rect.left(), rect.bottom()-cy), QPointF(rect.right(), rect.bottom()-cy))
            p.setFont(self._font(11, True)); p.setPen(C_TARGET_DIM)
            p.drawText(QRectF(rect.left(), rect.bottom()-cy + self._s(2), rect.width() - self._s(12), self._s(18)),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, str(int(ts)))
        # Off-scale target marker — target ABOVE visible: top edge
        if (spd + vr/2) < ts and ts != 0:
            p.setPen(QPen(C_TARGET_DIM, self._s(8)))
            p.drawLine(QPointF(rect.left(), rect.top()-cy), QPointF(rect.right(), rect.top()-cy))
            p.setFont(self._font(11, True)); p.setPen(C_TARGET_DIM)
            p.drawText(QRectF(rect.left(), rect.top()-cy - self._s(18), rect.width() - self._s(12), self._s(18)),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, str(int(ts)))
        fs = self._font(11, True)  # same size as current value
        for a in range(int(st) - 1, int(spd + vr/2) + 2):
            y = -(a - spd) * space
            if a == int(ts) and ts != 0:
                p.setPen(QPen(C_TARGET, self._s(4))); p.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            if a % 5 == 0:
                p.setPen(QPen(C_HUD, self._s(1.5))); p.drawLine(QPointF(rect.right()-self._s(8), y), QPointF(rect.right(), y))
                p.setFont(fs); p.setPen(C_HUD)
                p.drawText(QRectF(rect.left(), y-self._s(10), rect.width()-self._s(12), self._s(20)), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, str(a))
        p.restore()
        # Value box at center
        bw, bh = rect.width()*0.88, self._s(22)
        br = QRectF(rect.x() + (rect.width()-bw)/2, cy - bh/2, bw, bh)
        p.fillRect(br, C_BLACK); p.setPen(QPen(C_HUD, self._s(1.5))); p.drawRect(br)
        p.setFont(self._font(11, True)); p.setPen(C_HUD)
        p.drawText(br, Qt.AlignmentFlag.AlignCenter, f"{spd:.0f}")

    # ══════════════════════════════════════════════════════════════════
    # 9. ALTITUDE TAPE — tighter scale, more numbers visible
    # ══════════════════════════════════════════════════════════════════
    def _alt_tape(self, p, rect, own):
        cx, cy = rect.center().x(), rect.center().y(); rh = rect.height()
        p.fillRect(rect, QColor(0, 0, 0, 140))
        p.setPen(QPen(C_HUD, self._s(1))); p.drawRect(rect)
        alt = own.alt; vr = 30; space = rh / vr; ta = own.target_alt
        p.save(); p.translate(0, cy); p.setClipRect(QRectF(rect.left(), -rh/2, rect.width(), rh))
        st = alt - vr/2
        # Off-scale target marker — target BELOW visible: bottom edge
        if st > ta and ta != 0:
            p.setPen(QPen(C_TARGET_DIM, self._s(8)))
            p.drawLine(QPointF(rect.left(), rect.bottom()-cy), QPointF(rect.right(), rect.bottom()-cy))
            p.setFont(self._font(11, True)); p.setPen(C_TARGET_DIM)
            p.drawText(QRectF(rect.left() + self._s(10), rect.bottom()-cy + self._s(2),
                       rect.width() - self._s(14), self._s(18)),
                       Qt.AlignmentFlag.AlignLeft, str(int(ta)))
        # Off-scale target marker — target ABOVE visible: top edge
        if (alt + vr/2) < ta and ta != 0:
            p.setPen(QPen(C_TARGET_DIM, self._s(8)))
            p.drawLine(QPointF(rect.left(), rect.top()-cy), QPointF(rect.right(), rect.top()-cy))
            p.setFont(self._font(11, True)); p.setPen(C_TARGET_DIM)
            p.drawText(QRectF(rect.left() + self._s(10), rect.top()-cy - self._s(18),
                       rect.width() - self._s(14), self._s(18)),
                       Qt.AlignmentFlag.AlignLeft, str(int(ta)))
        fs = self._font(11, True); gd = False
        for a in range(int(st) - 1, int(alt + vr/2) + 2):
            y = -(a - alt) * space
            if a == int(ta) and ta != 0:
                p.setPen(QPen(C_TARGET, self._s(4))); p.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            if a == int(own.ground_alt) and own.ground_alt != 0 and not gd:
                p.fillRect(QRectF(rect.left(), y, rect.width(), -y), C_ALT_GROUND); gd = True
            if a % 5 == 0:
                p.setPen(QPen(C_HUD, self._s(1.5))); p.drawLine(QPointF(rect.left(), y), QPointF(rect.left()+self._s(8), y))
                p.setFont(fs); p.setPen(C_HUD)
                p.drawText(QRectF(rect.left()+self._s(10), y-self._s(10), rect.width()-self._s(14), self._s(20)), Qt.AlignmentFlag.AlignLeft, str(a))
        p.restore()
        # Value box at center
        bw, bh = rect.width()*0.88, self._s(22)
        br = QRectF(rect.x() + (rect.width()-bw)/2, cy - bh/2, bw, bh)
        p.fillRect(br, C_BLACK); p.setPen(QPen(C_HUD, self._s(1.5))); p.drawRect(br)
        p.setFont(self._font(11, True)); p.setPen(C_HUD)
        p.drawText(br, Qt.AlignmentFlag.AlignCenter, f"{alt:.0f}")

    # ══════════════════════════════════════════════════════════════════
    # 9b. VSI — climb/descent indicator on altitude tape left edge
    # ══════════════════════════════════════════════════════════════════
    def _vsi(self, p, alt_rect, own):
        l, t, b = alt_rect.left(), alt_rect.top(), alt_rect.bottom()
        w4 = alt_rect.width() / 3.5  # wider than before for visibility
        po = [QPointF(l, t), QPointF(l-w4, t+w4), QPointF(l-w4, b-w4), QPointF(l, b)]
        vr = 12; vs = max(vr/-2, min(vr/2, own.climb))
        sc = vs / -vr * (b-t); hh = (b-t)/2; pk = 0.0
        if sc > 0: pk = -w4
        elif sc < 0: pk = w4
        pi = [QPointF(l, t+hh), QPointF(l-w4, t+hh), QPointF(l-w4, t+hh+sc+pk), QPointF(l, t+hh+sc)]
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(QBrush(C_VSI)); p.drawPolygon(pi)
        # Thicker outline for visibility
        p.setPen(QPen(C_HUD, self._s(2.0))); p.setBrush(Qt.BrushStyle.NoBrush); p.drawPolygon(po)
        ls = 1.0 / -vr * (b-t)
        for a in range(1, vr):
            p.drawLine(QPointF(l-w4, t-ls*a), QPointF(l-w4/2, t-ls*a))

    # ══════════════════════════════════════════════════════════════════
    # 9c. VSI BAR — vertical climb/descent bar (Mission Planner style)
    # ══════════════════════════════════════════════════════════════════
    def _vsi_bar(self, p, alt_rect, own):
        """Mission Planner style vertical speed bar on the LEFT side of the
        altitude tape.  Colored segments (bottom→top):
          10 % dark blue (descent) → 55 % green (normal) → 25 % yellow
          (high climb) → 10 % red (excessive climb).
        Arrow pointer sits to the left of the bar, tip touching the bar
        edge.  At 0 m/s climb the arrow rests at the blue/green boundary.
        Positive climb moves up; negative (descent) moves down into blue."""
        # ── Layout: left of altitude tape, bottom-aligned ────────────
        bar_w = self._s(10)
        bar_h = alt_rect.height() * 0.375                # 50 % shorter than before
        bar_gap = bar_w + self._s(12)                    # dynamic anchor gap
        bar_x = alt_rect.left() - bar_gap                # left of altitude tape
        bar_y = alt_rect.bottom() - bar_h                # bottom-aligned
        bar_rect = QRectF(bar_x, bar_y, bar_w, bar_h)

        # ── Color segments (bottom → top) ──────────────────────────────
        blue_frac  = 0.10   # dark blue — descent
        green_frac = 0.55   # green — normal climb
        yellow_frac = 0.25  # yellow — high climb
        red_frac   = 0.10   # red — excessive climb
        blue_h  = bar_h * blue_frac
        green_h = bar_h * green_frac
        yellow_h = bar_h * yellow_frac
        red_h   = bar_h * red_frac

        # Bottom → top fill order
        y = bar_y + bar_h
        # Dark blue (descent) — bottom 10 %
        p.fillRect(QRectF(bar_x, y - blue_h, bar_w, blue_h), QColor("#1020a0"))
        y -= blue_h
        # Green (normal) — next 55 %
        p.fillRect(QRectF(bar_x, y - green_h, bar_w, green_h), QColor("#20b040"))
        y -= green_h
        # Yellow (high climb) — next 25 %
        p.fillRect(QRectF(bar_x, y - yellow_h, bar_w, yellow_h), QColor("#e0c020"))
        y -= yellow_h
        # Red (excessive) — top 10 %
        p.fillRect(QRectF(bar_x, y - red_h, bar_w, red_h), QColor("#e03030"))

        # ── Outline ──────────────────────────────────────────────────
        p.setPen(QPen(C_HUD, self._s(1.5)))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(bar_rect)

        # ── Arrow pointer ─────────────────────────────────────────────
        # Asymmetrical scale:
        #   descent: -2 m/s → bar bottom,   0 m/s → top of blue
        #   climb:    0 m/s → top of blue, +10 m/s → bar top
        blue_top_y = bar_y + bar_h - blue_h  # Y coordinate of blue/green boundary
        cr = own.climb
        if cr < 0.0:
            # Map [-2, 0] m/s into blue zone (bar_bottom .. blue_top)
            frac = max(-1.0, cr / 2.0)   # cr=-2 → -1.0, cr=0 → 0.0
            arrow_y = blue_top_y - frac * blue_h  # cr=-2 → bar_bottom, cr=0 → blue_top
        else:
            # Map [0, +10] m/s into green+yellow+red (blue_top .. bar_top)
            frac = min(1.0, cr / 10.0)   # cr=0 → 0.0, cr=10 → 1.0
            non_blue_h = bar_h - blue_h
            arrow_y = blue_top_y - frac * non_blue_h
        arrow_y = max(bar_y, min(bar_y + bar_h, arrow_y))

        # Arrow on LEFT side of bar, tip pointing RIGHT (touching bar edge)
        aw = self._s(9)
        ah = self._s(11)
        p.setPen(QPen(C_HUD, self._s(2.0)))
        p.setBrush(QBrush(C_HUD))
        arrow_pts = [
            QPointF(bar_x, arrow_y - ah/2),         # top-left
            QPointF(bar_x, arrow_y + ah/2),         # bottom-left
            QPointF(bar_x - aw, arrow_y),           # tip (pointing left = away from bar)
        ]
        # Tip should face the bar → tip at bar_x, base at bar_x - aw
        arrow_pts = [
            QPointF(bar_x - aw, arrow_y - ah/2),    # top-left (base top)
            QPointF(bar_x - aw, arrow_y + ah/2),    # bottom-left (base bottom)
            QPointF(bar_x, arrow_y),                # tip touching bar
        ]
        p.drawPolygon(arrow_pts)

    # ══════════════════════════════════════════════════════════════════
    # 10. SIGNAL BARS + CLOCK (top-right, above altitude tape)
    # ══════════════════════════════════════════════════════════════════
    def _signal_info(self, p, alt_rect, own):
        w = self.width(); h = self.height()
        fsize = max(h//30, 7)
        # When link is lost, force 0 % regardless of last-seen link_quality.
        lq = 0.0 if not self._link_ok else own.link_quality
        sx = w - self._s(52)
        sy = alt_rect.top() - int(fsize*3.2) - self._s(4)
        if sy < self._s(4): sy = self._s(4)

        # 3-bar signal indicator
        bar_w, bar_h = self._s(5), int(fsize*1.2)
        gap = self._s(2)
        for i in range(3):
            bh_i = bar_h - i * self._s(3)
            bx = sx + i*(bar_w + gap)
            by = sy + (bar_h - bh_i)
            if lq > (i+1)*30:
                p.fillRect(QRectF(bx, by, bar_w, bh_i), C_TARGET)
            else:
                p.fillRect(QRectF(bx, by, bar_w, bh_i), QColor(40, 40, 40))
        # Signal percentage — show 0% with red X when link is lost
        p.setFont(self._font(9, True))
        if not self._link_ok or lq == 0:
            p.setPen(C_RED)
            p.drawText(QRectF(sx + self._s(16), sy, self._s(40), bar_h),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "0%")
            p.setPen(QPen(C_RED, self._s(2)))
            p.drawLine(QPointF(sx + self._s(16), sy), QPointF(sx + self._s(48), sy + bar_h))
            p.drawLine(QPointF(sx + self._s(16), sy + bar_h), QPointF(sx + self._s(48), sy))
        else:
            p.setPen(C_HUD)
            p.drawText(QRectF(sx + self._s(16), sy, self._s(40), bar_h),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"{lq:.0f}%")

        # Clock below signal — Mission Planner ile birebir: DateTime.Now
        # (bilgisayarın lokal saati, uçaktan gelen bir şey DEĞİL)
        clock_y = sy + bar_h + self._s(4)
        p.setFont(self._font(9, True)); p.setPen(C_HUD)
        clock_str = time.strftime("%H:%M:%S")
        p.drawText(QRectF(sx - self._s(10), clock_y, self._s(70), self._s(14)), Qt.AlignmentFlag.AlignLeft, clock_str)

    # ══════════════════════════════════════════════════════════════════
    # 11. SPEED INFO — AS, GS, Battery below speed tape
    # ══════════════════════════════════════════════════════════════════
    def _speed_info(self, p, speed_rect, own):
        x = speed_rect.left() + self._s(4)
        y0 = speed_rect.bottom() + self._s(4)
        fh = self._font(9, True)  # big, bold
        p.setFont(fh)
        fm = p.fontMetrics()

        # AS / GS (two lines)
        as_txt = f"AS {own.airspeed:.1f}"
        p.setPen(C_RED if own.low_airspeed else C_HUD)
        p.drawText(QRectF(x, y0, self._s(90), self._s(16)), Qt.AlignmentFlag.AlignLeft, as_txt)
        gs_txt = f"GS {own.groundspeed:.1f}"
        p.setPen(C_RED if own.low_groundspeed else C_HUD)
        p.drawText(QRectF(x, y0 + self._s(16), self._s(90), self._s(16)), Qt.AlignmentFlag.AlignLeft, gs_txt)

        # ── Battery bar — right of AS/GS ──────────────────────────────
        tw = max(fm.horizontalAdvance(as_txt), fm.horizontalAdvance(gs_txt))
        box_h = self._s(34)
        box_w = box_h * 0.48
        box_y = y0 + self._s(16) - box_h / 2
        box_x = x + tw + self._s(12)

        # ── Calculate battery % from voltage range ────────────────────
        vmin = self.state.battery_voltage_min
        vmax = self.state.battery_voltage_max
        bat_pct = 0.0
        if own.battery_voltage > 0.1 and vmax > vmin:
            bat_pct = max(0.0, min(100.0, (own.battery_voltage - vmin) / (vmax - vmin) * 100.0))

        # Color based on calculated percentage
        if bat_pct <= 15:
            bat_color = C_RED
        elif bat_pct <= 35:
            bat_color = C_ORANGE
        else:
            bat_color = C_TARGET

        # Battery bar background (dark outline rectangle)
        bar_rect = QRectF(box_x, box_y, box_w, box_h)
        p.fillRect(bar_rect, QColor(20, 20, 20))
        p.setPen(QPen(C_HUD_DIM, self._s(1.0)))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(bar_rect)

        # Filled portion proportional to calculated %
        if own.battery_voltage > 0.1:
            fill_h = box_h * (bat_pct / 100.0)
            fill_rect = QRectF(box_x + self._s(2), box_y + box_h - fill_h + self._s(2),
                               box_w - self._s(4), fill_h - self._s(4))
            p.fillRect(fill_rect, bat_color)

        # Bat detail (voltage / current / calculated %) — below AS/GS
        y = y0 + self._s(36)
        tc = C_RED if bat_pct <= 15 else (C_ORANGE if bat_pct <= 35 else C_HUD)
        p.setFont(fh); p.setPen(tc)
        p.drawText(QRectF(x, y, self._s(160), self._s(18)), Qt.AlignmentFlag.AlignLeft,
                   f"Bat {own.battery_voltage:.2f}v {own.battery_current:.1f}A {bat_pct:.0f}%")

        # Cell voltage — same font
        cc = self._cell_count if self._cell_count > 0 else own.battery_cell_count
        if cc > 0 and own.battery_voltage > 0.1:
            y += self._s(18)
            cv = own.battery_voltage / cc
            p.drawText(QRectF(x, y, self._s(160), self._s(18)), Qt.AlignmentFlag.AlignLeft, f"Cell {cv:.2f}v")

    # ══════════════════════════════════════════════════════════════════
    # 12. ALTITUDE INFO — Mode + WP below altitude tape
    # ══════════════════════════════════════════════════════════════════
    def _alt_info(self, p, alt_rect, own):
        x = alt_rect.left() - self._s(30)
        rw = alt_rect.width() + self._s(30)
        y = alt_rect.bottom() + self._s(4)
        fh = self._font(9, True)  # big, bold

        # Mode — moved down a bit
        mode_str = own.mode if own.mode and own.mode != "UNKNOWN" else "----"
        mc = C_RED if (time.time() - self._mode_changed_at) < 2 else C_TARGET
        p.setFont(fh); p.setPen(mc)
        p.drawText(QRectF(x, y + self._s(4), rw, self._s(18)), Qt.AlignmentFlag.AlignRight, mode_str)

        # WP info — always show, flash color on WP change
        y += self._s(22)
        dist = own.dist_to_wp; du = getattr(self.state, 'dist_unit', 'm')
        wp_no = own.wp_no
        fs = self._font(9, True)
        p.setFont(fs)
        wc = C_RED if (time.time() - self._wp_changed_at) < 2 and wp_no > 0 else C_HUD
        p.setPen(wc)
        if dist > 0:
            if dist >= 1000:
                du = "k" if du == "m" else "mi"
                dist_disp = round(dist/1000.0, 1) if du == "k" else round(dist/5280.0, 1)
            else: dist_disp = int(dist)
            p.drawText(QRectF(x, y, rw, self._s(18)), Qt.AlignmentFlag.AlignRight, f"{dist_disp}{du}>{wp_no}")
        elif wp_no > 0:
            p.drawText(QRectF(x, y, rw, self._s(18)), Qt.AlignmentFlag.AlignRight, f"WP{wp_no}")

    # ══════════════════════════════════════════════════════════════════
    # 13. BANNERS — ARMED/DISARMED/SAFE/FAILSAFE
    # ══════════════════════════════════════════════════════════════════
    def _banners(self, p, own):
        cx, cy = self.width()/2, self.height()/2; hh = self.height()/2
        if own.armed != self._status_last: self._armed_timer = time.time()
        self._status_last = own.armed
        if not own.armed:
            p.setFont(self._font(18, True)); p.setPen(C_RED)
            fm = p.fontMetrics(); tw = fm.horizontalAdvance("DISARMED")
            p.drawText(QRectF(cx-tw/2, cy-hh/3-self._s(10), tw, self._s(30)), Qt.AlignmentFlag.AlignCenter, "DISARMED")
        elif (time.time() - self._armed_timer) < 8:
            p.setFont(self._font(26, True)); p.setPen(C_RED)
            fm = p.fontMetrics(); tw = fm.horizontalAdvance("ARMED")
            p.drawText(QRectF(cx-tw/2, cy-hh/3-self._s(10), tw, self._s(40)), Qt.AlignmentFlag.AlignCenter, "ARMED")
        if own.safety_active:
            p.setFont(self._font(16, True)); p.setPen(C_RED)
            fm = p.fontMetrics(); tw = fm.horizontalAdvance("SAFE")
            p.drawText(QRectF(cx-tw/2, cy-hh/6-self._s(10), tw, self._s(30)), Qt.AlignmentFlag.AlignCenter, "SAFE")
        if own.failsafe:
            p.setFont(self._font(24, True)); p.setPen(C_RED)
            p.drawText(QRectF(cx-self._s(85), cy-hh/5-self._s(10), self._s(170), self._s(35)), Qt.AlignmentFlag.AlignCenter, "FAILSAFE")
            # Show the last STATUSTEXT reason text below the banner
            if self._messages:
                _ts, _sev, _txt = self._messages[-1]
                now = time.time()
                if _txt and (now - _ts) < self.MESSAGE_DISPLAY_SECS:
                    p.setFont(self._font(11, True)); p.setPen(C_ORANGE)
                    fm = p.fontMetrics()
                    reason_w = min(fm.horizontalAdvance(_txt) + self._s(20), self._s(400))
                    p.drawText(QRectF(cx - reason_w/2, cy - hh/5 + self._s(28), reason_w, self._s(22)),
                               Qt.AlignmentFlag.AlignCenter, _txt)

    # ══════════════════════════════════════════════════════════════════
    # 14. AOA/SSA GAUGE
    # ══════════════════════════════════════════════════════════════════
    def _aoa_gauge(self, p, own):
        w, h = self.width(), self.height()
        bw, bh = w/25.0, h/5.0; bx, by = w - w/6.0, h/2.0 + h/20.0
        rct = QRectF(bx, by, bw, bh)
        rp, yp, gp = 90.0, 60.0, 10.0
        p.fillRect(QRectF(rct.left(), rct.top(), rct.width(), rct.height()*(100-rp)/100), C_AOA_RED)
        p.fillRect(QRectF(rct.left(), rct.top()+rct.height()*(100-rp)/100, rct.width(), rct.height()*(rp-yp)/100), C_AOA_YELLOW)
        p.fillRect(QRectF(rct.left(), rct.top()+rct.height()*(100-yp)/100, rct.width(), rct.height()*(yp-gp)/100), C_AOA_GREEN)
        p.fillRect(QRectF(rct.left(), rct.top()+rct.height()*(100-gp)/100, rct.width(), rct.height()*gp/100), C_AOA_BLUE)
        p.setPen(QPen(C_HUD, self._s(1.5))); p.setBrush(Qt.BrushStyle.NoBrush); p.drawRect(rct)
        ai = rct.height()*(100-gp)/100 - (own.AOA/own.crit_AOA)*(rct.height()*(rp-gp)/100)
        ai = max(0.0, min(float(rct.height()), ai))
        arr = [QPointF(rct.left()+rct.width()/5, rct.top()+ai),
               QPointF(rct.left()-rct.width()/2+rct.width()/5, rct.top()+rct.width()/2+ai),
               QPointF(rct.left()-rct.width()/2+rct.width()/5, rct.top()-rct.width()/2+ai)]
        p.setPen(QPen(C_HUD, self._s(1.5))); p.setBrush(QBrush(C_BLACK)); p.drawPolygon(arr)

    # ══════════════════════════════════════════════════════════════════
    # 15. PREARM STATUS (centered, above bottom row)
    # ══════════════════════════════════════════════════════════════════
    def _prearm_status(self, p, rect, own):
        if not own.armed:
            if own.prearm_status:
                p.setFont(self._font(8, True)); p.setPen(C_TARGET)
                p.drawText(rect, Qt.AlignmentFlag.AlignCenter, "Ready to Arm")
            else:
                p.setFont(self._font(8, True)); p.setPen(C_RED)
                p.drawText(rect, Qt.AlignmentFlag.AlignCenter, "Not Ready to Arm")

    # ══════════════════════════════════════════════════════════════════
    # 16. BOTTOM STATUS — VIB EKF | GPS
    # ══════════════════════════════════════════════════════════════════
    def _bottom_status(self, p, rect, own):
        w, h_ = rect.width(), rect.height()
        cy = rect.center().y(); x = self._s(8)
        fs = self._font(9, True)  # same size as AS/GS

        # VIBE
        vm = max(abs(own.vibex), abs(own.vibey), abs(own.vibez))
        if vm > VIBE_RED_THRESH: vc = C_RED
        elif vm > VIBE_YELLOW_THRESH: vc = C_ORANGE
        else: vc = C_TARGET
        p.setFont(fs); p.setPen(vc)
        p.drawText(QRectF(x, cy-self._s(9), self._s(36), self._s(18)), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "VIB")
        x += self._s(38)

        # EKF
        ekf = own.ekf_status
        if ekf > EKF_RED_THRESH: ec = C_RED
        elif ekf > EKF_YELLOW_THRESH: ec = C_ORANGE
        else: ec = C_TARGET
        p.setPen(ec)
        p.drawText(QRectF(x, cy-self._s(9), self._s(36), self._s(18)), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "EKF")
        x += self._s(38)

        # CPU (only if high)
        if own.cpu_load >= 100:
            p.setPen(C_RED)
            p.drawText(QRectF(x, cy-self._s(9), self._s(36), self._s(18)), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "CPU")

        # GPS on the right side
        gps_x = w - self._s(130)
        for idx, ft in enumerate([own.gps_fix_type, own.gps_fix_type2]):
            if idx >= 1 and ft == 0: continue
            col = C_RED if ft < 2 else C_HUD
            lbl = GPS_LABELS.get(ft, f"GPS:{ft}")
            if idx == 1: lbl = lbl.replace("GPS:", "GPS2:")
            p.setFont(fs); p.setPen(col)
            p.drawText(QRectF(gps_x, cy-self._s(9), self._s(125), self._s(18)), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, lbl)
            gps_x -= self._s(130)

        # Throttle/CLB/WND dim info — same font
        p.setFont(fs); p.setPen(C_HUD_DIM)
        info = f"THR {own.throttle:.0f}%  CLB {own.climb:+.1f}"
        if abs(own.wind_speed) > 0.1: info += f"  WND {own.wind_dir:.0f}°{own.wind_speed:.1f}"
        p.drawText(QRectF(w - self._s(420), cy-self._s(9), self._s(285), self._s(18)), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, info)

    # ══════════════════════════════════════════════════════════════════
    # 16b. CENTER-SCREEN WARNING/STATUS MESSAGE (Mission-Planner style)
    # ══════════════════════════════════════════════════════════════════
    MESSAGE_DISPLAY_SECS = 8.0

    def _center_message(self, p):
        """Mission-Planner-style warnings, placed in the LOWER half so they
        never overlap the ARMED/DISARMED banner (upper third):
          • red (severity 0-3)  → 40 % height (from the bottom) = 0.60·h
          • yellow (severity 4-5) → 30 % height (from the bottom) = 0.70·h
        Red (more critical) sits above yellow. Each slot shows the most
        critical / most recent message of its class."""
        if not self._messages:
            return
        now = time.time()
        best_red = None     # sev 0-3, keep most critical
        best_yellow = None  # sev 4-5, keep most recent
        for ts, sev, txt in reversed(self._messages):
            if now - ts > self.MESSAGE_DISPLAY_SECS or not txt:
                continue
            sev = int(sev)
            if sev <= 3:
                if best_red is None or sev < best_red[1]:
                    best_red = (ts, sev, txt)
            elif sev <= 5:
                if best_yellow is None:
                    best_yellow = (ts, sev, txt)
        w, h = self.width(), self.height()
        flags = int(Qt.AlignmentFlag.AlignCenter) | int(Qt.TextFlag.TextWordWrap)
        if best_red is not None:
            p.setFont(self._font(13, True))
            p.setPen(C_MSG_SEV.get(best_red[1], C_RED))
            p.drawText(QRectF(w * 0.10, h * 0.60 - h * 0.05, w * 0.80, h * 0.10),
                       flags, best_red[2])
        if best_yellow is not None:
            p.setFont(self._font(12, True))
            p.setPen(C_MSG_SEV.get(best_yellow[1], C_YELLOW))
            p.drawText(QRectF(w * 0.10, h * 0.70 - h * 0.05, w * 0.80, h * 0.10),
                       flags, best_yellow[2])

    # ══════════════════════════════════════════════════════════════════
    # 17. NO LINK
    # ══════════════════════════════════════════════════════════════════
    def _no_link(self, p):
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), C_NO_LINK_BG)
        bh = min(h * 0.14, self._s(40))
        br = QRectF(0, h/2 - bh/2, w, bh)
        p.fillRect(br, C_NO_LINK_BANNER)
        p.setFont(self._font(16, True)); p.setPen(C_NO_LINK_TEXT)
        p.drawText(br, Qt.AlignmentFlag.AlignCenter, "NO LINK")
