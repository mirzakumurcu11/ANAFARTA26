"""
PyQt6 QR parameter sliders — dynamic sliders from ykiGorev's qr_tunable metadata.

Sliderlar slider.py'deki yeniden kullanılabilir TuningSlider'dan gelir; başlık
ve log ise HSS panelininkiyle ortak (HssSectionHeader, HssLogWidget) — tema,
font ve yerleşim HSS paneliyle tutarlı kalır.
Embedded on the right side of the QR PARAMETERS section in control_window.
"""
import threading

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from hss_control_widget import (
    ACCENT_BRIGHT,
    BG2,
    TXT_MUTED,
    WARNING,
    HssLogWidget,
    HssSectionHeader,
)
from slider import TuningSlider

# ── Kind groups (from QR_PANEL.py) ──
KIND_META = [
    ("waypoint", "WAYPOINT PARAMETRELERI", ACCENT_BRIGHT),
    ("plane", "UCAK / AP PARAMETRELERI", WARNING),
]

GROUP_TITLES = {
    "genel": "Genel",
    "hizalanma": "Hizalanma WP",
    "dalis_baslangic": "Dalış Başlangıç WP",
    "dalis_bitis": "Dalış Bitiş WP",
    "duz_ucus": "Düz Uçuş WP",
    "exit_loiter": "Çıkış Loiter WP",
    "navigasyon": "Navigasyon",
    "servo": "Servo",
    "pitch": "Pitch",
    "enerji": "Enerji",
    "hiz": "Hız",
}
GROUP_ORDER = [
    "genel", "hizalanma", "dalis_baslangic", "dalis_bitis",
    "duz_ucus", "exit_loiter", "navigasyon", "servo",
    "pitch", "enerji", "hiz",
]


class QrSliderWidget(QWidget):
    """Dynamic QR parameter sliders — identical styling/layout to the HSS section.

    TCP staging: slider/elle-yazma değişiklikleri ANINDA gönderilmez; bekletilir
    (staged). Panelin KAYDET butonu commit_staged()'i çağırınca TCP'ye gider.
    GERİ GEL → revert_staged() son commit'li değerlere döner.
    """

    # Staged değişiklik var/yok (True=bekleyen değişiklik) — KAYDET'i yakmak için.
    staged_changed = pyqtSignal(bool)
    # UÇAK PARAM YÜKLE TCP yanıtı (arka plan thread'inden main thread'e taşır).
    _defaults_done = pyqtSignal(object)

    def __init__(self, tcp_client, parent=None):
        super().__init__(parent)
        self._tcp = tcp_client
        self._sliders: dict[str, TuningSlider] = {}
        self._staged: dict[str, float] = {}     # gönderilmemiş edit'ler
        self._committed: dict[str, float] = {}  # son sunucu/commit değerleri (revert referansı)
        self._built = False
        self._placeholder: QLabel | None = None
        self._defaults_btn: QPushButton | None = None
        self._defaults_busy = False
        self._await_plane_update = False  # UÇAK PARAM YÜKLE sonrası poll'da değer değişimi bekleniyor
        self._defaults_watchdog = QTimer(self)
        self._defaults_watchdog.setSingleShot(True)
        self._defaults_watchdog.timeout.connect(self._on_defaults_watchdog)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self._build_ui()
        self._connect_signals()

    def _build_ui(self) -> None:
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ── LEFT: Scrollable sliders (identical to HSS) ───────────────
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setStyleSheet(
            f"QScrollArea {{ background: {BG2}; border: none; }}"
        )
        self._container = QWidget()
        self._container.setStyleSheet(f"background: {BG2};")
        self._lay = QVBoxLayout(self._container)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(2)

        self._placeholder = QLabel("Bağlanınca QR parametreleri yüklenir…")
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setStyleSheet(
            f"color: {TXT_MUTED}; font-size: 10px; padding: 30px;"
            f"background: transparent; border: none;"
        )
        self._lay.addWidget(self._placeholder)
        self._lay.addStretch()
        self._scroll.setWidget(self._container)

        # QR LOG burada oluşur; yerleşimi control_window'da sol panelin altına yapılır
        # (log_widget ile dışarı verilir) → bu widget'ın kendi layout'una eklenmez.
        self._log = HssLogWidget(title="QR LOG")

        outer.addWidget(self._scroll)

    def _connect_signals(self) -> None:
        self._tcp.all_received.connect(self._on_all_data)
        self._defaults_done.connect(self._on_defaults_result)

    def _on_all_data(self, data: dict) -> None:
        if not data or data.get("status") != "ok":
            return

        # Populate once from metadata
        tunable = data.get("qr_tunable") or {}
        if not self._built and tunable:
            self._populate(tunable)

        # Update values — ama staged (bekleyen) veya kullanıcının yazdığı
        # (entry focus'ta) slider'ları EZME. Diğerleri için committed referansını
        # da güncelle (GERİ GEL bunu kullanır).
        values = data.get("qr_params") or {}
        _changed = False   # UÇAK PARAM YÜKLE sonrası gerçek değer değişimi tespiti
        for name, slider in self._sliders.items():
            if name not in values:
                continue
            try:
                val = float(values[name])
            except (TypeError, ValueError):
                continue
            if name in self._staged or slider.is_editing():
                continue
            if abs(val - self._committed.get(name, val)) > 1e-9:
                _changed = True
            slider.set_value(val)
            self._committed[name] = val

        # UÇAK PARAM YÜKLE isteği sonrası ilk gerçek değer değişimi → "güncellendi" onayı.
        if self._await_plane_update and _changed:
            self._await_plane_update = False
            self._defaults_watchdog.stop()
            self._log.append("✓ Uçak parametreleri güncellendi", "success")

    def _populate(self, tunable: dict) -> None:
        if self._built or not tunable:
            return
        if self._placeholder:
            self._placeholder.deleteLater()
            self._placeholder = None

        assigned: set = set()

        for kind, title, color in KIND_META:
            kind_names = [n for n, m in tunable.items() if m.get("kind") == kind]
            if not kind_names:
                continue
            self._add_kind_header(title, color, kind)
            by_group: dict[str, list] = {}
            for n in kind_names:
                by_group.setdefault(tunable[n].get("group", "diger"), []).append(n)
            ordered = [g for g in GROUP_ORDER if g in by_group] + \
                      [g for g in by_group if g not in GROUP_ORDER]
            for g in ordered:
                self._add_header(GROUP_TITLES.get(g, g.upper()), color)
                for n in by_group[g]:
                    self._add_slider(n, tunable[n], color)
            assigned.update(kind_names)

        leftover = [(n, m) for n, m in tunable.items() if n not in assigned]
        if leftover:
            self._add_header("DIGER", TXT_MUTED)
            for n, m in leftover:
                self._add_slider(n, m, TXT_MUTED)

        self._built = True

    def _add_header(self, title: str, color: str) -> None:
        self._insert(HssSectionHeader(title, color))

    def _add_kind_header(self, title: str, color: str, kind: str) -> None:
        """Ana sınıf (waypoint/plane) başlığı. plane'de sağa 'UÇAK PARAM. YÜKLE' butonu eklenir
        (plane paramlarını UÇAKTAN okuyup slider'lara seed eder; waypoint'lere dokunmaz)."""
        header = HssSectionHeader(title, color)
        if kind != "plane":
            self._insert(header)
            return
        row = QWidget()
        row.setStyleSheet(f"background: {BG2};")
        hl = QHBoxLayout(row)
        hl.setContentsMargins(0, 0, 12, 0)
        hl.setSpacing(0)
        hl.addWidget(header, 1)
        btn = QPushButton("⟳ UÇAK PARAM. YÜKLE")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setStyleSheet(
            f"QPushButton {{ background: {BG2}; color: {WARNING}; border: 1px solid {WARNING};"
            f" padding: 3px 10px; font-size: 10px; font-weight: 700; }}"
            f"QPushButton:hover {{ background: {WARNING}; color: #000; }}"
        )
        btn.clicked.connect(self._on_plane_defaults)
        self._defaults_btn = btn
        hl.addWidget(btn)
        self._insert(row)

    def _on_plane_defaults(self) -> None:
        if not self._tcp.is_connected:
            self._log.append("✗ Bağlı değil — uçak parametreleri istenemedi", "error")
            return
        if self._defaults_busy:
            return
        self._defaults_busy = True
        if self._defaults_btn is not None:
            self._defaults_btn.setEnabled(False)
        self._log.append("⏳ Uçak parametreleri okunuyor…", "info")

        def _worker():
            try:
                result = self._tcp.qr_plane_defaults()
            except Exception as e:
                result = {"status": "error", "message": str(e)}
            self._defaults_done.emit(result)

        threading.Thread(target=_worker, daemon=True, name="QrPlaneDefaults").start()

    def _on_defaults_result(self, result) -> None:
        self._defaults_busy = False
        if self._defaults_btn is not None:
            self._defaults_btn.setEnabled(True)
        if result and result.get("status") == "ok":
            self._await_plane_update = True
            self._log.append("⏳ Uçak parametreleri okunuyor, bekleniyor…", "info")
            # Watchdog: 20 saniye sonra hâlâ güncelleme gelmediyse timeout
            self._defaults_watchdog.start(20000)
        else:
            msg = result.get("message", "Hata") if result else "Bağlı değil"
            self._log.append(f"✗ Uçak param yükle: {msg}", "error")

    def _on_defaults_watchdog(self) -> None:
        """Watchdog: _await_plane_update 20 saniyede temizlenmediyse timeout."""
        if self._await_plane_update:
            self._await_plane_update = False
            self._log.append("⚠ Uçak parametre güncellemesi zaman aşımı — sunucu cevap vermedi", "warning")

    def _add_slider(self, name: str, meta: dict, color: str) -> None:
        step = float(meta.get("step", 1) or 1)
        ap = meta.get("ap_param")
        display = f"{name}  ->{ap}" if ap else name
        unit = self._qr_unit(name)
        decimals = self._decimals_for_step(step)

        slider = TuningSlider(
            name, float(meta["min"]), float(meta["max"]),
            step, decimals, color, display_name=display, unit=unit,
        )
        initial = float(meta.get("value", meta["min"]))
        slider.set_value(initial)
        slider.value_changed.connect(self._on_slider_changed)
        self._sliders[name] = slider
        self._committed[name] = initial
        self._insert(slider)

    def _insert(self, widget: QWidget) -> None:
        # Insert before the trailing stretch.
        self._lay.insertWidget(self._lay.count() - 1, widget)

    def _on_slider_changed(self, name: str, value: float) -> None:
        # ANINDA GÖNDERME — değişikliği bekleterek (stage) KAYDET'e bırak.
        self._staged[name] = value
        self._log.append(f"↗ stage [QR] {name} = {value}", "info")
        self.staged_changed.emit(True)

    # ── Staged commit / revert (panelin KAYDET / GERİ GEL butonları çağırır) ──

    def has_staged(self) -> bool:
        return bool(self._staged)

    def staged_overrides(self) -> dict:
        """Bekleyen (gönderilmemiş) slider değişiklikleri — önizleme hesabı için."""
        return dict(self._staged)

    def current_tuning(self) -> dict:
        """Tüm slider'ların güncel değeri + staged override'lar — qr_geometry tuning'i için.
        (KAYDET önizlemesi YKI hesabını yerel çalıştırır; tuning bu değerlerden gelir.)"""
        vals = {name: slider.value() for name, slider in self._sliders.items()}
        vals.update(self._staged)
        return vals

    def commit_staged(self) -> bool:
        """Bekleyen tüm değişiklikleri TCP üzerinden gönderir. Başarı→True."""
        if not self._staged:
            return True
        if not self._tcp.is_connected:
            self._log.append("✗ Bağlı değil — KAYDET gönderilemedi", "error")
            return False
        ok_all = True
        for name, value in list(self._staged.items()):
            result = self._tcp.set_param(name, value, "qr")
            if result and result.get("status") == "ok":
                self._committed[name] = value
                self._log.append(f"✓ [QR] {name} = {value}", "success")
            else:
                ok_all = False
                msg = result.get("message", "Hata") if result else "Bağlı değil"
                self._log.append(f"✗ {name}: {msg}", "error")
        self._staged.clear()
        self.staged_changed.emit(False)
        return ok_all

    def revert_staged(self) -> None:
        """Bekleyen değişiklikleri iptal eder; slider'ları son commit'li değere döndürür."""
        if not self._staged:
            return
        for name in list(self._staged.keys()):
            slider = self._sliders.get(name)
            if slider is not None:
                slider.set_value(self._committed.get(name, slider.value()))
        self._staged.clear()
        self._log.append("↶ Değişiklikler geri alındı", "info")
        self.staged_changed.emit(False)

    @property
    def log_widget(self) -> HssLogWidget:
        return self._log

    @staticmethod
    def _qr_unit(name: str) -> str:
        if name.endswith("_deg"):
            return "°"
        if name.endswith("_m"):
            return "m"
        if name.endswith("_s"):
            return "s"
        return ""

    @staticmethod
    def _decimals_for_step(step: float) -> int:
        if step >= 1:
            return 0
        if step >= 0.1:
            return 1
        return 2
