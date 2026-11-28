"""
Mission planning parameters + algorithm — runs locally in the QT interface.

Extended from old algo:
  - All 22 parameters for the takeoff/landing triangle geometry
  - prepare_mission() generates a full MAVLink waypoint list

No TCP — the mission plan is generated locally and written to
MissionPlanner via the existing UDP command channel.
"""

import threading
from dataclasses import dataclass, field
from typing import Dict, List

from geo_math import bearing_deg, destination_point


@dataclass
class MissionParams:
    """All parameters for the mission planning algorithm.  Thread-safe."""

    mission_ready: bool = True

    # ── Core positions ──────────────────────────────────────────────
    home_lat: float = 38.700880
    home_lon: float = 27.453856
    # Takeoff noktası — haritada seçilir, mission buradan başlar
    takeoff_lat: float = 38.700880
    takeoff_lon: float = 27.453856
    land_lat: float = 38.7008235
    land_lon: float = 27.4542117
    loiter_lat: float = 38.7002898
    loiter_lon: float = 27.4533963
    loiter_radius: float = 100.0
    loiter_alt: float = 100.0

    # ── First triangle (takeoff) ────────────────────────────────────
    first_wp_dist: float = 200.0
    first_wp_alt: float = 20.0
    first_triangle_base: float = 120.0
    first_triangle_height: float = 60.0
    first_triangle_transaction_alt: float = 30.0
    first_triangle_exit_alt: float = 40.0

    # ── Landing triangle ────────────────────────────────────────────
    land_distance: float = 215.0
    land_wp_alt: float = 22.0
    runway_dist: float = 150.0
    land_triangle_base: float = 120.0
    land_triangle_height: float = 60.0
    land_triangle_loiter_exit_alt: float = 40.0
    land_triangle_transaction_alt: float = 25.0

    # ── Waypoint acceptance (global — tum NAV_WAYPOINT'lere uygulanir) ──
    wp_accept_radius: float = 20.0

    # ── Other ───────────────────────────────────────────────────────
    takeoff_direction: int = 1          # 0 = left side, 1 = right side

    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)

    # ── Convenience setters ─────────────────────────────────────────

    def set_home(self, lat: float, lon: float) -> None:
        with self._lock:
            self.home_lat = float(lat)
            self.home_lon = float(lon)

    def set_takeoff(self, lat: float, lon: float) -> None:
        with self._lock:
            self.takeoff_lat = float(lat)
            self.takeoff_lon = float(lon)

    def set_land(self, lat: float, lon: float) -> None:
        with self._lock:
            self.land_lat = float(lat)
            self.land_lon = float(lon)

    def set_loiter(self, lat: float, lon: float, radius: float, alt: float) -> None:
        with self._lock:
            self.loiter_lat = float(lat)
            self.loiter_lon = float(lon)
            self.loiter_radius = float(radius)
            self.loiter_alt = float(alt)

    def set_mission_ready(self, ready: bool) -> None:
        with self._lock:
            self.mission_ready = bool(ready)

    def to_dict(self) -> Dict:
        with self._lock:
            return {
                "mission_ready": self.mission_ready,
                "home_lat": self.home_lat, "home_lon": self.home_lon,
                "takeoff_lat": self.takeoff_lat, "takeoff_lon": self.takeoff_lon,
                "land_lat": self.land_lat, "land_lon": self.land_lon,
                "loiter_lat": self.loiter_lat, "loiter_lon": self.loiter_lon,
                "loiter_radius": self.loiter_radius, "loiter_alt": self.loiter_alt,
                "first_wp_dist": self.first_wp_dist, "first_wp_alt": self.first_wp_alt,
                "first_triangle_base": self.first_triangle_base,
                "first_triangle_height": self.first_triangle_height,
                "first_triangle_transaction_alt": self.first_triangle_transaction_alt,
                "first_triangle_exit_alt": self.first_triangle_exit_alt,
                "land_distance": self.land_distance, "land_wp_alt": self.land_wp_alt,
                "runway_dist": self.runway_dist,
                "land_triangle_base": self.land_triangle_base,
                "land_triangle_height": self.land_triangle_height,
                "land_triangle_loiter_exit_alt": self.land_triangle_loiter_exit_alt,
                "land_triangle_transaction_alt": self.land_triangle_transaction_alt,
                "wp_accept_radius": self.wp_accept_radius,
            }


# ── Mission planning algorithm ──────────────────────────────────────────

def prepare_mission(params: MissionParams) -> List[Dict]:
    """Generate the full waypoint list from mission parameters.

    Returns a list of waypoint dicts:
      seq, cmd (MAVLink command), frame, lat, lon, alt,
      param1..param4, name

    Sequence:
      0: HOME        10: DO_JUMP→5
      1: TAKEOFF     11: LAND1 (=L3)
      2: WP1         12: LAND2 (=L2)
      3: WP2         13: LAND3 (=L1)
      4: WP3         14: THR (threshold)
      5: LOITER      15: LAND
      6-9: QR1..QR4
    """
    if not params.mission_ready:
        return []

    tko_lat, tko_lon = params.takeoff_lat, params.takeoff_lon

    # ── Runway bearing (takeoff → land) ───────────────────────────
    runway_angle = bearing_deg(tko_lat, tko_lon,
                               params.land_lat, params.land_lon)

    # ── Loiter tarafını otomatik belirle (takeoff→land hattının solu/sağı) ──
    loiter_angle = bearing_deg(tko_lat, tko_lon,
                               params.loiter_lat, params.loiter_lon)
    diff = (loiter_angle - runway_angle + 360) % 360
    takeoff_dir = 1 if diff < 180 else 0
    side = -90 if takeoff_dir == 0 else +90
    base_bearing = (runway_angle + side) % 360

    wp1_lat, wp1_lon = destination_point(
        tko_lat, tko_lon,
        runway_angle, params.first_wp_dist)
    wp3_lat, wp3_lon = destination_point(
        wp1_lat, wp1_lon,
        base_bearing, params.first_triangle_base)
    mid_lat, mid_lon = destination_point(
        wp1_lat, wp1_lon,
        base_bearing, params.first_triangle_base / 2.0)
    wp2_lat, wp2_lon = destination_point(
        mid_lat, mid_lon,
        runway_angle, params.first_triangle_height)

    # ── Landing triangle — L1, L2, L3, threshold ─────────────────
    land_angle = (runway_angle + 180) % 360
    land_base_bearing = base_bearing

    l1_lat, l1_lon = destination_point(
        params.land_lat, params.land_lon,
        land_angle, params.land_distance)
    l3_lat, l3_lon = destination_point(
        l1_lat, l1_lon,
        land_base_bearing, params.land_triangle_base)
    lmid_lat, lmid_lon = destination_point(
        l1_lat, l1_lon,
        land_base_bearing, params.land_triangle_base / 2.0)
    l2_lat, l2_lon = destination_point(
        lmid_lat, lmid_lon,
        land_angle, params.land_triangle_height)
    thr_lat, thr_lon = destination_point(
        params.land_lat, params.land_lon,
        land_angle, params.runway_dist)
    thr_alt = (params.land_wp_alt * params.runway_dist / params.land_distance
               if params.land_distance else 0.0)

    wp11_lat, wp11_lon = l3_lat, l3_lon
    wp11_alt = params.land_triangle_loiter_exit_alt

    # ── Build waypoint list ──────────────────────────────────────
    items: List[Dict] = []

    # seq 0: HOME — referans noktası (DO_SET_HOME yapmaz, sadece pozisyon)
    items.append(dict(seq=0, cmd=16, frame=0, current=0,
        lat=tko_lat, lon=tko_lon, alt=0.0,
        param1=0, param2=0, param3=0, param4=0, name="HOME"))

    # seq 1: TAKEOFF — kalkış noktası (haritada seçilen takeoff konumu)
    items.append(dict(seq=1, cmd=22, frame=6, current=0,
        lat=tko_lat, lon=tko_lon, alt=params.first_wp_alt,
        param1=15, param2=0, param3=0, param4=0, name="TAKEOFF"))

    # seq 2: NAV_WAYPOINT — kalkıştan sonraki ilk varış noktası
    items.append(dict(seq=2, cmd=16, frame=6, current=0,
        lat=wp1_lat, lon=wp1_lon, alt=params.first_wp_alt,
        param1=0, param2=params.wp_accept_radius, param3=0, param4=0, name="WP1"))

    items.append(dict(seq=3, cmd=16, frame=6, current=0,
        lat=wp2_lat, lon=wp2_lon, alt=params.first_triangle_transaction_alt,
        param1=0, param2=params.wp_accept_radius, param3=0, param4=0, name="WP2"))

    items.append(dict(seq=4, cmd=16, frame=6, current=0,
        lat=wp3_lat, lon=wp3_lon, alt=params.first_triangle_exit_alt,
        param1=0, param2=params.wp_accept_radius, param3=0, param4=0, name="WP3"))

    items.append(dict(seq=5, cmd=17, frame=6, current=0,
        lat=params.loiter_lat, lon=params.loiter_lon, alt=params.loiter_alt,
        param1=0, param2=0, param3=params.loiter_radius, param4=0, name="LOITER"))

    # QR waypoints: 4 adet (eskiden 5'ti), LOITER → LAND1 arası interpolasyon
    next_seq = 5
    for i in range(1, 5):
        next_seq += 1
        f = i / 5.0
        qlat = params.loiter_lat + (wp11_lat - params.loiter_lat) * f
        qlon = params.loiter_lon + (wp11_lon - params.loiter_lon) * f
        qalt = params.loiter_alt + (wp11_alt - params.loiter_alt) * f
        items.append(dict(seq=next_seq, cmd=16, frame=6, current=0,
            lat=qlat, lon=qlon, alt=qalt,
            param1=0, param2=params.wp_accept_radius, param3=0, param4=0, name=f"QR{i}"))

    # DO_JUMP → standby (LOITER = seq 5)
    do_jump_seq = next_seq + 1
    items.append(dict(seq=do_jump_seq, cmd=177, frame=2, current=0,
        lat=0.0, lon=0.0, alt=0.0,
        param1=5, param2=-1, param3=0, param4=0, name="DO_JUMP"))

    # Landing pattern: DO_JUMP'tan sonra dinamik
    land_start = do_jump_seq + 1
    items.append(dict(seq=land_start, cmd=16, frame=6, current=0,
        lat=l3_lat, lon=l3_lon, alt=params.land_triangle_loiter_exit_alt,
        param1=0, param2=params.wp_accept_radius, param3=0, param4=0, name="LAND1"))
    items.append(dict(seq=land_start+1, cmd=16, frame=6, current=0,
        lat=l2_lat, lon=l2_lon, alt=params.land_triangle_transaction_alt,
        param1=0, param2=params.wp_accept_radius, param3=0, param4=0, name="LAND2"))
    items.append(dict(seq=land_start+2, cmd=16, frame=6, current=0,
        lat=l1_lat, lon=l1_lon, alt=params.land_wp_alt,
        param1=0, param2=params.wp_accept_radius, param3=0, param4=0, name="LAND3"))
    items.append(dict(seq=land_start+3, cmd=16, frame=6, current=0,
        lat=thr_lat, lon=thr_lon, alt=thr_alt,
        param1=0, param2=params.wp_accept_radius, param3=0, param4=0, name="THR"))
    items.append(dict(seq=land_start+4, cmd=21, frame=6, current=0,
        lat=params.land_lat, lon=params.land_lon, alt=0.0,
        param1=0, param2=0, param3=0, param4=0, name="LAND"))

    return items
