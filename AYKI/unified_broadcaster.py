import json
import socket
import time
from typing import Dict

from PyQt6.QtCore import QObject, QTimer

from app_state import AppState
from event_bus import EventBus
from mode_manager import compute_mod_message


class UnifiedBroadcaster(QObject):
    def __init__(self, state: AppState, event_bus: EventBus):
        super().__init__()
        self.state = state
        self.event_bus = event_bus
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

        # Standalone modda uçak komutları (arm/mode/alt/speed/mission) artık
        # VehicleLink üzerinden doğrudan MAVLink ile gider — burada MP'ye
        # JSON komut GÖNDERİLMEZ. Bu broadcaster sadece YKI tarafını besler.
        # QR save anında hemen YKI'ye broadcast et
        self.event_bus.qr_saved.connect(self._on_qr_saved)

        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._broadcast_once)

    def start(self) -> None:
        if not self.timer.isActive():
            self.timer.start()

    def stop(self) -> None:
        if self.timer.isActive():
            self.timer.stop()

    def close(self) -> None:
        self.stop()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        self.sock.close()

    def _build_yki_payload(self) -> Dict:
        now_ms = int(time.time() * 1000)
        mod_msg = compute_mod_message(self.state)

        payload = {
            "MOD_MESAJI": mod_msg,
            "P_YAW_SERVO": int(self.state.virtual_p_yaw),
            "P_ALTITUDE_SERVO": int(self.state.virtual_p_alt),
            "P_SPEED_SERVO": int(self.state.virtual_p_spd),
            "I_YAW_SERVO": int(self.state.virtual_i_yaw),
            "I_ALTITUDE_SERVO": int(self.state.virtual_i_alt),
            "I_SPEED_SERVO": int(self.state.virtual_i_spd),
            "SPEED_MODE": int(self.state.intikal_speed_mode),
            "GCS_SPEED_MODE": int(getattr(self.state, "gcs_speed_mode", 0)),
            "GCS_SPEED_VALUE": float(getattr(self.state, "gcs_speed_value", 18.0)),
            "timestamp": now_ms,
        }

        if self.state.follow_active and self.state.followed_enemy_id is not None:
            payload["TARGET_ID"] = int(self.state.followed_enemy_id)
        else:
            payload["TARGET_ID"] = -1

        # YKI tarafi bu alani her pakette bekliyor; sadece save edilince icerik degisiyor.
        payload["QR_PARAMETRE"] = self.state.qr_params.to_dict()

        # QR_COORDS: YKI'nin listen_udp_localhost içinde özel olarak işlediği dict.
        # QR_SOURCE: 0=Bekleme, 1=Arayüz, 2=Sunucu.
        # Arayüz(1): kullanıcının seçtiği lat/lon YKI'ye gider → YKI plan hesaplar.
        # Sunucu(2): YKI sunucudan qr_koordinati çeker → GCS'ye geri yollar.
        # Bekleme(0): QR pasif — QR_COORDS PAKETE DAHİL EDİLMEZ (YKI'nın
        #   eski/last-known koordinatla yanlış plan hesaplamasını önler).
        qr_source = int(getattr(self.state, "qr_source", 0) or 0)
        if qr_source != 0:
            payload["QR_COORDS"] = {
                "QR_SOURCE": qr_source,
                "QR_LAT": float(getattr(self.state, "qr_lat", 0.0) or 0.0),
                "QR_LON": float(getattr(self.state, "qr_lon", 0.0) or 0.0),
            }

        # ── QR_CAMERA_CONFIG: her zaman dahil (bağımsız) ──────────────
        payload["QR_CAMERA_CONFIG"] = dict(getattr(self.state, "qr_camera_config", {}))

        # STANDBY_WAYPOINT: NONE modunda her zaman -1 (YKI karışmasın),
        # BEKLE modunda seçili WP neyse onu gönder.
        # selected_waypoint_seq state'te ASLA -1 yapılmaz; override sadece buradadır.
        if bool(getattr(self.state, "none_mode", False)):
            standby_wp = -1
        else:
            standby_wp = getattr(self.state, "selected_waypoint_seq", -1)
        payload["STANDBY_WAYPOINT"] = int(standby_wp) if standby_wp is not None and int(standby_wp) >= 0 else -1

        # KILITLENME_MOD: -1 = none, 0 = AUTO, 1 = MAN
        payload["KILITLENME_MOD"] = int(getattr(self.state, "kilitlenme_mod", -1))

        # ── Dynamic custom params (UI'dan + ile eklenen) ─────────────
        for p in self.state.custom_params:
            if isinstance(p, dict) and p.get("name"):
                payload[p["name"]] = float(p.get("value", 0))

        return payload

    def _on_qr_saved(self, _params: dict) -> None:
        """QR save anında YKI'ye hemen gönder."""
        self._broadcast_once()

    def _broadcast_once(self) -> None:
        if not self.timer.isActive():
            return
        yki_payload = self._build_yki_payload()
        yki_data = json.dumps(yki_payload, ensure_ascii=True).encode("utf-8")
        try:
            self.sock.sendto(yki_data, (self.state.broadcast_ip, int(self.state.broadcast_port)))
            if self.state.test_ip and int(self.state.test_port) > 0:
                self.sock.sendto(yki_data, (self.state.test_ip, int(self.state.test_port)))
        except OSError:
            pass  # socket closed during shutdown

        try:
            debug_text = "QT -> YKI\n" + json.dumps(yki_payload, indent=2, ensure_ascii=True)
            self.event_bus.outgoing_json_text.emit(debug_text)
        except RuntimeError:
            pass

