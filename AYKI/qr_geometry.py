"""
QR waypoint geometrisi — ykiGorev_2.py'deki hesabın BİREBİR (verbatim) kopyası.

Amaç: anafarta'da KAYDET'e basınca, YKI'ye HİÇBİR şey göndermeden, girilen
parametrelerle QR görev waypoint'lerini YKI ile AYNI şekilde hesaplayıp haritada
önizlemek. YKI koduna dokunulmaz; aşağıdaki fonksiyonlar ykiGorev_2.py'den olduğu
gibi kopyalanmıştır (optimize/refactor YOK).

Kaynak: /home/osm/Documents/IHA/Scripts/YKI/ykiGorev_2.py
"""
import math
from dataclasses import dataclass
from typing import Optional


# ── ykiGorev_2.py:453 ────────────────────────────────────────────────────────
def clamp(v, vmin, vmax):
    return max(vmin, min(vmax, v))


# ── ykiGorev_2.py:490 ────────────────────────────────────────────────────────
def get_offset_location_xy(lat, lon, dist_x, dist_y):
    lat_rad = math.radians(lat)
    m_per_lat = (
        111132.954
        - 559.822 * math.cos(2 * lat_rad)
        + 1.175 * math.cos(4 * lat_rad)
    )
    m_per_lon = (math.pi * 6378137.0 * math.cos(lat_rad)) / 180.0
    return lat + (dist_x / m_per_lat), lon + (dist_y / m_per_lon)


# ── ykiGorev_2.py:500 ────────────────────────────────────────────────────────
def get_offset_location_forward(lat, lon, forward_m, heading_deg):
    heading_rad = math.radians(heading_deg)
    north_m = forward_m * math.cos(heading_rad)
    east_m = forward_m * math.sin(heading_rad)
    return get_offset_location_xy(lat, lon, north_m, east_m)


# ── ykiGorev_2.py:1503 ───────────────────────────────────────────────────────
def haversine_metre(lat1, lon1, lat2, lon2):
    R = 6371000  # Dünya yarıçapı (metre)
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)

    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    return R * c  # sonuç: float, metre cinsinden


# ── ykiGorev_2.py:1518 ───────────────────────────────────────────────────────
def _closest_point_on_segment(px, py, ax, ay, bx, by):
    """Fence kenarı üzerindeki en yakın noktayı bul."""
    ab_x, ab_y = bx - ax, by - ay
    ap_x, ap_y = px - ax, py - ay
    ab_len_sq  = ab_x**2 + ab_y**2
    if ab_len_sq == 0:
        return ax, ay
    t = max(0.0, min(1.0, (ap_x * ab_x + ap_y * ab_y) / ab_len_sq))
    return ax + t * ab_x, ay + t * ab_y


# ── Fence (saha sınırı) geometrisi — ykiGorev_2.py:1022 ───────────────────────
def _polygon_rings(fences: list) -> list:
    """API/fence_list çıktısından geçerli polygon halkalarını çıkar."""
    rings = []
    for f in fences:
        if not isinstance(f, dict) or f.get("kind") != "polygon":
            continue
        try:
            coords = f["geojson"]["geometry"]["coordinates"][0]
        except (KeyError, IndexError, TypeError):
            continue
        if isinstance(coords, list) and len(coords) >= 4:
            rings.append(coords)
    return rings


# ── ykiGorev_2.py:1045 ───────────────────────────────────────────────────────
def _point_in_polygon(lat: float, lon: float, coords: list) -> bool:
    """Ray-casting: (lat,lon) noktası poligonun içinde mi. coords: [[lon,lat],...]."""
    inside = False
    n = len(coords)
    j = n - 1
    for i in range(n):
        xi, yi = coords[i][0], coords[i][1]   # lon, lat
        xj, yj = coords[j][0], coords[j][1]
        if ((yi > lat) != (yj > lat)) and \
           (lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


# ── ykiGorev_2.py:1060 ───────────────────────────────────────────────────────
def _min_dist_to_polygon_m(lat: float, lon: float, coords: list) -> float:
    """(lat,lon) noktasının poligon kenarlarına en yakın mesafesi (metre)."""
    best = float("inf")
    for i in range(len(coords) - 1):
        p1, p2 = coords[i], coords[i + 1]     # [lon, lat]
        clat, clon = _closest_point_on_segment(lat, lon, p1[1], p1[0], p2[1], p2[0])
        best = min(best, haversine_metre(lat, lon, clat, clon))
    return best


# ── ykiGorev_2.py:1070 ───────────────────────────────────────────────────────
def _inside_with_fence_space(lat: float, lon: float, ring: list, fence_space: float) -> bool:
    """(lat,lon) poligon İÇİNDE ve kenara en az fence_space metre mesafede mi (genel boşluk payı)."""
    return _point_in_polygon(lat, lon, ring) and _min_dist_to_polygon_m(lat, lon, ring) >= fence_space


# ── ykiGorev_2.py:844 ────────────────────────────────────────────────────────
@dataclass(frozen=True)
class QRMissionInputs:
    target_lat: float
    target_lon: float
    dive_angle: float
    max_alt: float
    min_alt: float
    wind_dir: float
    wind_speed: float
    speed: float


# ── ykiGorev_2.py:1075 ───────────────────────────────────────────────────────
def plan_qr_waypoints(fences, inputs: QRMissionInputs, tuning):
    """QR görevinin TÜM waypoint'lerini TEK yerde hesaplar (global YOK, bearing lokal).

    Sıra: dalış başı (entry_end) + hizalanma (entry_start) mesafeleri → bearing (rüzgar;
    fence sığmazsa ±5°…±180° tara) → dalış sonu (entry_dive=MIN) + düz uçuş (exit_dive)
    → exit loiter. exit_bearing=çıkış/ileri, entry_bearing=giriş/QR gerisi (her ikisi LOKAL).
    Dönüş: {entry_start, entry_end, entry_dive, exit_dive, exit_loiter} dict.
    """

    dive_angle = max(15.0, min(45.0, inputs.dive_angle))   # frozen input -> yerel; tan(0) yok
    angle_rad = math.radians(dive_angle)
    qr_lat, qr_lon = inputs.target_lat, inputs.target_lon
    wind_bearing = float(inputs.wind_dir) % 360.0          # rüzgar = ilk yaklaşma yönü
    entry_alt = max(inputs.max_alt, 105.0)                 # yaklaşma irtifası (qr_wp.py: max_alt>=105)

    # qr_wp.py wp3 (dalış başı) ve wp2 (hizalanma) QR'a uzaklıkları (dive fonksiyonuyla aynı konvansiyon)
    # ground speed (airspeed − headwind): hız+rüzgar tek terimde birleşir → tek tune param (hiz_etkisi)
    effective_speed = max(5.0, inputs.speed - inputs.wind_speed)
    dalis_basi_offset = tuning.dalis_baslangic_stabil_mesafe + tuning.dalis_baslangic_hiz_etkisi * effective_speed
    delta_h_start = inputs.max_alt
    # + kamera hedefleme payı (dist_min ile AYNI): ilk iki wp (dalış başı + hizalanma) de
    #   qr_pay·cos kadar geriye kayar → tüm "QR gerisi" hattı kamera offset'iyle hizalı.
    #   entry_start_dist bundan türediği için pay her ikisine de BİR KEZ yansır.
    entry_end_dist = delta_h_start / math.tan(angle_rad) + dalis_basi_offset + tuning.qr_pay  # wp3 dalış başı
    hizalanma_mesafe = tuning.hizalanma_mesafesi + tuning.hizalanma_hiz_etkisi * effective_speed
    entry_start_dist = entry_end_dist + hizalanma_mesafe                          # wp2 hizalanma

    # İlk tercih: rüzgar yönü. İki noktayı QR'ın gerisinde (entry_bearing) hesapla.
    exit_bearing = wind_bearing
    entry_bearing = exit_bearing + 180.0
    entry_start_lat, entry_start_lon = get_offset_location_forward(qr_lat, qr_lon, entry_start_dist, entry_bearing)
    entry_end_lat,   entry_end_lon   = get_offset_location_forward(qr_lat, qr_lon, entry_end_dist,   entry_bearing)

    # Fence: QR'ı içeren halka; İKİ nokta da fence_space payıyla içeride değilse rüzgardan döndürerek sığdır.
    space = tuning.fence_space   # GENEL saha boşluk payı (m)
    ring = next((r for r in fences if _point_in_polygon(qr_lat, qr_lon, r)), None) if fences else None
    if ring and not (_inside_with_fence_space(entry_start_lat, entry_start_lon, ring, space)
                     and _inside_with_fence_space(entry_end_lat, entry_end_lon, ring, space)):
        print(f"[ENTRY][FENCE] Rüzgar yönlü giriş saha sınırına ({space:.0f}m pay) sığmıyor → alternatif aranıyor...")
        for delta in [off * sign for off in range(5, 181, 5) for sign in (+1, -1)]:
            bearing = (wind_bearing + delta) % 360.0
            entry_bearing = bearing + 180.0
            entry_start_lat, entry_start_lon = get_offset_location_forward(qr_lat, qr_lon, entry_start_dist, entry_bearing)
            entry_end_lat,   entry_end_lon   = get_offset_location_forward(qr_lat, qr_lon, entry_end_dist,   entry_bearing)
            if (_inside_with_fence_space(entry_start_lat, entry_start_lon, ring, space)
                    and _inside_with_fence_space(entry_end_lat, entry_end_lon, ring, space)):
                exit_bearing = bearing
                print(f"[ENTRY][FENCE] Uygun yön {bearing:.1f}° (rüzgardan {delta:+d}°)")
                break
        else:
            # hiçbir yön fence_space payıyla sığmadı → HESABI İPTAL ET (mantıksız düz fallback YOK).
            print(f"[ENTRY][FENCE] ❌ HESAPLAMA İPTAL: hiçbir giriş yönü saha sınırına {space:.0f}m payla sığmadı.")
            print("[ENTRY][FENCE]    Parametreleri düzeltip tekrar deneyin "
                  "(örn. hizalanma/dalış mesafesini, dalış açısını, max_alt'ı veya fence_space'i küçült).")
            return None

    print(f"[QR] yön {exit_bearing:.1f}° | entry_start={entry_start_dist:.0f}m, entry_end={entry_end_dist:.0f}m geride | alt {entry_alt:.0f}m")

    # DALIŞ: entry_dive=MIN (dalış sonu, QR gerisi) + exit_dive=düz uçuş (QR ilerisi)
    min_alt = inputs.min_alt   # hedef MIN irtifa (home-relatif; QR yer seviyesi payı kaldırıldı = 0)
    irtifa_telafi = (tuning.dalis_bitis_stabil_mesafe
                     + tuning.dalis_bitis_hiz_etkisi * inputs.speed
                     + tuning.dalis_bitis_ruzgar_etkisi * inputs.wind_speed
                     + tuning.dalis_bitis_aci_etkisi * inputs.dive_angle)
    virtual_min = min_alt + irtifa_telafi   # komutlanan SANAL min irtifa
    dist_min = virtual_min / math.tan(angle_rad) + tuning.qr_pay  # + kamera hedefleme payı
    flat_alt = min_alt + tuning.duz_ucus_irtifa_farki
    flat_dist = tuning.duz_ucus_mesafe
    min_lat,  min_lon  = get_offset_location_forward(qr_lat, qr_lon, dist_min,  entry_bearing)
    flat_lat, flat_lon = get_offset_location_forward(qr_lat, qr_lon, flat_dist, exit_bearing)

    oran = max(0.0, min(1.0, float(tuning.glide_orani)))
    mid_lat = entry_end_lat + oran * (min_lat - entry_end_lat)
    mid_lon = entry_end_lon + oran * (min_lon - entry_end_lon)
    mid_alt = entry_alt    + oran * (virtual_min - entry_alt)

    return {
        "entry_start": {"command": "NAV_WAYPOINT", "lat": entry_start_lat, "lon": entry_start_lon, "alt": entry_alt,   "accept_radius": tuning.wp_tolerance},
        "entry_end":   {"command": "NAV_WAYPOINT", "lat": entry_end_lat,   "lon": entry_end_lon,   "alt": entry_alt,   "accept_radius": tuning.wp_tolerance},
        "dive_mid":    {"command": "NAV_WAYPOINT", "lat": mid_lat,  "lon": mid_lon,  "alt": mid_alt,     "accept_radius": tuning.wp_tolerance},
        "entry_dive":  {"command": "NAV_WAYPOINT", "lat": min_lat,  "lon": min_lon,  "alt": virtual_min, "accept_radius": tuning.wp_tolerance},
        "exit_dive":   {"command": "NAV_WAYPOINT", "lat": flat_lat, "lon": flat_lon, "alt": flat_alt,    "accept_radius": tuning.wp_tolerance},
    }


# ── QRParams.__init__ waypoint default'ları (ykiGorev_2.py:524-547) verbatim ──
# Slider'lar TCP'den dolmadıysa veya bir alan eksikse bu default'lar kullanılır.
DEFAULT_QR_TUNING = {
    "wp_tolerance":                 5.0,
    "qr_pay":                       10,
    "fence_space":                  15.0,
    "hizalanma_mesafesi":           150.0,
    "hizalanma_hiz_etkisi":         0.0,
    "dalis_baslangic_stabil_mesafe": 10.0,
    "dalis_baslangic_hiz_etkisi":   0.0,
    "dalis_bitis_stabil_mesafe":    0.0,
    "dalis_bitis_hiz_etkisi":       0.0,
    "dalis_bitis_ruzgar_etkisi":    0.0,
    "dalis_bitis_aci_etkisi":       0.0,
    "glide_orani":                  0.5,
    "duz_ucus_mesafe":              100.0,
    "duz_ucus_irtifa_farki":        10.0,
}
