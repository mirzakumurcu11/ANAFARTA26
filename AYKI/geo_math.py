import math
from typing import Tuple


EARTH_M_PER_DEG = 111320.0


def deg_to_rad(deg: float) -> float:
    return deg * math.pi / 180.0


def rad_to_deg(rad: float) -> float:
    return rad * 180.0 / math.pi


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    lat1r = deg_to_rad(lat1)
    lat2r = deg_to_rad(lat2)
    dlon = deg_to_rad(lon2 - lon1)
    y = math.sin(dlon) * math.cos(lat2r)
    x = math.cos(lat1r) * math.sin(lat2r) - math.sin(lat1r) * math.cos(lat2r) * math.cos(dlon)
    brng = rad_to_deg(math.atan2(y, x))
    return (brng + 360.0) % 360.0


def destination_point(lat: float, lon: float, bearing: float, distance_m: float) -> Tuple[float, float]:
    latr = deg_to_rad(lat)
    lonr = deg_to_rad(lon)
    br = deg_to_rad(bearing)
    dr = distance_m / 6371000.0

    lat2 = math.asin(math.sin(latr) * math.cos(dr) + math.cos(latr) * math.sin(dr) * math.cos(br))
    lon2 = lonr + math.atan2(
        math.sin(br) * math.sin(dr) * math.cos(latr),
        math.cos(dr) - math.sin(latr) * math.sin(lat2),
    )
    return rad_to_deg(lat2), rad_to_deg(lon2)


def flat_enu_m(apex_lat: float, apex_lon: float, target_lat: float, target_lon: float) -> Tuple[float, float]:
    east = (target_lon - apex_lon) * EARTH_M_PER_DEG * math.cos(deg_to_rad(apex_lat))
    north = (target_lat - apex_lat) * EARTH_M_PER_DEG
    return east, north


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    e, n = flat_enu_m(lat1, lon1, lat2, lon2)
    return math.sqrt(e * e + n * n)

