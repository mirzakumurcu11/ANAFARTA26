"""Native QPainter slippy-map widget — Mission Planner / GMap.NET style.

Replaces the QtWebEngine + Leaflet map.  Draws ESRI satellite tiles (served
by the local caching_tile_server on 127.0.0.1:8088) directly with QPainter,
plus all overlays (own aircraft, enemies, waypoints, trails, cone, HSS, QR,
fence, mission-edit markers).  Immediate-mode raster rendering = smooth pan/
zoom on any machine, no GPU/driver dependency, no black/white/flash.

Public API mirrors the old ``window.mpMap.*`` JS surface so map_plus_window
and the map_layers/* adapters can call it directly (no JSON, no IPC).

Callbacks are Qt signals:
    enemyClicked(int)          – an enemy marker was clicked
    wpSelected(int)            – a waypoint marker was clicked (edit mode)
    mapClicked(float, float)   – map clicked while a mission-edit sub is active
    qrSet(float, float)        – the draggable QR-edit marker was moved
"""

from __future__ import annotations

import math
import time
from typing import Dict, List, Optional, Tuple

from PyQt6.QtCore import Qt, QPointF, QRectF, QUrl, pyqtSignal
from PyQt6.QtGui import (
    QBrush, QColor, QFont, QFontMetrics, QPainter, QPen, QPixmap, QPolygonF,
)
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PyQt6.QtWidgets import QInputDialog, QMenu, QWidget

from ui_scale import scale, scale_f
from app_fonts import UI_FONT_FAMILY

TILE_SIZE = 256
MAX_NATIVE_ZOOM = 17
MIN_ZOOM = 3
MAX_ZOOM = 19
# Primary: local caching tile server (offline cache + upstream proxy).
# Fallback: ESRI World Imagery directly — works even if local server is down.
TILE_URLS = [
    "http://127.0.0.1:8088/{z}/{x}/{y}.png",
    "https://server.arcgisonline.com/ArcGIS/rest/services/"
    "World_Imagery/MapServer/tile/{z}/{y}/{x}",
]
BG = QColor("#09090B")
# How long to wait (seconds) before trying the next tile source for the
# same key.  Also the minimum time between retries of the same source.
TILE_RETRY_SEC = 8.0

# map_plus_window.py'nin alt kenara sabitlediği mode_overlay çubuğu 44px
# yüksekliğinde (self.mode_overlay.setGeometry(0, h-44, w, 44)) ve bu
# widget'ın ÜSTÜNE bindirilir — _draw_coords() kutusunun onun altında
# kalmaması için gereken toplam alt boşluk (44px bar + ~6px nefes payı).
# scale() ile ölçeklenir ki mode_overlay'in kendi scale(44) yüksekliğiyle
# her zaman senkron kalsın (yüksek DPI ekranlarda tekrar örtüşmesin).
MODE_BAR_CLEARANCE = scale(56)  # mode bar 44 + margin 12

_WP_CMD_NAMES = {
    16: "WP", 17: "LOITER", 18: "LOITER_T", 19: "LOITER_N", 20: "RTL",
    21: "LAND", 22: "TAKEOFF", 31: "SCRIPT_T", 32: "SCRIPT_T", 33: "ATT_T",
    34: "GUIDED", 80: "YAW_SPD", 84: "DELAY", 85: "ARM", 92: "SET_WP",
    93: "WP_DIST", 94: "WP_SPD", 112: "COND_DEL", 113: "CHG_ALT", 115: "YAW",
    183: "SERVO", 200: "JUMP", 211: "SET_CURR",
}


# ── Web-Mercator projection (fractional tile coords at a zoom) ──────────
def _lonlat_to_tile(lat: float, lon: float, z: int) -> Tuple[float, float]:
    n = float(2 ** z)
    xt = (lon + 180.0) / 360.0 * n
    lat = max(-85.05112878, min(85.05112878, lat))
    latr = math.radians(lat)
    yt = (1.0 - math.asinh(math.tan(latr)) / math.pi) / 2.0 * n
    return xt, yt


def _tile_to_lonlat(xt: float, yt: float, z: int) -> Tuple[float, float]:
    n = float(2 ** z)
    lon = xt / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * yt / n))))
    return lat, lon


def _enemy_color(eid: int, inside: bool) -> QColor:
    if inside:
        return QColor("#ff3f3f")
    hue = (float(eid or 1) * 137.508) % 360.0
    c = QColor()
    c.setHslF(hue / 360.0, 0.85, 0.62)
    return c


class TileMapWidget(QWidget):
    enemyClicked = pyqtSignal(int)
    wpSelected = pyqtSignal(int)
    mapClicked = pyqtSignal(float, float)
    qrSet = pyqtSignal(float, float)
    flyToRequested = pyqtSignal(float, float, float)  # lat, lon, alt(m)
    homeSetRequested = pyqtSignal(float, float)      # lat, lon — sağ tık Set Home
    autopanOffRequested = pyqtSignal()               # sağ tık → autopan deaktif
    # ── Waypoint-edit modu (WAYPOINT popup) ──────────────────────────────
    wpMoved = pyqtSignal(int, float, float)          # seq, lat, lon — WP sürüklendi
    wpInsertRequested = pyqtSignal(int, float, float)  # after_seq, lat, lon — segment ortasındaki '+' tıklandı

    # Sağ tık "Buraya Uç" menüsündeki hazır irtifa seçenekleri (m).
    _FLY_TO_ALTS = (50, 75, 100, 150, 200, 300)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._alive = True
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAutoFillBackground(True)
        self.setStyleSheet(f"background:{BG.name()};")
        # WA_OpaquePaintEvent: her piksel paintEvent'te boyanır — Qt arka plan
        # temizlemesi yapmaz. Windows GPU sürücü farklılıklarında siyah ekranı önler.
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

        # ── View state ──────────────────────────────────────────────
        self._clat = 39.93
        self._clon = 32.86
        self._zoom = 15

        # ── Tile cache / loader ─────────────────────────────────────
        self._cache: Dict[Tuple[int, int, int], QPixmap] = {}
        self._inflight: Dict[Tuple[int, int, int], float] = {}  # key→req_time
        self._failed: Dict[Tuple[int, int, int], float] = {}
        self._tiles_loaded = 0  # başarıyla yüklenmiş tile sayısı
        self._inflight_timeout = 30.0  # saniye — bu kadar eski istek temizlenir
        self._nam = QNetworkAccessManager(self)

        # ── Interaction ─────────────────────────────────────────────
        self._dragging = False
        self._drag_moved = False
        self._press_pos: Optional[QPointF] = None
        self._mouse_geo: Optional[Tuple[float, float]] = None
        self._qr_grab = False  # dragging the QR-edit marker

        # ── Overlay data ────────────────────────────────────────────
        self._own: Optional[dict] = None                 # {lat,lon,yaw}
        self._enemies: List[dict] = []
        self._selected_enemy: Optional[int] = None
        self._own_trail: List[list] = []
        self._trails: dict = {}
        self._cone: Optional[dict] = None
        self._nearest: Optional[Tuple[list, float]] = None
        self._follow: Optional[Tuple[list, float]] = None
        self._hss: List[dict] = []
        self._qr: Optional[Tuple[float, float]] = None
        self._waypoints: List[dict] = []
        self._wp_edit = False
        self._selected_wp = -1
        self._fence: List[list] = []
        self._home: Optional[Tuple[float, float]] = None
        self._takeoff_marker: Optional[Tuple[float, float]] = None
        self._land: Optional[Tuple[float, float]] = None
        self._loiter: Optional[Tuple[float, float, float]] = None  # lat,lon,radius
        self._prepared: List[dict] = []
        self._edit_visibility = False
        self._mission_edit_sub = ""
        self._home_select_mode = False   # "Set Home" context menu → harita seçim modu
        self._qr_edit: Optional[Tuple[float, float]] = None
        self._qr_preview: List[dict] = []
        self._qr_mission_overlay: List[dict] = []  # QR_MISSION_PLAN overlay (GÖNDER sonrası)
        self._fly_to: Optional[Tuple[float, float]] = None  # aktif fly-to hedefi (lat,lon)

        # ── Waypoint-edit modu (WAYPOINT popup) ─────────────────────────
        # Aktifken haritada YALNIZ kendi uçağımız + read edilen WP'ler görünür;
        # her WP sürüklenebilir; QR bloğundan sonraki (seq > _wpe_after_seq)
        # segmentlerin ortasında '+' düğmesi çıkar (araya WP eklemek için).
        self._wpe_mode = False
        self._wpe_after_seq = 11          # DO_JUMP seq sonrasına '+' konur
        self._wpe_standby_seq = 5         # standby altında WP2-stby arasına '+' konur
        self._wpe_grab_seq: Optional[int] = None   # sürüklenen WP'nin seq'i
        self._wpe_plus: List[Tuple[QPointF, int]] = []  # (ekran noktası, after_seq) — paint'te dolar

        # ── Native zoom buttons (bottom-left) ───────────────────────
        self._zoom_plus_rect: QRectF = QRectF()
        self._zoom_minus_rect: QRectF = QRectF()

    # ═══════════════════════════════════════════════════════════════
    #  Projection helpers (geo ↔ screen)
    # ═══════════════════════════════════════════════════════════════
    def _native_z(self) -> int:
        return min(self._zoom, MAX_NATIVE_ZOOM)

    def _scale(self) -> float:
        return float(2 ** (self._zoom - self._native_z()))

    def geo_to_screen(self, lat: float, lon: float) -> QPointF:
        nz = self._native_z()
        ts = TILE_SIZE * self._scale()
        xt, yt = _lonlat_to_tile(lat, lon, nz)
        cx, cy = _lonlat_to_tile(self._clat, self._clon, nz)
        return QPointF(self.width() / 2.0 + (xt - cx) * ts,
                       self.height() / 2.0 + (yt - cy) * ts)

    def screen_to_geo(self, px: float, py: float) -> Tuple[float, float]:
        nz = self._native_z()
        ts = TILE_SIZE * self._scale()
        cx, cy = _lonlat_to_tile(self._clat, self._clon, nz)
        xt = cx + (px - self.width() / 2.0) / ts
        yt = cy + (py - self.height() / 2.0) / ts
        return _tile_to_lonlat(xt, yt, nz)

    def _mpp(self, lat: float) -> float:
        """Meters per pixel at the current render zoom / given latitude."""
        return 156543.03392 * math.cos(math.radians(lat)) / float(2 ** self._zoom)

    # ═══════════════════════════════════════════════════════════════
    #  Tile loading
    # ═══════════════════════════════════════════════════════════════
    def _request_tile(self, z: int, x: int, y: int, src: int = 0) -> None:
        """Request a tile from source `src` (0=local cache, 1=ESRI direct)."""
        key = (z, x, y)
        if key in self._cache or key in self._inflight:
            return
        n = 2 ** z
        if x < 0 or y < 0 or x >= n or y >= n:
            return
        # Check if this key+source was recently tried and failed.
        fail_key = (src, z, x, y)
        ft = self._failed.get(fail_key)
        if ft is not None and (time.time() - ft) < TILE_RETRY_SEC:
            return
        url = TILE_URLS[src].format(z=z, x=x, y=y)
        self._inflight[key] = time.time()
        req = QNetworkRequest(QUrl(url))
        # Tag the reply with which source we tried so _on_tile_reply knows.
        reply = self._nam.get(req)
        reply.setProperty("_tile_src", src)
        reply.finished.connect(lambda r=reply, k=key: self._on_tile_reply(r, k))

    def _on_tile_reply(self, reply: QNetworkReply, key) -> None:
        self._inflight.pop(key, None)
        # Shutdown sırasında reply C++ tarafında çoktan silinmiş olabilir.
        try:
            err = reply.error()
            data = reply.readAll()
            src = reply.property("_tile_src")  # 0=local, 1=ESRI, None=unknown
            if src is None:
                src = 0
            else:
                src = int(src)
        except RuntimeError:
            return  # reply already deleted (app shutting down)
        reply.deleteLater()

        z, x, y = key
        fail_key = (src, z, x, y)

        # Success: valid image data → cache and draw.
        if err == QNetworkReply.NetworkError.NoError and not data.isEmpty():
            pm = QPixmap()
            if pm.loadFromData(data):
                self._cache[key] = pm
                self._tiles_loaded += 1
                if len(self._cache) > 3000:
                    for k in list(self._cache.keys())[:600]:
                        self._cache.pop(k, None)
                self.update()
                return
            # else: data was not a valid image → treat as failure

        # Failure: mark this source, then try the next source.
        self._failed[fail_key] = time.time()
        if src == 0 and len(TILE_URLS) > 1:
            # Local server failed → immediately try ESRI directly.
            self._request_tile(z, x, y, src=1)

    # ═══════════════════════════════════════════════════════════════
    #  Painting
    # ═══════════════════════════════════════════════════════════════

    def _safe_draw(self, name: str, draw_fn, p: QPainter) -> None:
        """Bir çizim katmanını izole eder: hata verse de diğer katmanlar yaşar."""
        p.save()
        try:
            draw_fn(p)
        except Exception as e:
            print(f"[map] draw layer '{name}' error: {e}")
        finally:
            try:
                p.restore()
            except Exception as e:
                print(f"[map] painter restore error after '{name}': {e}")

    def paintEvent(self, _):
        if not self._alive:
            return
        p = QPainter(self)
        try:
            p.fillRect(self.rect(), BG)
            if self.width() < 4 or self.height() < 4:
                return
            if not self._alive:
                return
            self._safe_draw("tiles", self._draw_tiles, p)

            if self._wpe_mode:
                if not self._alive: return
                self._safe_draw("wpe", self._draw_wpe, p)
                self._safe_draw("own", self._draw_own, p)
                self._safe_draw("coords", self._draw_coords, p)
                self._safe_draw("zoom_buttons", self._draw_zoom_buttons, p)
                return

            edit = self._edit_visibility
            if not edit:
                if not self._alive: return
                self._safe_draw("fence", self._draw_fence, p)
                self._safe_draw("waypoints", self._draw_waypoints, p)
                self._safe_draw("hss", self._draw_hss, p)
                self._safe_draw("trails", self._draw_trails, p)
                self._safe_draw("own_trail", self._draw_own_trail, p)
                self._safe_draw("cone", self._draw_cone, p)
                self._safe_draw("nearest", lambda pp: self._draw_line(pp, self._nearest, QColor("#ffffff"), 2, dash=True), p)
                self._safe_draw("follow", lambda pp: self._draw_line(pp, self._follow, QColor("#ff2828"), 2, dash=False), p)
                self._safe_draw("enemies", self._draw_enemies, p)

            if not self._alive: return
            self._safe_draw("fly_to", self._draw_fly_to, p)
            self._safe_draw("own", self._draw_own, p)
            self._safe_draw("qr", self._draw_qr, p)
            self._safe_draw("edit_markers", self._draw_edit_markers, p)
            self._safe_draw("prepared", self._draw_prepared, p)
            self._safe_draw("qr_edit", self._draw_qr_edit, p)
            self._safe_draw("qr_preview", self._draw_qr_preview, p)
            self._safe_draw("qr_mission_overlay", self._draw_qr_mission_overlay, p)
            self._safe_draw("coords", self._draw_coords, p)
            self._safe_draw("zoom_buttons", self._draw_zoom_buttons, p)
        except Exception as e:
            print(f"[map] paintEvent error: {e}")
        finally:
            if p.isActive():
                p.end()

    def closeEvent(self, event) -> None:
        self._alive = False
        super().closeEvent(event)

    def shutdown(self) -> None:
        """Widget silinmeden önce çağrılır; boyamayı durdurur."""
        self._alive = False

    def _draw_tiles(self, p: QPainter) -> None:
        nz = self._native_z()
        ts = TILE_SIZE * self._scale()
        cx, cy = _lonlat_to_tile(self._clat, self._clon, nz)
        w, h = self.width(), self.height()

        # ── Stale inflight cleanup: 30 saniyeden eski istekleri düş ──
        now = time.time()
        stale = [k for k, t in self._inflight.items()
                  if now - t > self._inflight_timeout]
        for k in stale:
            self._inflight.pop(k, None)

        # top-left world-tile coordinate at screen (0,0)
        left = cx - (w / 2.0) / ts
        top = cy - (h / 2.0) / ts
        x0 = math.floor(left)
        y0 = math.floor(top)
        x1 = math.floor(cx + (w / 2.0) / ts)
        y1 = math.floor(cy + (h / 2.0) / ts)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        any_drawn = False
        for tx in range(x0, x1 + 1):
            for ty in range(y0, y1 + 1):
                sx = w / 2.0 + (tx - cx) * ts
                sy = h / 2.0 + (ty - cy) * ts
                if self._draw_one_tile(p, nz, tx, ty, sx, sy, ts):
                    any_drawn = True

        # ── No tiles at all → show grid + status so user knows map is alive ──
        if self._tiles_loaded == 0:
            self._draw_no_tiles_overlay(p, w, h, cx, cy, nz, ts)

    def _draw_one_tile(self, p, z, x, y, sx, sy, ts) -> bool:
        """Draw one tile. Returns True if any pixel data was drawn."""
        dst = QRectF(sx, sy, ts, ts)
        pm = self._cache.get((z, x, y))
        if pm is not None:
            p.drawPixmap(dst, pm, QRectF(0, 0, TILE_SIZE, TILE_SIZE))
            return True
        self._request_tile(z, x, y)
        # FillEmptyTiles: draw the nearest available ancestor scaled.
        for k in range(1, 6):
            az = z - k
            if az < MIN_ZOOM - 1:
                break
            ai, aj = x >> k, y >> k
            apm = self._cache.get((az, ai, aj))
            if apm is not None:
                frac = 1 << k
                ox = (x - (ai << k)) / frac * TILE_SIZE
                oy = (y - (aj << k)) / frac * TILE_SIZE
                sw = TILE_SIZE / frac
                p.drawPixmap(dst, apm, QRectF(ox, oy, sw, sw))
                return True
        return False

    def _draw_no_tiles_overlay(self, p, w, h, cx, cy, nz, ts) -> None:
        """Draw a subtle coordinate grid while tiles are loading.
        Disappears automatically once the first tile arrives."""
        # ── Coordinate grid (1° spacing) ────────────────────────────
        pen = QPen(QColor(50, 60, 70, 80), 1)
        pen.setStyle(Qt.PenStyle.DashLine)
        p.setPen(pen)
        for la in range(math.floor(self._clat - 5), math.ceil(self._clat + 5)):
            _, sy = _lonlat_to_tile(la, 0, nz)
            sy = h / 2.0 + (sy - cy) * ts
            if 0 <= sy <= h:
                p.drawLine(QPointF(0, sy), QPointF(w, sy))
        for lo in range(math.floor(self._clon - 5), math.ceil(self._clon + 5)):
            sx, _ = _lonlat_to_tile(0, lo, nz)
            sx = w / 2.0 + (sx - cx) * ts
            if 0 <= sx <= w:
                p.drawLine(QPointF(sx, 0), QPointF(sx, h))

        # ── Small "yukleniyor..." hint ─────────────────────────────
        font = QFont(UI_FONT_FAMILY, scale(10))
        p.setFont(font)
        p.setPen(QColor("#52525b"))
        rect = QRectF(0, h * 0.45, w, scale(22))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, "y\u00fckleniyor...")

    # ── Overlay primitives ─────────────────────────────────────────
    def _poly(self, coords) -> QPolygonF:
        return QPolygonF([self.geo_to_screen(c[0], c[1]) for c in coords])

    def _draw_plane(self, p, pt: QPointF, heading: float, color: QColor,
                    size: float, glow: bool = False) -> None:
        p.save()
        p.translate(pt)
        p.rotate((heading or 0.0))
        s = scale_f(size)
        nose = QPolygonF([
            QPointF(0, -s * 0.55), QPointF(s * 0.42, s * 0.45),
            QPointF(0, s * 0.22), QPointF(-s * 0.42, s * 0.45),
        ])
        if glow:
            p.setPen(QPen(QColor("#ffffff"), scale_f(3.2)))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolygon(nose)
        p.setPen(QPen(QColor(0, 0, 0, 200), scale_f(1.2)))
        p.setBrush(QBrush(color))
        p.drawPolygon(nose)
        p.restore()

    def _label(self, p, pt: QPointF, fields, border: QColor,
               dx: float = 8, dy: float = -8) -> None:
        """Cok satirli, alan-bazli renkli arkaplan cipli etiket kutusu
        (dusman ucagi ID/ALT/SPD icin). `fields` = [(text, field_color), ...]
        — her satir kendi rengiyle vurgulanir (eskiden tum satirlar duz
        beyazdi, arkaplan cipi yoktu)."""
        p.setFont(QFont(UI_FONT_FAMILY, scale(8), QFont.Weight.Bold))
        fm = QFontMetrics(p.font())
        lines = [f[0] for f in fields]
        tw = max(fm.horizontalAdvance(s) for s in lines) + scale(8)
        line_h = fm.height()
        th = line_h * len(lines) + scale(4)
        x = pt.x() + scale_f(dx)
        y = pt.y() + scale_f(dy) - th
        box = QRectF(x, y, tw, th)
        p.setPen(QPen(border, scale_f(1)))
        p.setBrush(QBrush(QColor(0, 0, 0, 225)))
        p.drawRoundedRect(box, scale(4), scale(4))
        for i, (text, col) in enumerate(fields):
            chip = QRectF(x + scale(2), y + scale(2) + i * line_h, tw - scale(4), line_h)
            fc = QColor(col); fc.setAlphaF(0.22)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(fc))
            p.drawRoundedRect(chip, scale(3), scale(3))
            p.setPen(QPen(col))
            p.drawText(chip.adjusted(scale(4), 0, 0, 0),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)

    def _draw_own(self, p) -> None:
        if not self._own:
            return
        pt = self.geo_to_screen(self._own["lat"], self._own["lon"])
        self._draw_plane(p, pt, self._own.get("yaw", 0.0), QColor("#ff3f3f"), 26)

    def _draw_enemies(self, p) -> None:
        for e in self._enemies:
            pt = self.geo_to_screen(e["lat"], e["lon"])
            sel = self._selected_enemy is not None and self._selected_enemy == e.get("id")
            col = _enemy_color(int(e.get("id", 1)), bool(e.get("inside")))
            self._draw_plane(p, pt, e.get("heading", 0.0), col, 20, glow=sel)
            fields = [
                (f"ID:{e.get('id')}", QColor("#fbbf24")),
                (f"ALT:{float(e.get('alt', 0)):.0f}m", QColor("#4ade80")),
                (f"SPD:{float(e.get('speed', 0)):.1f}", QColor("#60a5fa")),
            ]
            self._label(p, pt, fields, QColor("#3f3f46"))

    def _draw_own_trail(self, p) -> None:
        if len(self._own_trail) < 2:
            return
        poly = self._poly(self._own_trail)
        p.setPen(QPen(QColor(26, 0, 0), scale_f(6))); p.drawPolyline(poly)
        p.setPen(QPen(QColor("#ff2a2a"), scale_f(3))); p.drawPolyline(poly)

    def _draw_trails(self, p) -> None:
        for item in self._trails.values():
            pts = item.get("points") if isinstance(item, dict) else None
            if not pts or len(pts) < 2:
                continue
            poly = self._poly(pts)
            p.setPen(QPen(QColor(10, 10, 10), scale_f(5))); p.drawPolyline(poly)
            p.setPen(QPen(_enemy_color(int(item.get("id", 1)), False), scale_f(3)))
            p.drawPolyline(poly)

    def _draw_cone(self, p) -> None:
        d = self._cone
        if not d or not d.get("coords"):
            return
        poly = self._poly(d["coords"])
        col = QColor(d.get("color", "#ffffff"))
        pen = QPen(col, scale_f(float(d.get("weight", 2))))
        if d.get("dashArray"):
            pen.setStyle(Qt.PenStyle.DashLine)
        p.setPen(pen)
        fo = float(d.get("fillOpacity", 0.0))
        if fo > 0:
            fc = QColor(col); fc.setAlphaF(fo); p.setBrush(QBrush(fc))
        else:
            p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolygon(poly)

    def _draw_line(self, p, data, color: QColor, weight: float, dash: bool) -> None:
        if not data:
            return
        coords, dist = data
        if not coords or len(coords) < 2:
            return
        poly = self._poly(coords)
        pen = QPen(color, scale_f(weight))
        if dash:
            pen.setStyle(Qt.PenStyle.DashLine)
        p.setPen(pen); p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolyline(poly)
        if dist and dist > 0:
            mid = QPointF((poly.at(0).x() + poly.at(1).x()) / 2,
                          (poly.at(0).y() + poly.at(1).y()) / 2)
            p.setFont(QFont(UI_FONT_FAMILY, scale(9), QFont.Weight.Bold))
            p.setPen(QPen(QColor("#ffffff")))
            p.drawText(mid, f"{dist:.0f}m")

    def _draw_hss(self, p) -> None:
        for z in self._hss:
            pt = self.geo_to_screen(z["lat"], z["lon"])
            r = float(z.get("radius", 0)) / max(self._mpp(z["lat"]), 1e-6)
            active = bool(z.get("active"))
            col = QColor("#ff3f3f") if active else QColor("#ffd700")
            fc = QColor(col); fc.setAlphaF(0.25 if active else 0.12)
            p.setPen(QPen(col, scale_f(2))); p.setBrush(QBrush(fc))
            p.drawEllipse(pt, r, r)

    def _draw_qr(self, p) -> None:
        if not self._qr:
            return
        self._draw_tag(p, self.geo_to_screen(*self._qr), "QR",
                       QColor("#ff3f3f"), QColor("#ffffff"))

    def _draw_tag(self, p, pt: QPointF, text: str, bg: QColor, border: QColor,
                  fg: QColor = QColor("#ffffff"), radius: float = -1) -> None:
        if radius < 0:
            radius = scale(4)  # default rounded
        p.setFont(QFont(UI_FONT_FAMILY, scale(8), QFont.Weight.Black))
        fm = QFontMetrics(p.font())
        tw = fm.horizontalAdvance(text) + scale(10)
        th = fm.height() + scale(2)
        box = QRectF(pt.x() - tw / 2, pt.y() - th / 2, tw, th)
        p.setPen(QPen(border, scale_f(2))); p.setBrush(QBrush(bg))
        if radius > 0:
            p.drawRoundedRect(box, radius, radius)
        else:
            p.drawRect(box)
        p.setPen(QPen(fg))
        p.drawText(box, Qt.AlignmentFlag.AlignCenter, text)

    def _draw_waypoints(self, p) -> None:
        wps = [w for w in self._waypoints if w.get("cmd") not in (22, 177)]
        if len(wps) > 1:
            poly = QPolygonF([self.geo_to_screen(w["lat"], w["lon"]) for w in wps])
            pen = QPen(QColor("#e9c46a"), scale_f(2)); pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen); p.setBrush(Qt.BrushStyle.NoBrush); p.drawPolyline(poly)
        for w in wps:
            pt = self.geo_to_screen(w["lat"], w["lon"])
            cmd = w.get("cmd")
            if cmd in (17, 18, 19):
                radius = abs(float(w.get("param3", 0))) or 100.0
                if radius > 500:
                    radius = radius / 100.0
                rpx = radius / max(self._mpp(w["lat"]), 1e-6)
                pen = QPen(QColor("#e9c46a"), scale_f(1.4)); pen.setStyle(Qt.PenStyle.DotLine)
                fc = QColor("#e9c46a"); fc.setAlphaF(0.06)
                p.setPen(pen); p.setBrush(QBrush(fc))
                p.drawEllipse(pt, rpx, rpx)
            col = {22: "#f4a261", 17: "#e9c46a", 21: "#ef476f", 16: "#60a5fa"}.get(cmd, "#a1a1aa")
            sel = self._selected_wp == w.get("seq")  # seçili WP her zaman kırmızı
            alt = w.get("alt")
            txt = f"#{w.get('seq')} {_WP_CMD_NAMES.get(cmd, 'CMD' + str(cmd))}"
            if alt:
                txt += f" {float(alt):.0f}m"
            self._draw_tag(p, QPointF(pt.x(), pt.y() - scale(12)), txt,
                           QColor("#18181b"),
                           QColor("#ff4a4a") if sel else QColor(col),
                           QColor(col), radius=0)

    def _draw_wpe(self, p) -> None:
        """WAYPOINT modu çizimi: dashed rota + sürüklenebilir WP tutamakları +
        TAKEOFF sonrası → LOITER arası segment ortalarında '+' düğmeleri."""
        self._wpe_plus = []
        nav = [w for w in self._waypoints if w.get("cmd") not in (22, 177)]
        # LOITER WP'sini dinamik bul (cmd=17)
        loiter_seq = None
        for w in self._waypoints:
            if w.get("cmd") == 17:
                loiter_seq = int(w.get("seq", -1))
                break

        # Dashed rota
        if len(nav) > 1:
            poly = QPolygonF([self.geo_to_screen(w["lat"], w["lon"]) for w in nav])
            pen = QPen(QColor("#e9c46a"), scale_f(2)); pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen); p.setBrush(Qt.BrushStyle.NoBrush); p.drawPolyline(poly)

        # WP tutamakları + yarıçap halkaları + etiketler
        for w in nav:
            pt = self.geo_to_screen(w["lat"], w["lon"])
            cmd = w.get("cmd")
            seq = int(w.get("seq", -1))
            # Yarıçap halkası (loiter tipi → param3, diğer → param2)
            rad = float(w.get("param3", 0)) if cmd in (17, 18, 19) else float(w.get("param2", 0))
            if rad > 0:
                rpx = rad / max(self._mpp(w["lat"]), 1e-6)
                pen = QPen(QColor("#e9c46a"), scale_f(1.2)); pen.setStyle(Qt.PenStyle.DotLine)
                fc = QColor("#e9c46a"); fc.setAlphaF(0.05)
                p.setPen(pen); p.setBrush(QBrush(fc)); p.drawEllipse(pt, rpx, rpx)
            # Sürükleme tutamağı (dolu daire — sürüklenense kırmızı)
            grabbed = (self._wpe_grab_seq == seq)
            hr = scale_f(7 if grabbed else 6)
            p.setPen(QPen(QColor(0, 0, 0, 200), scale_f(1.4)))
            p.setBrush(QBrush(QColor("#ff4a4a") if grabbed else QColor("#e9c46a")))
            p.drawEllipse(pt, hr, hr)
            # Etiket
            alt = w.get("alt")
            txt = f"#{seq} {_WP_CMD_NAMES.get(cmd, 'CMD' + str(cmd))}"
            if alt:
                txt += f" {float(alt):.0f}m"
            self._draw_tag(p, QPointF(pt.x(), pt.y() - scale(14)), txt,
                           QColor("#18181b"), QColor("#e9c46a"), QColor("#e9c46a"), radius=0)

        # '+' dugmeleri — zone 1: TAKEOFF sonrasi → LOITER arasi
        #                zone 2: DO_JUMP sonrasi (QR pattern'inden sonra)
        if loiter_seq is not None:
            # DO_JUMP (QR pattern sonu) bul
            jump_seq = None
            for w in self._waypoints:
                if w.get("cmd") == 177 and int(w.get("param1", 0)) == loiter_seq:
                    jump_seq = int(w.get("seq", -1))
                    break
            for a, b in zip(nav, nav[1:]):
                seq_a = int(a.get("seq", -1))
                seq_b = int(b.get("seq", -1))
                # Zone 1: seq_a >= 2 ve seq_b <= loiter_seq
                # Zone 2: jump_seq var ve seq_a >= jump_seq
                # Gap: seq_a DO_JUMP'tan hemen once, seq_b DO_JUMP'tan hemen sonra
                ok = False
                is_gap = False
                if seq_a >= 2 and seq_b <= loiter_seq:
                    ok = True
                elif jump_seq is not None and seq_a >= jump_seq:
                    ok = True
                elif jump_seq is not None and seq_a < jump_seq and seq_b > jump_seq:
                    ok = True
                    is_gap = True
                if not ok:
                    continue
                pa = self.geo_to_screen(a["lat"], a["lon"])
                pb = self.geo_to_screen(b["lat"], b["lon"])
                mid = QPointF((pa.x() + pb.x()) / 2.0, (pa.y() + pb.y()) / 2.0)
                self._wpe_plus.append((mid, int(a.get("seq"))))
                # Gap segmenti: farkli renkte noktali cizgi
                if is_gap:
                    gap_pen = QPen(QColor("#e9c46a"), scale_f(1.5))
                    gap_pen.setStyle(Qt.PenStyle.DotLine)
                    p.setPen(gap_pen); p.setBrush(Qt.BrushStyle.NoBrush)
                    p.drawLine(pa, pb)
                r = scale_f(9)
                p.setPen(QPen(QColor("#7bd389"), scale_f(1.6)))
                p.setBrush(QBrush(QColor(9, 20, 9, 235)))
                p.drawEllipse(mid, r, r)
                p.setPen(QPen(QColor("#7bd389"), scale_f(1.8)))
                p.drawLine(QPointF(mid.x() - r * 0.5, mid.y()), QPointF(mid.x() + r * 0.5, mid.y()))
                p.drawLine(QPointF(mid.x(), mid.y() - r * 0.5), QPointF(mid.x(), mid.y() + r * 0.5))

    def _draw_fence(self, p) -> None:
        if len(self._fence) < 2:
            return
        p.save()
        try:
            poly = self._poly(self._fence)
            from PyQt6.QtGui import QPainterPath
            world = QPainterPath()
            world.addRect(QRectF(self.rect()))
            fence_path = QPainterPath()
            fence_path.addPolygon(poly)
            outside = world.subtracted(fence_path)
            fc = QColor("#ff3f3f"); fc.setAlphaF(0.08)
            p.fillPath(outside, QBrush(fc))
            p.setPen(QPen(QColor("#ff3f3f"), scale_f(2))); p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolygon(poly)
        except Exception as e:
            print(f"[map] fence draw error: {e}")
        finally:
            p.restore()

    def _draw_edit_markers(self, p) -> None:
        if self._home:
            self._draw_tag(p, self.geo_to_screen(*self._home), "HOME",
                           QColor("#1a2a1a"), QColor("#7bd389"), QColor("#7bd389"))
        if self._takeoff_marker:
            self._draw_tag(p, self.geo_to_screen(*self._takeoff_marker), "TAKEOFF",
                           QColor("#1a2a1a"), QColor("#60a5fa"), QColor("#60a5fa"))
        if self._land:
            self._draw_tag(p, self.geo_to_screen(*self._land), "LAND",
                           QColor("#1a0d0d"), QColor("#ef476f"), QColor("#ef476f"))
        if self._loiter:
            lat, lon, radius = self._loiter
            pt = self.geo_to_screen(lat, lon)
            rpx = float(radius or 100) / max(self._mpp(lat), 1e-6)
            fc = QColor("#e9c46a"); fc.setAlphaF(0.12)
            pen = QPen(QColor("#e9c46a"), scale_f(2)); pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen); p.setBrush(QBrush(fc)); p.drawEllipse(pt, rpx, rpx)
            self._draw_tag(p, pt, "LOITER", QColor("#1a150a"),
                           QColor("#e9c46a"), QColor("#e9c46a"))

    def _draw_prepared(self, p) -> None:
        if not self._prepared:
            return
        pts = []
        for w in self._prepared:
            if w.get("cmd") in (177, 0, 178) or not w.get("lat"):
                continue
            pt = self.geo_to_screen(w["lat"], w["lon"])
            pts.append(pt)
            col = {22: "#f4a261", 17: "#e9c46a", 21: "#ef476f"}.get(w.get("cmd"), "#60a5fa")
            self._draw_tag(p, QPointF(pt.x(), pt.y() - scale(10)),
                           f"#{w.get('seq')} {w.get('name', '')}",
                           QColor("#18181b"), QColor(col), QColor(col))
        if len(pts) > 1:
            pen = QPen(QColor("#e9c46a"), scale_f(2)); pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen); p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolyline(QPolygonF(pts))

    def _draw_qr_edit(self, p) -> None:
        if not self._qr_edit:
            return
        self._draw_tag(p, self.geo_to_screen(*self._qr_edit), "QR",
                       QColor("#ff3f3f"), QColor("#ffffff"))

    def _draw_qr_preview(self, p) -> None:
        if not self._qr_preview:
            return
        pts = [self.geo_to_screen(w["lat"], w["lon"]) for w in self._qr_preview]
        pen = QPen(QColor("#f5d90a"), scale_f(2)); pen.setStyle(Qt.PenStyle.DashLine)
        p.setPen(pen); p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolyline(QPolygonF(pts))
        p.setBrush(QBrush(QColor("#f5d90a")))
        p.setPen(QPen(QColor("#f5d90a"), scale_f(2)))
        for pt in pts:
            p.drawEllipse(pt, scale_f(5), scale_f(5))

    def _draw_qr_mission_overlay(self, p) -> None:
        """QR_MISSION_PLAN overlay — GÖNDER sonrası YKI'dan gelen gerçek QR WP'leri.
        Normal WP'lerden farklı turuncu renkte, etiketler ALTTA."""
        if not self._qr_mission_overlay:
            return
        col = QColor("#f4a261")  # turuncu
        pts = []
        for w in self._qr_mission_overlay:
            lat = w.get("lat"); lon = w.get("lon")
            if not lat or not lon:
                continue
            pt = self.geo_to_screen(lat, lon)
            pts.append((pt, w))
        if not pts:
            return
        # 1) Kesik çizgi (altta)
        if len(pts) > 1:
            poly = QPolygonF([pt for pt, _ in pts])
            pen = QPen(col, scale_f(2)); pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen); p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolyline(poly)
        # 2) Noktalar (ortada)
        p.setBrush(QBrush(col))
        p.setPen(QPen(QColor("#1a1008"), scale_f(1.5)))
        for pt, _ in pts:
            p.drawEllipse(pt, scale_f(5), scale_f(5))
        # 3) Etiketler (en üstte — Z-order)
        for pt, w in pts:
            alt = w.get("alt", 0)
            seq = w.get("seq", "?")
            txt = f"#{seq} {float(alt):.0f}m"
            self._draw_tag(p, QPointF(pt.x(), pt.y() + scale(14)), txt,
                           QColor("#18181b"), col, col, radius=0)

    def _draw_fly_to(self, p) -> None:
        """Aktif fly-to hedefi: uçaktan hedefe %50 saydam sarı dinamik çizgi
        ve hedef noktasında küçük sarı daire. Hedefe ulaşınca çağıran taraf
        clearFlyToTarget() ile temizler."""
        if not self._fly_to:
            return
        tgt = self.geo_to_screen(self._fly_to[0], self._fly_to[1])
        # ── Dinamik çizgi (own → hedef), %50 saydam sarı ──
        if self._own:
            own_pt = self.geo_to_screen(self._own["lat"], self._own["lon"])
            line_col = QColor("#f5d90a"); line_col.setAlphaF(0.5)
            p.setPen(QPen(line_col, scale_f(2.5)))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawLine(own_pt, tgt)
        # ── Hedef dairesi ──
        fill = QColor("#f5d90a"); fill.setAlphaF(0.35)
        p.setPen(QPen(QColor("#f5d90a"), scale_f(2)))
        p.setBrush(QBrush(fill))
        p.drawEllipse(tgt, scale_f(6), scale_f(6))

    def _draw_coords(self, p) -> None:
        if not self._mouse_geo:
            return
        txt = f"{self._mouse_geo[0]:.5f} , {self._mouse_geo[1]:.5f}   z{self._zoom}"
        p.setFont(QFont(UI_FONT_FAMILY, scale(9), QFont.Weight.Bold))
        fm = QFontMetrics(p.font())
        tw = fm.horizontalAdvance(txt) + scale(12)
        # Alt kenardan MODE_BAR_CLEARANCE kadar yukarıda konumlandır — Qt
        # tarafındaki mode_overlay çubuğu (44px, map_plus_window.py) bu
        # widget'ın ÜSTÜNE bindirilir — eski 6px pay tamamen onun altında
        # kalıp koordinat kutusunu görünmez kılıyordu.
        box = QRectF((self.width() - tw) / 2,
                     self.height() - fm.height() - MODE_BAR_CLEARANCE,
                     tw, fm.height() + scale(4))
        p.setPen(QPen(QColor("#3f3f46"), scale_f(1))); p.setBrush(QBrush(QColor(0, 0, 0, 215)))
        p.drawRect(box)
        p.setPen(QPen(QColor("#e9c46a")))
        p.drawText(box, Qt.AlignmentFlag.AlignCenter, txt)

    def _draw_zoom_buttons(self, p) -> None:
        """Native zoom +/- buttons — bottom-left, above PAN."""
        btn_sz = scale(26)
        gap = scale(4)
        x = scale(12); y = self.height() - MODE_BAR_CLEARANCE - btn_sz * 2 - gap
        c_bg = QColor("#18181b")
        c_border = QColor("#52525b")
        c_text = QColor("#d4d4d8")
        font = QFont(UI_FONT_FAMILY, scale(14), QFont.Weight.Bold)

        # ── + ──
        self._zoom_plus_rect = QRectF(x, y, btn_sz, btn_sz)
        p.setPen(QPen(c_border, scale_f(1.5)))
        p.setBrush(QBrush(c_bg))
        p.drawRect(self._zoom_plus_rect)
        p.setFont(font); p.setPen(c_text)
        p.drawText(self._zoom_plus_rect, Qt.AlignmentFlag.AlignCenter, "+")

        # ── − ──
        self._zoom_minus_rect = QRectF(x, y + btn_sz + gap, btn_sz, btn_sz)
        p.setPen(QPen(c_border, scale_f(1.5)))
        p.setBrush(QBrush(c_bg))
        p.drawRect(self._zoom_minus_rect)
        p.setFont(font); p.setPen(c_text)
        p.drawText(self._zoom_minus_rect, Qt.AlignmentFlag.AlignCenter, "−")

    # ═══════════════════════════════════════════════════════════════
    #  Mouse / keyboard interaction
    # ═══════════════════════════════════════════════════════════════
    def mousePressEvent(self, ev):
        if ev.button() != Qt.MouseButton.LeftButton:
            return
        # ── Zoom buttons ─────────────────────────────────────────
        pos = ev.position()
        if self._zoom_plus_rect.contains(pos):
            self._zoom = min(MAX_ZOOM, self._zoom + 1)
            self.update(); return
        if self._zoom_minus_rect.contains(pos):
            self._zoom = max(MIN_ZOOM, self._zoom - 1)
            self.update(); return
        # ── Waypoint-edit modu: '+' ekle / WP sürükle / boş alan pan ─────
        if self._wpe_mode:
            # 1) Segment ortasındaki '+' düğmesi mi?
            for mid, after_seq in self._wpe_plus:
                if (pos - mid).manhattanLength() < scale_f(20):
                    lat, lon = self.screen_to_geo(pos.x(), pos.y())
                    self.wpInsertRequested.emit(int(after_seq), lat, lon)
                    return
            # 2) Bir WP tutamagi mi? (zone 1 veya zone 2 NAV_WAYPOINT)
            loiter_seq = None
            jump_seq = None
            for w in self._waypoints:
                if w.get("cmd") == 17:
                    loiter_seq = int(w.get("seq", -1))
                elif w.get("cmd") == 177 and loiter_seq is not None and int(w.get("param1", 0)) == loiter_seq:
                    jump_seq = int(w.get("seq", -1))
            for w in self._waypoints:
                seq = int(w.get("seq", -1))
                cmd = w.get("cmd")
                if loiter_seq is None or seq <= 1 or cmd not in (16, 21):
                    continue
                # Zone 1: WP1(seq=2) sonrasi → LOITER oncesi
                # Zone 2: DO_JUMP sonrasi
                ok = (seq >= 2 and seq < loiter_seq)
                if not ok and jump_seq is not None:
                    ok = (seq > jump_seq)
                if not ok:
                    continue
                pt = self.geo_to_screen(w["lat"], w["lon"])
                if (pos - pt).manhattanLength() < scale_f(18):
                    self._wpe_grab_seq = seq
                    self.wpSelected.emit(seq)
                    self.update()
                    return
            # 3) Boş alan → haritayı kaydır
            self._press_pos = pos
            self._drag_moved = False
            self._dragging = True
            return
        self._press_pos = ev.position()
        self._drag_moved = False
        # Grab the draggable QR-edit marker if clicked on it.
        if self._qr_edit is not None:
            qpt = self.geo_to_screen(*self._qr_edit)
            if (ev.position() - qpt).manhattanLength() < 22:
                self._qr_grab = True
                return
        self._dragging = True

    def mouseMoveEvent(self, ev):
        self._mouse_geo = self.screen_to_geo(ev.position().x(), ev.position().y())
        # ── Waypoint-edit modu: kavranan WP'yi imlece taşı ───────────────
        if self._wpe_mode and self._wpe_grab_seq is not None:
            lat, lon = self._mouse_geo
            for w in self._waypoints:
                if int(w.get("seq", -1)) == self._wpe_grab_seq:
                    w["lat"] = float(lat); w["lon"] = float(lon)
                    break
            self.wpMoved.emit(int(self._wpe_grab_seq), float(lat), float(lon))
            self.update()
            return
        if self._qr_grab:
            self._qr_edit = self.screen_to_geo(ev.position().x(), ev.position().y())
            self.update()
            return
        if self._dragging and self._press_pos is not None:
            delta = ev.position() - self._press_pos
            if delta.manhattanLength() > 3:
                self._drag_moved = True
            nz = self._native_z()
            ts = TILE_SIZE * self._scale()
            cx, cy = _lonlat_to_tile(self._clat, self._clon, nz)
            cx -= delta.x() / ts
            cy -= delta.y() / ts
            self._clat, self._clon = _tile_to_lonlat(cx, cy, nz)
            self._press_pos = ev.position()
            self.update()
        else:
            self.update()  # refresh coord readout

    def mouseReleaseEvent(self, ev):
        if ev.button() != Qt.MouseButton.LeftButton:
            return
        # ── Waypoint-edit modu: sürüklemeyi bitir (tıklama hit-test'i yok) ──
        if self._wpe_mode:
            if self._wpe_grab_seq is not None:
                seq = self._wpe_grab_seq
                self._wpe_grab_seq = None
                for w in self._waypoints:
                    if int(w.get("seq", -1)) == seq:
                        self.wpMoved.emit(seq, float(w["lat"]), float(w["lon"]))
                        break
                self.update()
            self._dragging = False
            self._press_pos = None
            return
        if self._qr_grab:
            self._qr_grab = False
            if self._qr_edit:
                self.qrSet.emit(self._qr_edit[0], self._qr_edit[1])
            return
        was_drag = self._dragging and self._drag_moved
        self._dragging = False
        if not was_drag and self._press_pos is not None:
            self._handle_click(ev.position())
        self._press_pos = None

    def _handle_click(self, pos: QPointF) -> None:
        # Home select mode: context menu "Set Home" — haritaya tıkla
        if self._home_select_mode:
            self._home_select_mode = False
            lat, lon = self.screen_to_geo(pos.x(), pos.y())
            self.mapClicked.emit(lat, lon)
            return
        # Mission-edit placement: any click sets the point.
        if self._mission_edit_sub:
            lat, lon = self.screen_to_geo(pos.x(), pos.y())
            self.mapClicked.emit(lat, lon)
            return
        # Enemy hit-test.
        best_id, best_d = None, 1e9
        for e in self._enemies:
            d = (self.geo_to_screen(e["lat"], e["lon"]) - pos).manhattanLength()
            if d < 20 and d < best_d:
                best_d, best_id = d, int(e.get("id"))
        if best_id is not None:
            self.enemyClicked.emit(best_id)
            return
        # Waypoint hit-test (edit mode).
        if self._wp_edit:
            for w in self._waypoints:
                if w.get("cmd") in (22, 177):
                    continue
                pt = self.geo_to_screen(w["lat"], w["lon"])
                if abs(pt.x() - pos.x()) < 65 and -28 < (pos.y() - pt.y()) < 4:
                    self.wpSelected.emit(int(w.get("seq")))
                    return

    def wheelEvent(self, ev):
        step = 1 if ev.angleDelta().y() > 0 else -1
        new_zoom = max(MIN_ZOOM, min(MAX_ZOOM, self._zoom + step))
        if new_zoom == self._zoom:
            return
        # Keep the geo point under the cursor fixed.
        cursor = ev.position()
        lat0, lon0 = self.screen_to_geo(cursor.x(), cursor.y())
        self._zoom = new_zoom
        # after zoom, shift center so (lat0,lon0) stays under the cursor
        pt = self.geo_to_screen(lat0, lon0)
        nz = self._native_z()
        ts = TILE_SIZE * self._scale()
        cx, cy = _lonlat_to_tile(self._clat, self._clon, nz)
        cx += (pt.x() - cursor.x()) / ts
        cy += (pt.y() - cursor.y()) / ts
        self._clat, self._clon = _tile_to_lonlat(cx, cy, nz)
        self.update()

    def leaveEvent(self, _):
        self._mouse_geo = None
        self.update()

    def contextMenuEvent(self, ev):
        """Sağ tık → 'Buraya Uç': irtifa seç, GUIDED ile o noktaya git.

        İrtifa seçimi burada yapılır; asıl MOD 4 + timeout + GUIDED goto
        akışı ``flyToRequested`` sinyalini dinleyen MapPlusWindow tarafında
        yürütülür (bkz. map_plus_window._on_fly_to_requested)."""
        self.autopanOffRequested.emit()  # sağ tık → autopan deaktif
        lat, lon = self.screen_to_geo(ev.pos().x(), ev.pos().y())
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu{background:#18181b;color:#e4e4e7;border:1px solid #3f3f46;}"
            "QMenu::item{padding:4px 22px;}"
            "QMenu::item:selected{background:#27272a;color:#fff;}"
            "QMenu::separator{height:1px;background:#3f3f46;margin:4px 6px;}"
        )
        fly = menu.addMenu("fly-to")
        for a in self._FLY_TO_ALTS:
            act = fly.addAction(f"{a} m")
            act.setData(float(a))
        fly.addSeparator()
        custom = fly.addAction("Diğer…")
        custom.setData(-1.0)
        menu.addSeparator()
        set_home = menu.addAction("Set Home")
        chosen = menu.exec(ev.globalPos())
        if chosen is None:
            return
        if chosen is set_home:
            self.homeSetRequested.emit(float(lat), float(lon))
            return
        data = chosen.data()
        if data is None:
            return
        alt = float(data)
        if alt < 0:  # "Diğer…" → serbest irtifa girişi
            val, ok = QInputDialog.getDouble(
                self, "Hedef İrtifa", "İrtifa (m):", 100.0, 0.0, 5000.0, 0)
            if not ok:
                return
            alt = float(val)
        self.flyToRequested.emit(float(lat), float(lon), alt)

    # ═══════════════════════════════════════════════════════════════
    #  Public API — mirrors the old window.mpMap.* surface
    # ═══════════════════════════════════════════════════════════════
    def panTo(self, latlon) -> None:
        if self._dragging or self._qr_grab or not latlon:
            return
        self._clat, self._clon = float(latlon[0]), float(latlon[1])
        self.update()

    def updateOwn(self, o: dict) -> None:
        self._own = {"lat": float(o["lat"]), "lon": float(o["lon"]),
                     "yaw": float(o.get("yaw", 0.0))}
        self.update()

    def selectEnemy(self, eid) -> None:
        self._selected_enemy = None if (eid is None or eid < 0) else int(eid)
        self.update()

    def updateEnemies(self, enemies: list) -> None:
        self._enemies = enemies or []
        self.update()

    def setTrails(self, trails: dict) -> None:
        self._trails = trails or {}
        self.update()

    def setOwnTrail(self, pts: list) -> None:
        self._own_trail = pts or []
        self.update()

    def setCone(self, d) -> None:
        self._cone = d if d and d.get("coords") else None
        self.update()

    def setNearestLine(self, coords, dist=0.0) -> None:
        self._nearest = (coords, float(dist)) if coords else None
        self.update()

    def setFollowLine(self, coords, dist=0.0) -> None:
        self._follow = (coords, float(dist)) if coords else None
        self.update()

    def setHss(self, items: list) -> None:
        self._hss = items or []
        self.update()

    def setQr(self, q) -> None:
        if q and q.get("lat"):
            self._qr = (float(q["lat"]), float(q["lon"]))
        else:
            self._qr = None
        self.update()

    def setWaypoints(self, wps: list) -> None:
        self._waypoints = wps or []
        self.update()

    def startEditMode(self) -> None:
        self._wp_edit = True; self.update()

    def stopEditMode(self) -> None:
        self._wp_edit = False; self._selected_wp = -1; self.update()

    # ── Waypoint-edit modu (WAYPOINT popup) ─────────────────────────────
    def startWaypointEdit(self, after_seq: int = 11, standby_seq: int = 5) -> None:
        """WAYPOINT modu: WP'ler sürüklenebilir, editable segmentlere '+' konur.
        Editable: seq > after_seq VE 2 < seq < standby_seq."""
        self._wpe_after_seq = int(after_seq)
        self._wpe_standby_seq = int(standby_seq) if standby_seq > 2 else 5
        self._wpe_grab_seq = None
        self._wpe_mode = True
        self.update()

    def setWaypointEditStandby(self, standby_seq: int) -> None:
        """Standby WP değişti → '+' aralıklarını güncelle (repaint yeterli)."""
        if standby_seq > 2:
            self._wpe_standby_seq = int(standby_seq)
            self.update()

    def stopWaypointEdit(self) -> None:
        self._wpe_mode = False
        self._wpe_grab_seq = None
        self._wpe_plus = []
        self.update()

    def setSelectedWp(self, seq: int) -> None:
        self._selected_wp = int(seq); self.update()

    def drawFence(self, corners: list) -> None:
        self._fence = corners or []; self.update()

    def clearFence(self) -> None:
        self._fence = []; self.update()

    # ── Mission edit ────────────────────────────────────────────────
    def startMissionEdit(self) -> None:
        self._mission_edit_sub = ""

    def stopMissionEdit(self) -> None:
        self._mission_edit_sub = ""
        self.clearEditMarkers()
        self.clearPreparedMission()
        self.setEditVisibility(False)

    def setEditVisibility(self, on: bool) -> None:
        self._edit_visibility = bool(on); self.update()

    def setMissionEditSub(self, sub: str) -> None:
        self._mission_edit_sub = sub or ""

    def setHomeSelectMode(self, on: bool) -> None:
        self._home_select_mode = bool(on); self.update()

    def updateHomeMarker(self, lat, lon) -> None:
        self._home = (float(lat), float(lon)); self.update()

    def clearHomeMarker(self) -> None:
        self._home = None; self.update()

    def updateTakeoffMarker(self, lat, lon) -> None:
        self._takeoff_marker = (float(lat), float(lon)); self.update()

    def updateLandMarker(self, lat, lon) -> None:
        self._land = (float(lat), float(lon)); self.update()

    def updateLoiterMarker(self, lat, lon, radius=100.0) -> None:
        self._loiter = (float(lat), float(lon), float(radius)); self.update()

    def clearEditMarkers(self) -> None:
        self._home = self._takeoff_marker = self._land = self._loiter = None; self.update()

    def hideEditMarkers(self) -> None:
        self._home = self._takeoff_marker = self._land = self._loiter = None; self.update()

    def setPreparedMission(self, items: list) -> None:
        self._prepared = items or []; self.update()

    def clearPreparedMission(self) -> None:
        self._prepared = []; self.update()

    # ── QR edit ─────────────────────────────────────────────────────
    def updateQrEditMarker(self, lat, lon) -> None:
        self._qr_edit = (float(lat), float(lon)); self.update()

    def clearQrEditMarker(self) -> None:
        self._qr_edit = None; self.update()

    def showQrPreview(self, pts: list) -> None:
        self._qr_preview = pts or []; self.update()

    def clearQrPreview(self) -> None:
        self._qr_preview = []; self.update()

    def setQrMissionOverlay(self, pts: list) -> None:
        self._qr_mission_overlay = pts or []; self.update()

    def clearQrMissionOverlay(self) -> None:
        self._qr_mission_overlay = []; self.update()

    # ── Fly-to hedefi ───────────────────────────────────────────────
    def setFlyToTarget(self, lat, lon) -> None:
        self._fly_to = (float(lat), float(lon)); self.update()

    def clearFlyToTarget(self) -> None:
        self._fly_to = None; self.update()
