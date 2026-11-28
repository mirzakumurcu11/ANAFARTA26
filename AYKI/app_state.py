import json
import os
import time
from dataclasses import asdict
from typing import Dict, List, Optional

from data_types import Enemy, Hss, OwnAircraft, QrParams, Waypoint
from mission_params import MissionParams


class AppState:
    def __init__(self, config_path: str):
        self.config_path = config_path

        self.hss_visible = False
        self.none_mode = False       # NONE: MOD=4 + STANDBY_WAYPOINT=-1 (LAND/WP/fly-to override)
        self.bekle_mode = True       # BEKLE: MOD=4 + gerçek standby WP gönderir (normal idle)
        self.lock_enabled = False
        self.enemies_visible = True
        self.qr_mode = False
        self.follow_active = False
        self.broadcast_active = True
        self.autopan_active = True
        self.qr_lat = 0.0
        self.qr_lon = 0.0
        # QR koordinat kaynağı (QR_SOURCE): 0=Bekleme, 1=Arayüz, 2=Sunucu.
        # Tel/dosya formatı QR_COORDS={QR_LAT, QR_LON, QR_SOURCE} dict'i (state'te düz tutulur).
        self.qr_source = 0
        self.short_mod_force: Optional[int] = None
        self.follow_forced_short0 = False

        self.selected_enemy_id: Optional[int] = None
        self.followed_enemy_id: Optional[int] = None
        self.auto_target_enemy_id: Optional[int] = None  # YKI AUTO mod best_id
        self.enemy_in_cone = False
        self.enemy_ids_in_cone: List[int] = []

        # ── Battery voltage range (HUD yüzde hesabı için) ────────────
        self.battery_voltage_min: float = 21.0   # 6S LiPo empty
        self.battery_voltage_max: float = 25.2   # 6S LiPo full

        # ── Video auto-switch bitrate thresholds (kbps) ──────────────
        self.video_green_threshold: float = 1200.0
        self.video_yellow_threshold: float = 600.0

        self.cone_length = 100.0
        self.cone_fov = 72.5
        self.cone_back = 20.0
        self.trail_seconds = 10.0

        # ── INTIKAL params (sent to YKI in the broadcast JSON) ──
        self.intikal_speed_mode = 0      # 0 = UNLOCKED, 1 = LOCKED

        # ── GCS sabit-hız override (map+ SPD butonu → YKI GCS_SPEED_MODE/VALUE) ──
        self.gcs_speed_mode = 0          # 0 = kapalı, 1 = intikal+HSS'de sabit airspeed override
        self.gcs_speed_value = 18.0      # m/s — MODE 1 iken uygulanan sabit airspeed

        self.broadcast_ip = "127.0.0.1"
        self.broadcast_port = 37003
        self.mp_out_ip = "127.0.0.1"
        self.mp_out_port = 38004
        self.test_ip = ""
        self.test_port = 0
        self.own_listen_port = 37005   # legacy (MP own-state); unused in standalone
        self.enemy_listen_port = 37004
        self.hud_stream_port = 37666   # legacy (MP HUD JPEG); unused in standalone

        # ── Standalone MAVLink link (uçağa doğrudan UDP/MAVLink bağlantı) ──
        # pymavlink mavutil formatları: "udpin:0.0.0.0:14550" (GCS dinler),
        # "udpout:<ip>:<port>" / "tcp:<ip>:<port>" (GCS bağlanır), "COMx" + baud.
        self.mav_conn_string = "udpin:0.0.0.0:14550"
        self.mav_source_system = 255   # bu GCS'in MAVLink sysid'si
        # ── Hedef araç sysid'si (Mission Planner'daki cihaz seçimi gibi) ──
        # Aynı UDP/TCP/serial hattından farklı sysid'li telemetriler gelebilir
        # (uçak + anten tracker + mavproxy/mavrouter köprüsündeki diğerleri).
        # 0 = Otomatik (ilk gelen ARAÇ heartbeat'ine kilitlen). >0 = yalnız o
        # sysid'in telemetrisini dinle (harita zıplamasını önler).
        self.mav_target_system = 0

        # ── Ham MAVLink çıkış hedefleri (Mission Planner "Output" sekmesi gibi) ──
        # Uçaktan alınan MAVLink byte akışı, YKI JSON broadcast'inden BAĞIMSIZ
        # olarak, buradaki her aktif hedefe byte-perfect UDP ile iletilir.
        # Her öğe: {"label": str, "ip": str, "port": int, "enabled": bool}
        self.output_destinations: List[Dict] = []

        # ── Fence (saha sınırı) köşe koordinatları ─────────────────────
        # [[lat, lon], ...] — MAP+ FENCE popup'ında DRAW ile çizilir,
        # oturumlar arası kalıcıdır.
        self.fence_corners: List[List[float]] = []

        self.virtual_p_yaw = 220
        self.virtual_p_alt = 250
        self.virtual_p_spd = 320
        self.virtual_i_yaw = 1
        self.virtual_i_alt = 1
        self.virtual_i_spd = 1

        self.own_aircraft = OwnAircraft()
        self.enemies: Dict[int, Enemy] = {}
        self.hss_items: Dict[int, Hss] = {}
        self.qr_params = QrParams()
        self.last_saved_qr_params: Optional[QrParams] = None

        self.waypoints: List[dict] = []
        self.selected_waypoint_seq: int = -1  # düzenleme için seçili WP seq
        self.kilitlenme_mod: int = -1  # -1=none, 0=AUTO, 1=MAN
        self.mission_params = MissionParams()  # home/land/loiter mission params
        self.qr_mission_plan: Optional[dict] = None  # YKI QR_MISSION_PLAN
        self.qr_show_published = False  # harita overlay kaynağı: False=KAYDET lokal fake,
                                        # True=GÖNDER sonrası YKI'nin gerçek QR_MISSION_PLAN'ı
        # ── Harita overlay widget görünürlük toggle'ları (WIDGETS menüsü) ──
        self.widget_visibility: Dict[str, bool] = {
            "wind": True,
            "heading": True,
            "throttle": True,
            "altitude": True,
        }
        self.qr_camera_config: Dict[str, object] = {
            "DINAMIK_ROI_GOSTER": True,
            "SELECTED_CAM": "HQ_6MM_WIDE",
            "SEARCH_MARGIN": 1.8,
        }

        # ── Dynamic custom parameters (UI'dan + ile eklenir, YKI JSON'a dahil edilir) ──
        # Her öğe: {"name": "PARAM_ADI", "min": 0.0, "max": 100.0, "value": 50.0, "step": 1.0}
        self.custom_params: List[Dict] = []

        self.last_enemy_packet_ms = 0
        self.last_own_packet_ms = 0  # tracks when MP last sent own-state

        # ── HUD display units ─────────────────────────────────────────
        self.speed_unit: str = "m/s"
        self.alt_unit: str = "m"
        self.dist_unit: str = "m"

        self.load()

    def set_own_aircraft(self, own: OwnAircraft) -> None:
        if own.timestamp_ms <= 0:
            own.timestamp_ms = int(time.time() * 1000)
        self.own_aircraft = own
        self.last_own_packet_ms = int(time.time() * 1000)

    def set_enemies(self, enemies: List[Enemy]) -> None:
        self.enemies = {enemy.team_id: enemy for enemy in enemies}
        self.last_enemy_packet_ms = int(time.time() * 1000)

    def set_hss(self, hss_items: List[Hss]) -> None:
        self.hss_items = {item.hss_id: item for item in hss_items}

    def save_qr_params(self, params: QrParams) -> None:
        self.qr_params = params
        self.last_saved_qr_params = QrParams(**params.to_dict())

    def load(self) -> None:
        if not os.path.exists(self.config_path):
            return

        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)

            self.cone_length = float(cfg.get("cone_length", self.cone_length))
            self.cone_fov = float(cfg.get("cone_fov", self.cone_fov))
            self.cone_back = float(cfg.get("cone_back", self.cone_back))
            self.trail_seconds = float(cfg.get("trail_seconds", self.trail_seconds))

            self.intikal_speed_mode = int(cfg.get("speed_mode", cfg.get("intikal_speed_mode", self.intikal_speed_mode)))

            self.gcs_speed_mode = int(cfg.get("gcs_speed_mode", self.gcs_speed_mode))
            self.gcs_speed_value = float(cfg.get("gcs_speed_value", self.gcs_speed_value))

            self.broadcast_ip = str(cfg.get("broadcast_ip", self.broadcast_ip))
            self.broadcast_port = int(cfg.get("broadcast_port", self.broadcast_port))
            self.mp_out_ip = str(cfg.get("mp_out_ip", self.mp_out_ip))
            self.mp_out_port = int(cfg.get("mp_out_port", self.mp_out_port))
            self.test_ip = str(cfg.get("test_ip", self.test_ip))
            self.test_port = int(cfg.get("test_port", self.test_port))
            self.own_listen_port = int(cfg.get("own_listen_port", self.own_listen_port))
            self.hud_stream_port = int(cfg.get("hud_stream_port", self.hud_stream_port))
            self.enemy_listen_port = int(cfg.get("enemy_listen_port", self.enemy_listen_port))

            self.mav_conn_string = str(cfg.get("mav_conn_string", self.mav_conn_string))
            self.mav_source_system = int(cfg.get("mav_source_system", self.mav_source_system))
            self.mav_target_system = int(cfg.get("mav_target_system", self.mav_target_system))

            out_dests = cfg.get("output_destinations")
            if isinstance(out_dests, list):
                normalized = []
                for d in out_dests:
                    if not isinstance(d, dict):
                        continue
                    try:
                        port = int(d.get("port", 0))
                    except (TypeError, ValueError):
                        continue
                    ip = str(d.get("ip", "")).strip()
                    if not ip or not (1 <= port <= 65535):
                        continue
                    normalized.append({
                        "label": str(d.get("label", "")),
                        "ip": ip,
                        "port": port,
                        "enabled": bool(d.get("enabled", True)),
                    })
                self.output_destinations = normalized

            fence_raw = cfg.get("fence_corners")
            if isinstance(fence_raw, list):
                clean = []
                for c in fence_raw:
                    if isinstance(c, list) and len(c) == 2:
                        try:
                            clean.append([float(c[0]), float(c[1])])
                        except (TypeError, ValueError):
                            pass
                self.fence_corners = clean

            self.virtual_p_yaw = int(cfg.get("virtual_p_yaw", self.virtual_p_yaw))
            self.virtual_p_alt = int(cfg.get("virtual_p_alt", self.virtual_p_alt))
            self.virtual_p_spd = int(cfg.get("virtual_p_spd", self.virtual_p_spd))
            self.virtual_i_yaw = int(cfg.get("virtual_i_yaw", self.virtual_i_yaw))
            self.virtual_i_alt = int(cfg.get("virtual_i_alt", self.virtual_i_alt))
            self.virtual_i_spd = int(cfg.get("virtual_i_spd", self.virtual_i_spd))

            # ── Dynamic custom params ─────────────────────────────────
            cp = cfg.get("custom_params")
            if isinstance(cp, list):
                self.custom_params = cp
            self.selected_waypoint_seq = int(cfg.get("selected_waypoint_seq", -1))

            # ── Battery voltage range ─────────────────────────────────
            self.battery_voltage_min = float(cfg.get("battery_voltage_min", self.battery_voltage_min))
            self.battery_voltage_max = float(cfg.get("battery_voltage_max", self.battery_voltage_max))

            # ── Video bitrate thresholds ────────────────────────────
            self.video_green_threshold = float(cfg.get("video_green_threshold", self.video_green_threshold))
            self.video_yellow_threshold = float(cfg.get("video_yellow_threshold", self.video_yellow_threshold))

            # ── Widget visibility toggles ───────────────────────────
            wv = cfg.get("widget_visibility")
            if isinstance(wv, dict):
                for k in ("wind", "heading", "throttle", "altitude"):
                    if k in wv:
                        self.widget_visibility[k] = bool(wv[k])

            # QR_COORDS kasıtlı olarak dosyadan GERİ YÜKLENMEZ (ne qr_lat/qr_lon
            # ne de qr_source) — self.qr_lat/qr_lon/qr_source zaten __init__'te
            # 0.0/0.0/0 varsayılanında; restart'ta eski/durgun koordinatların
            # kazara mission-edit UI'da görünüp Sunucu/Arayüz modunun otomatik
            # aktifleşmesini engellemek için state DAİMA "Bekleme" ile başlar.

            qr_raw = cfg.get("last_qr_params")
            if isinstance(qr_raw, dict):
                allowed = set(QrParams.__dataclass_fields__.keys())
                normalized = {k: v for k, v in qr_raw.items() if k in allowed}
                self.last_saved_qr_params = QrParams(**normalized)
                self.qr_params = QrParams(**normalized)
        except Exception:
            pass

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.config_path), exist_ok=True)
        data = {
            "cone_length": self.cone_length,
            "cone_fov": self.cone_fov,
            "cone_back": self.cone_back,
            "trail_seconds": self.trail_seconds,
            "speed_mode": self.intikal_speed_mode,
            "gcs_speed_mode": self.gcs_speed_mode,
            "gcs_speed_value": self.gcs_speed_value,
            "broadcast_ip": self.broadcast_ip,
            "broadcast_port": self.broadcast_port,
            "mp_out_ip": self.mp_out_ip,
            "mp_out_port": self.mp_out_port,
            "test_ip": self.test_ip,
            "test_port": self.test_port,
            "own_listen_port": self.own_listen_port,
            "enemy_listen_port": self.enemy_listen_port,
            "hud_stream_port": self.hud_stream_port,
            "mav_conn_string": self.mav_conn_string,
            "mav_source_system": self.mav_source_system,
            "mav_target_system": self.mav_target_system,
            "output_destinations": self.output_destinations,
            "fence_corners": self.fence_corners,
            "virtual_p_yaw": self.virtual_p_yaw,
            "virtual_p_alt": self.virtual_p_alt,
            "virtual_p_spd": self.virtual_p_spd,
            "virtual_i_yaw": self.virtual_i_yaw,
            "virtual_i_alt": self.virtual_i_alt,
            "virtual_i_spd": self.virtual_i_spd,
            "QR_COORDS": {
                "QR_LAT": self.qr_lat,
                "QR_LON": self.qr_lon,
                "QR_SOURCE": self.qr_source,
            },
            "last_qr_params": self.last_saved_qr_params.to_dict() if self.last_saved_qr_params else None,
            "selected_waypoint_seq": self.selected_waypoint_seq,
            "custom_params": self.custom_params,
            "battery_voltage_min": self.battery_voltage_min,
            "battery_voltage_max": self.battery_voltage_max,
            "video_green_threshold": self.video_green_threshold,
            "video_yellow_threshold": self.video_yellow_threshold,
            "widget_visibility": dict(self.widget_visibility),
        }
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

