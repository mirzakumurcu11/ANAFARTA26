import re

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QComboBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QWidget
from serial.tools import list_ports as serial_list_ports

# COM3, /dev/ttyUSB0, /dev/ttyACM0 vb. + ":baud" — seri porta benzeyen conn-string'i
# tanımak icin (uygulama yeniden açıldıgında dogru UI modunu on-secmek icin).
_SERIAL_CONN_RE = re.compile(r'^(COM\d+|/dev/tty\S+):(\d+)$', re.IGNORECASE)
_BAUD_RATES = ["57600", "115200", "230400", "460800", "921600"]


class CommunicationSection(QWidget):
    ports_applied = pyqtSignal(dict)
    yki_connect_requested = pyqtSignal(str, int)  # host, port
    yki_disconnect_requested = pyqtSignal()
    # ── Standalone MAVLink link (uçağa doğrudan bağlantı) ──
    mav_connect_requested = pyqtSignal(str, int, int)  # conn_string, source_system, baud (0=default)
    mav_disconnect_requested = pyqtSignal()
    # ── Hedef araç seçimi (Mission Planner cihaz combo'su gibi) ──
    # 0 = Otomatik (ilk uçak); >0 = yalnız o sysid'i dinle.
    mav_target_changed = pyqtSignal(int)

    def __init__(
        self,
        mav_conn_string: str,
        mav_source_system: int,
        enemy_listen_port: int,
        yki_tx_port: int,
        mav_target_system: int = 0,
        parent=None,
    ):
        super().__init__(parent)
        layout = QGridLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setHorizontalSpacing(10)
        layout.setVerticalSpacing(8)

        # ── MAVLINK (aircraft) connection row ───────────────────────────
        mav_row = QWidget()
        mav_row_lay = QHBoxLayout(mav_row)
        mav_row_lay.setContentsMargins(0, 0, 0, 0)
        mav_row_lay.setSpacing(4)

        # ── Bağlantı Tipi: Ağ (free-text conn string) / Seri (COM+baud) ──
        self.mav_conn_type_combo = QComboBox()
        self.mav_conn_type_combo.addItems(["Ağ (UDP/TCP)", "Seri (Serial)"])
        self.mav_conn_type_combo.setFixedWidth(112)
        self.mav_conn_type_combo.currentIndexChanged.connect(self._on_mav_conn_type_changed)

        self.mav_conn_edit = QLineEdit()
        self.mav_conn_edit.setPlaceholderText("udpin:0.0.0.0:14550")
        self.mav_conn_edit.setText(str(mav_conn_string))
        self.mav_conn_edit.setMinimumWidth(190)

        # ── Seri bağlantı alt-widget'ı: COM port + yenile + baud ─────────
        self.mav_serial_widget = QWidget()
        serial_lay = QHBoxLayout(self.mav_serial_widget)
        serial_lay.setContentsMargins(0, 0, 0, 0)
        serial_lay.setSpacing(4)

        self.mav_com_combo = QComboBox()
        self.mav_com_combo.setEditable(True)
        self.mav_com_combo.setMinimumWidth(110)
        self.mav_com_combo.setToolTip("COM portu (elle de yazılabilir)\nListe her açıldığında otomatik taranır")

        self.mav_baud_combo = QComboBox()
        self.mav_baud_combo.addItems(_BAUD_RATES)
        self.mav_baud_combo.setCurrentText("57600")
        self.mav_baud_combo.setFixedWidth(80)

        serial_lay.addWidget(self.mav_com_combo, 1)

        refresh_btn = QPushButton("⟳")
        refresh_btn.setFixedSize(28, 22)
        refresh_btn.setToolTip("COM portlarını tara")
        refresh_btn.setStyleSheet(
            "QPushButton { font-weight: 700; font-size: 11pt; color: #a1a1aa;"
            " background: #18181b; border: 1px solid #3f3f46; }"
            "QPushButton:hover { color: #fff; border-color: #7bd389; }")
        refresh_btn.clicked.connect(self._refresh_com_ports)
        serial_lay.addWidget(refresh_btn)

        serial_lay.addWidget(self.mav_baud_combo)
        self.mav_serial_widget.setVisible(False)

        self.mav_sysid_edit = QLineEdit()
        self.mav_sysid_edit.setPlaceholderText("255")
        self.mav_sysid_edit.setText(str(int(mav_source_system)))
        self.mav_sysid_edit.setFixedWidth(42)
        self.mav_sysid_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.mav_sysid_edit.setToolTip("GCS source system id")

        self.mav_connect_btn = QPushButton("▶ Bağlan")
        self.mav_connect_btn.setFixedWidth(80)
        self.mav_connect_btn.setStyleSheet(
            "QPushButton { font-weight: 700; font-size: 9pt;"
            " color: #4ade80; background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0b2a4a, stop:1 #1a3f66);"
            " border: 2px solid #3F3F46; border-radius: 0px; }"
            "QPushButton:hover { border-color: #2f6ea7; }"
        )

        self.mav_status_dot = QLabel("●")
        self.mav_status_dot.setStyleSheet("color: #f87171; font-size: 10px; background: transparent; border: none;")
        self.mav_status_dot.setFixedWidth(14)

        mav_row_lay.addWidget(self.mav_conn_type_combo)
        mav_row_lay.addWidget(self.mav_conn_edit, 1)
        mav_row_lay.addWidget(self.mav_serial_widget, 1)
        mav_row_lay.addWidget(self.mav_sysid_edit)
        mav_row_lay.addWidget(self.mav_connect_btn)
        mav_row_lay.addWidget(self.mav_status_dot)

        self.mav_connect_btn.clicked.connect(self._on_mav_btn_clicked)
        self.mav_conn_edit.returnPressed.connect(self._on_mav_btn_clicked)
        self._refresh_com_ports()

        # ── Hedef Sistem (Target) satırı — MP cihaz seçimi gibi ─────────
        # Aynı hattan gelen farklı sysid'ler burada listelenir; kullanıcı
        # yalnız bir aracı dinlemeyi seçer (harita zıplaması biter).
        mav_target_row = QWidget()
        mav_target_lay = QHBoxLayout(mav_target_row)
        mav_target_lay.setContentsMargins(0, 0, 0, 0)
        mav_target_lay.setSpacing(4)

        target_label = QLabel("Hedef Sistem:")
        target_label.setToolTip(
            "Aynı bağlantıdan (UDP/TCP/seri) birden fazla sysid gelebilir\n"
            "(uçak + anten tracker + köprülenmiş diğer araçlar).\n"
            "Yalnız dinlenecek aracı seç — 'Otomatik' ilk uçağa kilitlenir."
        )

        self.mav_target_combo = QComboBox()
        self.mav_target_combo.setMinimumWidth(190)
        self.mav_target_combo.setToolTip(
            "Bağlanınca hattaki cihazlarla otomatik dolar.\n"
            "Seçim canlı uygulanır — yeniden bağlanmaya gerek yok."
        )
        # İlk öğe: Otomatik (userData = 0).
        self.mav_target_combo.addItem("Otomatik (ilk uçak)", 0)
        self._target_sysid = int(mav_target_system or 0)
        if self._target_sysid:
            self.mav_target_combo.addItem(f"SYS {self._target_sysid}", self._target_sysid)
            self.mav_target_combo.setCurrentIndex(1)
        self.mav_target_combo.currentIndexChanged.connect(self._on_mav_target_changed)

        self.mav_device_count = QLabel("")
        self.mav_device_count.setStyleSheet("color: #9ca3af; font-size: 8pt; background: transparent; border: none;")

        mav_target_lay.addWidget(target_label)
        mav_target_lay.addWidget(self.mav_target_combo, 1)
        mav_target_lay.addWidget(self.mav_device_count)
        mav_target_lay.addStretch()

        # ── YKI TCP Connection row ──────────────────────────────────────
        yki_row = QWidget()
        yki_row_lay = QHBoxLayout(yki_row)
        yki_row_lay.setContentsMargins(0, 0, 0, 0)
        yki_row_lay.setSpacing(4)

        self.yki_ip_edit = QLineEdit()
        self.yki_ip_edit.setPlaceholderText("127.0.0.1")
        self.yki_ip_edit.setText("127.0.0.1")
        self.yki_ip_edit.setFixedWidth(95)
        self.yki_ip_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.yki_port_edit = QLineEdit()
        self.yki_port_edit.setPlaceholderText("5555")
        self.yki_port_edit.setText("5555")
        self.yki_port_edit.setFixedWidth(52)
        self.yki_port_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.yki_connect_btn = QPushButton("▶ Bağlan")
        self.yki_connect_btn.setFixedWidth(75)
        self.yki_connect_btn.setStyleSheet(
            "QPushButton { font-weight: 700; font-size: 9pt;"
            " color: #4ade80; background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0b2a4a, stop:1 #1a3f66);"
            " border: 2px solid #3F3F46; border-radius: 0px; }"
            "QPushButton:hover { border-color: #2f6ea7; }"
        )

        self.yki_status_dot = QLabel("●")
        self.yki_status_dot.setStyleSheet("color: #f87171; font-size: 10px; background: transparent; border: none;")
        self.yki_status_dot.setFixedWidth(14)

        yki_row_lay.addWidget(self.yki_ip_edit)
        yki_row_lay.addWidget(self.yki_port_edit)
        yki_row_lay.addWidget(self.yki_connect_btn)
        yki_row_lay.addWidget(self.yki_status_dot)
        yki_row_lay.addStretch()

        self.yki_connect_btn.clicked.connect(self._on_yki_btn_clicked)

        # ── YKI RX/TX port fields ───────────────────────────────────────
        self.ubiquiti_btn = QPushButton("Ubiquiti")
        self.user_edit = QLineEdit()
        self.user_edit.setPlaceholderText("username")
        self.pass_edit = QLineEdit()
        self.pass_edit.setPlaceholderText("password")
        self.ip_edit = QLineEdit()
        self.ip_edit.setPlaceholderText("local ip")
        self.connect_btn = QPushButton("Connect")
        self.enemy_listen_edit = QLineEdit(str(enemy_listen_port))
        self.yki_tx_edit = QLineEdit(str(yki_tx_port))

        self.apply_btn = QPushButton("Apply Ports")
        self.apply_btn.setMaximumWidth(140)

        # ── Layout ──────────────────────────────────────────────────────
        row = 0
        layout.addWidget(mav_row, row, 0, 1, 4); row += 1
        layout.addWidget(mav_target_row, row, 0, 1, 4); row += 1
        layout.addWidget(yki_row, row, 0, 1, 4); row += 1

        layout.addWidget(QLabel("Qt ← YKI RX"), row, 0)
        layout.addWidget(self.enemy_listen_edit, row, 1)
        layout.addWidget(QLabel("Enemy + HSS packets"), row, 2); row += 1

        layout.addWidget(QLabel("Qt → YKI TX"), row, 0)
        layout.addWidget(self.yki_tx_edit, row, 1)
        layout.addWidget(QLabel("Unified output to YKI"), row, 2); row += 1

        layout.addWidget(self.apply_btn, row, 1); row += 1
        layout.addWidget(self.ubiquiti_btn, row, 0)
        layout.addWidget(self.user_edit, row, 1)
        layout.addWidget(self.pass_edit, row, 2)
        layout.addWidget(self.ip_edit, row, 3)
        layout.addWidget(self.connect_btn, row, 4)

        self.apply_btn.clicked.connect(self._apply_ports)
        for edit in [self.enemy_listen_edit, self.yki_tx_edit]:
            edit.returnPressed.connect(self._apply_ports)

    # ── MAVLink connect button ──────────────────────────────────────────
    def _on_mav_conn_type_changed(self, index: int) -> None:
        is_serial = (index == 1)
        self.mav_serial_widget.setVisible(is_serial)
        self.mav_conn_edit.setVisible(not is_serial)
        if is_serial:
            self._refresh_com_ports()
        # Force layout recalculation
        self.mav_serial_widget.updateGeometry()
        self.mav_conn_edit.updateGeometry()

    def _refresh_com_ports(self) -> None:
        """COM port listesini tara ve combo'yu doldur (mevcut seçimi korur)."""
        current = self.mav_com_combo.currentText().strip()
        self.mav_com_combo.clear()
        try:
            ports = [p.device for p in serial_list_ports.comports()]
        except Exception:
            ports = []
        self.mav_com_combo.addItems(ports)
        if current:
            idx = self.mav_com_combo.findText(current)
            if idx >= 0:
                self.mav_com_combo.setCurrentIndex(idx)
            else:
                self.mav_com_combo.setCurrentText(current)

    def _on_mav_btn_clicked(self) -> None:
        if self.mav_connect_btn.text() == "■ Kes":
            self.mav_disconnect_requested.emit()
        else:
            baud = 0  # 0 = default (115200)
            if self.mav_conn_type_combo.currentIndex() == 1:
                # Seri: pymavlink "COM3:57600" formatini UDP sanar (':' var diye).
                # Sadece port adi gonderilir, baud ayri parametre.
                port = self.mav_com_combo.currentText().strip()
                conn = port if port else ""
                try:
                    baud = int(self.mav_baud_combo.currentText().strip() or "57600")
                except ValueError:
                    baud = 57600
            else:
                conn = self.mav_conn_edit.text().strip() or "udpin:0.0.0.0:14550"
            if not conn:
                return
            try:
                sysid = int(self.mav_sysid_edit.text().strip() or "255")
            except ValueError:
                sysid = 255
            self.mav_connect_requested.emit(conn, sysid, baud)

    # ── Hedef sistem (target sysid) seçimi ──────────────────────────────
    def _on_mav_target_changed(self, index: int) -> None:
        """Kullanıcı hedef combo'sundan bir cihaz seçti → sysid'i yayınla."""
        if index < 0:
            return
        data = self.mav_target_combo.itemData(index)
        try:
            sysid = int(data) if data is not None else 0
        except (TypeError, ValueError):
            sysid = 0
        self._target_sysid = sysid
        self.mav_target_changed.emit(sysid)

    def set_discovered_sysids(self, devices: list) -> None:
        """VehicleLink.sysids_updated → hattaki cihazlarla combo'yu tazele.

        devices: [{"sysid": int, "compid": int, "type": str}, ...].
        Mevcut seçim (sysid) korunur; seçili sysid listede yoksa yer tutucu
        olarak eklenir (kullanıcı seçimi kaybolmasın)."""
        combo = self.mav_target_combo
        selected = self._target_sysid  # userData bazlı korunacak seçim

        combo.blockSignals(True)
        combo.clear()
        combo.addItem("Otomatik (ilk uçak)", 0)

        present = set()
        for d in devices:
            try:
                sysid = int(d.get("sysid"))
            except (TypeError, ValueError):
                continue
            present.add(sysid)
            type_str = str(d.get("type", "")).strip()
            label = f"SYS {sysid} · {type_str}" if type_str else f"SYS {sysid}"
            combo.addItem(label, sysid)

        # Seçili sysid keşfedilenler arasında yoksa yer tutucu ekle.
        if selected and selected not in present:
            combo.addItem(f"SYS {selected} (bekleniyor)", selected)

        # Seçimi geri yükle (userData eşleşmesiyle).
        idx = combo.findData(selected)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.blockSignals(False)

        n = len(present)
        self.mav_device_count.setText(f"{n} cihaz" if n else "")

    def set_target_selection(self, sysid: int) -> None:
        """Hedef combo'yu belirli bir sysid'e ayarla (kayıtlı ayarı yüklerken)."""
        sysid = int(sysid or 0)
        self._target_sysid = sysid
        combo = self.mav_target_combo
        combo.blockSignals(True)
        idx = combo.findData(sysid)
        if idx < 0 and sysid:
            combo.addItem(f"SYS {sysid}", sysid)
            idx = combo.findData(sysid)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.blockSignals(False)

    def set_mav_connected(self, connected: bool) -> None:
        if connected:
            self.mav_connect_btn.setText("■ Kes")
            self.mav_connect_btn.setStyleSheet(
                "QPushButton { font-weight: 700; font-size: 9pt;"
                " color: #f87171; background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1a0000, stop:1 #2a0000);"
                " border: 2px solid #f87171; border-radius: 0px; }"
                "QPushButton:hover { border-color: #ff4a4a; }"
            )
            self.mav_status_dot.setStyleSheet("color: #4ade80; font-size: 10px; background: transparent; border: none;")
        else:
            self.mav_connect_btn.setText("▶ Bağlan")
            self.mav_connect_btn.setStyleSheet(
                "QPushButton { font-weight: 700; font-size: 9pt;"
                " color: #4ade80; background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0b2a4a, stop:1 #1a3f66);"
                " border: 2px solid #3F3F46; border-radius: 0px; }"
                "QPushButton:hover { border-color: #2f6ea7; }"
            )
            self.mav_status_dot.setStyleSheet("color: #f87171; font-size: 10px; background: transparent; border: none;")
        # ── Bağlıyken tüm bağlantı ayarlarını kilitle / aç ──────────
        for w in (self.mav_conn_type_combo, self.mav_conn_edit,
                  self.mav_com_combo, self.mav_baud_combo, self.mav_sysid_edit):
            w.setDisabled(connected)

    # ── YKI TCP connect button ──────────────────────────────────────────
    def _on_yki_btn_clicked(self) -> None:
        if self.yki_connect_btn.text() == "■ Kes":
            self.yki_disconnect_requested.emit()
        else:
            host = self.yki_ip_edit.text().strip() or "127.0.0.1"
            try:
                port = int(self.yki_port_edit.text().strip() or "5555")
            except ValueError:
                port = 5555
            self.yki_connect_requested.emit(host, port)

    def set_yki_connected(self, connected: bool) -> None:
        if connected:
            self.yki_connect_btn.setText("■ Kes")
            self.yki_connect_btn.setStyleSheet(
                "QPushButton { font-weight: 700; font-size: 9pt;"
                " color: #f87171; background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1a0000, stop:1 #2a0000);"
                " border: 2px solid #f87171; border-radius: 0px; }"
                "QPushButton:hover { border-color: #ff4a4a; }"
            )
            self.yki_status_dot.setStyleSheet("color: #4ade80; font-size: 10px; background: transparent; border: none;")
        else:
            self.yki_connect_btn.setText("▶ Bağlan")
            self.yki_connect_btn.setStyleSheet(
                "QPushButton { font-weight: 700; font-size: 9pt;"
                " color: #4ade80; background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0b2a4a, stop:1 #1a3f66);"
                " border: 2px solid #3F3F46; border-radius: 0px; }"
                "QPushButton:hover { border-color: #2f6ea7; }"
            )
            self.yki_status_dot.setStyleSheet("color: #f87171; font-size: 10px; background: transparent; border: none;")

    def apply_state(self, state) -> None:
        conn_string = str(state.mav_conn_string)
        m = _SERIAL_CONN_RE.match(conn_string.strip())
        if m:
            # Kaydedilmiş bağlantı bir COM portuna benziyor — Seri modunu
            # ve port/baud alanlarını önceden seç.
            self.mav_conn_type_combo.setCurrentIndex(1)
            self._refresh_com_ports()
            self.mav_com_combo.setCurrentText(m.group(1))
            baud = m.group(2)
            idx = self.mav_baud_combo.findText(baud)
            if idx >= 0:
                self.mav_baud_combo.setCurrentIndex(idx)
            else:
                self.mav_baud_combo.setCurrentText(baud)
        else:
            self.mav_conn_type_combo.setCurrentIndex(0)
            self.mav_conn_edit.setText(conn_string)
        self.mav_sysid_edit.setText(str(int(state.mav_source_system)))
        self.set_target_selection(int(getattr(state, "mav_target_system", 0) or 0))
        self.enemy_listen_edit.setText(str(int(state.enemy_listen_port)))
        self.yki_tx_edit.setText(str(int(state.broadcast_port)))

    def _port_or_zero(self, text: str) -> int:
        try:
            value = int(text.strip())
        except ValueError:
            return 0
        return value if 1 <= value <= 65535 else 0

    def _apply_ports(self) -> None:
        payload = {
            "enemy_listen_port": self._port_or_zero(self.enemy_listen_edit.text()),
            "yki_tx_port": self._port_or_zero(self.yki_tx_edit.text()),
        }
        self.ports_applied.emit(payload)
