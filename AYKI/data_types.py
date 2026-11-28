from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class OwnAircraft:
    lat: float = 0.0
    lon: float = 0.0
    alt: float = 0.0
    yaw: float = 0.0
    pitch: float = 0.0
    roll: float = 0.0
    wind_dir: float = 0.0
    wind_speed: float = 0.0
    mode: str = "UNKNOWN"
    groundspeed: float = 0.0
    airspeed: float = 0.0
    timestamp_ms: int = 0
    gps_time: float = 0.0           # Unix epoch seconds (GPS_RAW_INT.time_usec / 1e6)
    # ── Extended telemetry (standalone MAVLink link) ──────────────────
    # All optional with safe defaults so existing OwnAircraft() callers and
    # the map/footer (which only read the base fields) are unaffected.
    armed: bool = False
    heading: float = 0.0          # deg, 0-360 (GLOBAL_POSITION_INT.hdg / VFR_HUD.heading)
    climb: float = 0.0            # m/s (VFR_HUD.climb)
    throttle: float = 0.0         # % (VFR_HUD.throttle)
    battery_voltage: float = 0.0  # V
    battery_current: float = 0.0  # A
    battery_remaining: float = 0.0  # %
    gps_fix_type: int = 0         # GPS_RAW_INT.fix_type
    satellites_visible: int = 0   # GPS_RAW_INT.satellites_visible
    # ── Further extended for full HUD ────────────────────────────────
    target_heading: float = 0.0
    nav_roll: float = 0.0
    nav_pitch: float = 0.0
    ground_course: float = 0.0
    target_speed: float = 0.0
    turn_rate: float = 0.0
    target_alt: float = 0.0
    dist_to_wp: float = 0.0
    wp_no: int = 0
    xtrack_error: float = 0.0
    battery_cell_count: int = 0
    battery_voltage2: float = 0.0
    battery_current2: float = 0.0
    battery_remaining2: float = 100.0
    critical_voltage_alert: bool = False
    low_voltage_alert: bool = False
    gps_hdop: float = 99.0
    gps_fix_type2: int = 0
    gps_hdop2: float = 99.0
    failsafe: bool = False
    safety_active: bool = False
    connected: bool = True
    link_quality: float = 100.0
    # ── Home position (HOME_POSITION mesajından) ──
    home_lat: float = 0.0
    home_lon: float = 0.0
    home_alt: float = 0.0    # AMSL
    ekf_status: float = 0.0
    prearm_status: bool = False
    cpu_load: float = 0.0
    vibex: float = 0.0
    vibey: float = 0.0
    vibez: float = 0.0
    ground_alt: float = 0.0
    AOA: float = 0.0
    SSA: float = 0.0
    crit_AOA: float = 25.0
    crit_SSA: float = 30.0
    mode_changed_at: float = 0.0
    message: str = ""
    message_severity: int = 6
    low_groundspeed: bool = False
    low_airspeed: bool = False


@dataclass
class Enemy:
    team_id: int
    lat: float
    lon: float
    alt: float
    pitch: float
    heading: float
    roll: float
    speed: float
    age_diff: float = 0.0
    inside_cone: bool = False


@dataclass
class Hss:
    hss_id: int
    lat: float
    lon: float
    radius: float


@dataclass
class QrParams:
    max_alt: float = 100.0
    min_alt: float = 30.0
    speed: float = 20.0
    wind_dir: float = 270.0
    wind_speed: float = 5.0
    dive_angle: float = 45.0
    auto_wind: int = 0

    def to_dict(self) -> Dict[str, float]:
        return {
            "max_alt": self.max_alt,
            "min_alt": self.min_alt,
            "speed": self.speed,
            "wind_dir": self.wind_dir,
            "wind_speed": self.wind_speed,
            "dive_angle": self.dive_angle,
        }


@dataclass
class Waypoint:
    seq: int = 0
    cmd: int = 0
    frame: int = 0
    current: int = 0
    lat: float = 0.0
    lon: float = 0.0
    alt: float = 0.0
    param1: float = 0.0
    param2: float = 0.0
    param3: float = 0.0
    param4: float = 0.0


@dataclass
class IncomingCommsSummary:
    lines: List[str] = field(default_factory=list)
    timestamp_ms: int = 0

