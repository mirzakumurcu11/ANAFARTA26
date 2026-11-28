"""
yardimci_araclar.py — ortak yardımcı fonksiyonlar (coğrafi matematik,
poligon geometrisi, ENU dönüşümleri).

Hiçbir proje modülüne bağlı değildir — zincirin en altındadır.
anafarta.py'dan gelen parametreler: FOV_ANGLE, SUITABLE_HEADING_DIFFERENCE
"""

import math

import numpy as np
from geopy.distance import distance
from geopy import Point


# ── TEMEL COĞRAFİ FONKSİYONLAR   (kaynak satır 448–493) ───────────────────────
def project_gps(current_lat, current_lon, bearing_deg, distance_m):
    point = Point(current_lat, current_lon)
    destination = distance(kilometers=distance_m / 1000).destination(point, bearing_deg)
    return destination.latitude, destination.longitude


# düşman görüş alanında mı?
def is_in_fov(own_lat, own_lon, own_heading, enemy_lat, enemy_lon):
    delta_y = enemy_lat - own_lat
    delta_x = enemy_lon - own_lon
    target_bearing = (math.degrees(math.atan2(delta_x, delta_y)) + 360) % 360

    angle_diff = (target_bearing - own_heading + 360) % 360
    if angle_diff > 180:
        angle_diff = 360 - angle_diff

    return angle_diff <= (FOV_ANGLE / 2)


# düşman heading i uygun mu?
def is_heading_suitable(own_hdg, enemy_hdg):
    angle_diff = abs(own_hdg - enemy_hdg)

    if angle_diff > 180:
        angle_diff = 360 - angle_diff

    return angle_diff <= SUITABLE_HEADING_DIFFERENCE


def get_distance_meters(lat1, lon1, lat2, lon2):
    r = 6378137.0
    d_lat = math.radians(lat2 - lat1)
    d_lon = math.radians(lon2 - lon1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(d_lon / 2) ** 2
    )
    return r * (2 * math.atan2(math.sqrt(a), math.sqrt(1 - a)))



def clamp(v, vmin, vmax):
    return max(vmin, min(vmax, v))



# ── OFFSET KONUM HESABI   (kaynak satır 548–564) ──────────────────────────────
def get_offset_location_xy(lat, lon, dist_x, dist_y):
    lat_rad = math.radians(lat)
    m_per_lat = (
        111132.954
        - 559.822 * math.cos(2 * lat_rad)
        + 1.175 * math.cos(4 * lat_rad)
    )
    m_per_lon = (math.pi * 6378137.0 * math.cos(lat_rad)) / 180.0
    return lat + (dist_x / m_per_lat), lon + (dist_y / m_per_lon)

def get_offset_location_forward(lat, lon, forward_m, heading_deg):
    heading_rad = math.radians(heading_deg)
    north_m = forward_m * math.cos(heading_rad)
    east_m = forward_m * math.sin(heading_rad)
    return get_offset_location_xy(lat, lon, north_m, east_m)




# ── POLİGON (SAHA SINIRI) GEOMETRİSİ   (kaynak satır 1024–1037, 1047–1075) ────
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


def _min_dist_to_polygon_m(lat: float, lon: float, coords: list) -> float:
    """(lat,lon) noktasının poligon kenarlarına en yakın mesafesi (metre)."""
    best = float("inf")
    for i in range(len(coords) - 1):
        p1, p2 = coords[i], coords[i + 1]     # [lon, lat]
        clat, clon = _closest_point_on_segment(lat, lon, p1[1], p1[0], p2[1], p2[0])
        best = min(best, haversine_metre(lat, lon, clat, clon))
    return best


def _inside_with_fence_space(lat: float, lon: float, ring: list, fence_space: float) -> bool:
    """(lat,lon) poligon İÇİNDE ve kenara en az fence_space metre mesafede mi (genel boşluk payı)."""
    return _point_in_polygon(lat, lon, ring) and _min_dist_to_polygon_m(lat, lon, ring) >= fence_space


# ── FENCE GİRDİ NORMALİZASYONU — manuel (koddan) + arayüzden gelen sınırlar ───
# Sunucu /api/fences vermediği için saha sınırı artık (a) koda elle yazılan
# MANUEL_FENCE_LIST veya (b) arayüzün UDP ile gönderdiği FENCE_LIST'ten gelir.
# Bu fonksiyon HER İKİSİNİ DE, sunucunun eskiden verdiğiyle AYNI şekle çevirir
# ({"kind":"polygon","geojson":{"geometry":{"coordinates":[[[lon,lat],...]]}}}),
# böylece gorev_hss.py ve gorev_qr.py'de HİÇBİR DEĞİŞİKLİK gerekmez.
def normalize_fence_list(raw: list) -> list:
    """Fence girdisini standart (sunucu ile aynı) şekle çevirir. İki biçimi kabul eder:
      1) Sunucu/standart biçim : {"kind": "polygon", "geojson": {...}}          → olduğu gibi geçer.
      2) Basit nokta biçimi    : {"points": [[enlem, boylam], [enlem, boylam], ...]} → çevrilir.
    Geçersiz/eksik/bozuk poligonlar sessizce ATLANIR (biri bozuksa diğerlerini bozmasın).
    Halka kapanmamışsa (ilk nokta ≠ son nokta) otomatik kapatılır.
    """
    out = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        # 1) zaten standart (sunucu) biçimi mi?
        if item.get("kind") == "polygon" and isinstance(item.get("geojson"), dict):
            try:
                coords = item["geojson"]["geometry"]["coordinates"][0]
                if isinstance(coords, list) and len(coords) >= 4:
                    out.append(item)
                    continue
            except (KeyError, IndexError, TypeError):
                pass
        # 2) basit {"points": [[enlem, boylam], ...]} biçimi (arayüzden gelmesi beklenen)
        pts = item.get("points")
        if not isinstance(pts, list) or len(pts) < 3:
            continue
        try:
            ring = [[float(p[1]), float(p[0])] for p in pts]   # [enlem,boylam] → GeoJSON [boylam,enlem]
        except (TypeError, IndexError, ValueError):
            continue
        if ring[0] != ring[-1]:
            ring.append(ring[0])                                # halkayı kapat
        out.append({"kind": "polygon", "geojson": {"geometry": {"coordinates": [ring]}}})
    return out



# ── HSS GEOMETRİ YARDIMCILARI   (kaynak satır 1532–1572) ──────────────────────
def haversine_metre(lat1, lon1, lat2, lon2):
    R = 6371000  # Dünya yarıçapı (metre)
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)

    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    return R * c  # sonuç: float, metre cinsinden




def _closest_point_on_segment(px, py, ax, ay, bx, by):
    """Fence kenarı üzerindeki en yakın noktayı bul."""
    ab_x, ab_y = bx - ax, by - ay
    ap_x, ap_y = px - ax, py - ay
    ab_len_sq  = ab_x**2 + ab_y**2
    if ab_len_sq == 0:
        return ax, ay
    t = max(0.0, min(1.0, (ap_x * ab_x + ap_y * ab_y) / ab_len_sq))
    return ax + t * ab_x, ay + t * ab_y


def _get_bearing_hss(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """İki GPS noktası arasındaki yönü hesapla (0–360°)."""
    d_lon  = math.radians(lon2 - lon1)
    lat1_r = math.radians(lat1)
    lat2_r = math.radians(lat2)
    x = math.sin(d_lon) * math.cos(lat2_r)
    y = math.cos(lat1_r) * math.sin(lat2_r) - math.sin(lat1_r) * math.cos(lat2_r) * math.cos(d_lon)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


def _project_gps_hss(lat: float, lon: float, bearing: float, dist_m: float):
    """GPS noktasından belirli yön ve mesafede yeni nokta hesapla."""
    dest = distance(meters=dist_m).destination(Point(lat, lon), bearing)
    return dest.latitude, dest.longitude



# ── KERTERİZ (BEARING)   (kaynak satır 1752–1760) ─────────────────────────────
def bearing_to_target(lat1, lon1, lat2, lon2):
    y = math.sin(math.radians(lon2 - lon1)) * math.cos(math.radians(lat2))
    x = math.cos(math.radians(lat1)) * math.sin(math.radians(lat2)) - \
        math.sin(math.radians(lat1)) * math.cos(math.radians(lat2)) * \
        math.cos(math.radians(lon2 - lon1))
    bearing = math.degrees(math.atan2(y, x))
    return (bearing + 360) % 360




# ── ENU DÖNÜŞÜMLERİ — model feature'ları için   (kaynak satır 2373–2427) ──────
_ref_lat = None
_ref_lon = None
_ref_alt = None
EARTH_R = 6_371_000.0   # metre


def ned_yaw_to_enu(yaw_ned_rad):
    """NED yaw (rad) → ENU derece (0..360). yaw_enu = 90 - yaw_ned_deg (mod 360)."""
    yaw_ned_deg = math.degrees(yaw_ned_rad)
    return (90.0 - yaw_ned_deg) % 360.0


def ned_vel_to_enu(vx_ned, vy_ned, vz_ned):
    """NED [vx=kuzey, vy=doğu, vz=aşağı] → ENU [vE, vN, vU]."""
    return np.array([vy_ned, vx_ned, -vz_ned], dtype=np.float64)


def set_enu_reference(lat, lon, alt):
    global _ref_lat, _ref_lon, _ref_alt
    _ref_lat = lat
    _ref_lon = lon
    _ref_alt = alt


def latlon_to_enu(lat, lon, alt):
    """WGS84 → lokal ENU metre [E, N, U] (flat-earth). set_enu_reference önce çağrılmalı."""
    assert _ref_lat is not None, "set_enu_reference() çağrılmadı"
    dlat = math.radians(lat - _ref_lat)
    dlon = math.radians(lon - _ref_lon)
    N = dlat * EARTH_R
    E = dlon * EARTH_R * math.cos(math.radians(_ref_lat))
    U = alt - _ref_alt
    return np.array([E, N, U], dtype=np.float64)


def bearing_enu(from_enu, to_enu):
    """from→to yönünün kuzey referanslı ENU bearing'i (0..360)."""
    dE = to_enu[0] - from_enu[0]
    dN = to_enu[1] - from_enu[1]
    return math.degrees(math.atan2(dE, dN)) % 360.0


def relative_bearing(hunter_yaw_enu, abs_bearing_enu):
    """Düşmanın hunter burnuna göre göreli yatay açısı (-180..+180, + = sağ)."""
    rel = (abs_bearing_enu - hunter_yaw_enu + 540.0) % 360.0 - 180.0
    return float(rel)


def dist_3d(a_enu, b_enu):
    return float(np.linalg.norm(a_enu - b_enu))


# ── TÜRKÇE İSİM KÖPRÜLERİ ─────────────────────────────────────────────────────

mesafe = get_distance_meters            # (lat1, lon1, lat2, lon2) → metre
kerteriz = bearing_to_target            # (lat1, lon1, lat2, lon2) → 0..360°
projeksiyon = project_gps               # (lat, lon, yon_derece, metre) → (lat, lon)
offset_konum_xy = get_offset_location_xy
offset_konum_ileri = get_offset_location_forward
poligon_icinde_mi = _point_in_polygon
poligona_min_mesafe = _min_dist_to_polygon_m
fence_payi_ile_icinde_mi = _inside_with_fence_space
poligon_halkalari = _polygon_rings
fence_listesi_normallestir = normalize_fence_list   # (lat,lon nokta listesi | sunucu biçimi) → standart fence_list
