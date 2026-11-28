"""
gorev_hss.py — hava savunma sistemi kaçınma (MOD 3).   SAHİBİ: HSS'ci

  • HSSParams          : kaçınma katsayıları (panelden canlı ayarlanır)
  • hss_avoidance_step : MOD 3 reaktif kaçınma adımı — uçak/SITL ister

Potansiyel alan: GOAL_ATTRACTION + HSS_REPULSION + FENCE_REPULSION
toplam itme > HSS_REPULSION_THRESHOLD → GUIDED + kaçış waypoint, yoksa AUTO.

MOD 2 sabit rota izler; MOD 3 her 100 ms'de yeniden hesaplar.

KULLANIM (SITL ister — hesap ve komut aynı fonksiyonda):
    import anafarta, gorev_hss, gorev_haberlesme, pixhawk
    gorev_hss.hss_params.set("HSS_REPULSION", 30.0)
    gorev_haberlesme.hssler = [{"id":2,"hssEnlem":40.2331,
                                "hssBoylam":29.0074,"hssYaricap":75}]
    gorev_hss.hss_avoidance_step(pixhawk.connect_vehicle())

NOT: hss_avoidance_step içindeki gereksiz "global avci_state" kaldırıldı —
     nesne yeniden atanmıyor, sadece öznitelikleri değişiyor.
"""

import math
import threading
import time

import gorev_haberlesme
import pixhawk

# Saf fonksiyonlar — yeniden atanmadıkları için doğrudan import güvenli.
from yardimci_araclar import (
    haversine_metre, _closest_point_on_segment, _get_bearing_hss,
    _project_gps_hss, _point_in_polygon, clamp,
)


# ── HSS KAÇINMA PARAMETRELERİ   (kaynak satır 282–383) ────────────────────────
class HSSParams:
    """
    HSS kaçınma parametreleri.
    flight_control_v18.py'nin TCP SET komutu ile runtime'da değiştirilebilir.
    """
    def __init__(self):
        self._lock = threading.RLock()
        # ── HSS Potansiyel Alan ───────────────────────────────────────────────
        self._HSS_REPULSION           = 24.0   # HSS itme kuvveti
        self._HSS_RADIUS_MULTIPLIER   = 1.4    # Yarıçap çarpanı
        self._HSS_SAFETY_MARGIN       = 25.0   # Güvenlik marjı (m)
        self._HSS_REPULSION_THRESHOLD = 0.8    # Kaçınma eşiği
        self._HSS_ESCAPE_DISTANCE     = 120.0  # GUIDED waypoint mesafesi (m)
        self._HSS_DISABLE_ALTITUDE    = 50.0   # Minimum irtifa — altında HSS çalışmaz (m)
        self._GOAL_ATTRACTION         = 18.0   # İleri yön çekimi
        # ── Algılama Mesafesi ─────────────────────────────────────────────────
        self._MIN_DETECTION_RANGE     = 80.0   # Minimum algılama (m)
        self._MAX_DETECTION_RANGE     = 250.0  # Maksimum algılama (m) — eski HSS_DETECTION_RANGE
        # ── Fence (Saha Sınırı) Kaçınması ─────────────────────────────────────
        self._FENCE_REPULSION         = 60.0   # Fence itme kuvveti (m)
        self._FENCE_DETECTION_MULTIPLIER = 1.5 # Fence algılama çarpanı
        self._FENCE_CRITICAL_DISTANCE = 60.0   # Kritik fence mesafesi (m) — 2× kuvvet
        # ── GUIDED Karar ─────────────────────────────────────────────────────
        self._GUIDED_MIN_DURATION     = 1.5    # GUIDED'dan AUTO'ya dönüş için min süre (s)

        self._metadata = {
            "HSS_REPULSION":             {"min": 1,   "max": 50,  "step": 0.5},
            "HSS_RADIUS_MULTIPLIER":     {"min": 1.0, "max": 3.0, "step": 0.1},
            "HSS_SAFETY_MARGIN":         {"min": 0,   "max": 100, "step": 5},
            "HSS_REPULSION_THRESHOLD":   {"min": 0.1, "max": 5.0, "step": 0.1},
            "HSS_ESCAPE_DISTANCE":       {"min": 50,  "max": 300, "step": 5},
            "HSS_DISABLE_ALTITUDE":      {"min": 20,  "max": 100, "step": 5},
            "GOAL_ATTRACTION":           {"min": 1,   "max": 50,  "step": 0.5},
            "MIN_DETECTION_RANGE":       {"min": 20,  "max": 200, "step": 5},
            "MAX_DETECTION_RANGE":       {"min": 100, "max": 500, "step": 10},
            "FENCE_REPULSION":           {"min": 1,   "max": 80,  "step": 0.5},
            "FENCE_DETECTION_MULTIPLIER":{"min": 1.0, "max": 3.0, "step": 0.1},
            "FENCE_CRITICAL_DISTANCE":   {"min": 10,  "max": 100, "step": 5},
            "GUIDED_MIN_DURATION":       {"min": 0.5, "max": 5.0, "step": 0.1},
        }

    def __getattr__(self, name):
        if name.startswith('_'):
            return object.__getattribute__(self, name)
        priv = f"_{name}"
        if hasattr(self, priv):
            with self._lock:
                return getattr(self, priv)
        raise AttributeError(name)

    def get(self, name):
        with self._lock:
            return getattr(self, f"_{name}", None)

    def set(self, name, value):
        priv = f"_{name}"
        with self._lock:
            if hasattr(self, priv):
                old = getattr(self, priv)
                setattr(self, priv, float(value) if isinstance(old, float) else int(value))
                return True
        return False

    def get_all(self):
        with self._lock:
            return {n[1:]: getattr(self, n)
                    for n in dir(self)
                    if n.startswith('_') and not n.startswith('__')
                    and n not in ('_lock', '_metadata')
                    and not callable(getattr(self, n))}

    def get_tunable(self):
        with self._lock:
            return {n: {"value": getattr(self, f"_{n}"), **self._metadata[n]}
                    for n in self._metadata}

    def apply_preset(self, name):
        presets = {
            "aggressive": {
                "HSS_REPULSION": 12.0, "FENCE_REPULSION": 30.0,
                "HSS_REPULSION_THRESHOLD": 0.5, "GUIDED_MIN_DURATION": 1.0,
                "HSS_ESCAPE_DISTANCE": 80.0,  "GOAL_ATTRACTION": 25.0,
            },
            "balanced": {
                "HSS_REPULSION": 24.0, "FENCE_REPULSION": 60.0,
                "HSS_REPULSION_THRESHOLD": 0.8, "GUIDED_MIN_DURATION": 1.5,
                "HSS_ESCAPE_DISTANCE": 120.0, "GOAL_ATTRACTION": 18.0,
            },
            "safe": {
                "HSS_REPULSION": 35.0, "FENCE_REPULSION": 80.0,
                "HSS_REPULSION_THRESHOLD": 1.2, "GUIDED_MIN_DURATION": 2.0,
                "HSS_ESCAPE_DISTANCE": 160.0, "GOAL_ATTRACTION": 12.0,
            },
        }
        if name in presets:
            for k, v in presets[name].items():
                self.set(k, v)
            print(f"🎯 HSS PRESET: {name}")
            return True
        return False

hss_params = HSSParams()

# ── KAÇINMA DURUMU VE ADIMI   (kaynak satır 1574–1749) ────────────────────────
# HSS kaçınma durumu (thread-safe)
_hss_avoid_state = {
    "active":            False,
    "guided_start_time": 0.0,
    "last_log_time":     0.0,
}
_hss_avoid_lock = threading.Lock()

# ── HSS OTURUM HOLD-İRTİFASI ─────────────────────────────────────────────────
# MOD 3'e girildiği anki irtifa dondurulur; kaçış WP'leri canlı own_alt yerine
# bunu kullanır. Harici GCS (MissionPlanner) irtifayı değiştirirse — gerçek
# irtifa hold değerinden _HSS_ALT_ADOPT_M'den fazla ve _HSS_ALT_ADOPT_S'den uzun
# süre saparsa — YKI yeni irtifayı benimser (MP'den nasıl girilirse girilsin;
# rüzgâr/gust anlık sapmaları süre filtresiyle elenir).
_HSS_ALT_ADOPT_M = 4.0     # m — bu kadar sapma "harici komut" adayı sayılır
_HSS_ALT_ADOPT_S = 1.5     # s — sapmanın bu kadar sürmesi gerekir
_HSS_ENTRY_AIRSPEED = 15.0  # m/s — HSS girişinde bir kez set edilen airspeed
_hss_hold_alt = None
_hss_alt_off_since = 0.0


def hss_avoidance_step(vehicle, entry: bool = False) -> None:
    """
    ═══════════════════════════════════════════════════════════════════════
    MOD 3 — HSS + FENCE KAÇINMA  (hss_brain v16.3 algoritması entegre)
    ═══════════════════════════════════════════════════════════════════════

    ► MOD 2 (QR) : Önceden hesaplanmış SABIT waypoint rotası izler.
    ► MOD 3 (Bu) : REAKTİF yol — Her 100ms'de potansiyel alan hesabı
                   yapılır, HSS ve fence'e göre kaçış yönü belirlenir.

    Kuvvetler:
      +GOAL_ATTRACTION     → mevcut yönde devam kuvveti
      +HSS_REPULSION       → HSS bölgesinden uzaklaştırma (uzaklığa bağlı)
      +FENCE_REPULSION     → saha sınırından uzaklaştırma
      Toplam vektör = final_hdg (kaçış yönü)

    Karar:
      total_rep > HSS_REPULSION_THRESHOLD → GUIDED + yeni waypoint
      total_rep düşer + GUIDED_MIN_DURATION geçer → AUTO
    """

    gps_msg = pixhawk.global_position_int_msg
    if not gps_msg:
        return

    own_lat, own_lon, own_alt, own_hdg = pixhawk.get_scaled_gps(gps_msg)

    global _hss_hold_alt, _hss_alt_off_since

    # ── İrtifa ve enable koruması ────────────────────────────────────────────
    if own_alt < hss_params.HSS_DISABLE_ALTITUDE:
        pixhawk.avci.hss_disabled_reason = f"İrtifa ({own_alt:.0f}m < {hss_params.HSS_DISABLE_ALTITUDE:.0f}m)"
        with _hss_avoid_lock:
            _hss_avoid_state["active"] = False
        _hss_hold_alt = None   # pasifleşti → sonraki gerçek girişte yeniden dondurulsun
        _hss_log(f"⏸️  HSS pasif — irtifa ({own_alt:.0f}m) | HSS listesi: {len(gorev_haberlesme.hssler)} adet")
        return
    if not pixhawk.avci.hss_enabled:
        _hss_log("⏸️  HSS pasif — Manuel devre dışı")
        return
    pixhawk.avci.hss_disabled_reason = ""

    # ── HSS GİRİŞİ: irtifayı dondur + bir kez airspeed komutu bas ───────────
    # _send_change_speed'i HER girişte çağırıyoruz: GCS_SPEED_MODE=1 ise fonksiyon
    # içinde hedef zaten GCS_SPEED_VALUE'ye çevrilir (giriş 15 m/s'yi ezer), kapalı
    # ise _HSS_ENTRY_AIRSPEED (15) gider. Böylece mod geçişi sonrası hız hedefi
    # otopilota mutlaka bir kez yazılır (SPD'yi elle OFF/ON yapma ihtiyacı kalmaz).
    if entry or _hss_hold_alt is None:
        _hss_hold_alt = own_alt
        _hss_alt_off_since = 0.0
        _gcs_on = int(gorev_haberlesme.udp_sanal_servolar.get("GCS_SPEED_MODE", 0) or 0) == 1
        pixhawk._send_change_speed(vehicle, _HSS_ENTRY_AIRSPEED, speed_type=0)
        print(f"[MOD3] HSS girişi → irtifa donduruldu {_hss_hold_alt:.0f} m, "
              f"airspeed komutu gönderildi "
              f"({'GCS_SPEED_VALUE' if _gcs_on else f'{_HSS_ENTRY_AIRSPEED:.0f} m/s'})")

    # ── Harici (MissionPlanner) irtifa değişikliğini benimse ────────────────
    # Gerçek irtifa hold değerinden kalıcı olarak saparsa: MP birisi irtifa
    # komutu vermiş → yeni değeri hold olarak al. Kaçış aktifken YKI zaten
    # _hss_hold_alt komut ediyor, o yüzden kalıcı sapma ≈ harici müdahale.
    if abs(own_alt - _hss_hold_alt) > _HSS_ALT_ADOPT_M:
        if _hss_alt_off_since == 0.0:
            _hss_alt_off_since = time.time()
        elif time.time() - _hss_alt_off_since > _HSS_ALT_ADOPT_S:
            print(f"[MOD3] Harici irtifa değişikliği algılandı: hold "
                  f"{_hss_hold_alt:.0f} → {own_alt:.0f} m (MP)")
            _hss_hold_alt = own_alt
            _hss_alt_off_since = 0.0
    else:
        _hss_alt_off_since = 0.0

    # ── Dinamik algılama mesafesi (irtifaya bağlı) ───────────────────────────
    detect_range       = min(hss_params.MAX_DETECTION_RANGE,
                             max(hss_params.MIN_DETECTION_RANGE, own_alt * 3.5))
    fence_detect_range = detect_range * hss_params.FENCE_DETECTION_MULTIPLIER

    # ── Potansiyel Alan Vektörü ──────────────────────────────────────────────
    heading_rad      = math.radians(own_hdg)
    vec_x            = math.sin(heading_rad) * hss_params.GOAL_ATTRACTION
    vec_y            = math.cos(heading_rad) * hss_params.GOAL_ATTRACTION
    total_rep        = 0.0
    closest_hss_dist = 9999.0

    with gorev_haberlesme.thread_lock:
        current_hssler = list(gorev_haberlesme.hssler)
        current_fences = list(gorev_haberlesme.udp_sanal_servolar.get("FENCE_LIST", []) or [])

    # ── HSS listesi debug ────────────────────────────────────────────────────
    _hss_log(f"🔍 MOD3 | Alt:{own_alt:.0f}m | HSS:{len(current_hssler)} | Fence:{len(current_fences)} | Detect:{detect_range:.0f}m")

    # HSS kuvvetleri
    for hss in current_hssler:
        hss_lat    = hss.get("hssEnlem", 0)
        hss_lon    = hss.get("hssBoylam", 0)
        hss_radius = hss.get("hssYaricap", 0)
        if hss_lat == 0:
            continue
        dist_to_hss  = haversine_metre(own_lat, own_lon, hss_lat, hss_lon)
        safe_radius  = hss_radius * hss_params.HSS_RADIUS_MULTIPLIER + hss_params.HSS_SAFETY_MARGIN
        dist_to_edge = max(0.0, dist_to_hss - safe_radius)
        closest_hss_dist = min(closest_hss_dist, dist_to_edge)
        if dist_to_hss < safe_radius:
            strength = hss_params.HSS_REPULSION * 3.0
        elif dist_to_edge < detect_range:
            strength = ((detect_range - dist_to_edge) / detect_range) * hss_params.HSS_REPULSION
        else:
            continue
        away_rad  = math.radians(_get_bearing_hss(hss_lat, hss_lon, own_lat, own_lon))
        vec_x    += math.sin(away_rad) * strength
        vec_y    += math.cos(away_rad) * strength
        total_rep += strength

    # Fence (saha sınırı) kuvvetleri
    for fence in current_fences:
        if fence.get("kind") != "polygon":
            continue
        try:
            coords = fence["geojson"]["geometry"]["coordinates"][0]
            for i in range(len(coords) - 1):
                p1, p2 = coords[i], coords[i + 1]  # GeoJSON: [lon, lat]
                clat, clon = _closest_point_on_segment(
                    own_lat, own_lon, p1[1], p1[0], p2[1], p2[0])
                dist = haversine_metre(own_lat, own_lon, clat, clon)
                if dist < fence_detect_range:
                    ratio    = (fence_detect_range - dist) / fence_detect_range
                    strength = (ratio ** 2) * hss_params.FENCE_REPULSION
                    if dist < hss_params.FENCE_CRITICAL_DISTANCE:
                        strength *= 2.0
                    away_rad  = math.radians(_get_bearing_hss(clat, clon, own_lat, own_lon))
                    vec_x    += math.sin(away_rad) * strength
                    vec_y    += math.cos(away_rad) * strength
                    total_rep += strength
        except Exception as fe:
            print(f"[FENCE ERR] {fe}")

    # ── Kaçış yönü ───────────────────────────────────────────────────────────
    final_hdg = (math.degrees(math.atan2(vec_x, vec_y)) + 360) % 360

    cur_mode = pixhawk.get_mode_name(pixhawk.heartbeat_msg.custom_mode, vehicle) if pixhawk.heartbeat_msg else "UNKNOWN"

    now = time.time()

    # ── Kaçınma kararı ───────────────────────────────────────────────────────
    if len(current_hssler) == 0:
        # HSS listesi boş — LOITER'da bekle, AUTO/RTL'e düşme
        if cur_mode not in ("LOITER", "GUIDED"):
            print(f"\n⚠️  [MOD3] HSS listesi boş, {cur_mode} → LOITER")
            pixhawk.set_mode(vehicle, "LOITER", wait=False)
        else:
            _hss_log(f"✈️  [MOD3] HSS yok | {cur_mode} | Alt:{own_alt:.0f}m")
        return

    if total_rep > hss_params.HSS_REPULSION_THRESHOLD:
        # ── HSS TEHLİKESİ VAR → GUIDED + kaçış waypoint ─────────────────────
        if cur_mode != "GUIDED":
            print(f"\n🚨 [MOD3] KAÇINMA! Rep={total_rep:.2f} | HSS={closest_hss_dist:.0f}m | Hdg→{final_hdg:.0f}°")
            pixhawk.set_mode(vehicle, "GUIDED", wait=False)
            with _hss_avoid_lock:
                _hss_avoid_state["active"]            = True
                _hss_avoid_state["guided_start_time"] = now
            pixhawk.avci.guided_count     += 1
            pixhawk.avci.guided_start_time = now

        t_lat, t_lon = _project_gps_hss(own_lat, own_lon, final_hdg, hss_params.HSS_ESCAPE_DISTANCE)
        # İrtifa: HSS'e giriş anında dondurulan (veya harici MP komutuyla benimsenen)
        # hold değeri — canlı own_alt DEĞİL. Hıza karışma: enforce_min_speed=False →
        # DO_REPOSITION speed=-1 ("mevcut hızı koru"), tabanı yok, hızı harici GCS belirler.
        t_alt = max(hss_params.HSS_DISABLE_ALTITUDE, _hss_hold_alt)
        # DO_REPOSITION — ArduPlane GUIDED modda güvenilir waypoint gönderimi
        pixhawk._send_reposition(vehicle, t_lat, t_lon, t_alt, loiter_dir=0, enforce_min_speed=False)
        _hss_log(f"🛡️  GUIDED | Rep={total_rep:.1f} | HSS={closest_hss_dist:.0f}m | Hdg→{final_hdg:.0f}°")

    else:
        # ── HSS TEHLİKESİ YOK ────────────────────────────────────────────────
        if cur_mode == "GUIDED":
            with _hss_avoid_lock:
                elapsed = now - _hss_avoid_state.get("guided_start_time", now)
            if elapsed > hss_params.GUIDED_MIN_DURATION:
                pixhawk.avci.total_avoidance_time += elapsed
                with _hss_avoid_lock:
                    _hss_avoid_state["active"] = False
                print(f"\n [MOD3] Tehlike geçti → LOITER ({elapsed:.1f}s)")
                pixhawk.set_mode(vehicle, "LOITER", wait=False)
        elif cur_mode in ("AUTO", "RTL", "MANUAL", "STABILIZE"):
            # MOD 3 aktif ama uçak kontrol dışı bir modda → LOITER'a al
            print(f"\n  [MOD3] Uçak {cur_mode}'da → LOITER")
            pixhawk.set_mode(vehicle, "LOITER", wait=False)
        else:
            _hss_log(f"✈️  [MOD3] Bekleme | Rep={total_rep:.2f} | HSS={closest_hss_dist:.0f}m | {cur_mode}")


def _hss_log(msg: str) -> None:
    """HSS log mesajlarını 2 saniyede bir ekrana bas (görünür print)."""
    now = time.time()
    with _hss_avoid_lock:
        if now - _hss_avoid_state["last_log_time"] >= 2.0:
            _hss_avoid_state["last_log_time"] = now
            print(msg)
