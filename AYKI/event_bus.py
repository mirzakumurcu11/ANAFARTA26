from PyQt6.QtCore import QObject, pyqtSignal


class EventBus(QObject):
    own_aircraft_updated = pyqtSignal(object)
    enemies_updated = pyqtSignal(list)
    hss_updated = pyqtSignal(list)
    state_changed = pyqtSignal(str)
    follow_toggled = pyqtSignal(bool, int)
    incoming_comms_text = pyqtSignal(str)
    outgoing_json_text = pyqtSignal(str)
    qr_saved = pyqtSignal(dict)
    follow_selection_received = pyqtSignal(bool, int)
    yki_json_in_text = pyqtSignal(str)
    mp_json_in_text = pyqtSignal(str)
    video_control_changed = pyqtSignal(str)

    # ── new: video popup/embed coordination ───────────────────────────
    # True  = video should be in the popup window
    # False = video should be embedded back in MAP+
    waypoints_updated = pyqtSignal(list)

    video_popup_requested = pyqtSignal(bool)

    # ── new: MP komut gönder (rescue vb.) ─────────────────────────────
    # dict örn: {"command": "rescue", "mode": 4, "altitude": 100.0}
    # NOT: Standalone modda bu komutlar VehicleLink tarafından doğrudan
    # MAVLink'e çevrilir (eskiden UDP/JSON ile MP'ye gidiyordu).
    mp_command_send = pyqtSignal(dict)

    # ── Standalone MAVLink link sinyalleri ────────────────────────────
    # Uçak bağlantı durumu (heartbeat var/yok) — HUD "NO LINK" bandı ve
    # footer/durum göstergeleri için.
    link_changed = pyqtSignal(bool)
    # Otopilottan gelen STATUSTEXT mesajları: (severity, text).
    # severity: 0=emergency ... 7=debug (MAV_SEVERITY). HUD mesaj akışı için.
    statustext = pyqtSignal(int, str)
    # GCS arayüzünün kendi ürettiği mesajlar (bağlan/koptu, health, vibe vb.).
    # severity: 3-6 (info/warning). Map+ "ARAYÜZ" panelinde gösterilir.
    interface_log = pyqtSignal(int, str)

    # ── QR önizleme: KAYDET ile yerel hesaplanan plan dict'i (None = temizle) ──
    qr_preview_ready = pyqtSignal(object)

    # ── QR koordinatı YKI'den güncellendi (Sunucu modu fetch'i) → (lat, lon) ──
    qr_coords_updated = pyqtSignal(float, float)

    # ── Görev yükleme ilerleme sinyalleri (Mission Planner tarzı dialog) ──
    # vehicle_link → MissionUploadDialog: (percent 0-100, status_text)
    upload_progress = pyqtSignal(int, str)
    # vehicle_link → map_plus_window: (success, message)
    upload_done = pyqtSignal(bool, str)
    # MissionUploadDialog → vehicle_link: kullanıcı iptal etti
    upload_cancel = pyqtSignal()

    # QR_MISSION_PLAN overlay değişti → map yeniden okusun
    qr_mission_overlay_changed = pyqtSignal()
