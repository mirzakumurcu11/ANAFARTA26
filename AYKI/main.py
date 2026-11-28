import os
import socket
import sys

# ── Map rendering ──────────────────────────────────────────────────────
# The MAP+ map is a native QPainter tile widget (Mission Planner / GMap.NET
# style) — no QtWebEngine, so no Chromium GPU flags, no black/white/flash,
# identical rendering on every machine.

from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QApplication

from app_fonts import UI_FONT_FAMILY, load_app_fonts
from app_state import AppState
from control_window import ControlWindow
from event_bus import EventBus
from servo_sender import ServoSender
from shutdown import (
    cleanup,
    install_exit_hooks,
    register,
    register_known_ports,
)
from caching_tile_server import TileServer
from paths import ensure_dirs
from theme import apply_app_theme
from tracking_backend import TrackingBackend
from udp_listener import UdpListener
from ui_scale import init_scale
from unified_broadcaster import UnifiedBroadcaster
from vehicle_link import VehicleLink
from video_manager import VideoManager


def app_config_path() -> str:
    base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, "config", "settings.json")


def main() -> int:
    # Install exit hooks BEFORE anything that can bind a port — that way
    # even if construction fails partway, what got bound gets released.
    install_exit_hooks()

    instance_lock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        instance_lock.bind(("127.0.0.1", 37993))
    except OSError:
        return 1
    register("instance_lock", instance_lock)

    # ── Ensure portable data directories exist (tiles/, recordings/) ──
    ensure_dirs()

    app = QApplication(sys.argv)
    # fonts/ içindeki .ttf'leri yükle ve uygulama genelinde varsayılan yap —
    # QSS/tema uygulanmadan ÖNCE olmalı ki 'Space Grotesk' çözülebilsin.
    load_app_fonts()
    app.setFont(QFont(UI_FONT_FAMILY, 10))
    init_scale(app)
    apply_app_theme(app)

    state = AppState(app_config_path())
    event_bus = EventBus()

    listener = UdpListener(
        state,
        event_bus,
        enemy_port=state.enemy_listen_port,
    )
    broadcaster = UnifiedBroadcaster(state, event_bus)

    # ── Direct MAVLink link to the aircraft (replaces Mission Planner) ──
    # Decodes telemetry -> own_aircraft_updated/waypoints_updated and turns
    # event_bus.mp_command_send commands into MAVLink (arm/mode/alt/speed/mission).
    vehicle_link = VehicleLink(
        state, event_bus,
        conn_string=state.mav_conn_string,
        gcs_sysid=state.mav_source_system,
    )
    event_bus.mp_command_send.connect(vehicle_link.on_command)
    # Kullanıcı upload dialog'unda iptal ederse → vehicle_link'e ilet
    event_bus.upload_cancel.connect(vehicle_link._on_upload_cancel)

    servo_sender = ServoSender(target_ip="127.0.0.1", target_port=37007)
    tracker = TrackingBackend(state, event_bus)
    video_manager = VideoManager(state=state)

    # ── Lokal tile proxy — MP'nin yaptığı gibi cache'le ──────────────
    # Tile'lar anafarta_pyqt/tiles/ altında {z}/{x}/{y}.png olarak
    # saklanır. Online'ken gezilen bölgeler otomatik cache'e düşer,
    # offline'ken cache'den okunur.
    tile_server = TileServer(port=8088)
    tile_server.start()

    control_window = ControlWindow(
        state, event_bus, listener, video_manager, vehicle_link,
    )

    # Register every long-lived resource — shutdown.cleanup() walks the
    # registry in dependency-aware order.
    register("state", state)
    register("udp_listener", listener)
    register("vehicle_link", vehicle_link)
    register("broadcaster", broadcaster)
    register("servo_sender", servo_sender)
    register("tracker", tracker)
    register("video_manager", video_manager)
    register("tile_server", tile_server)
    register("control_window", control_window)

    # Tell shutdown which UDP ports we expect to be free post-cleanup.
    # Used purely for diagnostics — prints a warning if any are leaked.
    register_known_ports([
        37993,                       # instance lock
        8088,                        # tile cache proxy
        int(state.enemy_listen_port),
        10025,                       # default video udpsrc port
        5425,
    ])

    listener.start()
    broadcaster.start()
    vehicle_link.start()

    app.aboutToQuit.connect(cleanup)

    control_window.show()

    try:
        return app.exec()
    finally:
        cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
