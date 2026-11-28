import time
from collections import deque
from datetime import datetime
from typing import Deque, List, Tuple

from PyQt6.QtCore import Qt, QTimer, QEvent
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from tile_map_widget import TileMapWidget
from app_state import AppState
from cone_math import compute_apex, is_enemy_inside_cone
from data_types import Enemy, Hss, OwnAircraft, Waypoint
from event_bus import EventBus
from geo_math import destination_point, distance_m, bearing_deg
from map_layers.cone_layer import ConeLayer
from map_layers.enemies_layer import EnemiesLayer
from map_layers.hss_layer import HssLayer
from map_layers.lines_layer import LinesLayer
from map_layers.own_aircraft_layer import OwnAircraftLayer
from map_layers.trails_layer import TrailsLayer
from mode_manager import (
    MODE_BEKLE, MODE_HSS, MODE_LOCK, MODE_NONE, MODE_QR,
    get_mode_state, set_mode_enabled, set_short_mod_force,
)
from video_popup import VideoPopupWindow
from video_section import VideoSection
from video_manager import VideoDisplayWidget
from hud_widget import HUDWidget
from altitude_side_widget import AltitudeSideWidget
from throttle_bar_widget import ThrottleBarWidget
from wind_widget import WindWidget
from heading_widget import HeadingWidget
from tcp_connect_dialog import TcpConnectDialog
from link_status_bar import LinkStatusBar
from shutdown import register as _shutdown_register
from ui_scale import scale, scale_pt
from mission_upload_dialog import MissionUploadDialog

# Fly-to hedefine bu mesafeye (m) girilince marker (daire+çizgi) temizlenir.
# Sabit kanat uçak hedefin etrafında WP_LOITER_RAD (~60m) yarıçapında döndüğü
# için eşik loiter yarıçapından biraz büyük tutulur ki uçak bölgeye varınca
# marker güvenilir şekilde kaybolsun. Gerekirse tek yerden ayarlanabilir.
FLY_TO_REACHED_M = 80.0

class _VResizeHandle(QWidget):
    """İnce, sürüklenebilir dikey kenar — sol mesaj panelinin genişliğini
    fare ile ayarlamak için. `on_resize(dx)` her fare hareketinde delta-x
    (px) ile çağrılır; çağıran taraf genişliği kendi clamp'iyle uygular."""

    def __init__(self, on_resize, parent=None):
        super().__init__(parent)
        self._on_resize = on_resize
        self._dragging = False
        self._last_x = 0.0
        self.setFixedWidth(scale(6))
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        self.setStyleSheet("background: #27272a;")

    def mousePressEvent(self, event):
        self._dragging = True
        self._last_x = event.globalPosition().x()
        event.accept()

    def mouseMoveEvent(self, event):
        if not self._dragging:
            return
        x = event.globalPosition().x()
        dx = x - self._last_x
        self._last_x = x
        if dx:
            self._on_resize(dx)
        event.accept()

    def mouseReleaseEvent(self, event):
        self._dragging = False
        event.accept()


class MapPlusWindow(QMainWindow):
    """Combined window: map (70 %) + video & telemetry (30 %), mode overlay."""

    def __init__(self, state: AppState, event_bus: EventBus,
                 video_manager, yki_client=None, parent=None):
        super().__init__(parent)
        self.state = state
        self.event_bus = event_bus
        self.video_manager = video_manager
        self.yki_client = yki_client  # TCP kontrolleri için
        self._video_popup = None  # popup window, created on demand

        self.setWindowTitle("ANAFARTA MAP+")
        self.resize(scale(int(parent.win_w)), scale(int(parent.win_h))) if parent else self.resize(scale(1920), scale(1080))

        # ── Own-trail state (deque: O(1) popleft, no list comprehension churn) ──
        from collections import deque
        self._own_trail: Deque[Tuple[int, float, float]] = deque(maxlen=2400)
        self._latest_own: Optional[OwnAircraft] = None  # son telemetri referansı
        self._autopan_active = True  # merkezleme açık
        self._wp_pending = False  # go-wp onayı bekleniyor mu?
        self._home_select_mode = False  # sağ tık "Set Home" → haritada seçim modu
        self._home_marker = None  # (lat, lon) — haritada gösterilen home işareti
        self._land_pending = False  # (artık timeout yok, event-driven)
        self._land_stage2_active = False
        self._land_stage2_target = 0
        self._land_stage2_alt = 0.0
        self._land_stage2_alt_pending = False  # AUTO teyit edilince change_alt gönder
        self._land_standby_target = 0
        self._dying = False
        self._last_qr_sent: Tuple[float, float] = (0.0, 0.0)
        self._wp_timer = QTimer(self)
        self._wp_timer.setSingleShot(True)
        self._wp_timer.timeout.connect(self._on_wp_confirm)
        self._land_timer = QTimer(self)  # (artık kullanılmıyor, uyumluluk için)
        self._read_wp_timer = QTimer(self)
        self._read_wp_timer.setSingleShot(True)
        self._read_wp_timer.timeout.connect(self._on_read_wp_confirm)
        # ── Fly-To (harita sağ tık → GUIDED goto) ────────────────────────
        # Akış: MOD 4'e geç → timeout (diğer script standby'a geçsin) →
        # GUIDED ile hedefe git. MOD 4'te kalır (WP/LAND ile aynı mantık).
        self._fly_to_pending = False
        self._fly_to_active = False  # harita hedef marker'ı (daire+çizgi) gösteriliyor mu?
        self._fly_to_target = None  # (lat, lon, alt)
        self._fly_to_timer = QTimer(self)
        self._fly_to_timer.setSingleShot(True)
        self._fly_to_timer.timeout.connect(self._on_fly_to_confirm)

        # ── Waypoint edit mode state ─────────────────────────────────────
        self._waypoint_edit_mode = False  # EDIT WP toggle
        self._selected_wp_seq = -1  # düzenleme için seçili WP seq
        self._last_wps_sent: list = []  # son gönderilen waypoint listesi (JS karşılaştırma)
        self._wp_edit_cache: dict = {}  # düzenlenen WP'nin geçici değerleri

        # ── WAYPOINT popup (read WP'leri sürükle/düzenle/araya ekle) ─────
        self._wpe_active = False          # WAYPOINT modu aktif mi?
        self._wpe_items: list = []        # düzenlenen mission'ın çalışma kopyası
        self._wpe_after_seq = 11          # DO_JUMP seq (eski sabit; artık _wpe_can_edit kullanılır)
        self._wpe_standby_seq = 5       # standby WP seq (DYNAMIC — _wpe_build_list günceller)

        # ── Mission edit mode (EDIT button in bottom overlay) ──────────
        self._mission_edit_mode = False   # EDIT tuşu aktif mi?
        self._mission_edit_sub = ""       # "home" / "loiter" / "qr" / "land" / ""
        self._prepared_items: list = []   # PREPARE ile oluşturulan WP listesi
        # QR popup: değişiklik beklemede mi (Kaydet'e basılmadı) + programatik
        # yükleme guard'ı (setValue/setCurrentIndex dirty tetiklemesin)
        self._qr_loading = False
        self._qr_dirty = False
        # Loiter alt/radius programatik yükleme guard'ı (setValue anında
        # commit tetiklemesin — bkz. _on_loiter_field_changed)
        self._me_loiter_loading = False

        # ── Central splitter ─────────────────────────────────────────────
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)  # sağ panel asla 0 genişliğe düşmesin
        self.setCentralWidget(split)

        # ── LEFT 70 % — map ──────────────────────────────────────────────
        map_panel = QWidget()
        map_layout = QVBoxLayout(map_panel)
        map_layout.setContentsMargins(0, 0, 0, 0)

        # ── Native QPainter tile map (Mission Planner / GMap.NET style) ──
        # Immediate-mode raster rendering: smooth pan/zoom on any machine,
        # no GPU/driver dependency, no WebEngine (black/white/flash gone).
        self.web_view = TileMapWidget(self)
        self.web_view.installEventFilter(self)  # track resize from splitter drag
        self.web_view.enemyClicked.connect(self._on_enemy_map_clicked)
        self.web_view.wpSelected.connect(self._on_wp_selected)
        self.web_view.mapClicked.connect(self._on_mission_land_clicked)
        self.web_view.qrSet.connect(self._on_qr_map_set)
        self.web_view.flyToRequested.connect(self._on_fly_to_requested)
        self.web_view.homeSetRequested.connect(self._on_home_set_requested)
        self.web_view.autopanOffRequested.connect(self._on_autopan_off)

        map_layout.addWidget(self.web_view)

        # ── Top bar overlay on map ───────────────────────────────────
        self.top_bar = self._build_top_bar()
        self.top_bar.setParent(self.web_view)
        self.top_bar.show()

        # ── Mode button overlay on map ───────────────────────────────────
        self.mode_overlay = self._build_mode_overlay()
        self.mode_overlay.setParent(self.web_view)
        self.mode_overlay.show()

        # ── Mission edit popup (above mode overlay, shown when EDIT active) ──
        self.mission_edit_popup = self._build_mission_edit_popup()
        self.mission_edit_popup.setParent(self.web_view)
        self.mission_edit_popup.hide()

        # ── WAYPOINT edit popup (WP listesi + WRITE, WAYPOINT ile açılır) ──
        self.waypoint_edit_popup = self._build_waypoint_edit_popup()
        self.waypoint_edit_popup.setParent(self.web_view)
        self.waypoint_edit_popup.hide()

        # ── Right-side tools overlay (trail, fence, standby) ─────────
        self.tools_panel = self._build_tools_panel()
        self.tools_panel.setParent(self.web_view)
        self.tools_panel.hide()  # üst bara taşındı, gizle

        # ── Left-side messages overlay (two collapsible sections) ───
        self.messages_panel = self._build_messages_panel()
        self.messages_panel.setParent(self.web_view)
        self.messages_panel.show()
        self.event_bus.statustext.connect(self._on_statustext_msg)
        self.event_bus.interface_log.connect(self._on_interface_log_msg)

        # ── Fence popup overlay ─────────────────────────────────────
        self._init_fence_popup()

        # ── Restore persisted fence (oturumlar arası kalıcı) ─────
        if self.state.fence_corners and len(self.state.fence_corners) >= 2:
            self._load_fence_corners(self.state.fence_corners)
            self.web_view.drawFence(self.state.fence_corners)

        # ── Altitude side-view overlay (bottom-left, above mode bar) ────
        self.alt_side = AltitudeSideWidget()
        self.alt_side.setParent(self.web_view)
        self.alt_side.setVisible(self.state.widget_visibility.get("altitude", True))

        # ── Throttle bar (left of altitude widget) ───────────────────────
        self.throttle_bar = ThrottleBarWidget()
        self.throttle_bar.setParent(self.web_view)
        self.throttle_bar.setVisible(self.state.widget_visibility.get("throttle", True))

        # ── Wind indicator (above altitude + throttle) ───────────────────
        self.wind_widget = WindWidget()
        self.wind_widget.setParent(self.web_view)
        self.wind_widget.setVisible(self.state.widget_visibility.get("wind", True))

        # ── Heading comparison compass (above wind) ──────────────────────
        self.heading_widget = HeadingWidget()
        self.heading_widget.setParent(self.web_view)
        self.heading_widget.setVisible(self.state.widget_visibility.get("heading", True))

        # ── Link status bar (4G/UBI/RFD/ELRS/CUAV — UDP 14660) ──────
        try:
            self.link_status = LinkStatusBar(self.state)
            self.link_status.setParent(self.web_view)
            self.link_status.show()
            self.link_status.start(14660)
        except Exception as e:
            print(f"[MAP+] LinkStatusBar init error: {e}")
            self.link_status = None

        # ── WIDGETS + PAN overlay (right edge, above altitude widget) ──
        self.pan_overlay = QWidget()
        self.pan_overlay.setStyleSheet("background: rgba(9,9,11,180); border: 1px solid #3F3F46;")
        pan_layout = QVBoxLayout(self.pan_overlay)
        pan_layout.setContentsMargins(2, 2, 2, 2); pan_layout.setSpacing(2)

        # WIDGETS button — opens popup menu for map overlay toggles
        self.widgets_btn = QPushButton("WGT")
        self.widgets_btn.setFixedSize(scale(44), scale(22))
        self.widgets_btn.setStyleSheet(
            f"QPushButton{{font-weight:700;font-size:{scale_pt(8)}pt;color:#7bd389;background:#0a1a0f;border:1px solid #7bd389;border-radius:0;padding:0 2px;}}"
            "QPushButton:hover{background:#0f2a1f;}")
        self.widgets_btn.clicked.connect(self._on_widgets_menu)
        pan_layout.addWidget(self.widgets_btn, alignment=Qt.AlignmentFlag.AlignHCenter)

        self.autopan_btn = QPushButton("PAN")
        self.autopan_btn.setCheckable(True); self.autopan_btn.setChecked(True)
        self.autopan_btn.setFixedSize(scale(44), scale(22))
        self.autopan_btn.setStyleSheet(
            f"QPushButton{{font-weight:700;font-size:{scale_pt(8.5)}pt;color:#e9c46a;background:#1a150a;border:1px solid #e9c46a;border-radius:0;padding:0 4px;}}"
            "QPushButton:hover{background:#2a1f0f;}"
            "QPushButton:checked{color:#fff;background:#3d2c0c;border:1px solid #ff4a4a;}")
        self.autopan_btn.clicked.connect(self._on_autopan_toggled)
        pan_layout.addWidget(self.autopan_btn, alignment=Qt.AlignmentFlag.AlignHCenter)
        self.pan_overlay.setParent(self.web_view)
        self.pan_overlay.show()

        split.addWidget(map_panel)

        # ── RIGHT 30 % — video + telemetry ───────────────────────────────
        right = QWidget()
        right.setMinimumWidth(scale(260))  # splitter'ın sağ paneli ezmesini engelle
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(8, 8, 8, 8)
        right_layout.setSpacing(8)

        # ── Video panel ──────────────────────────────────────────────
        # New layout: controls strip on top, display surface below.
        # The display widget is owned by VideoManager (shared with the
        # popup window).  When the user pops out, we swap a placeholder
        # into the host area; on re-embed, the display comes back.
        video_panel = QWidget(self)
        self._video_panel = video_panel  # surface recording için sakla
        video_layout = QVBoxLayout(video_panel)
        video_layout.setContentsMargins(0, 0, 0, 0)
        video_layout.setSpacing(4)

        self._video_section = VideoSection(
            self.video_manager, show_popup_toggle=True,
        )
        self._video_section.popup_requested.connect(self._on_video_popup_requested_local)
        video_layout.addWidget(self._video_section)

        # ── Video surface row: video host ─────────────────────────────
        # (Eski VideoInstrumentPanel KALDIRILDI: minyatür mod widget'ları
        #  artık yayında görünmez ve REC yüzey kaydına dahil EDİLMEZ.)
        video_row = QWidget(self)
        self._video_row = video_row  # surface recording için sakla
        video_row_layout = QHBoxLayout(video_row)
        video_row_layout.setContentsMargins(0, 0, 0, 0)
        video_row_layout.setSpacing(0)

        self._video_host = QWidget(self)
        self._video_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._video_host.setStyleSheet("background: #0d1117;")
        self._video_host_layout = QVBoxLayout(self._video_host)
        self._video_host_layout.setContentsMargins(0, 0, 0, 0)
        self._video_host_layout.setSpacing(0)
        video_row_layout.addWidget(self._video_host, 1)

        video_layout.addWidget(video_row, 1)

        # Park the shared display widget here by default.
        self._attach_display_to_host()

        # Native telemetry-driven HUD (replace old MP JPEG stream)
        self.hud_widget = HUDWidget(
            state=self.state,
            event_bus=self.event_bus,
        )
        _shutdown_register("hud_widget", self.hud_widget)

        # ── VIDEO & HUD — 50/50 ──────────────────────────────
        right_layout.addWidget(video_panel, 1)
        right_layout.addWidget(self.hud_widget, 1)

        # ── Telemetry strip (no frame, no title) ────────────────────
        val_style = f"font-size: {scale_pt(12)}pt; font-weight: 800;"
        tele = QWidget()
        tele_layout = QGridLayout(tele)
        tele_layout.setContentsMargins(4, 0, 4, 0)
        tele_layout.setHorizontalSpacing(14)
        tele_layout.setVerticalSpacing(1)

        self.lbl_mode = QLabel("--"); self.lbl_mode.setStyleSheet(val_style + "color: #e9c46a;")
        self.lbl_alt  = QLabel("-- m"); self.lbl_alt.setStyleSheet(val_style + "color: #e0e0e0;")
        self.lbl_gs   = QLabel("-- m/s"); self.lbl_gs.setStyleSheet(val_style + "color: #e0e0e0;")
        self.lbl_as   = QLabel("-- m/s"); self.lbl_as.setStyleSheet(val_style + "color: #a1a1aa;")
        self.lbl_lat  = QLabel("--"); self.lbl_lat.setStyleSheet(val_style + "color: #e0e0e0;")
        self.lbl_lon  = QLabel("--"); self.lbl_lon.setStyleSheet(val_style + "color: #e0e0e0;")

        tele_layout.addWidget(QLabel("MODE"), 0, 0); tele_layout.addWidget(self.lbl_mode, 1, 0)
        tele_layout.addWidget(QLabel("ALT"),  0, 1); tele_layout.addWidget(self.lbl_alt,  1, 1)
        tele_layout.addWidget(QLabel("GS"),   0, 2); tele_layout.addWidget(self.lbl_gs,   1, 2)
        tele_layout.addWidget(QLabel("AS"),   0, 3); tele_layout.addWidget(self.lbl_as,   1, 3)
        tele_layout.addWidget(QLabel("LAT"),  0, 4); tele_layout.addWidget(self.lbl_lat,  1, 4)
        tele_layout.addWidget(QLabel("LON"),  0, 5); tele_layout.addWidget(self.lbl_lon,  1, 5)
        for i in range(6):
            tele_layout.itemAtPosition(0, i).widget().setStyleSheet(f"font-size: {scale_pt(7)}pt; font-weight: 600; color: #71717a;")
        right_layout.addWidget(tele, 0)

        split.addWidget(right)
        split.setSizes([
            int(self.width() * 0.70),
            int(self.width() * 0.30),
        ])

        # ── Map layers ───────────────────────────────────────────────────
        self.own_layer = OwnAircraftLayer(self.web_view)
        self.enemies_layer = EnemiesLayer(self.web_view)
        self.lines_layer = LinesLayer(self.web_view)
        self.cone_layer = ConeLayer(self.web_view)
        self.trails_layer = TrailsLayer(self.web_view)
        self.hss_layer = HssLayer(self.web_view)

        self.event_bus.own_aircraft_updated.connect(self._on_own_updated)
        self.event_bus.enemies_updated.connect(self._on_enemies_updated)
        self.event_bus.hss_updated.connect(self._on_hss_updated)
        self.event_bus.state_changed.connect(self._on_state_changed)
        self.event_bus.video_popup_requested.connect(
            self._on_video_popup_requested)
        self.event_bus.waypoints_updated.connect(self._on_waypoints_updated)
        self.event_bus.qr_preview_ready.connect(self._on_qr_preview_ready)
        self.event_bus.qr_coords_updated.connect(self._on_qr_coords_updated)
        self.event_bus.upload_progress.connect(self._on_upload_progress)
        self.event_bus.upload_done.connect(self._on_upload_done)
        self.event_bus.qr_mission_overlay_changed.connect(self._update_qr_mission_overlay)
        self.event_bus.link_changed.connect(self._on_link_changed)

        # ── Surface (widget) recording: REC → panel+video birlikte kayıt ──
        self.video_manager.record_state_changed.connect(self._on_rec_state_for_surface)
        self.video_manager.surface_grab_needed.connect(self._on_surface_grab)

        # Periodic telemetry refresh
        self._tele_timer = QTimer(self)
        self._tele_timer.setInterval(500)
        self._tele_timer.timeout.connect(self._refresh_telemetry)
        self._tele_timer.start()

        # Initial button state sync
        self._sync_mode_buttons()

    # ── Mode overlay buttons ────────────────────────────────────────────

    # Button theme constants (blue gradient bg, red/green border, fits 44px overlay)
    BTN_ON_STYLE = (
        "QPushButton {"
        f" font-weight: 800; font-size: {scale_pt(8.5)}pt; padding:0px 6px;"
        " color: #7bd389;"
        " background: qlineargradient(x1:0,y1:0,x2:0,y2:1,"
        " stop:0 #0d3d5c, stop:0.5 #0a2f4a, stop:1 #071e33);"
        " border: 2px solid #7bd389; border-radius: 0px;"
        "}"
        "QPushButton:hover {"
        " background: qlineargradient(x1:0,y1:0,x2:0,y2:1,"
        " stop:0 #124a6e, stop:0.5 #0f3a5c, stop:1 #0c2845);"
        "}"
    )
    BTN_OFF_STYLE = (
        "QPushButton {"
        f" font-weight: 800; font-size: {scale_pt(8.5)}pt; padding:0px 6px;"
        " color: #ef476f;"
        " background: qlineargradient(x1:0,y1:0,x2:0,y2:1,"
        " stop:0 #0d3d5c, stop:0.5 #0a2f4a, stop:1 #071e33);"
        " border: 2px solid #ef476f; border-radius: 0px;"
        "}"
        "QPushButton:hover {"
        " background: qlineargradient(x1:0,y1:0,x2:0,y2:1,"
        " stop:0 #124a6e, stop:0.5 #0f3a5c, stop:1 #0c2845);"
        "}"
    )

    # EDIT/SEND/PAN ortak stili — on/off (checked/unchecked) ayni renk semasi.
    # off  : altin (#e9c46a) yazi+cerceve, koyu altin bg
    # on   : beyaz yazi, kahve bg, kirmizi cerceve
    # disabled (sadece SEND, edit kapaliyken): gri/sönük
    EDIT_BTN_STYLE = (
        "QPushButton {"
        f" font-weight: 700; font-size: {scale_pt(8)}pt; padding:0px 5px;"
        " color: #e9c46a; background: #1a150a;"
        " border: 1px solid #e9c46a; border-radius: 0px;"
        "}"
        "QPushButton:hover { background: #2a1f0f; }"
        "QPushButton:checked {"
        " color: #ffffff; background: #3d2c0c;"
        " border: 1px solid #ff4a4a;"
        "}"
        "QPushButton:disabled {"
        " color: #3f3f46; background: #09090b;"
        " border: 1px solid #3f3f46;"
        "}"
    )

    def _build_mode_overlay(self) -> QWidget:
        wrap = QWidget()
        wrap.setStyleSheet("background: rgba(9,9,11,220); border-top: 2px solid #3F3F46;")
        layout = QHBoxLayout(wrap)
        layout.setContentsMargins(12, 4, 12, 4)
        layout.setSpacing(16)

        for code in [0, 1]:
            btn = QPushButton(f"{code} OFF")
            btn.setCheckable(True)
            btn.setFixedSize(scale(112), scale(32))  # thinner, fits overlay strip
            btn.setStyleSheet(self.BTN_OFF_STYLE)
            btn.clicked.connect(lambda checked, c=code: self._on_short_clicked(c, checked))
            self.__dict__[f"_short_btn_{code}"] = btn
            layout.addWidget(btn)

        # 4x gap between short-mod group and mode group
        layout.addSpacing(64)

        modes = [
            (MODE_LOCK, "YOLO - 0/1"),
            (MODE_QR, "QR - 2"),
            (MODE_HSS, "HSS - 3"),
            (MODE_BEKLE, "BEKLE - 4"),
            (MODE_NONE, "NONE - 4"),
        ]
        for mode, title in modes:
            item = QWidget()
            item_layout = QHBoxLayout(item)
            item_layout.setContentsMargins(0, 0, 0, 0)
            item_layout.setSpacing(2)

            btn = QPushButton(title)
            btn.setCheckable(True)
            btn.setFixedSize(scale(128), scale(32))
            btn.setStyleSheet(self.BTN_OFF_STYLE)
            if mode == MODE_LOCK:
                btn.clicked.connect(lambda checked, m=mode: self._on_yolo_toggle(m, checked))
            elif mode == MODE_QR:
                btn.clicked.connect(lambda checked, m=mode: self._on_qr_toggle(m, checked))
            else:
                btn.clicked.connect(lambda checked, m=mode: self._on_mode_clicked(m, checked))
            self.__dict__[f"_mode_btn_{mode}"] = btn
            item_layout.addWidget(btn)

            # YOLO butonunun yanına MANUEL/AUTO popup
            if mode == MODE_LOCK:
                popup_wrap = QWidget()
                popup_wrap.setStyleSheet("background: transparent;")
                popup_layout = QHBoxLayout(popup_wrap)  # yan yana
                popup_layout.setContentsMargins(0, 0, 0, 0)
                popup_layout.setSpacing(2)
                popup_wrap.setVisible(False)  # YOLO açılınca görünür

                self.yolo_manuel_btn = QPushButton("MANUEL")
                self.yolo_manuel_btn.setFixedSize(scale(90), scale(32))
                self.yolo_manuel_btn.setStyleSheet(
                    f"QPushButton {{ font-weight: 700; font-size: {scale_pt(8.5)}pt;"
                    " color: #a1a1aa; background: #18181b;"
                    " border: 1px solid #3f3f46; border-radius: 3px; padding:2px 8px; }"
                    "QPushButton:hover { background: #27272a; }"
                    "QPushButton:checked {"
                    " color: #ffffff; background: #3d0c0c;"
                    " border: 1px solid #ff4a4a; }"
                )
                self.yolo_manuel_btn.setCheckable(True)
                self.yolo_manuel_btn.clicked.connect(lambda: self._on_kilitlenme_clicked(1))
                popup_layout.addWidget(self.yolo_manuel_btn)

                self.yolo_auto_btn = QPushButton("AUTO")
                self.yolo_auto_btn.setFixedSize(scale(90), scale(32))
                self.yolo_auto_btn.setStyleSheet(
                    f"QPushButton {{ font-weight: 700; font-size: {scale_pt(8.5)}pt;"
                    " color: #a1a1aa; background: #18181b;"
                    " border: 1px solid #3f3f46; border-radius: 3px; padding:2px 8px; }"
                    "QPushButton:hover { background: #27272a; }"
                    "QPushButton:checked {"
                    " color: #ffffff; background: #0d3d5c;"
                    " border: 1px solid #7bd389; }"
                )
                self.yolo_auto_btn.setCheckable(True)
                self.yolo_auto_btn.clicked.connect(lambda: self._on_kilitlenme_clicked(0))
                popup_layout.addWidget(self.yolo_auto_btn)

                self._yolo_popup_wrap = popup_wrap
                item_layout.addWidget(popup_wrap)

            layout.addWidget(item)

        layout.addStretch()

        # ── WAYPOINT button (read WP'leri düzenle) ─────────────────────
        self.waypoint_edit_btn = QPushButton("WAYPOINT")
        self.waypoint_edit_btn.setCheckable(True)
        self.waypoint_edit_btn.setFixedSize(scale(96), scale(32))
        self.waypoint_edit_btn.setStyleSheet(
            "QPushButton {"
            f" font-weight: 800; font-size: {scale_pt(8.5)}pt;"
            " color: #7bd389;"
            " background: qlineargradient(x1:0,y1:0,x2:0,y2:1,"
            " stop:0 #0c3d1a, stop:0.5 #0a2f14, stop:1 #071e0d);"
            " border: 2px solid #7bd389; border-radius: 0px;"
            "}"
            "QPushButton:hover {"
            " background: qlineargradient(x1:0,y1:0,x2:0,y2:1,"
            " stop:0 #126e3a, stop:0.5 #0f5c2f, stop:1 #0c3d1a);"
            "}"
            "QPushButton:checked {"
            " color: #ff4a4a; border: 2px solid #ff4a4a;"
            " background: qlineargradient(x1:0,y1:0,x2:0,y2:1,"
            " stop:0 #3d0c0c, stop:0.5 #2f0a0a, stop:1 #1e0707);"
            "}"
        )
        self.waypoint_edit_btn.clicked.connect(self._on_waypoint_edit_toggled)
        layout.addWidget(self.waypoint_edit_btn)

        # ── EDIT (mission) button (far right of bottom overlay) ─────────
        self.mission_edit_btn = QPushButton("EDIT")
        self.mission_edit_btn.setCheckable(True)
        self.mission_edit_btn.setFixedSize(scale(80), scale(32))
        self.mission_edit_btn.setStyleSheet(
            "QPushButton {"
            f" font-weight: 800; font-size: {scale_pt(8.5)}pt;"
            " color: #e9c46a;"
            " background: qlineargradient(x1:0,y1:0,x2:0,y2:1,"
            " stop:0 #3d2c0c, stop:0.5 #2f1f0a, stop:1 #1e1207);"
            " border: 2px solid #e9c46a; border-radius: 0px;"
            "}"
            "QPushButton:hover {"
            " background: qlineargradient(x1:0,y1:0,x2:0,y2:1,"
            " stop:0 #6e4a12, stop:0.5 #5c3d0f, stop:1 #3d2c0c);"
            "}"
            "QPushButton:checked {"
            " color: #ff4a4a;"
            " border: 2px solid #ff4a4a;"
            " background: qlineargradient(x1:0,y1:0,x2:0,y2:1,"
            " stop:0 #3d0c0c, stop:0.5 #2f0a0a, stop:1 #1e0707);"
            "}"
        )
        self.mission_edit_btn.clicked.connect(self._on_mission_edit_toggled)
        layout.addWidget(self.mission_edit_btn)

        return wrap

    # ── Mission edit popup (Home / Loiter / QR / Land + Params + Prepare / Write) ──

    def _build_mission_edit_popup(self) -> QWidget:
        """Popup shown above the mode overlay when EDIT is active."""
        popup = QWidget()
        popup.setObjectName("missionEditPopup")
        popup.setStyleSheet(
            "QWidget#missionEditPopup {"
            " background: rgba(9,9,11,240);"
            " border: 2px solid #e9c46a;"
            "}"
        )
        popup.setFixedSize(scale(580), scale(620))

        root = QVBoxLayout(popup)
        root.setContentsMargins(10, 6, 10, 6)
        root.setSpacing(4)

        title = QLabel("MISSION EDIT")
        title.setStyleSheet(
            f"color: #e9c46a; font-size: {scale_pt(11)}pt; font-weight: 900;"
            " background: transparent;"
        )
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(title)

        # ── Sub-mode buttons row ──────────────────────────────────────
        sub_row = QHBoxLayout()
        sub_row.setSpacing(5)
        btn_style = (
            f"QPushButton {{ font-weight: 700; font-size: {scale_pt(8)}pt;"
            " color: #a1a1aa; background: #18181b;"
            " border: 1px solid #3f3f46; border-radius: 0px; padding: 1px 5px; }"
            "QPushButton:hover { background: #27272a; color: #fff; }"
            "QPushButton:checked { color: #fff; background: #3d2c0c; border: 1px solid #e9c46a; }"
        )
        for sub, label in [("takeoff","🛫 TAKEOFF"),("loiter","🔄 LOITER"),("qr","🎯 QR"),("land","⬇ LAND")]:
            btn = QPushButton(label)
            btn.setCheckable(True); btn.setFixedHeight(scale(28))
            btn.setStyleSheet(btn_style)
            btn.clicked.connect(lambda checked, s=sub: self._on_mission_sub_clicked(s))
            self.__dict__[f"_me_{sub}_btn"] = btn
            sub_row.addWidget(btn)
        root.addLayout(sub_row)

        # ── Global WP Radius (tüm NAV_WAYPOINT'lere uygulanır — PREPARE
        # beklemeden anında commit edilir; her sub-tab'da her zaman görünür) ──
        wpr_style = f"QDoubleSpinBox{{color:#fff;background:#18181b;border:1px solid #3f3f46;font-size:{scale_pt(9)}pt;padding:2px 4px;}}"
        wpr_row = QWidget(); wpr_row.setStyleSheet("background:transparent;")
        wprl = QHBoxLayout(wpr_row); wprl.setContentsMargins(0, 0, 0, 0); wprl.setSpacing(3)
        wpr_lbl = QLabel("WP Radius:")
        wpr_lbl.setStyleSheet(f"color:#a1a1aa;font-size:{scale_pt(9)}pt;font-weight:700;background:transparent;")
        wprl.addWidget(wpr_lbl)
        self._me_wp_radius = QDoubleSpinBox()
        self._me_wp_radius.setRange(1, 500); self._me_wp_radius.setSuffix(" m")
        self._me_wp_radius.setValue(self.state.mission_params.wp_accept_radius)
        self._me_wp_radius.setFixedWidth(scale(110))
        self._me_wp_radius.setStyleSheet(wpr_style)
        self._me_wp_radius.valueChanged.connect(self._on_wp_radius_changed)
        wprl.addWidget(self._me_wp_radius)
        wprl.addStretch()
        root.addWidget(wpr_row)

        self._me_coord_row = QWidget(); self._me_coord_row.setStyleSheet("background:transparent;")
        crl = QHBoxLayout(self._me_coord_row); crl.setContentsMargins(0,0,0,0)
        self._me_coord_label = QLabel(""); crl.addWidget(self._me_coord_label); crl.addStretch()
        self._me_coord_row.setVisible(False); root.addWidget(self._me_coord_row)

        # ── Loiter row (alt + radius) ──────────────────────────────────
        spin_style = f"QDoubleSpinBox{{color:#fff;background:#18181b;border:1px solid #3f3f46;font-size:{scale_pt(9)}pt;padding:2px 4px;}}"
        self._me_loiter_row = QWidget(); self._me_loiter_row.setStyleSheet("background:transparent;")
        lol = QHBoxLayout(self._me_loiter_row); lol.setContentsMargins(0,0,0,0); lol.setSpacing(3)
        for lbl_text, suf, rng, default in [("Alt:"," m",(0,5000),100.0),("Radius:"," m",(1,5000),100.0)]:
            lb=QLabel(lbl_text); lb.setStyleSheet(f"color:#a1a1aa;font-size:{scale_pt(9)}pt;font-weight:700;background:transparent;")
            lol.addWidget(lb)
            sp=QDoubleSpinBox(); sp.setRange(*rng); sp.setSuffix(suf); sp.setValue(default); sp.setFixedWidth(scale(110))
            sp.setStyleSheet(spin_style)
            sp.valueChanged.connect(self._on_loiter_field_changed)
            if "Alt" in lbl_text: self._me_loiter_alt=sp
            else: self._me_loiter_radius=sp
            lol.addWidget(sp)
        lol.addStretch(); self._me_loiter_row.setVisible(False); root.addWidget(self._me_loiter_row)

        # ── QR row: kaynak seçici + elle lat/lon girişi ─────────────────
        # Kaynak (QR_SOURCE): 0=Bekleme, 1=Arayüz, 2=Sunucu. Lat/Lon + harita
        # düzenleme yalnızca Arayüz(1) modunda aktif.
        self._me_qr_row = QWidget(); self._me_qr_row.setStyleSheet("background:transparent;")
        qrl = QHBoxLayout(self._me_qr_row); qrl.setContentsMargins(0,0,0,0); qrl.setSpacing(3)
        _kl = QLabel("Kaynak:"); _kl.setStyleSheet(f"color:#a1a1aa;font-size:{scale_pt(9)}pt;font-weight:700;background:transparent;")
        qrl.addWidget(_kl)
        self._me_qr_source = QComboBox(); self._me_qr_source.addItems(["Bekleme", "Arayüz", "Sunucu"])
        self._me_qr_source.setFixedWidth(scale(96)); self._me_qr_source.setStyleSheet(spin_style)
        self._me_qr_source.currentIndexChanged.connect(self._on_qr_source_changed_popup)
        qrl.addWidget(self._me_qr_source)
        for lbl_text in ("Lat:", "Lon:"):
            lb=QLabel(lbl_text); lb.setStyleSheet(f"color:#a1a1aa;font-size:{scale_pt(9)}pt;font-weight:700;background:transparent;")
            qrl.addWidget(lb)
            sp=QDoubleSpinBox(); sp.setDecimals(7); sp.setRange(-180.0,180.0); sp.setValue(0.0); sp.setFixedWidth(scale(110))
            sp.setStyleSheet(spin_style)
            sp.valueChanged.connect(self._on_qr_field_changed)
            if "Lat" in lbl_text: self._me_qr_lat=sp
            else: self._me_qr_lon=sp
            qrl.addWidget(sp)
        # Çok amaçlı Kaydet: kaynak + (Arayüz'de) koordinatı birlikte commit eder.
        self._me_qr_save_btn = QPushButton("KAYDET")
        self._me_qr_save_btn.setFixedSize(scale(96), scale(26))
        self._me_qr_save_btn.clicked.connect(self._on_qr_save)
        qrl.addWidget(self._me_qr_save_btn)
        qrl.addStretch(); self._me_qr_row.setVisible(False); root.addWidget(self._me_qr_row)
        self._set_qr_dirty(False)

        # ── Parameters: grouped — TAKEOFF + LANDING ────────────────────
        spin_h = scale(24); spin_w = scale(108)
        def _spn(rng, val, suf="", dec=0, w=spin_w):
            s = QDoubleSpinBox(); s.setRange(*rng); s.setValue(val); s.setDecimals(dec)
            s.setSuffix(suf); s.setFixedHeight(spin_h); s.setFixedWidth(w)
            s.setStyleSheet(spin_style); return s
        def _lbl(t): l=QLabel(t); l.setStyleSheet(f"color:#a1a1aa;font-size:{scale_pt(8)}pt;font-weight:600;background:transparent;"); return l

        mp = self.state.mission_params
        self._me_param_spins = {}

        # ── Helper: add a labelled spin to a grid, register key ────────
        def _add_param(grid, row, col, label, key, val, rng, suf=" m", dec=0):
            grid.addWidget(_lbl(label), row, col*2)
            sp = _spn(rng, val, suf, dec)
            grid.addWidget(sp, row, col*2+1)
            self._me_param_spins[key] = sp
            return sp

        # ── TAKEOFF section ────────────────────────────────────────────
        takeoff_group = QGroupBox("TAKEOFF  (Kalkış Üçgeni)")
        takeoff_group.setStyleSheet(
            f"QGroupBox{{color:#7bd389;font-size:{scale_pt(9)}pt;font-weight:700;border:1px solid #3f3f46;padding-top:12px;margin-top:4px;}}"
            "QGroupBox::title{subcontrol-origin:margin;left:8px;}"
        )
        tko_grid = QGridLayout(takeoff_group)
        tko_grid.setHorizontalSpacing(10); tko_grid.setVerticalSpacing(2)

        _add_param(tko_grid, 0, 0, "Kalkış Mesafesi", "wp_dist",    mp.first_wp_dist,                (0,5000))
        _add_param(tko_grid, 0, 1, "Kalkış İrtifası", "wp_alt",     mp.first_wp_alt,                 (0,5000))
        _add_param(tko_grid, 1, 0, "Üçgen Taban",     "tri_base",   mp.first_triangle_base,          (0,5000))
        _add_param(tko_grid, 1, 1, "Üçgen Uzunluk",   "tri_height", mp.first_triangle_height,        (0,5000))
        _add_param(tko_grid, 2, 0, "Geçiş İrtifası",  "trans_alt",  mp.first_triangle_transaction_alt,(0,5000))
        _add_param(tko_grid, 2, 1, "Çıkış İrtifası",  "exit_alt",   mp.first_triangle_exit_alt,       (0,5000))
        root.addWidget(takeoff_group)

        # ── LANDING section ────────────────────────────────────────────
        land_group = QGroupBox("LANDING  (İniş Üçgeni)")
        land_group.setStyleSheet(
            f"QGroupBox{{color:#ef476f;font-size:{scale_pt(9)}pt;font-weight:700;border:1px solid #3f3f46;padding-top:12px;margin-top:4px;}}"
            "QGroupBox::title{subcontrol-origin:margin;left:8px;}"
        )
        lnd_grid = QGridLayout(land_group)
        lnd_grid.setHorizontalSpacing(10); lnd_grid.setVerticalSpacing(2)

        _add_param(lnd_grid, 0, 0, "İniş Mesafesi",    "land_dist",   mp.land_distance,                  (0,5000))
        _add_param(lnd_grid, 0, 1, "İniş İrtifası",    "land_wp_alt", mp.land_wp_alt,                    (0,5000))
        _add_param(lnd_grid, 1, 0, "Pist Eşik Mesaf.", "runway_dist", mp.runway_dist,                    (0,5000))
        _add_param(lnd_grid, 1, 1, "Üçgen Taban",      "l_tri_base",  mp.land_triangle_base,             (0,5000))
        _add_param(lnd_grid, 2, 0, "Üçgen Uzunluk",    "l_tri_height",mp.land_triangle_height,           (0,5000))
        _add_param(lnd_grid, 2, 1, "Çıkış İrtifası",   "l_exit_alt",  mp.land_triangle_loiter_exit_alt,  (0,5000))
        _add_param(lnd_grid, 3, 0, "Geçiş İrtifası",   "l_trans_alt", mp.land_triangle_transaction_alt,  (0,5000))
        root.addWidget(land_group)

        root.addStretch()

        # ── Prepare + Write buttons ────────────────────────────────────
        bottom_row = QHBoxLayout(); bottom_row.setSpacing(8)
        self._me_status = QLabel(""); bottom_row.addWidget(self._me_status, 1)
        self._me_status.setStyleSheet(f"color:#a1a1aa;font-size:{scale_pt(8)}pt;font-weight:600;background:transparent;")

        self._me_prepare_btn = QPushButton("PREPARE")
        self._me_prepare_btn.setFixedSize(scale(90), scale(30))
        self._me_prepare_btn.setStyleSheet(
            f"QPushButton{{font-weight:800;font-size:{scale_pt(9)}pt;color:#fff;background:#0d3d5c;border:2px solid #e9c46a;padding:0 6px;}}"
            "QPushButton:hover{background:#124a6e;}"
        )
        self._me_prepare_btn.clicked.connect(self._on_prepare)
        bottom_row.addWidget(self._me_prepare_btn)

        self._me_write_btn = QPushButton("WRITE")
        self._me_write_btn.setFixedSize(scale(90), scale(30))
        self._me_write_btn.setEnabled(False)
        self._me_write_btn.setStyleSheet(
            f"QPushButton{{font-weight:800;font-size:{scale_pt(9)}pt;color:#fff;background:#1a2a1a;border:2px solid #7bd389;padding:0 6px;}}"
            "QPushButton:hover{background:#2a4a2a;}"
            "QPushButton:disabled{color:#3f3f46;background:#09090b;border:1px solid #3f3f46;}"
        )
        self._me_write_btn.clicked.connect(self._on_write)
        bottom_row.addWidget(self._me_write_btn)

        root.addLayout(bottom_row)
        return popup

    def _on_mission_edit_toggled(self, checked: bool) -> None:
        """EDIT butonuna basılınca mission edit modunu aç/kapat."""
        if checked:
            self._mission_edit_mode = True
            self._mission_edit_sub = ""
            self._prepared_items = []
            self._update_mission_edit_ui()
            self._position_mission_edit_popup()
            self.mission_edit_popup.show()
            self.mission_edit_popup.raise_()
            # Haritada sadece own aircraft görünsün
            self.web_view.startMissionEdit(); self.web_view.setEditVisibility(True)
            # Takeoff/Land marker'larını göster
            mp = self.state.mission_params
            self.web_view.updateTakeoffMarker(mp.takeoff_lat, mp.takeoff_lon)
            self.web_view.updateLandMarker(mp.land_lat, mp.land_lon)
        else:
            self._mission_edit_mode = False
            self._mission_edit_sub = ""
            self._prepared_items = []
            self._update_mission_edit_ui()
            self.mission_edit_popup.hide()
            self.web_view.stopMissionEdit(); self.web_view.setEditVisibility(False)
            if self._last_wps_sent:
                self.web_view.setWaypoints(self._last_wps_sent)

    def _on_mission_sub_clicked(self, sub: str) -> None:
        """Bir alt mod seçildi (home/loiter/qr/land). Loiter = haritaya tıkla."""
        if self._mission_edit_sub == sub:
            self._mission_edit_sub = ""
        else:
            self._mission_edit_sub = sub
        self._update_mission_edit_ui()
        self.web_view.setMissionEditSub(self._mission_edit_sub)
        # Sürüklenebilir QR marker'ı: Arayüz'de state'teki koordinatı göster,
        # diğer modlarda temizle. QR sekmesinden çıkınca da temizle.
        if self._mission_edit_sub == "qr":
            if int(getattr(self.state, "qr_source", 0) or 0) == 1:
                qlat = float(getattr(self.state, "qr_lat", 0.0) or 0.0)
                qlon = float(getattr(self.state, "qr_lon", 0.0) or 0.0)
                if abs(qlat) > 1e-9 and abs(qlon) > 1e-9:
                    self.web_view.updateQrEditMarker(qlat, qlon)
            else:
                self.web_view.clearQrEditMarker()
        else:
            self.web_view.clearQrEditMarker()

    def _update_mission_edit_ui(self) -> None:
        """Mission edit popup içindeki buton ve alanları güncelle."""
        sub = self._mission_edit_sub
        for s in ["takeoff","loiter","qr","land"]:
            btn = getattr(self, f"_me_{s}_btn", None)
            if btn: btn.setChecked(sub == s)

        self._me_loiter_row.setVisible(sub == "loiter")
        self._me_qr_row.setVisible(sub == "qr")
        self._me_coord_row.setVisible(sub in ("takeoff","land"))

        mp = self.state.mission_params
        coord_style = f"color:#e9c46a;font-size:{scale_pt(9)}pt;font-weight:700;background:#18181b;padding:3px 8px;border:1px solid #3f3f46;"

        if sub == "takeoff":
            self._me_coord_label.setText(f"Takeoff: {mp.takeoff_lat:.7f}, {mp.takeoff_lon:.7f}  (click)")
            self._me_coord_label.setStyleSheet(coord_style.replace("#e9c46a","#7bd389"))
            self._me_status.setText("Click on map to set takeoff point")
        elif sub == "loiter":
            self._me_loiter_loading = True
            self._me_loiter_alt.setValue(mp.loiter_alt)
            self._me_loiter_radius.setValue(mp.loiter_radius)
            self._me_loiter_loading = False
            self._me_status.setText("Click on map to set loiter point")
        elif sub == "qr":
            qlat = float(getattr(self.state, "qr_lat", 0.0) or 0.0)
            qlon = float(getattr(self.state, "qr_lon", 0.0) or 0.0)
            src = int(getattr(self.state, "qr_source", 0) or 0)
            # State'ten yükle — programatik (dirty tetiklemesin), combo döngüsü kapalı
            self._qr_loading = True
            self._me_qr_source.blockSignals(True)
            self._me_qr_source.setCurrentIndex(src)
            self._me_qr_source.blockSignals(False)
            self._me_qr_lat.setValue(qlat)
            self._me_qr_lon.setValue(qlon)
            self._qr_loading = False
            self._apply_qr_source_enabled()
            self._set_qr_dirty(False)   # yeni yüklendi → temiz
            if src == 1:
                self._me_status.setText("Arayüz: tıkla/sürükle ya da lat-lon yaz → KAYDET")
            elif src == 2:
                self._me_status.setText("Sunucu: koordinat sunucudan çekilecek → KAYDET")
            else:
                self._me_status.setText("Bekleme: QR pasif. Kaynak seç → KAYDET")
        elif sub == "land":
            self._me_coord_label.setText(f"Land: {mp.land_lat:.7f}, {mp.land_lon:.7f}  (click)")
            self._me_coord_label.setStyleSheet(coord_style.replace("#e9c46a","#ef476f"))
            self._me_status.setText("Click on map to set land")
        else:
            self._me_status.setText("")

    def _read_params_from_ui(self) -> None:
        """Spinbox'lardaki değerleri mission_params'a yaz."""
        mp = self.state.mission_params
        mapping = {
            "wp_dist":"first_wp_dist","wp_alt":"first_wp_alt",
            "tri_base":"first_triangle_base","tri_height":"first_triangle_height",
            "trans_alt":"first_triangle_transaction_alt","exit_alt":"first_triangle_exit_alt",
            "land_dist":"land_distance","land_wp_alt":"land_wp_alt",
            "runway_dist":"runway_dist",
            "l_tri_base":"land_triangle_base","l_tri_height":"land_triangle_height",
            "l_exit_alt":"land_triangle_loiter_exit_alt","l_trans_alt":"land_triangle_transaction_alt",
        }
        for ui_key, attr in mapping.items():
            sp = self._me_param_spins.get(ui_key)
            if sp:
                setattr(mp, attr, float(sp.value()) if "dir" not in ui_key else int(sp.value()))

    def _on_prepare(self) -> None:
        """PREPARE: UI'dan parametreleri oku, algoritmayı çalıştır, WP'leri haritada göster."""
        self._read_params_from_ui()
        mp = self.state.mission_params
        print(f"[PREPARE] takeoff={mp.takeoff_lat:.7f},{mp.takeoff_lon:.7f}  land={mp.land_lat:.7f},{mp.land_lon:.7f}  loiter={mp.loiter_lat:.7f},{mp.loiter_lon:.7f}")
        from mission_params import prepare_mission
        self._prepared_items = prepare_mission(mp)
        if not self._prepared_items:
            self._me_status.setText("mission_ready=false")
            return
        # Home/Land edit marker'larını gizle, prepared mission'ı göster
        self.web_view.hideEditMarkers()
        self.web_view.setPreparedMission(self._prepared_items)
        self._me_write_btn.setEnabled(True)
        self._me_status.setText(f"Prepared {len(self._prepared_items)} WPs — press WRITE")

    def _on_write(self) -> None:
        """WRITE: PREPARE ile oluşturulmuş WP'leri uçağa MAVLink ile yükle.

        Mission Planner tarzı ilerleme dialog'u açar; her WP'nin yüklenme
        durumu canlı gösterilir, kullanıcı çarpıdan iptal edebilir."""
        # Önce prepare et (en güncel home/land/loiter/parametrelerle)
        self._on_prepare()
        if not self._prepared_items:
            self._me_status.setText("Prepare failed")
            return

        items = list(self._prepared_items)
        total = len(items)

        # Dialog'u oluştur ve göster
        self._upload_dlg = MissionUploadDialog(self, total, "Görev Yükleniyor")
        self._upload_dlg.setWindowTitle("Görev Yükleniyor")
        self._upload_dlg.show()  # non-modal — kullanıcı ana pencereyi kullanabilir

        # Dialog kapanınca (çarpı/iptal) → upload'ı iptal et
        self._upload_dlg.cancelled_by_user.connect(self._on_upload_cancel_requested)

        # Upload sırasında WRITE butonlarını pasifleştir (çift tıklama önlemi)
        self._me_write_btn.setEnabled(False)
        if hasattr(self, '_wpe_write_btn'):
            self._wpe_write_btn.setEnabled(False)

        # Upload başlat
        self._me_status.setText("Uçağa yükleniyor...")
        self.event_bus.mp_command_send.emit({
            "command": "upload_mission",
            "items": items,
        })

        # Yazılan WP'leri yerel mission modeli olarak benimse
        self.state.waypoints = list(items)
        self._on_waypoints_updated(items)
        self._last_wps_sent = list(items)
        self.web_view.setWaypoints(items)

    def _on_upload_progress(self, percent: int, status: str) -> None:
        """VehicleLink'ten gelen ilerleme → dialog'a ilet."""
        if hasattr(self, '_upload_dlg') and self._upload_dlg is not None:
            self._upload_dlg.update_progress(percent, status)

    def _on_upload_done(self, success: bool, message: str) -> None:
        """Upload bitti — dialog'u sonuçla, butonları geri aç, STANDBY'yi ayarla."""
        if self._dying or self.web_view is None:
            return
        dlg = getattr(self, '_upload_dlg', None)
        if dlg is not None:
            dlg.mark_done(success, message)
            self._upload_dlg = None

        # WRITE butonlarını geri aç
        if hasattr(self, '_me_write_btn'):
            self._me_write_btn.setEnabled(True)
        if hasattr(self, '_wpe_write_btn'):
            self._wpe_write_btn.setEnabled(True)

        if success:
            # Loiter WP'sini (cmd=17) bul ve otomatik STANDBY yap
            loiter_seq = self._find_loiter_seq()
            if loiter_seq is not None:
                self.state.selected_waypoint_seq = loiter_seq
                self._selected_wp_seq = loiter_seq
                self.web_view.setSelectedWp(loiter_seq)
                if hasattr(self, 'standby_wp_label'):
                    self.standby_wp_label.setText(str(loiter_seq))
                self.event_bus.state_changed.emit("standby_wp")
                self.state.save()
            self._me_status.setText(f"Yüklendi ✓ — Loiter STANDBY")
        else:
            self._me_status.setText(f"Hata: {message}")

    def _on_upload_cancel_requested(self) -> None:
        """Kullanıcı dialog'da çarpıya bastı → upload'ı iptal et."""
        self.event_bus.upload_cancel.emit()
        self._me_status.setText("Yükleme iptal edildi")
        # WRITE butonlarını geri aç
        if hasattr(self, '_me_write_btn'):
            self._me_write_btn.setEnabled(True)
        if hasattr(self, '_wpe_write_btn'):
            self._wpe_write_btn.setEnabled(True)

    def _update_qr_mission_overlay(self) -> None:
        """QR_MISSION_PLAN overlay'ini güncelle (GÖNDER sonrası YKI verisi).
        qr_show_published False ise overlay temizlenir."""
        if self._dying:
            return
        if not getattr(self.state, "qr_show_published", False):
            self.web_view.clearQrMissionOverlay()
            return
        plan = self.state.qr_mission_plan
        if not plan or not isinstance(plan, dict):
            self.web_view.clearQrMissionOverlay()
            return
        # QR_MISSION_PLAN'den seq'li WP listesi oluştur
        # Yeni format: wp1 (loiter), wp2-4 (waypoint)
        # Seq numaraları STANDBY WP'sinden sonra başlar
        base_seq = self.state.selected_waypoint_seq if self.state.selected_waypoint_seq >= 0 else self._find_loiter_seq()
        if base_seq is None:
            base_seq = 1  # fallback: ilk WP'den basla
        qr_order = ["wp1", "wp2", "wp3", "wp4"]
        pts = []
        for i, key in enumerate(qr_order):
            entry = plan.get(key)
            if isinstance(entry, dict) and entry.get("lat"):
                pts.append({
                    "lat": float(entry.get("lat", 0)),
                    "lon": float(entry.get("lon", 0)),
                    "alt": float(entry.get("alt", 0)),
                    "seq": base_seq + 1 + i,
                })
        if pts:
            self.web_view.setQrMissionOverlay(pts)
        else:
            self.web_view.clearQrMissionOverlay()

    def _on_autopan_off(self) -> None:
        """Sağ tık → autopan deaktif."""
        self._autopan_active = False

    def _on_home_set_requested(self, lat: float, lon: float) -> None:
        """Sağ tık 'Set Home' → direkt home kur (ASL: uçağın güncel AMSL'i)."""
        own = self._latest_own
        if own is None:
            self._me_status.setText("Set Home: önce uçağa bağlanın")
            return
        if own.armed:
            self._me_status.setText("Set Home: sadece disarm iken")
            return
        # Autopan deaktif
        self._autopan_active = False
        # Home marker'ı göster
        self._home_marker = (float(lat), float(lon))
        self.web_view.updateHomeMarker(lat, lon)
        # DO_SET_HOME: ASL için uçağın güncel AMSL'ini kullan
        amsl = getattr(own, 'home_alt', 0.0) or 0.0
        if abs(amsl) < 0.01:
            amsl = 0.0  # bilinmiyorsa 0 → uçak kendi hesaplasın
        self.event_bus.mp_command_send.emit({
            "command": "set_home",
            "lat": lat,
            "lon": lon,
            "alt": amsl,
        })
        self._me_status.setText(f"Home set: {lat:.7f}, {lon:.7f}")

    def _on_link_changed(self, connected: bool) -> None:
        """Bağlantı kopunca HOME marker'ını temizle."""
        if not connected and self._home_marker is not None:
            self._home_marker = None
            self.web_view.clearHomeMarker()

    def _position_mission_edit_popup(self) -> None:
        if self.mode_overlay is None: return
        mo_y = self.mode_overlay.y(); mo_w = self.mode_overlay.width()
        pw = self.mission_edit_popup.width(); ph = self.mission_edit_popup.height()
        self.mission_edit_popup.move(max(0, mo_w - pw - 12), max(0, mo_y - ph - 4))

    # ══════════════════════════════════════════════════════════════════
    #  WAYPOINT edit — read WP'leri haritada sürükle/düzenle/araya ekle
    # ══════════════════════════════════════════════════════════════════
    # ArduPilot NAV komut adları (WP listesi etiketleri için)
    _WPE_CMD_NAMES = {
        16: "WAYPOINT", 17: "LOITER_UNLIM", 18: "LOITER_TURNS", 19: "LOITER_TIME",
        20: "RTL", 21: "LAND", 22: "TAKEOFF", 177: "DO_JUMP",
    }

    @classmethod
    def _wpe_cmd_name(cls, cmd) -> str:
        return cls._WPE_CMD_NAMES.get(int(cmd) if cmd is not None else -1, f"CMD{cmd}")

    @staticmethod
    def _wpe_is_loiter(cmd) -> bool:
        try:
            return int(cmd) in (17, 18, 19)
        except (TypeError, ValueError):
            return False

    def _build_waypoint_edit_popup(self) -> QWidget:
        popup = QWidget()
        popup.setObjectName("waypointEditPopup")
        popup.setStyleSheet(
            "QWidget#waypointEditPopup {"
            " background: rgba(9,9,11,240);"
            " border: 2px solid #7bd389;"
            "}"
        )
        popup.setFixedSize(scale(470), scale(560))

        root = QVBoxLayout(popup)
        root.setContentsMargins(10, 6, 10, 6)
        root.setSpacing(4)

        title = QLabel("WAYPOINT EDIT")
        title.setStyleSheet(
            f"color: #7bd389; font-size: {scale_pt(11)}pt; font-weight: 900;"
            " background: transparent;"
        )
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(title)

        self._wpe_status = QLabel("Önce READ ile mission'ı indir")
        self._wpe_status.setStyleSheet(
            f"color: #a1a1aa; font-size: {scale_pt(8)}pt; background: transparent;")
        self._wpe_status.setWordWrap(True)
        root.addWidget(self._wpe_status)

        # ── WP listesi (scrollable) ───────────────────────────────────
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea{background:transparent;border:1px solid #3f3f46;}")
        list_host = QWidget()
        list_host.setStyleSheet("background:transparent;")
        self._wpe_list_layout = QVBoxLayout(list_host)
        self._wpe_list_layout.setContentsMargins(4, 4, 4, 4)
        self._wpe_list_layout.setSpacing(3)
        scroll.setWidget(list_host)
        root.addWidget(scroll, 1)

        # ── Bottom row: WRITE + KAPAT ─────────────────────────────────
        bottom = QHBoxLayout()
        hint = QLabel("Haritada WP'leri sürükle · yeşil '+' ile araya ekle")
        hint.setStyleSheet(f"color:#7bd389; font-size:{scale_pt(7.5)}pt; background:transparent;")
        bottom.addWidget(hint)
        bottom.addStretch()

        self._wpe_write_btn = QPushButton("WRITE")
        self._wpe_write_btn.setFixedSize(scale(90), scale(30))
        self._wpe_write_btn.setStyleSheet(
            "QPushButton {"
            f" font-weight: 800; font-size: {scale_pt(9)}pt; color: #fff;"
            " background: qlineargradient(x1:0,y1:0,x2:0,y2:1,"
            " stop:0 #126e3a, stop:1 #0a2f14); border: 2px solid #7bd389; border-radius:0; }"
            "QPushButton:hover { background: #178a49; }"
            "QPushButton:disabled { color:#52525b; border-color:#3f3f46; background:#18181b; }"
        )
        self._wpe_write_btn.clicked.connect(self._on_wpe_write)
        bottom.addWidget(self._wpe_write_btn)

        close_btn = QPushButton("KAPAT")
        close_btn.setFixedSize(scale(70), scale(30))
        close_btn.setStyleSheet(
            f"QPushButton{{font-weight:700;font-size:{scale_pt(8.5)}pt;color:#a1a1aa;"
            "background:#18181b;border:1px solid #3f3f46;border-radius:0;}}"
            "QPushButton:hover{color:#fff;background:#27272a;}")
        close_btn.clicked.connect(lambda: self.waypoint_edit_btn.click())
        bottom.addWidget(close_btn)
        root.addLayout(bottom)

        return popup

    def _position_waypoint_edit_popup(self) -> None:
        if self.mode_overlay is None: return
        mo_y = self.mode_overlay.y()
        pw = self.waypoint_edit_popup.width(); ph = self.waypoint_edit_popup.height()
        self.waypoint_edit_popup.move(12, max(0, mo_y - ph - 4))

    def _on_waypoint_edit_toggled(self, checked: bool) -> None:
        if checked:
            # EDIT (mission) ile aynı anda açık olmasın
            if hasattr(self, 'mission_edit_btn') and self.mission_edit_btn.isChecked():
                self.mission_edit_btn.setChecked(False)
                self._on_mission_edit_toggled(False)
            self._wpe_active = True
            # Autopan'ı geçici kapat — sürükleme sırasında harita uçağa kaymasın
            self._wpe_prev_autopan = self._autopan_active
            self._autopan_active = False
            if hasattr(self, 'autopan_btn'):
                self.autopan_btn.setChecked(False)
            # Son READ edilen mission'ın derin kopyası (WP dict'leri kopyalanır)
            base = self._last_wps_sent or self.state.waypoints or []
            self._wpe_items = [dict(w) for w in base]
            # seq == index güvencesi (read mission zaten 0..n-1 sıralı gelir)
            for i, it in enumerate(self._wpe_items):
                it["seq"] = i
            self.web_view.setWaypoints(self._wpe_items)
            self._wpe_standby_seq = max(2, self.state.selected_waypoint_seq) if self.state.selected_waypoint_seq >= 0 else 5
            # DO_JUMP seq'ini dinamik bul (QR pattern'inin sonu)
            jump_seq = self._wpe_find_jump_seq(self._wpe_standby_seq)
            self._wpe_after_seq = jump_seq if jump_seq is not None else self._wpe_standby_seq + 5
            self.web_view.startWaypointEdit(self._wpe_after_seq, self._wpe_standby_seq)
            try:
                self.web_view.wpMoved.connect(self._on_wpe_wp_moved)
                self.web_view.wpInsertRequested.connect(self._on_wpe_insert)
            except TypeError:
                pass
            self._wpe_build_list()
            n = len([it for it in self._wpe_items if it.get("cmd") not in (22, 177)])
            if n:
                self._wpe_status.setText(f"{n} WP — haritada sürükle, '+' ile araya ekle")
            else:
                self._wpe_status.setText("WP yok — önce READ WP ile mission'ı indir")
            self._wpe_write_btn.setEnabled(n > 0)
            self._position_waypoint_edit_popup()
            self.waypoint_edit_popup.show(); self.waypoint_edit_popup.raise_()
        else:
            self._wpe_active = False
            try:
                self.web_view.wpMoved.disconnect(self._on_wpe_wp_moved)
                self.web_view.wpInsertRequested.disconnect(self._on_wpe_insert)
            except TypeError:
                pass
            self.web_view.stopWaypointEdit()
            # Normal görünüme dön (son gerçek mission'ı göster)
            self.web_view.setWaypoints(self._last_wps_sent)
            self.waypoint_edit_popup.hide()
            # Autopan'ı eski haline döndür
            if getattr(self, '_wpe_prev_autopan', False):
                self._autopan_active = True
                if hasattr(self, 'autopan_btn'):
                    self.autopan_btn.setChecked(True)

    def _wpe_clear_list(self) -> None:
        while self._wpe_list_layout.count():
            item = self._wpe_list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

    def _wpe_build_list(self) -> None:
        self._wpe_clear_list()
        nav = [it for it in self._wpe_items if it.get("cmd") not in (22, 177)]
        if not nav:
            lbl = QLabel("WP yok")
            lbl.setStyleSheet("color:#a1a1aa; background:transparent;")
            self._wpe_list_layout.addWidget(lbl)
            self._wpe_list_layout.addStretch()
            return
        for it in nav:
            self._wpe_list_layout.addWidget(self._wpe_make_row(it))
        self._wpe_list_layout.addStretch()

    def _wpe_make_row(self, it: dict) -> QWidget:
        row = QWidget(); row.setStyleSheet("background:transparent;")
        h = QHBoxLayout(row); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(5)
        seq = int(it.get("seq", -1)); cmd = it.get("cmd")
        # QR sonrası (eklenebilir/silinebilir bölge) WP'leri yeşil, öncekiler sarı
        post = self._wpe_can_edit(seq)
        lbl = QLabel(f"#{seq} {self._wpe_cmd_name(cmd)}")
        lbl.setStyleSheet(
            f"color:{'#7bd389' if post else '#e9c46a'}; background:transparent;"
            f" font-weight:700; font-size:{scale_pt(8)}pt;")
        lbl.setFixedWidth(scale(132))
        h.addWidget(lbl)

        # Alt / R — YALNIZ tam sayı (QSpinBox). setValue connect'ten ÖNCE
        # yapılır ki başlangıç değeri handler'ı tetikleyip orijinal alt'ı
        # bozmasın (dokunulmayan WP'ler orijinal değerini korur).
        al = QLabel("Alt"); al.setStyleSheet(f"color:#a1a1aa;background:transparent;font-size:{scale_pt(8)}pt;")
        h.addWidget(al)
        alt_sp = QSpinBox(); alt_sp.setRange(0, 5000); alt_sp.setSuffix(" m")
        alt_sp.setFixedWidth(scale(74))
        alt_sp.setValue(int(round(float(it.get("alt", 0) or 0))))
        alt_sp.valueChanged.connect(lambda v, d=it: self._wpe_set_alt(d, v))
        h.addWidget(alt_sp)

        rl = QLabel("R"); rl.setStyleSheet(f"color:#a1a1aa;background:transparent;font-size:{scale_pt(8)}pt;")
        h.addWidget(rl)
        rad_sp = QSpinBox(); rad_sp.setRange(0, 2000); rad_sp.setSuffix(" m")
        rad_sp.setFixedWidth(scale(74))
        rad_sp.setValue(int(round(self._wpe_get_radius(it))))
        rad_sp.valueChanged.connect(lambda v, d=it: self._wpe_set_radius(d, v))
        h.addWidget(rad_sp)
        h.addStretch()

        # Sil (✕) — yalnız QR sonrası WP'ler silinebilir (QR/kalkış bozulmasın)
        del_btn = QPushButton("✕")
        del_btn.setFixedSize(scale(22), scale(22))
        if post:
            del_btn.setToolTip("Bu WP'yi sil")
            del_btn.setStyleSheet(
                f"QPushButton{{font-weight:900;font-size:{scale_pt(9)}pt;color:#ff6b6b;"
                "background:#2a0a0a;border:1px solid #ff4a4a;border-radius:0;}"
                "QPushButton:hover{background:#3d0c0c;color:#fff;}")
            del_btn.clicked.connect(lambda _=False, d=it: self._on_wpe_delete(d))
        else:
            del_btn.setEnabled(False)
            del_btn.setToolTip("QR/kalkış WP'si silinemez")
            del_btn.setStyleSheet(
                f"QPushButton{{font-size:{scale_pt(9)}pt;color:#3f3f46;"
                "background:#18181b;border:1px solid #27272a;border-radius:0;}")
        h.addWidget(del_btn)
        return row

    def _wpe_get_radius(self, it: dict) -> float:
        if self._wpe_is_loiter(it.get("cmd")):
            return float(it.get("param3", 0) or 0)
        return float(it.get("param2", 0) or 0)

    def _wpe_set_radius(self, it: dict, value) -> None:
        v = float(int(value))  # yalnız tam sayı
        if self._wpe_is_loiter(it.get("cmd")):
            it["param3"] = v
        else:
            it["param2"] = v
        self.web_view.setWaypoints(self._wpe_items)  # yarıçap halkasını yeniden çiz
        self._wpe_mark_dirty()

    def _wpe_set_alt(self, it: dict, value) -> None:
        it["alt"] = float(int(value))  # yalnız tam sayı
        self.web_view.update()
        self._wpe_mark_dirty()

    def _on_wpe_delete(self, it: dict) -> None:
        """✕ tıklandı → WP'yi sil (yalnız QR sonrası). Kalan seq'ler yeniden
        numaralanır ve DO_JUMP hedefleri kaydırılır."""
        seq = int(it.get("seq", -1))
        if not self._wpe_can_edit(seq):
            return  # HOME/TAKEOFF/standby/QR bloğu silinemez
        idx = next((i for i, w in enumerate(self._wpe_items) if w is it), None)
        if idx is None:
            return
        self._wpe_items.pop(idx)
        # DO_JUMP hedeflerini kaydır (silinen seq'ten SONRAKİ hedefler -1)
        for w in self._wpe_items:
            if w.get("cmd") == 177 and int(w.get("param1", 0)) > seq:
                w["param1"] = int(w.get("param1", 0)) - 1
        for i, w in enumerate(self._wpe_items):
            w["seq"] = i
        self.web_view.setWaypoints(self._wpe_items)
        self._wpe_build_list()
        self._wpe_mark_dirty()
        n = len([w for w in self._wpe_items if w.get("cmd") not in (22, 177)])
        self._wpe_status.setText(f"{n} WP — #{seq} silindi")

    def _on_wpe_wp_moved(self, seq: int, lat: float, lon: float) -> None:
        """Harita WP sürükledi → çalışma modelini güncelle (harita dict'i zaten
        paylaşımlı olsa da güvenli tarafta kal)."""
        for it in self._wpe_items:
            if int(it.get("seq", -1)) == int(seq):
                it["lat"] = float(lat); it["lon"] = float(lon)
                break
        self._wpe_mark_dirty()

    def _find_loiter_seq(self):
        """Waypoint listesinde LOITER (cmd=17) WP'sinin seq'ini bul.
        Once _wpe_items'e, yoksa state.waypoints'e, yoksa _last_wps_sent'e bakar.
        Hicbirinde yoksa None doner."""
        for source in [getattr(self, '_wpe_items', None),
                       self.state.waypoints,
                       self._last_wps_sent]:
            if not source:
                continue
            for w in source:
                if w.get("cmd") == 17:
                    return int(w.get("seq", 5))
        return None

    def _wpe_find_jump_seq(self, loiter_seq: int):
        """DO_JUMP (cmd=177) WP'sini bul — loiter_seq'e atlayan.
        QR pattern'inin sonu burasidir; bu seq'ten sonrasi zone 2 (editable)."""
        for it in self._wpe_items:
            if it.get("cmd") == 177 and int(it.get("param1", 0)) == loiter_seq:
                return int(it.get("seq", -1))
        return None

    def _wpe_can_edit(self, seq: int) -> bool:
        """Bu seq'teki WP duzenlenebilir mi?
        Zone 1: WP1(seq>2) ile LOITER arasi NAV_WAYPOINT'ler.
        Zone 2: DO_JUMP(QR sonu) sonrasi NAV_WAYPOINT'ler."""
        if seq <= 2:
            return False  # HOME, TAKEOFF, WP1 — sabit
        # LOITER WP'sini dinamik bul (cmd=17)
        loiter_seq = None
        for it in self._wpe_items:
            if it.get("cmd") == 17:
                loiter_seq = int(it.get("seq", -1))
                break
        if loiter_seq is None:
            return False
        it = next((w for w in self._wpe_items if int(w.get("seq", -1)) == seq), None)
        if it is None or it.get("cmd") != 16:
            return False  # sadece NAV_WAYPOINT
        # Zone 1: LOITER oncesi (WP1 sonrasi)
        if seq > 2 and seq < loiter_seq:
            return True
        # Zone 2: QR pattern (DO_JUMP) sonrasi
        jump_seq = self._wpe_find_jump_seq(loiter_seq)
        if jump_seq is not None and seq > jump_seq:
            return True
        return False

    def _on_wpe_insert(self, after_seq: int, lat: float, lon: float) -> None:
        """Yesil '+' tiklandi → after_seq ile sonrasi arasina NAV_WAYPOINT ekle.
        Hem zone 1 (LOITER oncesi) hem zone 2 (DO_JUMP sonrasi) icin gecerli."""
        after_seq = int(after_seq)
        if after_seq <= 1:
            return
        # LOITER ve DO_JUMP'u bul
        loiter_seq = None
        for it in self._wpe_items:
            if it.get("cmd") == 17:
                loiter_seq = int(it.get("seq", -1))
                break
        jump_seq = self._wpe_find_jump_seq(loiter_seq) if loiter_seq is not None else None
        # after_seq zone 1'de mi zone 2'de mi?
        ok_zone1 = (loiter_seq is not None and after_seq >= 2 and after_seq < loiter_seq)
        ok_zone2 = (jump_seq is not None and after_seq > jump_seq)
        # Gap: DO_JUMP koprusu segmenti — after_seq QR pattern icinde (jump oncesi)
        ok_gap = (jump_seq is not None and loiter_seq is not None
                  and after_seq > loiter_seq and after_seq < jump_seq)
        if not (ok_zone1 or ok_zone2 or ok_gap):
            return
        idx = next((i for i, it in enumerate(self._wpe_items)
                    if int(it.get("seq", -1)) == after_seq), None)
        if idx is None:
            return
        # Gap insert: DO_JUMP'tan sonra ekle (zone 2'ye), DO_JUMP'tan once degil
        if ok_gap:
            jump_idx = next((i for i, it in enumerate(self._wpe_items)
                             if int(it.get("seq", -1)) == jump_seq), None)
            if jump_idx is not None:
                idx = jump_idx  # DO_JUMP'un kendisini after_seq gibi kullan
                after_seq = jump_seq
        ins_pos = idx + 1
        ins_seq = after_seq + 1
        a = self._wpe_items[idx]
        b = self._wpe_items[ins_pos] if ins_pos < len(self._wpe_items) else a
        # Iki komsunun ortalamasi — tam sayiya yuvarla (integer irtifa)
        alt = float(round((float(a.get("alt", 0) or 0) + float(b.get("alt", 0) or 0)) / 2.0))
        # Varsayilan radius: global wp_accept_radius, yoksa 30m
        default_r = float(getattr(self.state.mission_params, "wp_accept_radius", 30) or 30)
        new_wp = {
            "seq": ins_seq, "cmd": 16, "frame": int(a.get("frame", 3)),
            "current": 0, "autocontinue": 1,
            "lat": float(lat), "lon": float(lon), "alt": float(alt),
            "param1": 0.0, "param2": default_r, "param3": 0.0, "param4": 0.0,
        }
        # DO_JUMP hedeflerini kaydır (ins_seq ve sonrasına referans veren +1)
        for it in self._wpe_items:
            if it.get("cmd") == 177 and int(it.get("param1", 0)) >= ins_seq:
                it["param1"] = int(it.get("param1", 0)) + 1
        self._wpe_items.insert(ins_pos, new_wp)
        # yeniden seq'le (seq == index)
        for i, it in enumerate(self._wpe_items):
            it["seq"] = i
        self.web_view.setWaypoints(self._wpe_items)
        self._wpe_build_list()
        self._wpe_mark_dirty()
        n = len([it for it in self._wpe_items if it.get("cmd") not in (22, 177)])
        self._wpe_status.setText(f"{n} WP — yeni WP eklendi (#{ins_seq})")

    def _wpe_mark_dirty(self) -> None:
        if hasattr(self, '_wpe_write_btn'):
            self._wpe_write_btn.setEnabled(bool(self._wpe_items))

    def _on_wpe_write(self) -> None:
        """WRITE: düzenlenen WP listesini uçağa yükle — mevcut EDIT WRITE ile
        BİREBİR aynı yol (MissionUploadDialog + upload_mission)."""
        items = list(self._wpe_items)
        if not items:
            self._wpe_status.setText("Yazılacak WP yok")
            return
        total = len(items)
        self._upload_dlg = MissionUploadDialog(self, total, "Görev Yükleniyor")
        self._upload_dlg.setWindowTitle("Görev Yükleniyor")
        self._upload_dlg.show()
        self._upload_dlg.cancelled_by_user.connect(self._on_upload_cancel_requested)
        # Upload sırasında butonları pasifleştir
        if hasattr(self, '_wpe_write_btn'):
            self._wpe_write_btn.setEnabled(False)
        if hasattr(self, '_me_write_btn'):
            self._me_write_btn.setEnabled(False)
        self._wpe_status.setText("Uçağa yükleniyor...")
        self.event_bus.mp_command_send.emit({
            "command": "upload_mission",
            "items": items,
        })
        # Yazılanı yerel mission modeli olarak benimse
        self.state.waypoints = list(items)
        self._last_wps_sent = list(items)

    # ── Handle JS → Python callbacks for mission edit ─────

    def _on_mission_wp_dragged(self, lat: float, lon: float, seq: int) -> None:
        pass  # artık WP sürükleme yok

    def _on_wp_radius_changed(self, value: float) -> None:
        """Global WP kabul yarıçapı (param2, tüm NAV_WAYPOINT'ler) — anında
        commit, PREPARE'ye basmayı beklemez."""
        self.state.mission_params.wp_accept_radius = float(value)

    def _on_loiter_field_changed(self, _value=None) -> None:
        """Loiter Alt/Radius kutusu değişince ANINDA commit et — haritaya
        tekrar tıklamaya gerek yok. Henüz haritada bir loiter noktası
        seçilmediyse (lat/lon hâlâ 0,0) hiçbir şey yapma."""
        if self._me_loiter_loading:
            return
        mp = self.state.mission_params
        if abs(mp.loiter_lat) < 1e-9 and abs(mp.loiter_lon) < 1e-9:
            return
        alt = self._me_loiter_alt.value()
        radius = self._me_loiter_radius.value()
        mp.set_loiter(mp.loiter_lat, mp.loiter_lon, radius, alt)
        self.web_view.updateLoiterMarker(mp.loiter_lat, mp.loiter_lon, radius)

    def _on_mission_land_clicked(self, lat: float, lon: float) -> None:
        """JS'den gelen harita tıklaması (takeoff / loiter / land / qr)."""
        sub = self._mission_edit_sub
        mp = self.state.mission_params
        if sub == "land":
            mp.set_land(lat, lon)
            self._update_mission_edit_ui()
            self.web_view.updateLandMarker(lat, lon)
        elif sub == "takeoff":
            mp.set_takeoff(lat, lon)
            self._update_mission_edit_ui()
            self.web_view.updateTakeoffMarker(lat, lon)
        elif sub == "loiter":
            alt = self._me_loiter_alt.value()
            radius = self._me_loiter_radius.value()
            mp.set_loiter(lat, lon, radius, alt)
            self._update_mission_edit_ui()
            self.web_view.updateLoiterMarker(lat, lon, radius)
        elif sub == "qr":
            # Arayüz'de haritaya tıklayarak QR noktası koy (beklemeye alır,
            # KAYDET'e basılınca işlenir). Sürükleme zaten qrSet ile çalışıyor.
            self._on_qr_map_set(lat, lon)

    # ── Top bar overlay (compact single row) ──────────────────────

    def _build_top_bar(self) -> QWidget:
        wrap = QWidget()
        wrap.setStyleSheet("background: rgba(9,9,11,220); border-bottom: 2px solid #3F3F46;")
        layout = QHBoxLayout(wrap)
        layout.setContentsMargins(8, 5, 8, 5)
        layout.setSpacing(4)

        # Alt (mode) overlay butonlarıyla AYNI tema: mavi gradyan zemin, 2px
        # çerçeve, köşesiz. Aksiyon butonları olduğu için nötr gri vurgu.
        S = (f"QPushButton{{font-weight:800;font-size:{scale_pt(8.5)}pt;"
             " color:#d4d4d8;"
             " background: qlineargradient(x1:0,y1:0,x2:0,y2:1,"
             " stop:0 #0d3d5c, stop:0.5 #0a2f4a, stop:1 #071e33);"
             " border:2px solid #3f3f46;border-radius:0;padding:0 8px;}"
             "QPushButton:hover{background: qlineargradient(x1:0,y1:0,x2:0,y2:1,"
             " stop:0 #124a6e, stop:0.5 #0f3a5c, stop:1 #0c2845); border-color:#52525b;}")
        hh = scale(32)

        def _btn(text, cb, w=0, style=S):
            b = QPushButton(text)
            b.setFixedHeight(hh)
            if w: b.setFixedWidth(scale(w))
            b.setStyleSheet(style)
            b.clicked.connect(cb)
            layout.addWidget(b)
            return b

        # MODE — dropdown + action button
        self._mode_list = ["MANUAL","STABILIZE","FBWA","FBWB","AUTO","GUIDED","LOITER","RTL","LAND","TAKEOFF"]
        mode_wrap = QWidget()
        mode_wrap.setStyleSheet("background: transparent;")
        mode_layout_inner = QHBoxLayout(mode_wrap)
        mode_layout_inner.setContentsMargins(0, 0, 0, 0)
        mode_layout_inner.setSpacing(4)
        self.qa_mode_combo = QComboBox()
        self.qa_mode_combo.addItems(self._mode_list)
        self.qa_mode_combo.setFixedHeight(hh)
        self.qa_mode_combo.setFixedWidth(scale(100))
        self.qa_mode_combo.setStyleSheet(
            f"QComboBox{{color:#d4d4d8;background:#18181b;border:1px solid #3f3f46;font-size:{scale_pt(8.5)}pt;font-weight:700;padding:0 6px;}}"
            "QComboBox:hover{background:#27272a;border-color:#52525b;}"
            "QComboBox::drop-down{border:none;width:14px;}"
            f"QComboBox QAbstractItemView{{color:#d4d4d8;background:#18181b;selection-background-color:#27272a;border:1px solid #3f3f46;font-size:{scale_pt(8.5)}pt;}}"
        )
        mode_layout_inner.addWidget(self.qa_mode_combo)
        self.qa_mode_send_btn = QPushButton()
        self.qa_mode_send_btn.setFixedSize(hh, hh)
        self.qa_mode_send_btn.setStyleSheet(
            "QPushButton{background:#18181b;border:1px solid #3f3f46;border-radius:0;}"
            "QPushButton:hover{background:#3d2c0c;border-color:#e9c46a;}"
            "QPushButton:pressed{background:#e9c46a;}"
        )
        self.qa_mode_send_btn.clicked.connect(self._send_mode)
        mode_layout_inner.addWidget(self.qa_mode_send_btn)
        layout.addWidget(mode_wrap)

        layout.addSpacing(12)  # MODE → ALT/SPD

        # ALT — input field + action button
        alt_wrap = QWidget()
        alt_wrap.setStyleSheet("background: transparent;")
        alt_layout_sub = QHBoxLayout(alt_wrap)
        alt_layout_sub.setContentsMargins(0, 0, 0, 0)
        alt_layout_sub.setSpacing(1)
        self.qa_alt_input = QDoubleSpinBox()
        self.qa_alt_input.setRange(0, 5000)
        self.qa_alt_input.setValue(100)
        self.qa_alt_input.setDecimals(0)
        self.qa_alt_input.setFixedHeight(hh)
        self.qa_alt_input.setFixedWidth(scale(58))
        self.qa_alt_input.setStyleSheet(
            f"QDoubleSpinBox{{color:#d4d4d8;background:#18181b;border:1px solid #3f3f46;font-size:{scale_pt(8.5)}pt;font-weight:700;padding:0 6px;}}"
            "QDoubleSpinBox:hover{background:#27272a;border-color:#52525b;}"
            "QDoubleSpinBox::up-button{width:0;height:0;border:none;padding:0;margin:0;}"
            "QDoubleSpinBox::down-button{width:0;height:0;border:none;padding:0;margin:0;}"
        )
        alt_layout_sub.addWidget(self.qa_alt_input)
        # Seç: tıklayınca / focus olunca içerik tamamen seçilsin
        _alt_le = self.qa_alt_input.lineEdit()
        _alt_orig = _alt_le.mousePressEvent
        _alt_le.mousePressEvent = lambda e, s=self.qa_alt_input, o=_alt_orig: (s.selectAll(), o(e))
        self.qa_alt_btn = QPushButton("İRTİFA")
        self.qa_alt_btn.setFixedHeight(hh)
        self.qa_alt_btn.setStyleSheet(
            f"QPushButton{{font-weight:700;font-size:{scale_pt(8.5)}pt;color:#7bd389;background:#0d1a0d;border:1px solid #7bd389;border-radius:0;padding:0 6px;}}"
            "QPushButton:hover{background:#142214;}"
            "QPushButton:pressed{background:#7bd389;color:#000;}"
        )
        self.qa_alt_btn.clicked.connect(self._on_send_alt)
        alt_layout_sub.addWidget(self.qa_alt_btn)
        layout.addWidget(alt_wrap)

        # SPD — input field + action button
        spd_wrap = QWidget()
        spd_wrap.setStyleSheet("background: transparent;")
        spd_layout_sub = QHBoxLayout(spd_wrap)
        spd_layout_sub.setContentsMargins(0, 0, 0, 0)
        spd_layout_sub.setSpacing(1)
        self.qa_spd_input = QDoubleSpinBox()
        self.qa_spd_input.setRange(5, 200)
        self.qa_spd_input.setValue(20)
        self.qa_spd_input.setDecimals(0)
        self.qa_spd_input.setFixedHeight(hh)
        self.qa_spd_input.setFixedWidth(scale(58))
        self.qa_spd_input.setStyleSheet(
            f"QDoubleSpinBox{{color:#d4d4d8;background:#18181b;border:1px solid #3f3f46;font-size:{scale_pt(8.5)}pt;font-weight:700;padding:0 6px;}}"
            "QDoubleSpinBox:hover{background:#27272a;border-color:#52525b;}"
            "QDoubleSpinBox::up-button{width:0;height:0;border:none;padding:0;margin:0;}"
            "QDoubleSpinBox::down-button{width:0;height:0;border:none;padding:0;margin:0;}"
        )
        spd_layout_sub.addWidget(self.qa_spd_input)
        # Seç: tıklayınca / focus olunca içerik tamamen seçilsin
        _spd_le = self.qa_spd_input.lineEdit()
        _spd_orig = _spd_le.mousePressEvent
        _spd_le.mousePressEvent = lambda e, s=self.qa_spd_input, o=_spd_orig: (s.selectAll(), o(e))
        self.qa_spd_btn = QPushButton("HIZ")
        self.qa_spd_btn.setFixedHeight(hh)
        self.qa_spd_btn.setStyleSheet(
            f"QPushButton{{font-weight:700;font-size:{scale_pt(8.5)}pt;color:#60a5fa;background:#0d1a2a;border:1px solid #60a5fa;border-radius:0;padding:0 6px;}}"
            "QPushButton:hover{background:#142240;}"
            "QPushButton:pressed{background:#60a5fa;color:#000;}"
        )
        self.qa_spd_btn.clicked.connect(self._on_send_spd)
        spd_layout_sub.addWidget(self.qa_spd_btn)
        layout.addWidget(spd_wrap)

        layout.addSpacing(24)  # ALT/SPD → ARM/DISARM (2x)

        # ARM
        _btn("ARM", self._on_qa_arm, 48,
             f"QPushButton{{font-weight:700;font-size:{scale_pt(8.5)}pt;color:#ef476f;background:#1a0d0d;border:1px solid #ef476f;border-radius:0;padding:0 6px;}}"
             "QPushButton:hover{background:#2a1010;}")

        # DISARM
        _btn("DISARM", self._on_qa_disarm, 66,
             f"QPushButton{{font-weight:700;font-size:{scale_pt(8.5)}pt;color:#7bd389;background:#0d1a0d;border:1px solid #7bd389;border-radius:0;padding:0 6px;}}"
             "QPushButton:hover{background:#102210;}")

        layout.addSpacing(24)  # ARM/DISARM → WP/LAND (2x)

        # WP — dropdown + action button
        wp_wrap = QWidget()
        wp_wrap.setStyleSheet("background: transparent;")
        wp_layout_sub = QHBoxLayout(wp_wrap)
        wp_layout_sub.setContentsMargins(0, 0, 0, 0)
        wp_layout_sub.setSpacing(1)
        self.qa_wp_combo = QComboBox()
        self.qa_wp_combo.addItems([str(i) for i in range(21)])
        self.qa_wp_combo.setCurrentIndex(0)
        self.qa_wp_combo.setFixedHeight(hh)
        self.qa_wp_combo.setFixedWidth(scale(44))
        self.qa_wp_combo.setStyleSheet(
            f"QComboBox{{color:#e9c46a;background:#1a150a;border:1px solid #e9c46a;font-size:{scale_pt(8.5)}pt;font-weight:700;padding:0 4px;}}"
            "QComboBox:hover{background:#2a1f0f;}"
            "QComboBox::drop-down{border:none;width:12px;}"
            f"QComboBox QAbstractItemView{{color:#e9c46a;background:#1a150a;selection-background-color:#2a1f0f;border:1px solid #e9c46a;font-size:{scale_pt(8.5)}pt;}}"
        )
        wp_layout_sub.addWidget(self.qa_wp_combo)
        self.go_wp_btn = QPushButton("WP")
        self.go_wp_btn.setCheckable(True)
        self.go_wp_btn.setFixedHeight(hh)
        self.go_wp_btn.setStyleSheet(
            f"QPushButton{{font-weight:700;font-size:{scale_pt(8.5)}pt;color:#e9c46a;background:#1a150a;border:1px solid #e9c46a;border-radius:0;padding:0 6px;}}"
            "QPushButton:hover{background:#2a1f0f;}"
            "QPushButton:checked{color:#ff4a4a;background:#1a0d0d;border:1px solid #ff4a4a;}"
            "QPushButton:pressed{background:#e9c46a;color:#000;}")
        self.go_wp_btn.clicked.connect(self._on_go_wp_clicked)
        wp_layout_sub.addWidget(self.go_wp_btn)
        layout.addWidget(wp_wrap)

        # LAND — dropdown + action button
        land_wrap = QWidget()
        land_wrap.setStyleSheet("background: transparent;")
        land_layout_sub = QHBoxLayout(land_wrap)
        land_layout_sub.setContentsMargins(0, 0, 0, 0)
        land_layout_sub.setSpacing(1)
        self.qa_land_combo = QComboBox()
        self.qa_land_combo.addItems([str(i) for i in range(21)])
        self.qa_land_combo.setCurrentIndex(11)
        self.qa_land_combo.setFixedHeight(hh)
        self.qa_land_combo.setFixedWidth(scale(44))
        self.qa_land_combo.setStyleSheet(
            f"QComboBox{{color:#ef476f;background:#1a0d0d;border:1px solid #ef476f;font-size:{scale_pt(8.5)}pt;font-weight:700;padding:0 3px;}}"
            "QComboBox:hover{background:#2a1010;}"
            "QComboBox::drop-down{border:none;width:12px;}"
            f"QComboBox QAbstractItemView{{color:#ef476f;background:#1a0d0d;selection-background-color:#2a1010;border:1px solid #ef476f;font-size:{scale_pt(8.5)}pt;}}"
        )
        land_layout_sub.addWidget(self.qa_land_combo)
        self.land_btn = QPushButton("LAND")
        self.land_btn.setCheckable(True)
        self.land_btn.setFixedHeight(hh)
        self.land_btn.setStyleSheet(
            f"QPushButton{{font-weight:700;font-size:{scale_pt(8.5)}pt;color:#ef476f;background:#1a0d0d;border:1px solid #ef476f;border-radius:0;padding:0 6px;}}"
            "QPushButton:hover{background:#2a1010;}"
            "QPushButton:checked{color:#ff4a4a;background:#1a0d0d;border:1px solid #ff4a4a;}"
            "QPushButton:pressed{background:#ef476f;color:#000;}")
        self.land_btn.clicked.connect(self._on_land_clicked)
        land_layout_sub.addWidget(self.land_btn)
        layout.addWidget(land_wrap)

        layout.addSpacing(24)  # WP/LAND → READ (2x)

        # READ
        self.read_wp_btn = QPushButton("READ")
        self.read_wp_btn.setFixedSize(scale(50), hh)
        self.read_wp_btn.setCheckable(True)
        self.read_wp_btn.setStyleSheet(
            f"QPushButton{{font-weight:700;font-size:{scale_pt(8.5)}pt;color:#7bd389;background:#0d1a0d;border:1px solid #7bd389;border-radius:0;padding:0 6px;}}"
            "QPushButton:hover{background:#142214;}"
            "QPushButton:checked{color:#f4a261;background:#1f140a;border:1px solid #f4a261;}")
        self.read_wp_btn.clicked.connect(self._on_read_wp_clicked)
        layout.addWidget(self.read_wp_btn)

        layout.addSpacing(16)

        # ── Tools: TRAIL / FENCE / STANDBY (sağ panelden üst bara taşındı) ──
        trail_wrap = QWidget()
        trail_wrap.setStyleSheet("background: transparent;")
        trail_inner = QHBoxLayout(trail_wrap)
        trail_inner.setContentsMargins(0, 0, 0, 0); trail_inner.setSpacing(2)
        self.trail_minus_btn = QPushButton("\u2212"); self.trail_minus_btn.setFixedSize(scale(24), hh)
        self.trail_minus_btn.setStyleSheet(f"QPushButton{{font-weight:900;font-size:{scale_pt(10)}pt;color:#7bd389;background:#0d1a0d;border:1px solid #7bd389;padding:0;}}"
            "QPushButton:hover{background:#142214;}")
        self.trail_minus_btn.clicked.connect(self._on_trail_minus); trail_inner.addWidget(self.trail_minus_btn)
        self.trail_val_label = QLabel(f"{self.state.trail_seconds:.0f}s")
        self.trail_val_label.setFixedSize(scale(36), hh); self.trail_val_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.trail_val_label.setStyleSheet(f"color:#fff;font-size:{scale_pt(9)}pt;font-weight:800;background:#18181b;border:1px solid #3f3f46;")
        trail_inner.addWidget(self.trail_val_label)
        self.trail_plus_btn = QPushButton("+"); self.trail_plus_btn.setFixedSize(scale(24), hh)
        self.trail_plus_btn.setStyleSheet(f"QPushButton{{font-weight:900;font-size:{scale_pt(10)}pt;color:#7bd389;background:#0d1a0d;border:1px solid #7bd389;padding:0;}}"
            "QPushButton:hover{background:#142214;}")
        self.trail_plus_btn.clicked.connect(self._on_trail_plus); trail_inner.addWidget(self.trail_plus_btn)
        layout.addWidget(trail_wrap)

        self.fence_btn = QPushButton("FENCE"); self.fence_btn.setCheckable(True); self.fence_btn.setFixedHeight(hh)
        self.fence_btn.setStyleSheet(
            f"QPushButton{{font-weight:700;font-size:{scale_pt(8.5)}pt;color:#7bd389;background:#0d1a0d;border:1px solid #7bd389;padding:0 8px;}}"
            "QPushButton:hover{background:#142214;}"
            "QPushButton:checked{color:#fff;background:#3d0c0c;border:1px solid #ff4a4a;}")
        self.fence_btn.clicked.connect(self._on_fence_clicked); layout.addWidget(self.fence_btn)

        self.standby_circle_btn = QPushButton("STANDBY"); self.standby_circle_btn.setFixedHeight(hh)
        self.standby_circle_btn.setStyleSheet(
            f"QPushButton{{font-weight:700;font-size:{scale_pt(8.5)}pt;color:#e9c46a;background:#1a150a;border:1px solid #e9c46a;padding:0 8px;}}"
            "QPushButton:hover{background:#2a1f0f;}")
        self.standby_circle_btn.clicked.connect(self._on_standby_clicked); layout.addWidget(self.standby_circle_btn)

        self.standby_wp_label = QLabel("--")
        self.standby_wp_label.setFixedSize(scale(28), hh)
        self.standby_wp_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.standby_wp_label.setStyleSheet(
            f"color:#e9c46a;font-size:{scale_pt(9)}pt;font-weight:800;"
            "background:#1a150a;border:1px solid #e9c46a;")
        layout.addWidget(self.standby_wp_label)

        # ── GCS sabit-hız override (YKI GCS_SPEED_MODE / GCS_SPEED_VALUE) ──────
        # SPD butonu: ON iken çerçeve yeşil → state.gcs_speed_mode=1 (broadcaster
        # her tick GCS_SPEED_MODE/VALUE'yu YKI'ye yollar). Yanında input + OK:
        # OK'a basınca girilen değer state.gcs_speed_value olur.
        layout.addSpacing(12)
        gcs_spd_wrap = QWidget()
        gcs_spd_wrap.setStyleSheet("background: transparent;")
        gcs_spd_sub = QHBoxLayout(gcs_spd_wrap)
        gcs_spd_sub.setContentsMargins(0, 0, 0, 0)
        gcs_spd_sub.setSpacing(1)

        self.gcs_spd_btn = QPushButton("SPD")
        self.gcs_spd_btn.setCheckable(True)
        self.gcs_spd_btn.setFixedHeight(hh)
        self.gcs_spd_btn.setFixedWidth(scale(44))
        self.gcs_spd_btn.setStyleSheet(
            f"QPushButton{{font-weight:800;font-size:{scale_pt(8.5)}pt;color:#9ca3af;"
            "background:#0a0f0a;border:2px solid #3f3f46;border-radius:0;padding:0 4px;}"
            "QPushButton:hover{background:#141a14;}"
            "QPushButton:checked{color:#000;background:#7bd389;border:2px solid #7bd389;}")
        self.gcs_spd_btn.setToolTip("GCS sabit-hız override — ON iken YKI GCS_SPEED_MODE=1")
        self.gcs_spd_btn.setChecked(bool(getattr(self.state, "gcs_speed_mode", 0)))
        self.gcs_spd_btn.toggled.connect(self._on_gcs_spd_toggled)
        gcs_spd_sub.addWidget(self.gcs_spd_btn)

        self.gcs_spd_input = QDoubleSpinBox()
        self.gcs_spd_input.setRange(5, 200)
        self.gcs_spd_input.setDecimals(0)
        self.gcs_spd_input.setValue(float(getattr(self.state, "gcs_speed_value", 18.0)))
        self.gcs_spd_input.setFixedHeight(hh)
        self.gcs_spd_input.setFixedWidth(scale(52))
        self.gcs_spd_input.setStyleSheet(
            f"QDoubleSpinBox{{color:#d4d4d8;background:#18181b;border:1px solid #3f3f46;font-size:{scale_pt(8.5)}pt;font-weight:700;padding:0 4px;}}"
            "QDoubleSpinBox:hover{background:#27272a;border-color:#52525b;}"
            "QDoubleSpinBox::up-button{width:0;height:0;border:none;padding:0;margin:0;}"
            "QDoubleSpinBox::down-button{width:0;height:0;border:none;padding:0;margin:0;}")
        _gcs_le = self.gcs_spd_input.lineEdit()
        _gcs_orig = _gcs_le.mousePressEvent
        _gcs_le.mousePressEvent = lambda e, s=self.gcs_spd_input, o=_gcs_orig: (s.selectAll(), o(e))
        gcs_spd_sub.addWidget(self.gcs_spd_input)

        self.gcs_spd_ok_btn = QPushButton("OK")
        self.gcs_spd_ok_btn.setFixedHeight(hh)
        self.gcs_spd_ok_btn.setFixedWidth(scale(30))
        self.gcs_spd_ok_btn.setStyleSheet(
            f"QPushButton{{font-weight:800;font-size:{scale_pt(8.5)}pt;color:#7bd389;background:#0d1a0d;border:1px solid #7bd389;border-radius:0;padding:0 4px;}}"
            "QPushButton:hover{background:#142214;}"
            "QPushButton:pressed{background:#7bd389;color:#000;}")
        self.gcs_spd_ok_btn.clicked.connect(self._on_gcs_spd_ok)
        gcs_spd_sub.addWidget(self.gcs_spd_ok_btn)

        layout.addWidget(gcs_spd_wrap)

        layout.addStretch()
        return wrap

    def _on_gcs_spd_toggled(self, checked: bool) -> None:
        """SPD butonu ON/OFF → YKI GCS_SPEED_MODE (broadcaster her tick yollar)."""
        self.state.gcs_speed_mode = 1 if checked else 0
        try:
            self.state.save()
        except Exception:
            pass

    def _on_gcs_spd_ok(self) -> None:
        """OK → input'taki değer state.gcs_speed_value olur (YKI GCS_SPEED_VALUE)."""
        self.state.gcs_speed_value = float(self.gcs_spd_input.value())
        try:
            self.state.save()
        except Exception:
            pass

    def _send_mode(self):
        """Seçili modu MP'ye gönder — dropdown yanındaki butona basınca."""
        m = self.qa_mode_combo.currentText()
        self.event_bus.mp_command_send.emit({"command": "set_mode", "mode": m})

    def _on_send_alt(self):
        """ALT butonuna basınca input'taki irtifa değerini gönder."""
        alt = self.qa_alt_input.value()
        if alt > 0:
            self.state.own_aircraft.target_alt = alt
            self.event_bus.mp_command_send.emit({"command": "change_alt", "alt": alt})

    def _on_send_spd(self):
        """SPD butonuna basınca input'taki hız değerini gönder."""
        speed = self.qa_spd_input.value()
        if speed > 0:
            self.state.own_aircraft.target_speed = speed
            self.event_bus.mp_command_send.emit({"command": "change_speed", "speed": speed})

    # ── Tools panel (collapsible right-side overlay) ──────────────
    def _build_tools_panel(self) -> QWidget:
        wrap = QWidget()
        wrap.setStyleSheet("background: rgba(9,9,11,200); border-left: 1px solid #3F3F46;")
        outer = QVBoxLayout(wrap)
        outer.setContentsMargins(0, 0, 0, 0); outer.setSpacing(0)

        # Toggle button (◀ = collapse left, ▶ = expand right)
        self.tools_toggle_btn = QPushButton("◀")
        self.tools_toggle_btn.setFixedSize(scale(32), scale(32))
        self.tools_toggle_btn.setStyleSheet(
            f"QPushButton{{font-weight:900;font-size:{scale_pt(12)}pt;color:#a1a1aa;background:#18181b;border:1px solid #3f3f46;border-radius:0;padding:0;}}"
            "QPushButton:hover{color:#fff;background:#27272a;}")
        self.tools_toggle_btn.clicked.connect(self._toggle_tools)
        outer.addWidget(self.tools_toggle_btn, 0, Qt.AlignmentFlag.AlignRight)

        # Collapsible content
        self.tools_content = QWidget()
        self.tools_content.setFixedWidth(scale(200))
        layout = QVBoxLayout(self.tools_content)
        layout.setContentsMargins(6, 6, 6, 6); layout.setSpacing(4)
        outer.addWidget(self.tools_content)
        self.tools_content.hide()
        self._tools_expanded = False

        btn_h = scale(32)

        # Trail
        trail_row = QHBoxLayout()
        lbl = QLabel("TRAIL")
        lbl.setStyleSheet(f"color:#a1a1aa;font-size:{scale_pt(8.5)}pt;font-weight:700;background:transparent;")
        trail_row.addWidget(lbl)
        self.trail_minus_btn = QPushButton("\u2212"); self.trail_minus_btn.setFixedSize(scale(28), btn_h)
        self.trail_minus_btn.setStyleSheet(f"QPushButton{{font-weight:900;font-size:{scale_pt(12)}pt;color:#7bd389;background:#0d1a0d;border:1px solid #7bd389;padding:0;}}"
            "QPushButton:hover{background:#142214;}")
        self.trail_minus_btn.clicked.connect(self._on_trail_minus); trail_row.addWidget(self.trail_minus_btn)
        self.trail_val_label = QLabel(f"{self.state.trail_seconds:.0f}s")
        self.trail_val_label.setFixedSize(scale(48), btn_h); self.trail_val_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.trail_val_label.setStyleSheet(f"color:#fff;font-size:{scale_pt(10)}pt;font-weight:800;background:#18181b;border:1px solid #3f3f46;")
        trail_row.addWidget(self.trail_val_label)
        self.trail_plus_btn = QPushButton("+"); self.trail_plus_btn.setFixedSize(scale(28), btn_h)
        self.trail_plus_btn.setStyleSheet(f"QPushButton{{font-weight:900;font-size:{scale_pt(12)}pt;color:#7bd389;background:#0d1a0d;border:1px solid #7bd389;padding:0;}}"
            "QPushButton:hover{background:#142214;}")
        self.trail_plus_btn.clicked.connect(self._on_trail_plus); trail_row.addWidget(self.trail_plus_btn)
        trail_row.addStretch(); layout.addLayout(trail_row)

        # Fence
        self.fence_btn = QPushButton("FENCE"); self.fence_btn.setCheckable(True); self.fence_btn.setFixedHeight(btn_h)
        self.fence_btn.setStyleSheet(f"QPushButton{{font-weight:700;font-size:{scale_pt(8.5)}pt;color:#7bd389;background:#0d1a0d;border:1px solid #7bd389;padding:0 6px;}}"
            "QPushButton:hover{background:#142214;}"
            "QPushButton:checked{color:#fff;background:#3d0c0c;border:1px solid #ff4a4a;}")
        self.fence_btn.clicked.connect(self._on_fence_clicked); layout.addWidget(self.fence_btn)

        # Standby Circle
        self.standby_circle_btn = QPushButton("STANDBY"); self.standby_circle_btn.setFixedHeight(btn_h)
        self.standby_circle_btn.setStyleSheet(f"QPushButton{{font-weight:700;font-size:{scale_pt(8.5)}pt;color:#e9c46a;background:#1a150a;border:1px solid #e9c46a;padding:0 6px;}}"
            "QPushButton:hover{background:#2a1f0f;}")
        self.standby_circle_btn.clicked.connect(self._on_standby_clicked); layout.addWidget(self.standby_circle_btn)

        layout.addStretch()
        return wrap

    def _toggle_tools(self):
        self._tools_expanded = not self._tools_expanded
        self.tools_content.setVisible(self._tools_expanded)
        self.tools_toggle_btn.setText("▶" if self._tools_expanded else "◀")
        self._reposition_tools_panel()

    def _reposition_tools_panel(self):
        """Keep the collapsible tools panel pinned to the map's right edge.

        Collapsed -> only the 18px toggle shows; expanded -> the panel grows
        leftward while the toggle stays glued to the right edge.
        """
        if not hasattr(self, 'tools_panel') or self.tools_panel is None:
            return
        if self.web_view is None:
            return
        w = self.web_view.width()
        hint = self.tools_panel.sizeHint()
        tp_w = hint.width()
        tp_h = hint.height()
        self.tools_panel.setGeometry(w - tp_w, scale(44), tp_w, tp_h)

    # ── Left-side messages panel (two collapsible sections) ──────
    MSG_PANEL_MIN_W = scale(200)
    MSG_PANEL_MAX_W = scale(600)
    MSG_LIST_MAX_H = scale(350)
    MSG_LIST_MAX_ITEMS = 100

    # Shared item style for both lists.
    _MSG_LIST_STYLE = (
        "QListWidget{color:#c0c0c0;background:#09090b;border:1px solid #27272a;"
        "font-size:%dpt;font-weight:600;}"
        "QListWidget::item{padding:3px 4px;border-bottom:1px solid #1a1a20;}"
        "QListWidget::item:selected{background:#1a2a3a;}"
    )

    def _build_messages_panel(self) -> QWidget:
        wrap = QWidget()
        wrap.setStyleSheet("background: rgba(9,9,11,200); border-right: 1px solid #3F3F46;")
        outer = QVBoxLayout(wrap)
        outer.setContentsMargins(0, 0, 0, 0); outer.setSpacing(0)

        # Master toggle — shows/hides the entire content row (both sections)
        self.msg_toggle_btn = QPushButton("▶")
        self.msg_toggle_btn.setFixedSize(scale(32), scale(32))
        self.msg_toggle_btn.setStyleSheet(
            f"QPushButton{{font-weight:900;font-size:{scale_pt(12)}pt;color:#a1a1aa;"
            "background:#18181b;border:1px solid #3f3f46;border-radius:0;padding:0;}"
            "QPushButton:hover{color:#fff;background:#27272a;}")
        self.msg_toggle_btn.clicked.connect(self._toggle_messages)
        outer.addWidget(self.msg_toggle_btn, 0, Qt.AlignmentFlag.AlignLeft)

        # Content row: sections column + resize handle
        self._msg_content_row = QWidget()
        row_l = QHBoxLayout(self._msg_content_row)
        row_l.setContentsMargins(0, 0, 0, 0); row_l.setSpacing(0)

        self._msg_panel_width = scale(280)
        self.msg_content = QWidget()
        self.msg_content.setFixedWidth(self._msg_panel_width)
        col = QVBoxLayout(self.msg_content)
        col.setContentsMargins(4, 4, 4, 4); col.setSpacing(2)

        # ── "UÇAK" section (real MAVLink STATUSTEXT) ──────────────
        self._aircraft_section = self._build_msg_section("UÇAK", self._msg_panel_width)
        col.addWidget(self._aircraft_section)

        # ── "ARAYÜZ" section (GCS-generated messages) ─────────────
        self._interface_section = self._build_msg_section("ARAYÜZ", self._msg_panel_width)
        col.addWidget(self._interface_section)

        row_l.addWidget(self.msg_content)

        self._msg_resize_handle = _VResizeHandle(self._on_msg_panel_resize)
        row_l.addWidget(self._msg_resize_handle)

        outer.addWidget(self._msg_content_row)
        self._msg_content_row.hide()
        self._msg_expanded = False

        return wrap

    def _build_msg_section(self, title: str, width: int) -> QWidget:
        """Build one collapsible message section: [▼/▶ TITLE] + list widget."""
        from PyQt6.QtWidgets import QListWidget

        sec = QWidget()
        sec.setStyleSheet("background: transparent;")
        sl = QVBoxLayout(sec)
        sl.setContentsMargins(0, 0, 0, 0); sl.setSpacing(1)

        # Section header toggle button
        btn = QPushButton(f"▼ {title}")
        btn.setFixedHeight(scale(24))
        btn.setStyleSheet(
            f"QPushButton{{font-weight:700;font-size:{scale_pt(10)}pt;color:#a1a1aa;"
            "background:#18181b;border:1px solid #27272a;border-radius:2px;"
            "padding:0 6px;text-align:left;}"
            "QPushButton:hover{color:#fff;background:#27272a;}")
        sl.addWidget(btn)

        # List widget (hidden when collapsed)
        lst = QListWidget()
        lst.setStyleSheet(self._MSG_LIST_STYLE % scale_pt(11))
        lst.setMaximumHeight(self.MSG_LIST_MAX_H)
        lst.hide()
        sl.addWidget(lst)

        # Wire toggle — store title as Qt property so collapse/expand
        # can reconstruct button text without closure capture issues.
        btn.setProperty("_sec_title", title)
        btn.clicked.connect(lambda: self._toggle_msg_section(btn, lst))
        # Store references for later access
        sec._title_btn = btn
        sec._lst = lst
        sec._title = title
        return sec

    def _toggle_msg_section(self, btn: QPushButton, lst) -> None:
        """Expand/collapse a single message section."""
        if lst.isVisible():
            lst.hide()
            btn.setText(f"▶ {btn.property('_sec_title') or ''}")
        else:
            lst.show()
            btn.setText(f"▼ {btn.property('_sec_title') or ''}")
        self._reposition_messages_panel()

    def _on_msg_panel_resize(self, dx: float) -> None:
        """Sürüklenerek mesaj panelinin genişliği değiştirilirken çağrılır."""
        new_w = int(self._msg_panel_width + dx)
        new_w = max(self.MSG_PANEL_MIN_W, min(self.MSG_PANEL_MAX_W, new_w))
        if new_w == self._msg_panel_width:
            return
        self._msg_panel_width = new_w
        self.msg_content.setFixedWidth(new_w)
        self._reposition_messages_panel()

    def _toggle_messages(self):
        self._msg_expanded = not self._msg_expanded
        self._msg_content_row.setVisible(self._msg_expanded)
        self.msg_toggle_btn.setText("◀" if self._msg_expanded else "▶")
        self._reposition_messages_panel()

    def _reposition_messages_panel(self):
        if not hasattr(self, 'messages_panel') or self.messages_panel is None:
            return
        if self.web_view is None:
            return
        hint = self.messages_panel.sizeHint()
        mp_w = hint.width()
        mp_h = hint.height()
        self.messages_panel.setGeometry(0, scale(44), mp_w, mp_h)

    # ── Shared message-insertion helper ───────────────────────────
    @staticmethod
    def _append_msg_item(lst, sev: int, text: str) -> None:
        """Append a color-coded, timestamped item to a QListWidget.

        Colors: red (sev ≤ 3), yellow (4-5), neutral (6-7).
        Newest at bottom; keeps max MSG_LIST_MAX_ITEMS items."""
        if sev <= 3:
            color = "#ff5555"
        elif sev <= 5:
            color = "#ffcc00"
        else:
            color = "#c0c0c0"
        ts = time.strftime("%H:%M:%S")
        item_text = f"[{ts}] {text.strip()}"
        from PyQt6.QtWidgets import QListWidgetItem
        from PyQt6.QtGui import QColor
        item = QListWidgetItem(item_text)
        item.setForeground(QColor(color))
        lst.addItem(item)
        lst.scrollToBottom()
        while lst.count() > MapPlusWindow.MSG_LIST_MAX_ITEMS:
            lst.takeItem(0)

    def _on_statustext_msg(self, sev: int, text: str):
        """Real MAVLink STATUSTEXT → "UÇAK" section."""
        if self._dying:
            return
        sec = getattr(self, '_aircraft_section', None)
        if sec is None:
            return
        self._append_msg_item(sec._lst, int(sev), text)

    def _on_interface_log_msg(self, sev: int, text: str):
        """GCS-generated messages → "ARAYÜZ" section."""
        if self._dying:
            return
        sec = getattr(self, '_interface_section', None)
        if sec is None:
            return
        self._append_msg_item(sec._lst, int(sev), text)

    # ── Fence popup ──────────────────────────────────────────────
    def _init_fence_popup(self) -> None:
        self._fence_rows: list = []

        self._fence_popup = QWidget()
        self._fence_popup.setStyleSheet("background: rgba(9,9,11,240); border: 2px solid #e9c46a;")
        fp_layout = QVBoxLayout(self._fence_popup)
        fp_layout.setContentsMargins(8, 8, 8, 8)
        fp_layout.setSpacing(4)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea{background:#09090b;border:1px solid #3f3f46;}QScrollBar:vertical{width:8px;background:#09090b;}QScrollBar::handle:vertical{background:#3f3f46;min-height:20px;}QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0;}")
        self._fence_scroll_content = QWidget()
        self._fence_scroll_content.setStyleSheet("background: transparent;")
        self._fence_scroll_layout = QVBoxLayout(self._fence_scroll_content)
        self._fence_scroll_layout.setContentsMargins(4, 4, 4, 4)
        self._fence_scroll_layout.setSpacing(3)
        self._fence_scroll_layout.addStretch()
        scroll.setWidget(self._fence_scroll_content)
        fp_layout.addWidget(scroll, 1)

        fp_add_row = QHBoxLayout()
        fp_add_row.addStretch()
        self._fence_add_btn = QPushButton("+ KOSE")
        self._fence_add_btn.setFixedSize(scale(88), scale(26))
        self._fence_add_btn.setStyleSheet(f"QPushButton{{font-weight:800;font-size:{scale_pt(8.5)}pt;color:#7bd389;background:#0d1a0d;border:1px solid #7bd389;border-radius:3px;padding:0 5px;}}"
            "QPushButton:hover{background:#142214;}")
        self._fence_add_btn.clicked.connect(self._on_fence_add_corner)
        fp_add_row.addWidget(self._fence_add_btn)
        fp_add_row.addStretch()
        fp_layout.addLayout(fp_add_row)

        fp_btns = QHBoxLayout()
        self._f_draw_btn = QPushButton("DRAW")
        self._f_draw_btn.setStyleSheet(f"QPushButton{{font-weight:800;font-size:{scale_pt(8.5)}pt;color:#7bd389;background:#0d1a0d;border:1px solid #7bd389;border-radius:3px;padding:2px 8px;}}")
        self._f_draw_btn.clicked.connect(self._on_fence_draw)
        fp_btns.addWidget(self._f_draw_btn)
        self._f_cancel_btn = QPushButton("CANCEL")
        self._f_cancel_btn.setStyleSheet(f"QPushButton{{font-weight:800;font-size:{scale_pt(8.5)}pt;color:#ef476f;background:#1a0d0d;border:1px solid #ef476f;border-radius:3px;padding:2px 8px;}}")
        self._f_cancel_btn.clicked.connect(self._on_fence_cancel)
        fp_btns.addWidget(self._f_cancel_btn)
        fp_layout.addLayout(fp_btns)

        self._fence_popup.resize(scale(320), scale(240))
        self._fence_popup.setParent(self.web_view)
        self._fence_popup.hide()

        self._on_fence_add_corner()
        self._on_fence_add_corner()

    def _on_autopan_toggled(self, checked: bool) -> None:
        self._autopan_active = checked
        # Renk on/off (checked/unchecked) EDIT_BTN_STYLE ile Qt tarafindan otomatik.

    def _on_widgets_menu(self) -> None:
        """WIDGETS butonu → harita overlay widget'ları için toggle menüsü."""
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu{background:#1a1a1e;border:1px solid #3F3F46;color:#e0e0e0;}"
            "QMenu::item{padding:4px 20px 4px 8px;}"
            "QMenu::item:selected{background:#2a2a3e;}"
        )
        wv = self.state.widget_visibility

        def _make_action(key: str, label: str):
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(wv.get(key, True))
            action.toggled.connect(lambda checked, k=key: self._toggle_map_widget(k, checked))
            return action

        _make_action("wind", "☰ Wind")
        _make_action("heading", "☰ Heading")
        _make_action("throttle", "☰ Throttle")
        _make_action("altitude", "☰ Altitude")
        menu.exec(self.widgets_btn.mapToGlobal(self.widgets_btn.rect().bottomLeft()))

    def _toggle_map_widget(self, key: str, visible: bool) -> None:
        """Harita overlay widget'ını aç/kapat ve state'e kaydet."""
        self.state.widget_visibility[key] = visible
        self.state.save()
        widget_map = {
            "wind": self.wind_widget,
            "heading": self.heading_widget,
            "throttle": self.throttle_bar,
            "altitude": self.alt_side,
        }
        w = widget_map.get(key)
        if w is not None:
            w.setVisible(visible)

    def _on_trail_minus(self) -> None:
        val = max(3, self.state.trail_seconds - 3)
        self.state.trail_seconds = val
        self.trail_val_label.setText(f"{val:.0f}s")

    def _on_trail_plus(self) -> None:
        val = min(120, self.state.trail_seconds + 3)
        self.state.trail_seconds = val
        self.trail_val_label.setText(f"{val:.0f}s")

    # ── Quick Actions handlers ────────────────────────────────────

    def _on_qa_arm(self) -> None:
        self.event_bus.mp_command_send.emit({"command": "arm"})

    def _on_qa_disarm(self) -> None:
        """DISARM butonu: önce normal disarm gönder,
        başarısız olursa 2.5s sonra popup ile force sor."""
        self.event_bus.mp_command_send.emit({"command": "disarm"})
        # 2.5 saniye sonra hala armed ise force disarm sor
        self._disarm_check_timer = QTimer(self)
        self._disarm_check_timer.setSingleShot(True)
        self._disarm_check_timer.timeout.connect(self._check_force_disarm)
        self._disarm_check_timer.start(1200)

    def _check_force_disarm(self):
        """Eğer uçak hala armed ise force disarm popup'ı göster."""
        if self._dying:
            return
        armed = self.state.own_aircraft.armed
        if not armed:
            return  # disarm başarılı
        from PyQt6.QtWidgets import QMessageBox
        ans = QMessageBox.question(
            self, "Disarm Failed",
            "Normal disarm failed.\nForce disarm?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.event_bus.mp_command_send.emit({"command": "force_disarm"})

    # ── Competition box ───────────────────────────────────────────────

    def _on_fence_clicked(self, checked: bool) -> None:
        if checked:
            # Popup'ı FENCE butonunun SOLUNA konumlandır — buton sağ kenara
            # sabitli tools_panel içinde, sağa/aşağıya açılırsa ekran
            # dışına taşıp kırpılıyordu.
            btn_pos = self.fence_btn.mapTo(self.web_view, self.fence_btn.rect().topLeft())
            popup_w = self._fence_popup.width()
            popup_h = self._fence_popup.height()
            x = btn_pos.x() - popup_w
            if x < 0:
                x = 0
            y = btn_pos.y()
            max_y = max(0, self.web_view.height() - popup_h)
            if y > max_y:
                y = max_y
            self._fence_popup.move(x, y)
            self._fence_popup.show()
            self._fence_popup.raise_()
        else:
            self._fence_popup.hide()

    def _on_fence_add_corner(self) -> None:
        """Add a new corner input row to the fence popup."""
        idx = len(self._fence_rows) + 1

        def _make_input(placeholder):
            inp = QLineEdit()
            inp.setPlaceholderText(placeholder)
            inp.setStyleSheet(
                "color: #fff; background: #09090b; border: 1px solid #3f3f46;"
                f" font-size: {scale_pt(9)}pt; padding: 2px 6px;"
            )
            return inp

        row_widget = QWidget()
        row_widget.setStyleSheet("background: transparent;")
        row_layout = QHBoxLayout(row_widget)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(3)

        lbl = QLabel(f"{idx}.")
        lbl.setStyleSheet(f"color: #a1a1aa; font-weight: 800; font-size: {scale_pt(9)}pt; background: transparent;")
        lbl.setFixedWidth(scale(20))
        row_layout.addWidget(lbl)

        lat_inp = _make_input(f"K{idx} Enlem")
        lon_inp = _make_input(f"K{idx} Boylam")
        row_layout.addWidget(lat_inp)
        row_layout.addWidget(lon_inp)

        # Remove button (×) — only useful when > 2 corners
        rm_btn = QPushButton("×")
        rm_btn.setFixedSize(scale(22), scale(22))
        rm_btn.setStyleSheet(
            f"QPushButton {{ font-weight: 900; font-size: {scale_pt(11)}pt;"
            " color: #ef476f; background: #1a0d0d;"
            " border: 1px solid #ef476f; }"
            "QPushButton:hover { background: #3d0c0c; color: #fff; }"
        )
        rm_btn.clicked.connect(lambda _, rw=row_widget: self._on_fence_remove_corner(rw))
        row_layout.addWidget(rm_btn)

        # Insert before the stretch at the end
        self._fence_scroll_layout.insertWidget(
            self._fence_scroll_layout.count() - 1, row_widget)
        self._fence_rows.append((lat_inp, lon_inp, row_widget, lbl, rm_btn))
        self._update_fence_row_labels()

    def _on_fence_remove_corner(self, row_widget: QWidget) -> None:
        """Remove a corner row (keep at least 2)."""
        if len(self._fence_rows) <= 2:
            return  # minimum 2 köşe
        for i, (lat_inp, lon_inp, rw, lbl, rm_btn) in enumerate(self._fence_rows):
            if rw is row_widget:
                self._fence_scroll_layout.removeWidget(rw)
                rw.deleteLater()
                del self._fence_rows[i]
                break
        self._update_fence_row_labels()

    def _update_fence_row_labels(self) -> None:
        """Re-number corner labels after add/remove."""
        for i, (lat_inp, lon_inp, rw, lbl, rm_btn) in enumerate(self._fence_rows):
            lbl.setText(f"{i + 1}.")
            lat_inp.setPlaceholderText(f"K{i + 1} Enlem")
            lon_inp.setPlaceholderText(f"K{i + 1} Boylam")
        # Hide remove buttons if only 2 corners remain
        show_rm = len(self._fence_rows) > 2
        for _, _, _, _, rm_btn in self._fence_rows:
            rm_btn.setVisible(show_rm)

    def _load_fence_corners(self, corners: list) -> None:
        """Kayıtlı fence köşelerini popup input alanlarına yükle (başlangıçta)."""
        # Mevcut varsayılan row'ları temizle
        for _, _, rw, _, _ in list(self._fence_rows):
            self._fence_scroll_layout.removeWidget(rw)
            rw.deleteLater()
        self._fence_rows.clear()
        # Kayıtlı her köşe için row ekle
        for i, (lat, lon) in enumerate(corners):
            self._on_fence_add_corner()
            lat_inp, lon_inp, _, _, _ = self._fence_rows[-1]
            lat_inp.setText(f"{lat:.7f}")
            lon_inp.setText(f"{lon:.7f}")
        # En az 2 köşe garantile
        while len(self._fence_rows) < 2:
            self._on_fence_add_corner()
        self._update_fence_row_labels()

    def _on_fence_draw(self) -> None:
        corners = []
        for lat_inp, lon_inp, _, _, _ in self._fence_rows:
            try:
                lat = float(lat_inp.text().strip() or 0)
                lon = float(lon_inp.text().strip() or 0)
            except ValueError:
                return
            if abs(lat) < 1 or abs(lon) < 1:
                return
            corners.append([lat, lon])
        if len(corners) < 2:
            return
        self.web_view.drawFence(corners)
        # Persist: oturumlar arası kalsın
        self.state.fence_corners = corners
        self.state.save()
        self.fence_btn.setChecked(False)
        self._fence_popup.hide()

    def _on_fence_cancel(self) -> None:
        self.fence_btn.setChecked(False)
        self._fence_popup.hide()

    # ── Waypoint display & edit ───────────────────────────────────────

    MAV_CMD_NAMES = {
        16: "WP", 17: "LOITER", 18: "LOITER_TIME",
        19: "LOITER_TURNS", 20: "NAV_RETURN_TO_LAUNCH",
        21: "LAND", 22: "TAKEOFF", 31: "NAV_NAV_SCRIPT_TIME",
        32: "NAV_NAV_SCRIPT_TIME", 33: "NAV_NAV_ATTUDE_TIME",
        34: "NAV_NAV_GUIDED", 80: "NAV_NAV_SET_YAW_SPEED",
        84: "NAV_NAV_DELAY", 85: "NAV_NAV_ARM",
        92: "NAV_NAV_SET_WP", 93: "NAV_NAV_SET_WP_DISTANCE",
        94: "NAV_NAV_SET_WP_SPEED",
        112: "COND_DELAY", 113: "COND_CHANGE_ALT",
        115: "COND_YAW", 183: "DO_SET_SERVO",
        200: "DO_JUMP", 211: "DO_SET_MISSION_CURRENT",
    }

    def _on_waypoints_updated(self, wps: list) -> None:
        """Waypoint listesini haritada göster — EDIT modu kapalıysa.
        
        READ ile gelen gerçek mission'u olduğu gibi gösterir,
        QR merge/replace YAPILMAZ. QR overlay ayrı bir katmandır.
        """
        if self._dying:
            return
        self._last_wps_sent = list(wps)
        if self._mission_edit_mode:
            return
        self.web_view.setWaypoints(wps)
        # Kayıtlı standby WP'sini geri yükle
        standby = self.state.selected_waypoint_seq
        if standby >= 0:
            self._selected_wp_seq = standby
            self.web_view.setSelectedWp(standby)
            if hasattr(self, 'standby_wp_label'):
                self.standby_wp_label.setText(str(standby))

    # ── QR_MISSION_PLAN seq → key mapping (YKI prepare_mission ile aynı) ──
    _QR_SEQ_MAP = {6: "wp1", 7: "wp2", 8: "wp3", 9: "wp4"}

    def _merge_qr_mission_plan(self, wps: list) -> list:
        """QR_MISSION_PLAN'deki waypoint'leri mevcut listeye merge et.
        Seq 5-9 arası WP'leri QR planındakilerle değiştirir."""
        qr_plan = self.state.qr_mission_plan
        if not qr_plan or not isinstance(qr_plan, dict):
            return wps
        # Build lookup: seq → QR plan entry
        qr_by_seq = {}
        for seq, key in self._QR_SEQ_MAP.items():
            entry = qr_plan.get(key)
            if isinstance(entry, dict) and entry.get("lat"):
                qr_by_seq[seq] = entry
        if not qr_by_seq:
            return wps
        # Merge: replace matching seq waypoints
        merged = []
        for wp in wps:
            seq = wp.get("seq", -1)
            if seq in qr_by_seq:
                entry = qr_by_seq[seq]
                wp = dict(wp)  # shallow copy so we don't mutate original
                wp["lat"] = float(entry.get("lat", wp.get("lat", 0)))
                wp["lon"] = float(entry.get("lon", wp.get("lon", 0)))
                wp["alt"] = float(entry.get("alt", wp.get("alt", 0)))
                wp["cmd"] = 16  # NAV_WAYPOINT
                # Carry over accept_radius from YKI plan (if present)
                ar = entry.get("accept_radius")
                if ar is not None:
                    wp["param2"] = float(ar)
            merged.append(wp)
        return merged

    def _on_standby_clicked(self) -> None:
        """STANDBY butonu: WP seçim moduna gir, haritada bir WP'ye tıkla."""
        self._waypoint_edit_mode = True
        self.web_view.setMissionEditSub("")
        self.web_view.setEditVisibility(False)
        self.web_view.startEditMode()
        if self._last_wps_sent:
            self.web_view.setWaypoints(self._last_wps_sent)
        # Buton kırmızı yansın (seçim modunda)
        if hasattr(self, 'standby_circle_btn'):
            self.standby_circle_btn.setStyleSheet(
                f"QPushButton{{font-weight:700;font-size:{scale_pt(8.5)}pt;color:#fff;"
                f"background:#3d0c0c;border:1px solid #ff4a4a;padding:0 8px;}}")
        self._me_status.setText("Haritada standby WP'sini seçin...")

    def _on_standby_circle_toggled(self, checked: bool) -> None:
        """STANDBY CIRCLE toggle — açıkken WP seç, seçileni STANDBY_WAYPOINT yap."""
        if checked:
            # WP seçim moduna gir — QR merged WP'leri göster.
            # EDIT modundan kalma state'i temizle: _mission_edit_sub boş
            # olmalı (tıklama WP hit-test'e gitsin), _edit_visibility False
            # olmalı (WP'ler çizilsin).
            self._waypoint_edit_mode = True
            self.web_view.setMissionEditSub("")
            self.web_view.setEditVisibility(False)
            self.web_view.startEditMode()
            if self._last_wps_sent:
                self.web_view.setWaypoints(self._last_wps_sent)
            if hasattr(self, 'standby_circle_btn'):
                self.standby_circle_btn.setStyleSheet(
                    f"QPushButton{{font-weight:700;font-size:{scale_pt(8.5)}pt;color:#fff;background:#3d0c0c;border:1px solid #ff4a4a;padding:0 8px;}}")
        else:
            # Seçimi iptal et — normal görünüme dön
            self._waypoint_edit_mode = False
            self._selected_wp_seq = -1
            self.state.selected_waypoint_seq = -1
            self._wp_edit_cache = {}
            self.web_view.setSelectedWp(-1)
            self.web_view.stopEditMode()
            if hasattr(self, 'standby_wp_label'):
                self.standby_wp_label.setText("--")
            if hasattr(self, 'standby_circle_btn'):
                self.standby_circle_btn.setStyleSheet(
                    f"QPushButton{{font-weight:700;font-size:{scale_pt(8.5)}pt;color:#e9c46a;background:#1a150a;border:1px solid #e9c46a;padding:0 8px;}}")
            if self._last_wps_sent:
                self.web_view.setWaypoints(self._last_wps_sent)
            self.event_bus.state_changed.emit("standby_wp")

    def _on_wp_selected(self, seq: int) -> None:
        """JS'den gelen WP seçimi — STANDBY CIRCLE için."""
        self._selected_wp_seq = int(seq)
        self.web_view.setSelectedWp(int(seq))
        # Sadece STANDBY modunda standby değiştir (WP edit modunda değil)
        if not self.web_view._wpe_mode:
            self.state.selected_waypoint_seq = int(seq)
            self.event_bus.state_changed.emit("standby_wp")
            if hasattr(self, 'standby_wp_label'):
                self.standby_wp_label.setText(str(seq))
            self.state.save()
            # STANDBY modundan çık — SONRA kırmızı çerçeveyi ayarla
            self._waypoint_edit_mode = False
            self.web_view.stopEditMode()
            self.web_view.setSelectedWp(int(seq))
            # STANDBY butonu normale dönsün
            if hasattr(self, 'standby_circle_btn'):
                self.standby_circle_btn.setStyleSheet(
                    f"QPushButton{{font-weight:700;font-size:{scale_pt(8.5)}pt;color:#e9c46a;"
                    f"background:#1a150a;border:1px solid #e9c46a;padding:0 8px;}}"
                    "QPushButton:hover{background:#2a1f0f;}")
            self._me_status.setText(f"Standby: WP{seq}")
        # WP edit modunda _on_wp_selected hiçbir şey yapmaz —
        # standby sınırları sadece WPE açılırken veya STANDBY butonu ile değişir.

    # ── Kilitlenme modu (YOLO popup) ──────────────────────────────────

    def _on_kilitlenme_clicked(self, mod: int) -> None:
        """0=AUTO (klasik YOLO), 1=MANUEL (haritadan düşman seç, tıklayınca follow).

        MANUEL'e geçince: follow temizlenir, düşman seçimi beklenir
        AUTO'ya geçince:   follow temizlenir, YKI otomatik yönetir"""
        self.state.kilitlenme_mod = int(mod)
        self._yolo_popup_pending = False
        if not self.state.lock_enabled:
            set_mode_enabled(self.state, MODE_LOCK, True)
        # Her iki yönde de follow + seçimi temizle
        self.state.follow_active = False
        self.state.followed_enemy_id = None
        self.state.selected_enemy_id = None
        self.web_view.selectEnemy(-1)
        self._sync_mode_buttons()
        self.event_bus.state_changed.emit("modes")

    # ── Waypoint go ─────────────────────────────────────────────────

    def _on_go_wp_clicked(self, checked: bool) -> None:
        """WP butonuna basildi: NONE (MOD 4) -> 2s bekle -> MP'ye go-wp komutu."""
        if checked:
            self._wp_pending = True
            self.go_wp_btn.setText("MOD4")
            wp = int(self.qa_wp_combo.currentText() or 0)
            self.go_wp_btn.setStyleSheet(
                f"QPushButton{{font-weight:700;font-size:{scale_pt(7.5)}pt;color:#f4a261;padding:0 4px;"
                "background:#1f140a;border:1px solid #f4a261;border-radius:0;}")
            # Önce MOD 4'e geç ve orada KAL — WP gönderildikten sonra da MOD 4
            # kalır (diğer scripte MOD 4 sinyali gider, timeout ile beklenir).
            set_mode_enabled(self.state, MODE_NONE, True)
            self._sync_mode_buttons()
            self.event_bus.state_changed.emit("modes")
            self._wp_target = wp
            self._wp_timer.start(2000)
        else:
            self._wp_timer.stop()
            self._wp_pending = False
            self._reset_go_wp_button()

    def _on_wp_confirm(self) -> None:
        """0.5s sonra: MP'ye go-wp gönder, sonra eski moda dön."""
        if not self._wp_pending:
            return
        self._wp_pending = False

        if not self.state.none_mode:
            self.go_wp_btn.setChecked(False)
            self._reset_go_wp_button()
            return

        wp = getattr(self, '_wp_target', 0)
        self.event_bus.mp_command_send.emit({
            "command": "go_wp",
            "wp": wp,
        })
        self.go_wp_btn.setChecked(False)
        self._reset_go_wp_button()
        # MOD 4'te KAL — önceki moda geri DÖNME (kullanıcı isteği).

    def _reset_go_wp_button(self) -> None:
        """WP butonunu üst bardaki kompakt stiline döndür."""
        self.go_wp_btn.setText("WP")
        self.go_wp_btn.setStyleSheet(
            f"QPushButton{{font-weight:700;font-size:{scale_pt(8.5)}pt;color:#e9c46a;background:#1a150a;border:1px solid #e9c46a;border-radius:0;padding:0 6px;}}"
            "QPushButton:hover{background:#2a1f0f;}"
            "QPushButton:checked{color:#ff4a4a;background:#1a0d0d;border:1px solid #ff4a4a;}"
            "QPushButton:pressed{background:#e9c46a;color:#000;}")

    # ── LAND button (timeout YOK, event-driven) ───────────────────

    def _on_land_clicked(self, checked: bool) -> None:
        """LAND butonu: basılı değilken veya sekans aktifken → İPTAL.
        Basılı ve sekans pasif → BAŞLAT (2-stage, timeout'suz)."""
        # Sekans zaten aktif → iptal et
        if self._land_stage2_active:
            self._cancel_land_stage2()
            self._land_timer.stop()
            self._land_pending = False
            self.land_btn.setChecked(False)
            self._reset_land_button()
            return

        if not checked:
            return

        # ── BAŞLAT ──────────────────────────────────────────────────
        land_wp = int(self.qa_land_combo.currentText() or 11)
        standby_wp = int(getattr(self.state, "selected_waypoint_seq", -1) or -1)
        if standby_wp < 0:
            standby_wp = land_wp

        self.land_btn.setStyleSheet(
            f"QPushButton{{font-weight:700;font-size:{scale_pt(7.5)}pt;color:#f4a261;padding:0 4px;"
            "background:#1f140a;border:1px solid #f4a261;border-radius:0;}")
        set_mode_enabled(self.state, MODE_NONE, True)
        self._sync_mode_buttons()
        self.event_bus.state_changed.emit("modes")

        self._land_target = land_wp
        self._land_standby_target = standby_wp
        land_alt = self._find_wp_alt(land_wp)
        self._land_stage2_alt = land_alt

        if standby_wp == land_wp:
            self.event_bus.mp_command_send.emit({
                "command": "go_wp",
                "wp": land_wp,
            })
            self.land_btn.setChecked(False)
            self._reset_land_button()
            return

        # Stage 1: standby WP'ye git + AUTO teyit sonrası irtifa
        self.event_bus.mp_command_send.emit({
            "command": "go_wp",
            "wp": standby_wp,
        })

        self._land_stage2_active = True
        self._land_stage2_alt_pending = True
        self._land_stage2_target = land_wp
        self.land_btn.setChecked(False)
        self.land_btn.setText("İPTAL")
        self.land_btn.setStyleSheet(
            f"QPushButton{{font-weight:700;font-size:{scale_pt(7.5)}pt;color:#ef476f;padding:0 4px;"
            "background:#1a0d0d;border:1px solid #ef476f;border-radius:0;}"
            "QPushButton:hover{background:#2a1010;}")

    def _find_wp_alt(self, seq: int) -> float:
        """Waypoint listesinden seq numaralı WP'nin irtifasını bul."""
        wps = getattr(self, '_last_wps_sent', []) or []
        for wp in wps:
            if isinstance(wp, dict) and wp.get("seq", -1) == seq:
                return float(wp.get("alt", 0.0) or 0.0)
        # fallback: mission_params'taki land_wp_alt
        return float(getattr(self.state.mission_params, "land_wp_alt", 22.0) or 22.0)

    def _check_land_stage2_from_telemetry(self, own) -> None:
        """Telemetri geldikçe çağrılır — timeout yok, gerçek irtifa verisine bakar."""
        if not self._land_stage2_active:
            return
        # NONE modundan çıkılmışsa iptal
        if not self.state.none_mode:
            self._cancel_land_stage2()
            self._reset_land_button()
            return
        if own is None or abs(own.lat) < 0.0001:
            return

        # ── AUTO teyit edilince irtifa komutunu gönder (race-condition fix) ──
        if getattr(self, '_land_stage2_alt_pending', False):
            if own.mode == "AUTO":
                self._land_stage2_alt_pending = False
                try:
                    self.event_bus.mp_command_send.emit({
                        "command": "change_alt",
                        "alt": self._land_stage2_alt,
                    })
                except Exception:
                    pass
            return  # henüz irtifa kontrolüne geçme

        # Pilot otopilot modunu değiştirdiyse (AUTO dışı) iptal
        if own.mode and own.mode != "AUTO" and own.mode != "UNKNOWN":
            self._cancel_land_stage2()
            self._reset_land_button()
            return
        land_alt = self._land_stage2_alt
        if abs(own.alt - land_alt) <= 10.0:
            self._land_stage2_active = False
            land_wp = self._land_stage2_target
            self.event_bus.mp_command_send.emit({
                "command": "go_wp",
                "wp": land_wp,
            })
            self._reset_land_button()

    def _cancel_land_stage2(self) -> None:
        """Stage-2 izlemeyi durdur, LAND akışını iptal et."""
        self._land_stage2_active = False
        self._land_stage2_alt_pending = False
        self._land_stage2_target = 0

    def _reset_land_button(self) -> None:
        """LAND butonunu üst bardaki kompakt stiline döndür."""
        self._cancel_land_stage2()
        self.land_btn.setText("LAND")
        self.land_btn.setStyleSheet(
            f"QPushButton{{font-weight:700;font-size:{scale_pt(8.5)}pt;color:#ef476f;background:#1a0d0d;border:1px solid #ef476f;border-radius:0;padding:0 6px;}}"
            "QPushButton:hover{background:#2a1010;}"
            "QPushButton:checked{color:#ff4a4a;background:#1a0d0d;border:1px solid #ff4a4a;}"
            "QPushButton:pressed{background:#ef476f;color:#000;}")

    # ── Fly-To (harita sağ tık → GUIDED goto) ───────────────────────

    def _on_fly_to_requested(self, lat: float, lon: float, alt: float) -> None:
        """Haritada sağ tık 'fly-to': önce MOD 4'e geç, timeout kadar bekle
        (diğer scripte MOD 4 sinyali gidip standby'a geçsin), sonra GUIDED ile
        hedefe git. WP/LAND gibi MOD 4'te KALIR. Hedefe ulaşılana kadar haritada
        hedef dairesi + uçaktan hedefe dinamik çizgi gösterilir."""
        self._fly_to_target = (float(lat), float(lon), float(alt))
        self._fly_to_pending = True
        self._fly_to_active = True
        self.web_view.setFlyToTarget(float(lat), float(lon))
        set_mode_enabled(self.state, MODE_NONE, True)
        self._sync_mode_buttons()
        self.event_bus.state_changed.emit("modes")
        self._fly_to_timer.start(2000)

    def _on_fly_to_confirm(self) -> None:
        """2s sonra: MOD 4 hâlâ aktifse GUIDED goto komutunu MP'ye gönder."""
        if not self._fly_to_pending:
            return
        self._fly_to_pending = False
        if not self.state.none_mode:
            self._clear_fly_to_marker()  # bu arada mod değişmiş → iptal
            return
        tgt = self._fly_to_target
        if not tgt:
            self._clear_fly_to_marker()
            return
        lat, lon, alt = tgt
        self.event_bus.mp_command_send.emit({
            "command": "fly_to",
            "lat": lat, "lon": lon, "alt": alt,
        })
        # MOD 4'te KAL — geri dönme. Marker hedefe ulaşana kadar durur.

    def _clear_fly_to_marker(self) -> None:
        """Fly-to hedef marker'ını (daire+çizgi) temizle ve durumu sıfırla."""
        self._fly_to_pending = False
        self._fly_to_active = False
        self._fly_to_timer.stop()
        self.web_view.clearFlyToTarget()

    # ── READ WP button (5s delay → send read_wp to MP via UDP) ────

    def _on_read_wp_clicked(self, checked: bool) -> None:
        """READ butonuna basılınca 5 saniye say, sonra MP'ye read_wp gönder."""
        if checked:
            self.read_wp_btn.setText("WAIT")
            self.read_wp_btn.setStyleSheet(
                f"QPushButton{{font-weight:700;font-size:{scale_pt(7.5)}pt;color:#f4a261;padding:0 3px;"
                "background:#1f140a;border:1px solid #f4a261;border-radius:0;}")
            self._read_wp_timer.start(2000)
        else:
            self._read_wp_timer.stop()
            self._reset_read_wp_button()

    def _on_read_wp_confirm(self) -> None:
        """5 saniye sonra: MP'ye read_wp komutu gönder."""
        self.event_bus.mp_command_send.emit({"command": "read_wp"})
        self.read_wp_btn.setChecked(False)
        self._reset_read_wp_button()

    def _reset_read_wp_button(self) -> None:
        """READ butonunu üst bardaki kompakt stiline döndür."""
        self.read_wp_btn.setText("READ")
        self.read_wp_btn.setStyleSheet(
            f"QPushButton{{font-weight:700;font-size:{scale_pt(7.5)}pt;color:#7bd389;background:#0d1a0d;border:1px solid #7bd389;border-radius:0;padding:0 3px;}}"
            "QPushButton:hover{background:#142214;}"
            "QPushButton:checked{color:#f4a261;background:#1f140a;border:1px solid #f4a261;}")

    # ── Mode click handlers (emit state_changed for cross-window sync) ──

    def _on_mode_clicked(self, mode: str, checked: bool) -> None:
        if checked and mode not in {MODE_NONE, MODE_BEKLE} and self.yki_client is not None and not self.yki_client.is_connected:
            self._show_tcp_required()
            self._sync_mode_buttons()
            return
        set_mode_enabled(self.state, mode, bool(checked))
        self._sync_mode_buttons()
        self.event_bus.state_changed.emit("modes")

    def _show_tcp_required(self) -> None:
        dlg = TcpConnectDialog(
            self, title="TCP Bağlantısı Gerekli",
            message="Önce TCP bağlantısı kurunuz.",
            reconnect_cb=lambda: self.yki_client.connect_to_server(
                self.yki_client.host, self.yki_client.port),
            button_text="Bağlan",
        )
        dlg.show()

    def _on_yolo_toggle(self, mode: str, checked: bool) -> None:
        """YOLO toggle: OFF hemen kapatır, ON ise sadece popup'ı açar."""
        if not checked:
            self._yolo_popup_pending = False
            set_mode_enabled(self.state, mode, False)
            self._sync_mode_buttons()
            self.event_bus.state_changed.emit("modes")
            return
        # TCP kontrolü
        if self.yki_client is not None and not self.yki_client.is_connected:
            self._show_tcp_required()
            self._sync_mode_buttons()
            return
        # Açma: popup'ı göster
        self._yolo_popup_pending = True
        if hasattr(self, '_yolo_popup_wrap') and self._yolo_popup_wrap is not None:
            self._yolo_popup_wrap.setVisible(True)
        btn = getattr(self, '_mode_btn_lock', None)
        if btn is not None:
            btn.setChecked(False)
            btn.setText("OFF")
            btn.setStyleSheet(self.BTN_OFF_STYLE)

    def _on_qr_toggle(self, mode: str, checked: bool) -> None:
        """QR toggle: acarken QR koordinat ve standby WP kontrolu yapar."""
        if not checked:
            set_mode_enabled(self.state, mode, False)
            self._sync_mode_buttons()
            self.event_bus.state_changed.emit("modes")
            return
        # TCP kontrolu
        if self.yki_client is not None and not self.yki_client.is_connected:
            self._show_tcp_required()
            self._sync_mode_buttons()
            return
        from PyQt6.QtWidgets import QMessageBox

        # QR koordinat kontrolu
        if abs(self.state.qr_lat) < 0.0001 and abs(self.state.qr_lon) < 0.0001:
            QMessageBox.warning(self, "QR Koordinat Eksik",
                "Once QR koordinati secin!\nHaritadan bir noktaya tiklayin veya koordinat girin.")
            self._sync_mode_buttons()
            return

        # Standby loiter WP kontrolu
        loiter_seq = self._find_loiter_seq()
        if loiter_seq is None:
            QMessageBox.warning(self, "Standby WP Eksik",
                "Mission'da Loiter (standby) waypoint'i bulunamadi!\n"
                "Once mission'i yukleyin.")
            self._sync_mode_buttons()
            return

        ans = QMessageBox.question(
            self, "Mod 2",
            "Mod 2'ye gecilsin mi?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            self._sync_mode_buttons()
            return
        set_mode_enabled(self.state, mode, True)
        self._sync_mode_buttons()
        self.event_bus.state_changed.emit("modes")

    # ── QR preview on map ────────────────────────────────────────────
    _QR_PREVIEW_ORDER = ["entry_start", "entry_end", "dive_mid", "entry_dive", "exit_dive"]

    def _on_qr_map_set(self, lat: float, lon: float) -> None:
        """Harita tıkla/sürükle → spinbox + state + marker'ı güncelle.
        State'e HER ZAMAN yazılır ki qr_geometry önizlemesi (control_window)
        güncel koordinatları okusun. Sadece Arayüz seçiliyken işlenir."""
        # Always update state so the QR preview always reads the latest coords
        self.state.qr_lat = float(lat)
        self.state.qr_lon = float(lon)
        if not hasattr(self, '_me_qr_source') or self._me_qr_source is None:
            # Fallback: popup yok — state güncellendi, harita marker'ı bas
            self.state.save()
            self.event_bus.qr_coords_updated.emit(float(lat), float(lon))
            self.web_view.updateQrEditMarker(lat, lon)
            return
        if self._me_qr_source.currentIndex() != 1:
            return
        self._me_qr_lat.setValue(float(lat))   # valueChanged → dirty
        self._me_qr_lon.setValue(float(lon))
        self.web_view.updateQrEditMarker(lat, lon)

    def _on_qr_preview_ready(self, plan) -> None:
        """plan dict ise 5 waypoint'i sarı önizleme katmanı olarak çiz; None ise temizle."""
        if self._dying:
            return
        if not plan or not isinstance(plan, dict):
            self.web_view.clearQrPreview()
            return
        pts = []
        for key in self._QR_PREVIEW_ORDER:
            e = plan.get(key)
            if isinstance(e, dict) and e.get("lat") is not None:
                pts.append({
                    "lat": float(e.get("lat", 0.0)),
                    "lon": float(e.get("lon", 0.0)),
                    "alt": float(e.get("alt", 0.0)),
                    "key": key,
                })
        if not pts:
            self.web_view.clearQrPreview()
            return
        self.web_view.showQrPreview(pts)

    def _apply_qr_source_enabled(self) -> None:
        """Lat/Lon kutuları sadece Arayüz'de aktif."""
        if not hasattr(self, '_me_qr_source') or self._me_qr_source is None:
            return
        manual = self._me_qr_source.currentIndex() == 1
        self._me_qr_lat.setEnabled(manual)
        self._me_qr_lon.setEnabled(manual)

    def _set_qr_dirty(self, dirty: bool) -> None:
        """Bekleyen değişiklik varsa KAYDET yeşil (aktif), yoksa sönük koyu gri."""
        if not hasattr(self, '_me_qr_save_btn') or self._me_qr_save_btn is None:
            return
        self._qr_dirty = bool(dirty)
        if dirty:
            self._me_qr_save_btn.setStyleSheet(
                f"QPushButton{{font-weight:900;font-size:{scale_pt(9)}pt;color:#fff;background:#1f7a3d;"
                "border:2px solid #4ade80;padding:2px 6px;}"
                "QPushButton:hover{background:#258a47;}"
            )
        else:
            self._me_qr_save_btn.setStyleSheet(
                f"QPushButton{{font-weight:700;font-size:{scale_pt(9)}pt;color:#71717a;background:#27272a;"
                "border:1px solid #3f3f46;padding:2px 6px;}"
            )

    def _on_qr_source_changed_popup(self, idx: int) -> None:
        """Kaynak combo değişti — ANINDA UYGULANMAZ; sadece beklemeye alınır (KAYDET yakılır)."""
        self._apply_qr_source_enabled()
        if idx == 1:
            qlat = float(getattr(self.state, "qr_lat", 0.0) or 0.0)
            qlon = float(getattr(self.state, "qr_lon", 0.0) or 0.0)
            if abs(qlat) > 1e-9 and abs(qlon) > 1e-9:
                self.web_view.updateQrEditMarker(qlat, qlon)
        else:
            self.web_view.clearQrEditMarker()
        if not self._qr_loading:
            self._set_qr_dirty(True)

    def _on_qr_field_changed(self, *args) -> None:
        """Lat/Lon kutusu değişti → beklemeye al (KAYDET yak)."""
        if not self._qr_loading:
            self._set_qr_dirty(True)

    def _on_qr_save(self) -> None:
        """Çok amaçlı KAYDET: kaynak + (Arayüz'de) koordinatı state'e işle."""
        if not hasattr(self, '_me_qr_source') or self._me_qr_source is None:
            return
        src = int(self._me_qr_source.currentIndex())
        self.state.qr_source = src
        if src == 1:
            self.state.qr_lat = float(self._me_qr_lat.value())
            self.state.qr_lon = float(self._me_qr_lon.value())
        self.state.save()
        self._set_qr_dirty(False)
        if self._mission_edit_sub == "qr":
            self._update_mission_edit_ui()
        if src == 1:
            self.web_view.updateQrEditMarker(self.state.qr_lat, self.state.qr_lon)
        else:
            self.web_view.clearQrEditMarker()
        # YKI'ye hemen gönder (broadcaster qr_saved'e bağlı → _broadcast_once)
        self.event_bus.qr_saved.emit({
            "QR_SOURCE": src,
            "QR_LAT": self.state.qr_lat,
            "QR_LON": self.state.qr_lon,
        })

    def _on_qr_coords_updated(self, lat: float, lon: float) -> None:
        """YKI'den QR koordinatı güncellendi (Sunucu modu) → haritada QR marker'ını
        anında güncelle; QR popup'ı açıksa lat/lon alanlarını ve marker'ı doldur."""
        if self._dying:
            return
        # Haritadaki ana QR marker'ını güncelle
        self._emit_qr_if_changed()
        # Mission edit popup'ta QR sekmesi açıksa spinbox'ları güncelle
        if not hasattr(self, '_me_qr_lat') or self._me_qr_lat is None:
            return
        if self._mission_edit_sub != "qr":
            return
        self._qr_loading = True
        try:
            self._me_qr_lat.setValue(float(lat))
            self._me_qr_lon.setValue(float(lon))
        finally:
            self._qr_loading = False
        self._set_qr_dirty(False)

    def _on_short_clicked(self, code: int, checked: bool) -> None:
        set_short_mod_force(self.state, code, bool(checked))
        self._sync_mode_buttons()
        self.event_bus.state_changed.emit("short_mod_override")

    # ── Box helper ───────────────────────────────────────────────────────

    def _box(self, title: str, child: QWidget) -> QGroupBox:
        box = QGroupBox(title)
        layout = QVBoxLayout(box)
        layout.setContentsMargins(10, 16, 10, 10)
        layout.addWidget(child)
        return box

    def _on_enemy_map_clicked(self, team_id: int) -> None:
        """Called from JS when user clicks an enemy marker on the map.

        Sadece YOLO MANUEL (kilitlenme_mod=1, lock_enabled=True) aktifken
        çalışır. Düşmana tıklandığı an follow başlar — ayrıca FOLLOW butonu
        yoktur, kullanıcı doğrudan haritadan seçer.
        """
        km = int(getattr(self.state, "kilitlenme_mod", 0) or 0)
        if not self.state.lock_enabled or km != 1:
            return  # sadece YOLO MANUEL'de tıklanabilir
        tid = int(team_id)
        self.state.selected_enemy_id = tid
        self.web_view.selectEnemy(tid)
        # MANUEL modunda tıklama = anında follow başlat
        from mode_manager import set_follow_tracking
        set_follow_tracking(self.state, True, tid)
        self._sync_mode_buttons()
        self.event_bus.state_changed.emit("follow")

    # ── Telemetry refresh ───────────────────────────────────────────────

    def _refresh_telemetry(self):
        own = self.state.own_aircraft
        # ── Paylaşılan düşman değişkenleri (try blokları dışında initialize) ──
        enemy_alt = 0.0
        enemy_pitch = 0.0
        enemy_hdg = 0.0
        has_enemy = False
        target_hdg = 0.0
        has_target = False
        # ── Target heading: otopilotun komut ettiği yön (nav_bearing) ──
        target_hdg = own.target_heading
        has_target = abs(own.target_heading) > 0.01
        # ── Enemy data ─────────────────────────────────────────────
        fid = self.state.followed_enemy_id
        if fid is None:
            fid = self.state.selected_enemy_id
        if fid is None:
            fid = self.state.auto_target_enemy_id
        if fid is not None and fid in self.state.enemies:
            enemy = self.state.enemies[fid]
            enemy_alt = enemy.alt
            enemy_pitch = enemy.pitch
            enemy_hdg = enemy.heading
            has_enemy = True
        # ── Altitude side-view widget ──────────────────────────────
        try:
            if hasattr(self, 'alt_side') and self.alt_side is not None:
                # Intikal edilen dusman varsa onun verisini de gec
                enemy_alt2 = 0.0
                enemy_pitch2 = 0.0
                has_enemy2 = False
                fid2 = self.state.followed_enemy_id       # MANUEL takip
                if fid2 is None:
                    fid2 = self.state.selected_enemy_id   # haritadan secim
                if fid2 is None:
                    fid2 = self.state.auto_target_enemy_id  # YKI AUTO mod best_id
                if fid2 is not None and fid2 in self.state.enemies:
                    enemy = self.state.enemies[fid2]
                    enemy_alt2 = enemy.alt
                    enemy_pitch2 = enemy.pitch
                    has_enemy2 = True
                self.alt_side.update_state(own.alt, own.pitch, own.target_alt,
                                           enemy_alt2, enemy_pitch2, has_enemy2)
        except RuntimeError:
            pass
        # ── Throttle bar ──────────────────────────────────────────
        try:
            if hasattr(self, 'throttle_bar') and self.throttle_bar is not None:
                self.throttle_bar.update_state(own.throttle)
        except RuntimeError:
            pass
        # ── Wind widget ───────────────────────────────────────────
        try:
            if hasattr(self, 'wind_widget') and self.wind_widget is not None:
                self.wind_widget.update_state(own.wind_dir, own.wind_speed, own.heading or own.yaw)
        except RuntimeError:
            pass
        # ── Heading comparison ────────────────────────────────────
        try:
            if hasattr(self, 'heading_widget') and self.heading_widget is not None:
                enemy_hdg2 = 0.0
                has_enemy2 = False
                fid2 = self.state.followed_enemy_id
                if fid2 is None:
                    fid2 = self.state.selected_enemy_id
                if fid2 is None:
                    fid2 = self.state.auto_target_enemy_id
                if fid2 is not None and fid2 in self.state.enemies:
                    enemy_hdg2 = self.state.enemies[fid2].heading
                    has_enemy2 = True
                self.heading_widget.update_state(
                    own.heading or own.yaw, enemy_hdg2, has_enemy2,
                    target_hdg, has_target)
        except RuntimeError:
            pass
        # ── Telemetry strip ────────────────────────────────────────
        has_data = abs(own.lat) > 0.0001 or abs(own.lon) > 0.0001
        if has_data:
            mode_display = own.mode if own.mode and own.mode != "UNKNOWN" else "--"
            self.lbl_mode.setText(f"{mode_display}")
            self.lbl_alt.setText(f"{own.alt:.0f} m")
            self.lbl_gs.setText(f"{own.groundspeed:.1f} m/s")
            self.lbl_as.setText(f"{own.airspeed:.1f} m/s")
            self.lbl_lat.setText(f"{own.lat:.7f}")
            self.lbl_lon.setText(f"{own.lon:.7f}")
        else:
            self.lbl_mode.setText("--")
            self.lbl_alt.setText("-- m")
            self.lbl_gs.setText("-- m/s")
            self.lbl_as.setText("-- m/s")
            self.lbl_lat.setText("--")
            self.lbl_lon.setText("--")

    # ── Resize ───────────────────────────────────────────────────────────

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reposition_overlay()
        # Force repaint of right-panel widgets after resize — bazı Windows
        # GPU sürücülerinde paint event'ler resize sonrası düşebiliyor.
        if hasattr(self, 'hud_widget') and self.hud_widget is not None:
            self.hud_widget.update()
        if hasattr(self, '_video_host') and self._video_host is not None:
            self._video_host.update()

    def eventFilter(self, obj, event):
        if obj is self.web_view and event.type() == QEvent.Type.Resize:
            self._reposition_overlay()
        return super().eventFilter(obj, event)

    def _reposition_overlay(self):
        w = self.web_view.width()
        h = self.web_view.height()
        # Top bar: single compact row at the top
        if hasattr(self, 'top_bar') and self.top_bar is not None:
            self.top_bar.setGeometry(0, 0, w, scale(44))
        # Mode overlay: 44px at the bottom
        if hasattr(self, 'mode_overlay') and self.mode_overlay is not None:
            self.mode_overlay.setGeometry(0, h - scale(44), w, scale(44))
        # Mission edit popup: above the mode overlay
        if hasattr(self, 'mission_edit_popup') and self.mission_edit_popup is not None:
            self._position_mission_edit_popup()
        # WAYPOINT edit popup: above the mode overlay (left side)
        if hasattr(self, 'waypoint_edit_popup') and self.waypoint_edit_popup is not None:
            self._position_waypoint_edit_popup()
        # Tools panel (trail/fence/standby): collapsible, pinned to right edge
        self._reposition_tools_panel()
        # Messages panel: collapsible, pinned to left edge
        self._reposition_messages_panel()
        # Altitude side-view: bottom-right, above mode bar and mouse coords
        margin = scale(12)
        mode_bar_h = scale(44)
        bottom_gap = margin  # same spacing as right margin
        try:
            if hasattr(self, 'alt_side') and self.alt_side is not None:
                aw = self.alt_side.width()
                ah = self.alt_side.height()
                self.alt_side.setGeometry(w - aw - margin, h - mode_bar_h - bottom_gap - ah, aw, ah)
        except RuntimeError:
            pass
        # Throttle bar: left of altitude widget, same height
        try:
            if hasattr(self, 'throttle_bar') and self.throttle_bar is not None:
                tw = self.throttle_bar.width()
                th = self.throttle_bar.height()
                if hasattr(self, 'alt_side') and self.alt_side is not None:
                    ax = self.alt_side.x()
                    ay = self.alt_side.y()
                else:
                    ax = w - margin
                    ay = h - mode_bar_h - margin - th
                self.throttle_bar.setGeometry(ax - tw - scale(4), ay, tw, th)
        except RuntimeError:
            pass
        # Wind widget: above altitude + throttle, right-aligned with altitude
        try:
            if hasattr(self, 'wind_widget') and self.wind_widget is not None:
                ww = self.wind_widget.width()
                wh = self.wind_widget.height()
                self.wind_widget.setGeometry(
                    w - ww - margin,
                    h - mode_bar_h - bottom_gap - 325 - wh - scale(4),
                    ww, wh)
        except RuntimeError:
            pass
        # Heading comparison: above wind widget, same width
        try:
            if hasattr(self, 'heading_widget') and self.heading_widget is not None:
                hw = self.heading_widget.width()
                hh = self.heading_widget.height()
                if hasattr(self, 'wind_widget') and self.wind_widget is not None:
                    wx = self.wind_widget.x()
                    wy = self.wind_widget.y()
                else:
                    wx = w - hw - margin
                    wy = h - mode_bar_h - margin - scale(325) - scale(190) - scale(4)
                self.heading_widget.setGeometry(wx, wy - hh - scale(4), hw, hh)
        except RuntimeError:
            pass
        # Link status bar: top-right, below top bar
        try:
            if hasattr(self, 'link_status') and self.link_status is not None:
                lw = self.link_status.width()
                lh = self.link_status.height()
                top_bar_h = scale(44)
                self.link_status.setGeometry(w - lw - margin, top_bar_h + scale(4), lw, lh)
        except RuntimeError:
            pass
        # PAN toggle: below + right of native zoom buttons, same margins
        try:
            if hasattr(self, 'pan_overlay') and self.pan_overlay is not None:
                hint = self.pan_overlay.sizeHint()
                po_w = hint.width(); po_h = hint.height()
                pan_x = scale(12) + scale(26) + scale(4)  # margin + zoom_w + gap
                pan_y = h - scale(56) - po_h  # same bottom margin as zoom minus
                self.pan_overlay.setGeometry(pan_x, pan_y, po_w, po_h)
        except RuntimeError:
            pass

    # ── State sync ───────────────────────────────────────────────────────

    def _on_state_changed(self, _tag: str) -> None:
        if self._dying:
            return
        self._sync_mode_buttons()
        # Go-WP pending iken başka moda geçilirse iptal et
        if self._wp_pending and not self.state.none_mode:
            self._wp_timer.stop()
            self._wp_pending = False
            self.go_wp_btn.setChecked(False)
            self._reset_go_wp_button()
        # LAND stage-2 aktifken MOD 4'ten çıkılırsa iptal
        if self._land_stage2_active and not self.state.none_mode:
            self._cancel_land_stage2()
            self._reset_land_button()
        # Fly-To aktifken (bekliyor VEYA uçak hedefe giderken) MOD 4'ten
        # çıkılırsa hedef marker'ını temizle ve komutu iptal say.
        if self._fly_to_active and not self.state.none_mode:
            self._clear_fly_to_marker()

    def _sync_mode_buttons(self):
        if self._dying:
            return
        try:
            state_by_mode = get_mode_state(self.state)
        except RuntimeError:
            return
        mode_titles = {
            MODE_LOCK: "YOLO", MODE_QR: "QR", MODE_HSS: "HSS",
            MODE_BEKLE: "BEKLE", MODE_NONE: "NONE",
        }
        for mode, key in [
            (MODE_LOCK, "_mode_btn_lock"),
            (MODE_QR, "_mode_btn_qr"),
            (MODE_HSS, "_mode_btn_hss"),
            (MODE_BEKLE, "_mode_btn_bekle"),
            (MODE_NONE, "_mode_btn_none"),
        ]:
            try:
                btn = self.__dict__.get(key)
                if btn:
                    enabled = state_by_mode.get(mode, False)
                    btn.setChecked(enabled)
                    btn.setText(mode_titles[mode])
                    btn.setStyleSheet(self.BTN_ON_STYLE if enabled else self.BTN_OFF_STYLE)
            except RuntimeError:
                pass  # button C++ object already deleted
        for code in (0, 1):
            try:
                btn = self.__dict__.get(f"_short_btn_{code}")
                if btn:
                    enabled = state_by_mode.get(f"short{code}", False)
                    btn.setChecked(enabled)
                    btn.setText(f"{code} {'ON' if enabled else 'OFF'}")
                    btn.setStyleSheet(self.BTN_ON_STYLE if enabled else self.BTN_OFF_STYLE)
            except RuntimeError:
                pass

        # ── YOLO popup sync (MANUEL/AUTO) ───────────────────────────
        try:
            self._sync_yolo_popup(state_by_mode)
        except RuntimeError:
            pass

        # ── MANUEL değilse haritadaki düşman seçimini ve follow çizgisini temizle ──
        km = int(getattr(self.state, "kilitlenme_mod", 0) or 0)
        if not self.state.lock_enabled or km != 1:
            try:
                self.state.selected_enemy_id = None
                self.web_view.selectEnemy(-1)
                self.lines_layer.set_follow(None)
            except RuntimeError:
                pass

    def _sync_yolo_popup(self, state_by_mode: dict) -> None:
        """YOLO acikken MANUEL/AUTO popup'larini goster, kapaliyken gizle."""
        if not hasattr(self, '_yolo_popup_wrap') or self._yolo_popup_wrap is None:
            return
        yolo_on = bool(state_by_mode.get(MODE_LOCK, False))
        pending = getattr(self, '_yolo_popup_pending', False)
        show = yolo_on or pending
        self._yolo_popup_wrap.setVisible(show)
        if show:
            mod = int(getattr(self.state, "kilitlenme_mod", 0))
            if hasattr(self, 'yolo_auto_btn'):
                self.yolo_auto_btn.setChecked(yolo_on and mod == 0)
            if hasattr(self, 'yolo_manuel_btn'):
                self.yolo_manuel_btn.setChecked(yolo_on and mod == 1)

    # ── Map updates ─────────────────────────────────────────────────────
    # ── Map updates ─────────────────────────────────────────────────────

    def _on_own_updated(self, own: OwnAircraft) -> None:
        if self._dying:
            return
        self._latest_own = own  # son telemetri

        # ── LAND stage-2: telemetri ile irtifa kontrolü (timeout yok) ──
        if self._land_stage2_active:
            try:
                self._check_land_stage2_from_telemetry(own)
            except Exception:
                pass

        # ── HOME marker: disarm = kullanıcı set ettiyse göster, arm = gerçek uçak home ──
        if own.armed:
            if abs(own.home_lat) > 0.01 and abs(own.home_lon) > 0.01:
                self._home_marker = (own.home_lat, own.home_lon)
                self.web_view.updateHomeMarker(own.home_lat, own.home_lon)
        elif self._home_marker is not None:
            # disarm: kullanıcının set ettiği home'u göster (zaten _home_marker'da)
            pass

        # ── Apex (koni baslangic noktasi) — ucak ikonu buraya hizalanir ─
        apex_lat, apex_lon = destination_point(
            own.lat, own.lon,
            (own.yaw + 180.0) % 360.0,
            self.state.cone_back,
        )

        # ── Autopan: ucagi ekranin ortasina hizala (zoom degistirme) ─
        if self._autopan_active and abs(own.lat) > 0.0001:
            self.web_view.panTo([own.lat, own.lon])

        # Ucak ikonu GPS noktasinda sabit kalsin, koni apex'ten geriye buyusun
        self.own_layer.update_at(own, own.lat, own.lon)

        # ── Fly-to: hedefe ulaşıldıysa marker'ı (daire+çizgi) temizle ──
        if self._fly_to_active and self._fly_to_target and abs(own.lat) > 0.0001:
            ft_lat, ft_lon, _ft_alt = self._fly_to_target
            if distance_m(own.lat, own.lon, ft_lat, ft_lon) < FLY_TO_REACHED_M:
                self._clear_fly_to_marker()

        # QR — sadece değiştiyse gönder (mission-edit modunda dahi akmalı;
        # Sunucu modunda YKI'dan gelen koordinat her zaman görünür olmalı)
        self._emit_qr_if_changed()

        # ── Mission edit modunda koni/trail güncellenmesin ──────
        if self._mission_edit_mode:
            return

        # ── Own trail (deque: O(1) popleft, fixed maxlen) ────────────
        now_ms = int(time.time() * 1000)
        if abs(own.lat) > 0.0001:
            self._own_trail.append((now_ms, own.lat, own.lon))
            expiry = now_ms - int(self.state.trail_seconds * 1000)
            while self._own_trail and self._own_trail[0][0] < expiry:
                self._own_trail.popleft()
            if len(self._own_trail) >= 2:
                pts = [[p[1], p[2]] for p in self._own_trail]
                self.web_view.setOwnTrail(pts)

        # Cone must follow own aircraft immediately — not just on enemy ticks.
        self._update_cone(own, self.state.enemy_in_cone)

    def _on_enemies_updated(self, enemies: List[Enemy]) -> None:
        if self._dying:
            return
        # QR — mission-edit modunda dahi akmalı (Sunucu modu YKI-driven)
        self._emit_qr_if_changed()
        if self._mission_edit_mode:
            return
        own = self.state.own_aircraft
        enriched = []
        enemy_in_cone = False
        for enemy in enemies:
            inside = self.state.lock_enabled and is_enemy_inside_cone(
                enemy, own,
                self.state.cone_length,
                self.state.cone_fov,
                self.state.cone_back,
            )
            enemy.inside_cone = inside
            if inside:
                enemy_in_cone = True
            enriched.append(enemy)

        self.state.enemy_in_cone = enemy_in_cone
        self.enemies_layer.update(enriched)
        self.trails_layer.update(enriched, self.state.trail_seconds)

        # Lines + enemy highlight
        if enriched:
            follow_id = self.state.followed_enemy_id
            auto_id = self.state.auto_target_enemy_id
            km = int(getattr(self.state, "kilitlenme_mod", 0) or 0)

            if follow_id is not None and self.state.follow_active:
                # MANUEL follow aktif → kirmizi cizgi + highlight
                self.lines_layer.set_nearest(None)
                target = next((e for e in enriched if e.team_id == follow_id), None)
                if target:
                    follow_dist = distance_m(own.lat, own.lon, target.lat, target.lon)
                    self.lines_layer.set_follow(
                        [[own.lat, own.lon], [target.lat, target.lon]], follow_dist)
                else:
                    self.lines_layer.set_follow(None)
            elif self.state.lock_enabled and km == 0 and auto_id is not None:
                # AUTO mod → YKI'nin sectigi dusmana kirmizi cizgi + highlight
                self.lines_layer.set_nearest(None)
                target = next((e for e in enriched if e.team_id == auto_id), None)
                if target:
                    follow_dist = distance_m(own.lat, own.lon, target.lat, target.lon)
                    self.lines_layer.set_follow(
                        [[own.lat, own.lon], [target.lat, target.lon]], follow_dist)
                    try:
                        self.web_view.selectEnemy(auto_id)
                    except RuntimeError:
                        pass
                else:
                    self.lines_layer.set_follow(None)
            elif self.state.lock_enabled:
                # Follow yok, YOLO aktif → en yakin dusmana cizgi
                self.lines_layer.set_follow(None)
                nearest = min(enriched, key=lambda e: distance_m(own.lat, own.lon, e.lat, e.lon))
                near_dist = distance_m(own.lat, own.lon, nearest.lat, nearest.lon)
                self.lines_layer.set_nearest(
                    [[own.lat, own.lon], [nearest.lat, nearest.lon]], near_dist)
            else:
                # YOLO kapali, follow da yok → hicbir cizgi cizilmesin
                self.lines_layer.set_follow(None)
                self.lines_layer.set_nearest(None)
        else:
            self.lines_layer.set_nearest(None)
            self.lines_layer.set_follow(None)

        # Cone
        self._update_cone(own, enemy_in_cone)

    def _on_hss_updated(self, hss_items: List[Hss]) -> None:
        if self._dying or self._mission_edit_mode:
            return
        # Always draw HSS — yellow when mode OFF, red when ON.
        own = self.state.own_aircraft
        self.hss_layer.update(hss_items, self.state.hss_visible,
                              own_lat=own.lat, own_lon=own.lon)

    def _update_cone(self, own: OwnAircraft, enemy_in_cone: bool) -> None:
        # Match AnafartaOverlay.cs DrawCone() exactly.
        # Koni/işaret her modda çizilir (YOLO 0/1 dahil) — sadece kırmızı dolgu
        # (hedef koni içinde) YOLO kilitliyken tetiklenir.
        apex = destination_point(
            own.lat, own.lon,
            (own.yaw + 180.0) % 360.0,
            self.state.cone_back,
        )
        coords = [[apex[0], apex[1]]]
        steps = max(14, int(self.state.cone_fov / 3.0))
        left = (own.yaw - self.state.cone_fov / 2.0) % 360.0
        for i in range(steps + 1):
            bearing = (left + (self.state.cone_fov * i / steps)) % 360.0
            pt = destination_point(apex[0], apex[1], bearing, self.state.cone_length)
            coords.append([pt[0], pt[1]])

        low = own.alt < 10.0
        payload = {"coords": coords}

        if low:
            # C#: Fill=transparent, Stroke=white dashed
            payload["color"] = "#ffffff"
            payload["fillOpacity"] = 0.0
            payload["weight"] = 2
            payload["dashArray"] = "6 4"
        elif self.state.lock_enabled and enemy_in_cone:
            # C#: Fill=red(80), Stroke=#ff4646
            payload["color"] = "#ff4646"
            payload["fillOpacity"] = 0.31
            payload["weight"] = 2
        else:
            # C#: Fill=transparent, Stroke=white solid
            payload["color"] = "#ffffff"
            payload["fillOpacity"] = 0.0
            payload["weight"] = 2

        self.web_view.setCone(payload)

    def _emit_qr_if_changed(self) -> None:
        """QR'ı sadece koordinat değiştiğinde JS'e gönder — spamming önle.
        Bekleme modunda (source==0) QR gösterilmez."""
        src = int(getattr(self.state, "qr_source", 0) or 0)
        if src == 0:
            # Bekleme modu — QR marker'ı temizle
            if self._last_qr_sent != (0.0, 0.0):
                self._last_qr_sent = (0.0, 0.0)
                self.web_view.setQr({})
            return
        qr_lat = getattr(self.state, "qr_lat", 0.0) or 0.0
        qr_lon = getattr(self.state, "qr_lon", 0.0) or 0.0
        if (qr_lat, qr_lon) == self._last_qr_sent:
            return
        self._last_qr_sent = (qr_lat, qr_lon)
        self.web_view.setQr({'lat': qr_lat, 'lon': qr_lon})

    def closeEvent(self, event):
        # ══ Gate: silence all signal handlers BEFORE touching any widget ══
        self._dying = True
        # Stop timers first — they generate the most late callbacks.
        if hasattr(self, '_tele_timer') and self._tele_timer is not None:
            try:
                self._tele_timer.stop()
            except RuntimeError:
                pass
        if hasattr(self, '_wp_timer') and self._wp_timer is not None:
            try:
                self._wp_timer.stop()
            except RuntimeError:
                pass
        if hasattr(self, '_land_timer') and self._land_timer is not None:
            try:
                self._land_timer.stop()
            except RuntimeError:
                pass
        if hasattr(self, '_read_wp_timer') and self._read_wp_timer is not None:
            try:
                self._read_wp_timer.stop()
            except RuntimeError:
                pass
        if hasattr(self, '_fly_to_timer') and self._fly_to_timer is not None:
            try:
                self._fly_to_timer.stop()
            except RuntimeError:
                pass
        # Disconnect event bus so no more callbacks arrive.
        try:
            self.event_bus.own_aircraft_updated.disconnect(self._on_own_updated)
            self.event_bus.enemies_updated.disconnect(self._on_enemies_updated)
            self.event_bus.hss_updated.disconnect(self._on_hss_updated)
            self.event_bus.state_changed.disconnect(self._on_state_changed)
            self.event_bus.video_popup_requested.disconnect(
                self._on_video_popup_requested)
        except (TypeError, RuntimeError):
            pass  # already disconnected or partially destroyed
        # Stop link status bar UDP listener
        if hasattr(self, 'link_status') and self.link_status is not None:
            try:
                self.link_status.stop()
            except Exception:
                pass
        # 1. Stop HUD UDP listener.
        if hasattr(self, 'hud_widget') and self.hud_widget is not None:
            try:
                self.hud_widget.stop()
            except RuntimeError:
                pass
        # 1b. Stop surface (widget) recording — finalise MP4 file.
        if hasattr(self, 'video_manager') and self.video_manager is not None:
            try:
                self.video_manager.stop_surface_record()
            except Exception:
                pass
        # 2. Detach the shared display widget — VideoManager owns it,
        #    other windows may still want it.  Must happen BEFORE Qt
        #    destroys child widgets.
        if hasattr(self, 'video_manager') and self.video_manager is not None:
            try:
                display = self.video_manager.display
                if display.parent() is self._video_host:
                    display.setParent(None)
            except RuntimeError:
                pass  # already deleted
        # 3. Tear down the native map widget (stops its tile network jobs).
        if hasattr(self, 'web_view') and self.web_view is not None:
            try:
                self.web_view.shutdown()
                self.web_view.deleteLater()
                self.web_view = None
            except RuntimeError:
                pass
        super().closeEvent(event)

    # ── Video host / popup coordination ─────────────────────────────────

    def _attach_display_to_host(self) -> None:
        """Move (or keep) the shared display widget inside our embed slot."""
        try:
            display = self.video_manager.display
        except RuntimeError:
            return  # VideoManager or its display already destroyed (app shutting down)
        # Verify the C++ object is still alive before touching it.
        try:
            _ = display.parent()  # sip.isdeleted check via attribute access
        except RuntimeError:
            return  # display widget C++ object already deleted
        if display.parent() is self._video_host:
            display.show()
            return
        # Wipe any placeholder currently in the host.
        self._clear_host(keep_display=False)
        self._video_host_layout.addWidget(display)
        display.show()

    def _clear_host(self, keep_display: bool) -> None:
        """Remove every child from the host slot, optionally keeping display."""
        try:
            display = self.video_manager.display
            _ = display.parent()  # canlılık kontrolü
        except RuntimeError:
            display = None
        layout = self._video_host_layout
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is None:
                continue
            if keep_display and display is not None and w is display:
                # Just unparent so we can re-add it cleanly.
                w.setParent(None)
                continue
            if display is not None and w is display:
                w.setParent(None)
            else:
                w.deleteLater()

    def _on_video_popup_requested(self, popout: bool) -> None:
        if popout:
            # Display moved to popup; show placeholder here.
            self._clear_host(keep_display=False)
            placeholder = QLabel("VIDEO IN POPUP WINDOW")
            placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
            placeholder.setStyleSheet(
                "color: #e9c46a; background: #1a150a;"
                "border: 2px solid #e9c46a; font-weight: 800;"
                f"font-size: {scale_pt(11)}pt;"
            )
            self._video_host_layout.addWidget(placeholder)
        else:
            # Bring the display back.
            self._attach_display_to_host()
        # Keep popup button in sync with global state.
        if hasattr(self, '_video_section'):
            try:
                self._video_section.set_popup_button_state(popout)
            except RuntimeError:
                pass

    def _on_video_popup_requested_local(self, popout: bool) -> None:
        """MAP+ local popup button → manage popup directly."""
        try:
            display = self.video_manager.display
            # C++ nesnesinin hâlâ canlı olduğunu doğrula (parent() erişimi
            # sip.isdeleted kontrolü gibi davranır).
            _ = display.parent()
        except RuntimeError:
            # Display widget C++ nesnesi silinmiş — yeniden oluştur.
            self.video_manager.display = VideoDisplayWidget()
            try:
                self.video_manager._new_frame.connect(
                    self.video_manager.display.set_image)
            except Exception:
                pass
            display = self.video_manager.display

        if popout:
            # Move display to popup window
            if self._video_popup is None:
                self._video_popup = VideoPopupWindow(display, parent=self)
                self._video_popup.closed.connect(self._on_popup_closed)
            else:
                central = self._video_popup.centralWidget()
                if central is not None and central.layout() is not None \
                        and display.parent() is not central:
                    central.layout().addWidget(display)
            self._video_popup.show()
            self._video_popup.raise_()
            self._video_popup.activateWindow()
            self._clear_host(keep_display=False)
            placeholder = QLabel("VIDEO IN POPUP")
            placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
            placeholder.setStyleSheet(
                "color: #e9c46a; background: #1a150a;"
                "border: 2px solid #e9c46a; font-weight: 800;"
                f"font-size: {scale_pt(11)}pt;")
            self._video_host_layout.addWidget(placeholder)
        else:
            if self._video_popup is not None:
                self._video_popup.hide()
            self._attach_display_to_host()

        self._video_section.set_popup_button_state(popout)

    def _on_popup_closed(self) -> None:
        """Popup X button → embed back."""
        self._on_video_popup_requested_local(False)

    # ── Surface (widget) recording — REC → panel + video birlikte ──────

    def _on_rec_state_for_surface(self, active: bool, path: str) -> None:
        """REC toggle edilince surface recording'i başlat/durdur.
        Herhangi bir hata (eksik ffmpeg, silinmiş manager vb.) uygulamayı bozmasın."""
        if self._dying:
            return
        try:
            if active:
                # Extract base name from the main recording path
                # e.g. "recordings/mission_2026-07-22_14-30-00.ts"
                #  →   "mission_2026-07-22_14-30-00"
                import os as _os
                base = _os.path.splitext(_os.path.basename(path))[0] if path else \
                       datetime.now().strftime("mission_%Y-%m-%d_%H-%M-%S")
                self.video_manager.start_surface_record(base)
            else:
                self.video_manager.stop_surface_record()
        except Exception as e:
            print(f"[MAP+] surface record hatası: {e}")

    def _on_surface_grab(self) -> None:
        """Surface kayıt için video_panel (kontrol strip + panel + video) grab."""
        if self._dying:
            return
        try:
            row = getattr(self, '_video_panel', None)
            if row is None:
                return
            pixmap = row.grab()
            if pixmap is not None and not pixmap.isNull():
                qimg = pixmap.toImage()
                self.video_manager.push_surface_frame(qimg)
        except (RuntimeError, Exception):
            pass  # widget silinmiş veya grab başarısız → frame atla

