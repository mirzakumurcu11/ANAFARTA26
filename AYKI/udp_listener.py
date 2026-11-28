import json
import select
import socket
import threading
import time
from typing import Dict, List

from app_state import AppState
from data_types import Enemy, Hss
from event_bus import EventBus


class UdpListener:
    """Enemy + HSS + QR telemetry listener (YKI companion system, UDP 37004).

    NOTE: In the standalone build the own-aircraft telemetry no longer arrives
    here.  It used to come from Mission Planner as JSON on `own_port` (37005);
    it is now decoded directly from MAVLink by ``vehicle_link.VehicleLink`` and
    published on the same EventBus signals.  ``own_port`` is still accepted for
    backward-compatible call sites but is intentionally unused — no socket is
    bound for it.
    """

    def __init__(
        self,
        state: AppState,
        event_bus: EventBus,
        own_port: int = 37005,  # accepted for back-compat; NOT bound (see note)
        enemy_port: int = 37004,
    ):
        self.state = state
        self.event_bus = event_bus
        self.own_port = own_port  # unused; kept so callers/config stay valid
        self.enemy_port = enemy_port

        self._running = False
        self._thread = None
        self._enemy_sock = None
        self._last_enemy_raw = "No packet yet."

    def _pretty_json_or_text(self, text: str) -> str:
        try:
            return json.dumps(json.loads(text), indent=2, ensure_ascii=True)
        except Exception:
            return text

    def _emit_incoming_snapshot(self) -> None:
        payload = "YKI -> QT ENEMY/HSS RX\n" + self._last_enemy_raw
        self.event_bus.incoming_comms_text.emit(payload)

    def rebind_ports(
        self,
        own_port: int | None = None,
        enemy_port: int | None = None,
    ) -> None:
        # own_port is ignored (own telemetry comes from VehicleLink now), but the
        # parameter is kept so existing callers (control_window) keep working.
        if own_port is not None:
            self.own_port = int(own_port)

        new_enemy = self.enemy_port if enemy_port is None else int(enemy_port)
        if new_enemy == self.enemy_port:
            return

        was_running = self._running
        if was_running:
            self.stop()

        self.enemy_port = new_enemy

        if was_running:
            self.start()

    def start(self) -> None:
        if self._running:
            return
        self._running = True

        self._enemy_sock = self._open_socket(self.enemy_port)

        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    @staticmethod
    def _open_socket(port: int):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", int(port)))
        sock.setblocking(False)
        return sock

    def stop(self) -> None:
        self._running = False

        if self._enemy_sock:
            try:
                self._enemy_sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            self._enemy_sock.close()
            self._enemy_sock = None

        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def close(self) -> None:
        self.stop()

    def cleanup(self) -> None:
        self.stop()

    def _loop(self) -> None:
        while self._running:
            try:
                if self._enemy_sock is None:
                    time.sleep(0.05)
                    continue
                readable, _, _ = select.select([self._enemy_sock], [], [], 0.25)
                for sock in readable:
                    data, _ = sock.recvfrom(65535)
                    text = data.decode("utf-8", errors="ignore").strip()
                    if not text:
                        continue
                    self._handle_enemy_packet(text)
            except Exception:
                continue

    def _handle_enemy_packet(self, text: str) -> None:
        self._last_enemy_raw = self._pretty_json_or_text(text)
        try:
            payload = json.loads(text)
        except Exception:
            self.event_bus.yki_json_in_text.emit("YKI -> QT ENEMY/HSS RX\n" + self._last_enemy_raw)
            self._emit_incoming_snapshot()
            return

        root = payload.get("data", payload) if isinstance(payload, dict) else {}
        enemy_raw = root.get("konumBilgileri", []) if isinstance(root, dict) else []
        hss_raw = root.get("hss_koordinat_bilgileri", []) if isinstance(root, dict) else []

        enemies: Dict[int, Enemy] = {}
        for item in enemy_raw:
            try:
                lat = float(item.get("iha_enlem", 0.0))
                lon = float(item.get("iha_boylam", 0.0))
                if abs(lat) < 1.0 and abs(lon) < 1.0:
                    continue
                team_id = int(item.get("takim_numarasi", -1))
                if team_id < 0:
                    continue

                enemies[team_id] = Enemy(
                    team_id=team_id,
                    lat=lat,
                    lon=lon,
                    alt=float(item.get("iha_irtifa", 0.0)),
                    pitch=float(item.get("iha_dikilme", 0.0)),
                    heading=float(item.get("iha_yonelme", 0.0)) % 360.0,
                    roll=float(item.get("iha_yatis", 0.0)),
                    speed=float(item.get("iha_hiz", item.get("iha_hizi", 0.0))),
                    age_diff=float(item.get("zaman_farki", 0.0)),
                )
            except Exception:
                continue

        hss_items: List[Hss] = []
        for item in hss_raw:
            try:
                hss_items.append(
                    Hss(
                        hss_id=int(item.get("id", 0)),
                        lat=float(item.get("hssEnlem", 0.0)),
                        lon=float(item.get("hssBoylam", 0.0)),
                        radius=float(item.get("hssYaricap", 0.0)),
                    )
                )
            except Exception:
                continue

        enemy_list = list(enemies.values())
        self.state.set_enemies(enemy_list)
        self.state.set_hss(hss_items)

        # ── Extract QR coordinates from YKI payload (nested QR_COORDS) ──────
        # YKI sends QR_COORDS = {QR_LAT, QR_LON, QR_SOURCE}. Arayüz modunda (1)
        # GUI koordinatın sahibi → YKI echo'su state.qr_lat/lon'u EZMEZ.
        qr_coords = root.get("QR_COORDS") if isinstance(root, dict) else None
        if isinstance(qr_coords, dict) and self.state.qr_source != 1:
            qr_lat = float(qr_coords.get("QR_LAT", 0.0) or 0.0)
            qr_lon = float(qr_coords.get("QR_LON", 0.0) or 0.0)
            if abs(qr_lat) > 0.0001 and abs(qr_lon) > 0.0001:
                if qr_lat != self.state.qr_lat or qr_lon != self.state.qr_lon:
                    self.state.qr_lat = qr_lat
                    self.state.qr_lon = qr_lon
                    # Sunucu modunda map + popup spinbox'ları anında güncellensin
                    self.event_bus.qr_coords_updated.emit(qr_lat, qr_lon)

        self.event_bus.enemies_updated.emit(enemy_list)
        self.event_bus.hss_updated.emit(hss_items)

        # ── Extract QR_MISSION_PLAN from YKI payload ────────────────────
        qr_plan = root.get("QR_MISSION_PLAN") if isinstance(root, dict) else None
        if isinstance(qr_plan, dict) and qr_plan:
            if qr_plan != self.state.qr_mission_plan:
                self.state.qr_mission_plan = qr_plan
                # QR overlay güncellensin — artık waypoint merge YOK
                self.event_bus.qr_mission_overlay_changed.emit()
                # GÖNDER sonrası: sarı preview overlay'ini de güncelle
                if getattr(self.state, "qr_show_published", False):
                    self.event_bus.qr_preview_ready.emit(qr_plan)

        self.event_bus.yki_json_in_text.emit("YKI -> QT ENEMY/HSS RX\n" + self._last_enemy_raw)
        self._emit_incoming_snapshot()
