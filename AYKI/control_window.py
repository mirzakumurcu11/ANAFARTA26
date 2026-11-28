from PyQt6.QtWidgets import (
    QApplication,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from PyQt6.QtCore import QTimer, Qt

from ui_scale import scale, scale_pt

import types

import qr_geometry
from broadcast_section import BroadcastSection
from comms_center_section import CommsCenterSection
from communication_section import CommunicationSection
from dynamic_params_widget import DynamicParamsWidget
from enemy_list_widget import EnemyListWidget
from enemy_section import EnemySection
from footer_bar import FooterBar
from hss_control_widget import HssControlWidget
from log_view import LogView
from mode_manager import MODE_BEKLE, MODE_HSS, MODE_LOCK, MODE_NONE, MODE_QR, compute_mod_message, get_mode_state, set_mode_enabled, set_short_mod_force
from output_section import OutputSection
from qr_param_section import QrParamSection
from qr_slider_widget import QrSliderWidget
from script_tabs import ScriptTabs
from yki_tcp_client import YkiTcpClient
from tcp_connect_dialog import TcpConnectDialog


class ControlWindow(QMainWindow):
    def __init__(self, state, event_bus, udp_listener,
                 video_manager=None, vehicle_link=None, parent=None):
        super().__init__(parent)
        self.state = state
        self.event_bus = event_bus
        self.udp_listener = udp_listener
        self.vehicle_link = vehicle_link
        self._video_manager = video_manager  # only passed to MAP+
        self._map_plus_window = None

        self.setWindowTitle("ANAFARTA CONTROL")
        self.resize(scale(1540), scale(920))

        # ── Percentage layout constants ────────────────────────────────────
        self.win_w = 1920
        self.win_h = 1080
        pct_script_w = 0.40    # center panel width
        pct_json_max_w = 0.393  # right panel max width
        pct_terminal_h = 0.80  # terminal section height

        self.log_view = LogView()

        self._syncing_mode_ui = False

        # ── Shared YKI TCP client (all embedded panels share this) ──────
        self.yki_client = YkiTcpClient(self)

        # ── Embedded panel widgets ──────────────────────────────────────
        self.enemy_list_widget = EnemyListWidget(self.yki_client, state)
        self.hss_control_widget = HssControlWidget(self.yki_client)
        self.qr_slider_widget = QrSliderWidget(self.yki_client)
        self.dynamic_params_widget = DynamicParamsWidget(state)

        self.hero_words = ["TRACK", "LOCK", "FOLLOW", "BROADCAST", "CONTROL"]
        self.hero_index = 0

        self.communication_section = CommunicationSection(
            mav_conn_string=state.mav_conn_string,
            mav_source_system=state.mav_source_system,
            enemy_listen_port=state.enemy_listen_port,
            yki_tx_port=state.broadcast_port,
            mav_target_system=state.mav_target_system,
        )
        self.output_section = OutputSection(destinations=state.output_destinations)
        self.enemy_section = EnemySection(state, event_bus)
        self.qr_param_section = QrParamSection(state, event_bus)
        self.broadcast_section = BroadcastSection(state, event_bus, show_panels=False)
        self.center_comms = CommsCenterSection(event_bus)

        self.script_tabs = ScriptTabs()
        self.footer_bar = FooterBar(state)

        root = QWidget(self)
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        hero = self._build_hero()
        root_layout.addWidget(hero)

        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(12, 12, 12, 12)
        left_layout.setSpacing(10)

        self.mode_strip = self._build_mode_strip()
        self.mode_settings_stack = self._build_mode_settings_stack()
        left_layout.addWidget(self._box("MODE CONTROL", self.mode_strip))
        left_layout.addSpacing(10)

        settings_wrap = QWidget()
        settings_wrap_layout = QVBoxLayout(settings_wrap)
        settings_wrap_layout.setContentsMargins(20, 10, 20, 10)
        settings_wrap_layout.addWidget(self.mode_settings_stack, 1)
        left_layout.addWidget(settings_wrap, 1)
        left_layout.addWidget(self._collapsible_box("COMMUNICATION", self.communication_section, expanded=False))
        left_layout.addWidget(self._collapsible_box("MAVLINK OUTPUTS", self.output_section, expanded=False))
        left_layout.addWidget(self._collapsible_box("UNIFIED BROADCAST", self.broadcast_section, expanded=False))

        center_panel = QWidget()
        center_layout = QVBoxLayout(center_panel)
        center_layout.setContentsMargins(12, 12, 12, 12)
        center_layout.setSpacing(0)

        center_split = QSplitter(Qt.Orientation.Vertical)
        center_split.setChildrenCollapsible(False)
        center_split.addWidget(self._box("SCRIPT TERMINALS", self.script_tabs))
        center_split.addWidget(self._box("LOG", self.log_view))
        center_split.setStretchFactor(0, 4)
        center_split.setStretchFactor(1, 1)
        center_split.setSizes([
            int(self.win_h * pct_terminal_h),
            int(self.win_h * 0.023),
        ])

        center_layout.addWidget(center_split, 1)
        center_layout.addWidget(self.footer_bar)

        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(12, 12, 12, 12)
        right_layout.setSpacing(12)
        right_layout.addWidget(self._collapsible_box("JSON VIEWS", self.center_comms, expanded=True))

        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setWidget(left_panel)
        # Show horizontal scrollbar only when left panel drops below 60 % of window.
        left_panel.setMinimumWidth(int(self.win_w * 0.595))

        center_scroll = QScrollArea()
        center_scroll.setWidgetResizable(True)
        center_scroll.setWidget(center_panel)
        center_scroll.setMinimumWidth(10)

        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setWidget(right_panel)
        right_scroll.setMinimumWidth(scale(10))   # her zaman görünür, handle kaybolmaz
        right_scroll.setMaximumWidth(int(self.win_w * 0.45))  # ekranın yarısından fazla olamaz

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(True)
        split.addWidget(left_scroll)
        split.addWidget(center_scroll)
        split.addWidget(right_scroll)
        split.setCollapsible(0, False)  # left
        split.setCollapsible(1, False)  # center
        split.setCollapsible(2, False)  # right — kapatılamaz, hep görünür
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setStretchFactor(2, 0)
        split.setSizes([
            int(self.win_w * (1 - pct_script_w)),
            int(self.win_w * pct_script_w),
            scale(10),
        ])

        root_layout.addWidget(split, 1)

        self.setCentralWidget(root)

        self.communication_section.ports_applied.connect(self._apply_ports)
        self.communication_section.yki_connect_requested.connect(self._yki_connect)
        self.communication_section.yki_disconnect_requested.connect(self._yki_disconnect)
        self.yki_client.connected.connect(self.communication_section.set_yki_connected)
        self.yki_client.connected.connect(self._on_yki_connection_changed)
        # ── MAVLink (aircraft) connect/disconnect + link status ──
        self.communication_section.mav_connect_requested.connect(self._mav_connect)
        self.communication_section.mav_disconnect_requested.connect(self._mav_disconnect)
        self.communication_section.mav_target_changed.connect(self._mav_set_target)
        self.output_section.destinations_changed.connect(self._on_output_destinations_changed)
        # İlk yükleme: connect öncesi emit kaçtığı için state'i elle güncelle
        self._on_output_destinations_changed(self.output_section.get_destinations())
        if self.vehicle_link is not None:
            self.vehicle_link.link_changed.connect(self.communication_section.set_mav_connected)
            self.vehicle_link.error_occurred.connect(self.log_view.append_line)
            self.vehicle_link.sysids_updated.connect(self.communication_section.set_discovered_sysids)
        self.event_bus.state_changed.connect(self._on_state_changed)

        # ── QR PARAMETERS durum makinesi: KAYDET(önizleme) → GÖNDER(commit) ──
        # KAYDET: girilen paramlarla QR waypoint'lerini YEREL hesaplar (qr_geometry,
        #   YKI hesabının kopyası) ve haritada gösterir; YKI'ye HİÇBİR şey gitmez.
        # GÖNDER: yalnız önizleme sonrası aktif → _save (UDP) + commit_staged (TCP).
        # GERİ GEL: sol QrParams + sağ TCP slider'ları son kayıtlıya döndür.
        self._qr_previewed = False
        self.qr_param_section.preview_btn.clicked.connect(self._on_qr_preview)
        self.qr_param_section.send_btn.clicked.connect(self._on_qr_send)
        self.qr_param_section.start_btn.clicked.connect(self._on_qr_start)
        self.qr_param_section.revert_btn.clicked.connect(self._on_qr_revert)
        # Herhangi bir düzenleme (sol editör veya sağ slider stage) → önizlemeyi geçersiz kıl.
        self.qr_param_section.edited.connect(self._on_qr_dirty)
        self.qr_slider_widget.staged_changed.connect(
            lambda on: self.qr_param_section.mark_dirty() if on else None)

        self.hero_timer = QTimer(self)
        self.hero_timer.setInterval(1200)
        self.hero_timer.timeout.connect(self._tick_hero)
        self.hero_timer.start()

        self._sync_mode_buttons()
        self._select_mode_page(MODE_LOCK)
        self._update_mode_banner()

    def _build_hero(self) -> QWidget:
        hero = QWidget(self)
        hero.setObjectName("heroPanel")
        hero_layout = QHBoxLayout(hero)
        hero_layout.setContentsMargins(8, 4, 0, 4)
        hero_layout.setSpacing(8)

        self.hero_title = QLabel("ANAFARTA")
        self.hero_title.setObjectName("heroTitle")
        self.hero_title.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)

        # Left group: title
        left_group = QWidget()
        left_layout = QHBoxLayout(left_group)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(8)
        left_layout.addWidget(self.hero_title)
        left_layout.addStretch()

        # Center: mode indicator — dead center
        self.hero_mode = QLabel("MODE: 0 -> DEFAULT")
        self.hero_mode.setStyleSheet(f"font-size: {scale(18)}px; font-weight: 900;")
        self.hero_mode.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hero_mode.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self.hero_mode.setMinimumWidth(scale(280))

        # Right group: hero_word | gap | MAP+ (button at far right edge)
        right_group = QWidget()
        right_layout = QHBoxLayout(right_group)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        self.hero_word = QLabel(self.hero_words[0])
        self.hero_word.setObjectName("heroWord")
        self.hero_word.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.hero_word.setMinimumWidth(int(self.win_w * 0.117))
        self.hero_word.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        right_layout.addWidget(self.hero_word)
        right_layout.addSpacing(20)

        self.ui_btn = QPushButton("UI")
        self.ui_btn.setFixedSize(scale(48), scale(32))
        self.ui_btn.setStyleSheet(
            "QPushButton {"
            f" font-weight: 800; font-size: {scale_pt(10)}pt;"
            " color: #ffffff; background: #2a2a2e;"
            " border: 2px solid #5a5a5e; border-radius: 0px;"
            "}"
            "QPushButton:hover { background: #3a3a3e; }"
        )
        self.ui_btn.clicked.connect(self._open_ayki_ui)
        right_layout.addWidget(self.ui_btn)
        right_layout.addSpacing(8)

        self.map_plus_btn = QPushButton("MAP+")
        self.map_plus_btn.setFixedSize(scale(96), scale(32))
        self.map_plus_btn.setStyleSheet(
            "QPushButton {"
            f" font-weight: 800; font-size: {scale_pt(10)}pt;"
            " color: #ffffff; background: #0b2a4a;"
            " border: 2px solid #2d679a; border-radius: 0px;"
            "}"
            "QPushButton:hover { background: #14426e; }"
        )
        self.map_plus_btn.clicked.connect(self._open_map_plus)
        right_layout.addWidget(self.map_plus_btn)

        # Assemble: left (stretch=0) — center (stretch=0) — right (stretch=0)
        # With stretches on both sides of center, it stays dead center.
        hero_layout.addWidget(left_group, 0)
        hero_layout.addStretch(1)
        hero_layout.addWidget(self.hero_mode, 0)
        hero_layout.addStretch(1)
        hero_layout.addWidget(right_group, 0)

        return hero

    def _build_mode_strip(self) -> QWidget:
        wrap = QWidget(self)
        layout = QHBoxLayout(wrap)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(18)

        self.mode_select_buttons = {}
        self.mode_toggle_buttons = {}
        self.short_mode_toggles = {}

        for code in [0, 1]:
            btn = QPushButton(f"{code} OFF")
            btn.setCheckable(True)
            btn.setFixedWidth(scale(80))
            btn.clicked.connect(lambda checked, c=code: self._set_short_mod_override(c, checked))
            self.short_mode_toggles[code] = btn
            layout.addWidget(btn)

        modes = [
            (MODE_LOCK, "YOLO - 0/1"),
            (MODE_QR, "QR - 2"),
            (MODE_HSS, "HSS - 3"),
            (MODE_BEKLE, "BEKLE - 4"),
            (MODE_NONE, "NONE - 4"),
        ]
        for mode, title in modes:
            item = QWidget(self)
            item_layout = QHBoxLayout(item)
            item_layout.setContentsMargins(0, 0, 0, 0)
            item_layout.setSpacing(2)

            select_btn = QPushButton(title)
            select_btn.setMinimumWidth(scale(72))
            select_btn.setStyleSheet("font-weight: 800; color: #d1d5db; border: 2px solid #3f3f46;")
            if mode in {MODE_NONE, MODE_BEKLE}:
                select_btn.setEnabled(False)
            else:
                select_btn.clicked.connect(lambda _=False, m=mode: self._select_mode_page(m))

            toggle_btn = QPushButton("OFF")
            toggle_btn.setCheckable(True)
            toggle_btn.setFixedWidth(scale(67))
            if mode == MODE_LOCK:
                toggle_btn.clicked.connect(lambda checked, m=mode: self._on_yolo_toggle(m, checked))
            elif mode == MODE_QR:
                toggle_btn.clicked.connect(lambda checked, m=mode: self._on_qr_toggle(m, checked))
            else:
                toggle_btn.clicked.connect(lambda checked, m=mode: self._set_mode_enabled(m, checked))

            self.mode_select_buttons[mode] = select_btn
            self.mode_toggle_buttons[mode] = toggle_btn

            item_layout.addWidget(select_btn)
            item_layout.addWidget(toggle_btn)

            # YOLO butonunun yanına MANUEL/AUTO popup
            if mode == MODE_LOCK:
                popup_wrap = QWidget()
                popup_wrap.setStyleSheet("background: transparent;")
                popup_layout = QVBoxLayout(popup_wrap)
                popup_layout.setContentsMargins(0, 0, 0, 0)
                popup_layout.setSpacing(1)
                popup_wrap.setVisible(False)

                self.yolo_manuel_btn = QPushButton("MANUEL")
                self.yolo_manuel_btn.setFixedWidth(scale(104))
                self.yolo_manuel_btn.setStyleSheet(
                    f"QPushButton {{ font-weight: 700; font-size: {scale_pt(7.5)}pt;"
                    " color: #a1a1aa; background: #18181b;"
                    " border: 1px solid #3f3f46; border-radius: 0px; }"
                    "QPushButton:hover { background: #27272a; }"
                    "QPushButton:checked {"
                    " color: #ffffff; background: #3d0c0c;"
                    " border: 1px solid #ff4a4a; }"
                )
                self.yolo_manuel_btn.setCheckable(True)
                self.yolo_manuel_btn.clicked.connect(lambda: self._on_kilitlenme_clicked(1))
                popup_layout.addWidget(self.yolo_manuel_btn)

                self.yolo_auto_btn = QPushButton("AUTO")
                self.yolo_auto_btn.setFixedWidth(scale(104))
                self.yolo_auto_btn.setStyleSheet(
                    f"QPushButton {{ font-weight: 700; font-size: {scale_pt(7.5)}pt;"
                    " color: #a1a1aa; background: #18181b;"
                    " border: 1px solid #3f3f46; border-radius: 0px; }"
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

        return wrap

    def _build_mode_settings_stack(self) -> QStackedWidget:
        stack = QStackedWidget(self)
        self.mode_pages = {}

        # ── LOCK (YOLO) page ──────────────────────────────────────────────
        lock_page = QWidget(self)
        lock_page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        lock_layout = QVBoxLayout(lock_page)
        lock_layout.setContentsMargins(0, 0, 0, 0)
        lock_layout.setSpacing(10)

        # ENEMY GEOMETRY — split vertically: left = scrollable (enemy + dynamic params),
        # right = enemy list (TCP). Left side scrollable so dynamic params list can grow.
        enemy_split = QSplitter(Qt.Orientation.Horizontal)
        enemy_split.setChildrenCollapsible(False)
        enemy_split.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        # Left: scrollable area with enemy section + dynamic params
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll_wrap = QWidget()
        left_scroll_lay = QVBoxLayout(left_scroll_wrap)
        left_scroll_lay.setContentsMargins(0, 0, 0, 0)
        left_scroll_lay.setSpacing(6)
        left_scroll_lay.addWidget(self._collapsible_box("DYNAMIC PARAMS", self.dynamic_params_widget, expanded=True))
        left_scroll_lay.addWidget(self.enemy_section)
        left_scroll_lay.addStretch()
        left_scroll.setWidget(left_scroll_wrap)

        enemy_split.addWidget(left_scroll)
        enemy_split.addWidget(self.enemy_list_widget)
        enemy_split.setStretchFactor(0, 1)
        enemy_split.setStretchFactor(1, 2)
        enemy_split.setSizes([250, 500])

        lock_layout.addWidget(self._box("ENEMY GEOMETRY", enemy_split), 6)
        # (INTIKAL TUNING, VIRTUAL PID, REAL PID kaldırıldı)

        # ── QR page ──────────────────────────────────────────────────────
        qr_page = QWidget(self)
        qr_page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        qr_layout = QVBoxLayout(qr_page)
        qr_layout.setContentsMargins(0, 0, 0, 0)
        qr_layout.setSpacing(10)

        # Sol sütun: UDP paramları (üst) + altında kısa QR LOG (slider widget'ının log'u
        # buraya taşınır → boş alan dolar, log yüksekliği kaplamaz). Sağ: sliderlar tam en.
        qr_left = QWidget()
        qr_left_lay = QVBoxLayout(qr_left)
        qr_left_lay.setContentsMargins(0, 0, 0, 0)
        qr_left_lay.setSpacing(6)
        qr_left_lay.addWidget(self.qr_param_section, 0)
        qr_log = self.qr_slider_widget.log_widget
        # QR LOG kalan tüm dikey alanı kaplasın (sabit yükseklik/stretch yok).
        qr_left_lay.addWidget(qr_log, 1)

        qr_split = QSplitter(Qt.Orientation.Horizontal)
        qr_split.setChildrenCollapsible(False)
        qr_split.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        qr_split.addWidget(qr_left)
        qr_split.addWidget(self.qr_slider_widget)
        qr_split.setStretchFactor(0, 1)
        qr_split.setStretchFactor(1, 2)
        qr_split.setSizes([300, 520])

        qr_layout.addWidget(self._box("QR PARAMETERS", qr_split), 1)

        # ── HSS page ─────────────────────────────────────────────────────
        hss_page = QWidget(self)
        hss_page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        hss_layout = QVBoxLayout(hss_page)
        hss_layout.setContentsMargins(0, 0, 0, 0)
        hss_layout.setSpacing(10)

        # HSS — fills available space; internal split: sliders (left) + thin log (right)
        hss_layout.addWidget(self._box("HSS", self.hss_control_widget), 1)

        self.mode_pages[MODE_LOCK] = lock_page
        self.mode_pages[MODE_QR] = qr_page
        self.mode_pages[MODE_HSS] = hss_page

        stack.addWidget(hss_page)
        stack.addWidget(lock_page)
        stack.addWidget(qr_page)
        return stack

    def _collapsible_box(self, title: str, child: QWidget, expanded: bool = False) -> QGroupBox:
        box = QGroupBox(title)
        box.setCheckable(True)
        box.setChecked(expanded)
        layout = QVBoxLayout(box)
        if expanded:
            layout.setContentsMargins(20, 10, 20, 10)
            box.setMaximumHeight(16777215)
        else:
            layout.setContentsMargins(20, 5, 20, 5)
            box.setMaximumHeight(scale(40))
        layout.addWidget(child, 1)
        child.setVisible(expanded)
        box.toggled.connect(lambda checked: self._on_collapse_toggled(box, child, checked))
        return box

    def _on_collapse_toggled(self, box: QGroupBox, child: QWidget, checked: bool) -> None:
        child.setVisible(checked)
        if checked:
            box.layout().setContentsMargins(20, 10, 20, 10)
            box.setMaximumHeight(16777215)  # Qt default max
        else:
            box.layout().setContentsMargins(20, 5, 20, 5)
            box.setMaximumHeight(scale(40))

    def _box(self, title: str, child: QWidget) -> QGroupBox:
        box = QGroupBox(title)
        layout = QVBoxLayout(box)
        layout.setContentsMargins(20, 10, 20, 10)
        layout.addWidget(child, 1)
        return box

    def _tick_hero(self) -> None:
        self.hero_index = (self.hero_index + 1) % len(self.hero_words)
        self.hero_word.setText(self.hero_words[self.hero_index])
        self._update_mode_banner()

    def _on_state_changed(self, _tag: str) -> None:
        self._sync_mode_buttons()
        self._update_mode_banner()

    def _open_ayki_ui(self) -> None:
        from UI.ayki import AykiWindow
        self._ayki_win = AykiWindow(self)
        self._ayki_win.show()

    def _open_map_plus(self) -> None:
        from map_plus_window import MapPlusWindow
        # Singleton: if already open, close it.  If not open, create it.
        existing = getattr(self, '_map_plus_window', None)
        if existing is not None and existing.isVisible():
            existing.close()
            self._map_plus_window = None
            self._set_map_plus_button_active(False)
            return
        self._map_plus_window = MapPlusWindow(
            self.state, self.event_bus, self._video_manager,
            yki_client=self.yki_client,
        )
        self._map_plus_window.destroyed.connect(self._on_map_plus_closed)
        self._map_plus_window.show()
        self._set_map_plus_button_active(True)

    def _set_map_plus_button_active(self, active: bool) -> None:
        """Safely update MAP+ button appearance — survives widget deletion."""
        btn = getattr(self, 'map_plus_btn', None)
        if btn is None:
            return
        try:
            if active:
                btn.setText("MAP+ ●")
                btn.setStyleSheet(
                    "QPushButton {"
                    f" font-weight: 800; font-size: {scale_pt(10)}pt;"
                    " color: #ff3f3f; background: #1a0000;"
                    " border: 2px solid #ff3f3f; border-radius: 0px;"
                    "}"
                    "QPushButton:hover { background: #2a0000; }"
                )
            else:
                btn.setText("MAP+")
                btn.setStyleSheet(
                    "QPushButton {"
                    f" font-weight: 800; font-size: {scale_pt(10)}pt;"
                    " color: #ffffff; background: #0b2a4a;"
                    " border: 2px solid #2d679a; border-radius: 0px;"
                    "}"
                    "QPushButton:hover { background: #14426e; }"
                )
        except RuntimeError:
            pass  # widget already deleted (app shutting down)

    def _on_map_plus_closed(self) -> None:
        """Reset MAP+ button when window is closed by the user (X button)."""
        self._map_plus_window = None
        self._set_map_plus_button_active(False)

    def _sync_mode_buttons(self) -> None:
        self._syncing_mode_ui = True
        state_by_mode = get_mode_state(self.state)
        for mode, button in self.mode_toggle_buttons.items():
            enabled = state_by_mode[mode]
            button.setChecked(enabled)
            button.setText("ON" if enabled else "OFF")
            button.setStyleSheet(
                "font-weight: 800; color: #7bd389; border: 2px solid #7bd389;"
                if enabled
                else "font-weight: 800; color: #ef476f; border: 2px solid #ef476f;"
            )

        for code, btn in self.short_mode_toggles.items():
            enabled = bool(state_by_mode.get(f"short{code}", False))
            btn.setChecked(enabled)
            btn.setText(f"{code} {'ON' if enabled else 'OFF'}")
            btn.setStyleSheet(
                "font-weight: 800; color: #7bd389; border: 2px solid #7bd389;"
                if enabled
                else "font-weight: 800; color: #ef476f; border: 2px solid #ef476f;"
            )

        for mode, btn in self.mode_select_buttons.items():
            selected = self.mode_settings_stack.currentWidget() == self.mode_pages.get(mode)
            btn.setStyleSheet(
                "font-weight: 900; color: #ffffff; border: 2px solid #ffffff;"
                if selected
                else "font-weight: 800; color: #d1d5db; border: 2px solid #3f3f46;"
            )

        # ── YOLO popup sync ──────────────────────────────────────────
        self._sync_yolo_popup(state_by_mode)

        # ── BAŞLAT: yalnız MOD 2 (QR) aktifken basılabilir (GÖNDER'den bağımsız) ──
        self.qr_param_section.start_btn.setEnabled(compute_mod_message(self.state) == 2)

        self._syncing_mode_ui = False

    def _select_mode_page(self, mode: str) -> None:
        page = self.mode_pages.get(mode)
        if page is None:
            return
        self.mode_settings_stack.setCurrentWidget(page)
        self._sync_mode_buttons()

    def _set_mode_enabled(self, mode: str, enabled: bool) -> None:
        if self._syncing_mode_ui:
            return
        # NONE / BEKLE dışındaki modlara geçerken TCP kontrolü
        if enabled and mode not in {MODE_NONE, MODE_BEKLE} and not self.yki_client.is_connected:
            self._show_tcp_required_popup(mode)
            # Butonu eski haline döndür
            self._sync_mode_buttons()
            return
        set_mode_enabled(self.state, mode, bool(enabled))
        self._sync_mode_buttons()
        self.event_bus.state_changed.emit("modes")

    def _show_tcp_required_popup(self, mode: str) -> None:
        """TCP bağlantısı yokken mod değiştirmeye çalışınca uyarı."""
        dlg = TcpConnectDialog(
            self,
            title="TCP Bağlantısı Gerekli",
            message="Önce TCP bağlantısı kurunuz.",
            reconnect_cb=lambda: self._yki_reconnect(),
            button_text="Bağlan",
        )
        dlg.show()

    def _on_yolo_toggle(self, mode: str, checked: bool) -> None:
        """YOLO toggle: OFF hemen kapatır, ON ise sadece popup'ı açar —
        asıl aktifleştirme MANUEL/AUTO seçilince olur."""
        if self._syncing_mode_ui:
            return
        if not checked:
            self._yolo_popup_pending = False
            set_mode_enabled(self.state, mode, False)
            self._sync_mode_buttons()
            self.event_bus.state_changed.emit("modes")
            return
        # Açma: popup'ı göster, MODE henüz değişmesin.
        # Toggle butonu KIRMIZI (OFF) kalsın — MANUEL/AUTO seçilince yeşil olacak.
        self._yolo_popup_pending = True
        if hasattr(self, '_yolo_popup_wrap') and self._yolo_popup_wrap is not None:
            self._yolo_popup_wrap.setVisible(True)
        # Toggle'ı görsel olarak güncelle (kırmızı OFF)
        btn = self.mode_toggle_buttons.get(MODE_LOCK)
        if btn is not None:
            btn.setChecked(False)
            btn.setText("OFF")
            btn.setStyleSheet("font-weight: 800; color: #ef476f; border: 2px solid #ef476f;")

    # ── QR PARAMETERS: önizleme / gönder / geri al durum makinesi ──────────────
    def _set_qr_send_enabled(self, enabled: bool) -> None:
        btn = self.qr_param_section.send_btn
        btn.setEnabled(bool(enabled))
        if enabled:
            btn.setStyleSheet(
                "QPushButton{font-weight:800;color:#fff;background:#1f7a3d;"
                "border:2px solid #4ade80;}QPushButton:hover{background:#258a47;}")
        else:
            btn.setStyleSheet("")

    def _on_qr_preview(self) -> None:
        """KAYDET: girilen paramlarla QR waypoint'lerini YEREL hesapla (qr_geometry,
        YKI hesabının birebir kopyası) ve haritada göster. YKI'ye HİÇBİR şey gitmez."""
        from PyQt6.QtWidgets import QMessageBox
        inputs = self.qr_param_section.current_inputs()
        inputs["target_lat"] = float(getattr(self.state, "qr_lat", 0.0) or 0.0)
        inputs["target_lon"] = float(getattr(self.state, "qr_lon", 0.0) or 0.0)
        if abs(inputs["target_lat"]) < 1e-9 and abs(inputs["target_lon"]) < 1e-9:
            QMessageBox.warning(self, "QR Önizleme",
                                "QR koordinatı yok. QR_COORDS kaynağını 'Arayüz' yapıp koordinat girin.")
            return
        if self.state.selected_waypoint_seq < 0:
            QMessageBox.warning(self, "QR Önizleme",
                                "Standby noktası seçilmedi. MAP+ üzerinde STANDBY tuşuna basıp bir waypoint seçin.")
            return
        tuning_d = {**qr_geometry.DEFAULT_QR_TUNING, **self.qr_slider_widget.current_tuning()}
        tuning = types.SimpleNamespace(**tuning_d)
        try:
            mi = qr_geometry.QRMissionInputs(**inputs)
            plan = qr_geometry.plan_qr_waypoints([], mi, tuning)
        except Exception as e:
            QMessageBox.warning(self, "QR Önizleme", f"Hesap hatası: {e}")
            return
        if not plan:
            QMessageBox.warning(self, "QR Önizleme",
                                "Plan hesaplanamadı — parametreleri kontrol edin.")
            self.event_bus.qr_preview_ready.emit(None)
            return
        self.state.qr_show_published = False   # KAYDET = lokal fake önizleme modu
        self.event_bus.qr_preview_ready.emit(plan)
        self._qr_previewed = True
        self._set_qr_send_enabled(True)

    def _on_qr_send(self) -> None:
        """GÖNDER: önizlenen paramları gerçekten bas — UDP (qr_saved) + TCP (set_param).
        BAŞLAT'tan bağımsız (BAŞLAT her zaman aktif).
        Harita overlay'i fake önizlemeden YKI'nin GERÇEK QR_MISSION_PLAN'ına GEÇER:
        mevcut plan varsa hemen çizilir, yeni paramlarla güncelleneni udp_listener
        getirince overlay tazelenir (qr_show_published=True iken)."""
        self.qr_param_section._save()            # UDP qr_saved
        self.qr_slider_widget.commit_staged()    # TCP set_param
        self._qr_previewed = False
        self._set_qr_send_enabled(False)
        self.state.qr_show_published = True
        self.event_bus.qr_preview_ready.emit(self.state.qr_mission_plan)
        self.event_bus.qr_mission_overlay_changed.emit()

    def _on_qr_start(self) -> None:
        """BAŞLAT: uçağı seq5 standby loiter'a konumlandır + AUTO + max_alt'a tırman.
        GÖNDER'den bağımsız; dalış (seq6) tetiği YOK — operatör ayrıca tetikler."""
        target_alt = float(self.qr_param_section.max_alt.value())
        self.log_view.append_line(
            f"[QR] BAŞLAT: seq5 standby + AUTO + {target_alt:.0f}m tırmanış...")
        self.event_bus.mp_command_send.emit({
            "command": "qr_start",
            "target_alt": target_alt,
        })

    def _on_qr_revert(self) -> None:
        """GERİ GEL: sol QrParams + sağ TCP slider'ları son kayıtlıya döndür, önizlemeyi temizle.
        BAŞLAT'a DOKUNMAZ (her zaman aktif)."""
        self.qr_param_section._revert()
        self.qr_slider_widget.revert_staged()
        self._qr_previewed = False
        self._set_qr_send_enabled(False)
        self.state.qr_show_published = False
        self.event_bus.qr_preview_ready.emit(None)
        self.event_bus.qr_mission_overlay_changed.emit()

    def _on_qr_dirty(self, *args) -> None:
        """Herhangi bir düzenleme → önizleme/plan bayatladı: GÖNDER'i kilitle, overlay'i sil."""
        if self._qr_previewed or self.state.qr_show_published:
            self._qr_previewed = False
            self.state.qr_show_published = False
            self.event_bus.qr_preview_ready.emit(None)
            self.event_bus.qr_mission_overlay_changed.emit()
        self._set_qr_send_enabled(False)

    def _on_qr_toggle(self, mode: str, checked: bool) -> None:
        """QR toggle: acarken QR koordinat ve standby WP kontrolu yapar."""
        if self._syncing_mode_ui:
            return
        if not checked:
            set_mode_enabled(self.state, mode, False)
            self._sync_mode_buttons()
            self.event_bus.state_changed.emit("modes")
            return
        # TCP kontrolu
        if not self.yki_client.is_connected:
            self._show_tcp_required_popup(mode)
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
        if self.vehicle_link is not None:
            loiter_seq = self.vehicle_link._find_loiter_seq()
            if loiter_seq is None:
                QMessageBox.warning(self, "Standby WP Eksik",
                    "Mission'da Loiter (standby) waypoint'i bulunamadi!\n"
                    "Once mission'i yukleyin.")
                self._sync_mode_buttons()
                return

        # Acma: once mod gecisini onayla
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

    def _set_short_mod_override(self, code: int, enabled: bool) -> None:
        if self._syncing_mode_ui:
            return
        set_short_mod_force(self.state, int(code), bool(enabled))
        self._sync_mode_buttons()
        self.event_bus.state_changed.emit("short_mod_override")

    def _sync_yolo_popup(self, state_by_mode: dict) -> None:
        """YOLO açıkken MANUEL/AUTO popup'larını göster, kapalıyken gizle."""
        if not hasattr(self, '_yolo_popup_wrap') or self._yolo_popup_wrap is None:
            return
        yolo_on = bool(state_by_mode.get(MODE_LOCK, False))
        pending = getattr(self, '_yolo_popup_pending', False)
        show = yolo_on or pending
        self._yolo_popup_wrap.setVisible(show)
        if show:
            if not yolo_on and pending:
                # İlk açılış: hiçbiri seçili değil, ikisini de kaldır
                self.yolo_auto_btn.setChecked(False)
                self.yolo_manuel_btn.setChecked(False)
            else:
                mod = int(getattr(self.state, "kilitlenme_mod", 0))
                self.yolo_auto_btn.setChecked(mod == 0)
                self.yolo_manuel_btn.setChecked(mod == 1)

    def _on_kilitlenme_clicked(self, mod: int) -> None:
        """0=AUTO (klasik YOLO), 1=MANUEL (haritadan düşman seç, tıklayınca follow).

        MANUEL'e geçince: follow temizlenir, düşman seçimi beklenir, MOD=NONE
        AUTO'ya geçince:   follow temizlenir, YKI otomatik yönetir, MOD=0/1
        """
        # TCP kontrolü
        if not self.state.lock_enabled and not self.yki_client.is_connected:
            self._show_tcp_required_popup(MODE_LOCK)
            self._yolo_popup_pending = False
            self._sync_mode_buttons()
            return
        self.state.kilitlenme_mod = int(mod)
        self._yolo_popup_pending = False
        if not self.state.lock_enabled:
            set_mode_enabled(self.state, MODE_LOCK, True)
        # Her iki yönde de follow temizle (MANUEL: kullanıcı seçecek, AUTO: YKI yönetecek)
        self.state.follow_active = False
        self.state.followed_enemy_id = None
        self.state.selected_enemy_id = None
        self._sync_mode_buttons()
        self.event_bus.state_changed.emit("modes")
        if hasattr(self, 'yolo_auto_btn'):
            self.yolo_auto_btn.setChecked(mod == 0)
            self.yolo_manuel_btn.setChecked(mod == 1)

    def _update_mode_banner(self) -> None:
        mod = int(compute_mod_message(self.state))
        labels = {
            0: "DEFAULT",
            1: "YOLO",
            2: "QR",
            3: "HSS",
            4: "NONE",
        }
        self.hero_mode.setText(f"MODE: {mod} -> {labels.get(mod, 'DEFAULT')}")
        self.hero_mode.setStyleSheet(f"font-size: {scale(18)}px; font-weight: 900;")

    def _on_output_destinations_changed(self, destinations: list) -> None:
        """Ham MAVLink çıkış hedef listesi değişti — state'e yaz + kaydet.
        vehicle_link._rx_loop() bu listeyi her mesajda okuyup UDP forward eder."""
        self.state.output_destinations = destinations
        self.state.save()

    def _apply_ports(self, payload: dict) -> None:
        enemy_port = int(payload.get("enemy_listen_port", 0) or 0)
        yki_tx_port = int(payload.get("yki_tx_port", 0) or 0)

        if enemy_port > 0:
            self.state.enemy_listen_port = enemy_port
        if yki_tx_port > 0:
            self.state.broadcast_port = yki_tx_port

        try:
            self.udp_listener.rebind_ports(
                enemy_port=self.state.enemy_listen_port,
            )
            self.log_view.append_line(
                "QT PORTS UPDATED | "
                f"enemy:{self.state.enemy_listen_port} "
                f"ykiTx:{self.state.broadcast_port}"
            )
        except Exception as ex:
            self.log_view.append_line(f"PORT APPLY FAILED: {ex}")

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_mode_buttons()
        self._update_mode_banner()
        self.communication_section.apply_state(self.state)

    def _mav_connect(self, conn_string: str, sysid: int, baud: int = 0) -> None:
        """(Re)connect the direct MAVLink link to the aircraft."""
        if self.vehicle_link is None:
            self.log_view.append_line("[MAVLINK] VehicleLink yok")
            return
        self.state.mav_conn_string = conn_string
        self.state.mav_source_system = int(sysid)
        self.log_view.append_line(f"[MAVLINK] Bağlanılıyor: {conn_string} (sysid={sysid})…")
        self.vehicle_link.set_conn_string(conn_string, sysid, baud)

    def _mav_disconnect(self) -> None:
        """Drop the direct MAVLink link."""
        if self.vehicle_link is None:
            return
        self.vehicle_link.stop()
        self.communication_section.set_mav_connected(False)
        self.log_view.append_line("[MAVLINK] Bağlantı kesildi")

    def _mav_set_target(self, sysid: int) -> None:
        """Kullanıcı hedef araç sysid'sini değiştirdi (Otomatik = 0).

        Canlı uygulanır — mevcut hat üzerinde yalnız seçilen sysid dinlenir,
        yeniden bağlanmaya gerek yoktur. Seçim kalıcı olarak kaydedilir."""
        self.state.mav_target_system = int(sysid)
        self.state.save()
        if self.vehicle_link is not None:
            self.vehicle_link.set_target_sysid(int(sysid) or None)
        if sysid:
            self.log_view.append_line(f"[MAVLINK] Hedef sistem → SYS {int(sysid)}")
        else:
            self.log_view.append_line("[MAVLINK] Hedef sistem → Otomatik (ilk uçak)")

    def _yki_connect(self, host: str, port: int) -> None:
        """Connect the shared YKI TCP client."""
        self.log_view.append_line(f"[YKI] Connecting to {host}:{port}…")
        ok = self.yki_client.connect_to_server(host, port)
        if ok:
            self.log_view.append_line("[YKI] Connected")
        else:
            self.log_view.append_line("[YKI] Connection failed")

    def _yki_disconnect(self) -> None:
        """Disconnect the shared YKI TCP client."""
        self.yki_client.disconnect()
        self.log_view.append_line("[YKI] Disconnected")

    def _on_yki_connection_changed(self, connected: bool) -> None:
        """YKI TCP bağlantısı değişince popup göster/gizle."""
        if not connected and not self.yki_client.is_reconnecting:
            # Sadece gerçek kopma / kullanıcı disconnect → popup
            # Auto-reconnect sırasında popup gösterme (arkada sessizce bağlanır)
            dlg = TcpConnectDialog.disconnect_popup(
                self,
                reconnect_cb=lambda: self._yki_reconnect(),
            )
            dlg.show()
            self._tcp_disconnect_dlg = dlg
        elif connected and hasattr(self, '_tcp_disconnect_dlg') and self._tcp_disconnect_dlg is not None:
            # Yeniden bağlandı → popup'ı kapat
            try:
                self._tcp_disconnect_dlg.close()
            except Exception:
                pass
            self._tcp_disconnect_dlg = None

    def _yki_reconnect(self) -> None:
        """Kopma popup'ındaki 'Yeniden Bağlan' → son bilinen host/port ile bağlan."""
        host = self.yki_client.host
        port = self.yki_client.port
        self._yki_connect(host, port)

    def cleanup(self):
        self.hero_timer.stop()
        self.script_tabs.stop_all()
        # Disconnect YKI TCP client
        if self.yki_client.is_connected:
            self.yki_client.disconnect()
        # Close popup if it exists — VideoManager is stopped separately by
        # shutdown.cleanup().
        if getattr(self, '_video_popup', None) is not None:
            try:
                self._video_popup.close()
            except Exception:
                pass
            self._video_popup = None
        self.footer_bar.stop()

    def closeEvent(self, event):
        """Qt calls this when the window is closed (X button / Alt+F4 / etc)."""
        self.cleanup()
        super().closeEvent(event)
        app = QApplication.instance()
        if app is not None:
            app.quit()