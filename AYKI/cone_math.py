import math
from typing import Tuple

from data_types import Enemy, OwnAircraft
from geo_math import deg_to_rad, destination_point, flat_enu_m


def axis_from_yaw(yaw_deg: float) -> Tuple[float, float, float]:
    yaw_rad = deg_to_rad(yaw_deg)
    return math.sin(yaw_rad), math.cos(yaw_rad), 0.0


def compute_apex(own: OwnAircraft, back_m: float) -> Tuple[float, float, float]:
    back_bearing = (own.yaw + 180.0) % 360.0
    lat, lon = destination_point(own.lat, own.lon, back_bearing, back_m)
    return lat, lon, own.alt


def is_enemy_inside_cone(enemy: Enemy, own: OwnAircraft, cone_length_m: float, fov_deg: float, back_m: float) -> bool:
    apex_lat, apex_lon, apex_alt = compute_apex(own, back_m)
    east, north = flat_enu_m(apex_lat, apex_lon, enemy.lat, enemy.lon)
    up = enemy.alt - apex_alt

    d = math.sqrt(east * east + north * north + up * up)
    if d <= 0.0:
        return True

    if d > cone_length_m:
        return False

    ax, ay, az = axis_from_yaw(own.yaw)
    dot = east * ax + north * ay + up * az
    half_angle = deg_to_rad(fov_deg / 2.0)
    cos_theta = math.cos(half_angle)
    return (dot / d) >= cos_theta

