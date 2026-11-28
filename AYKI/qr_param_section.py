from PyQt6.QtCore import QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from data_types import QrParams
from slider import _NoWheelSpinBox

GREEN_BORDER = "QDoubleSpinBox { border: 2px solid #4ade80; }"
NORMAL_BORDER = "QDoubleSpinBox { border: 1px solid #3f3f46; }"


class QrParamSection(QWidget):
    # Sol editörlerden herhangi biri değişti → önizleme geçersizleştirme tetiği.
    edited = pyqtSignal()

    def __init__(self, state, event_bus, parent=None):
        super().__init__(parent)
        self.state = state
        self.event_bus = event_bus

        form = QFormLayout(self)

        self.max_alt = self._num(0, 2000, 100)
        self.min_alt = self._num(0, 2000, 30)
        self.speed = self._num(0, 300, 20)
        self.wind_dir = self._num(0, 360, 270)
        self.wind_speed = self._num(0, 100, 5)
        self.dive_angle = self._num(0, 90, 45)

        self.auto_wind = QCheckBox("Auto Wind")
        self.auto_wind_status = QLabel("manual")

        # KAYDET = önizleme (YKI hesabını yerel çalıştırıp haritada gösterir, GÖNDERMEZ).
        # GÖNDER = gerçek commit (UDP qr_saved + TCP staged slider'lar) — yalnız önizleme sonrası aktif.
        # GERİ GEL = sol QrParams + sağ TCP slider'ları son kayıtlıya döndür.
        # Üçü de control_window'da bağlanır (durum makinesi orada).
        self.preview_btn = QPushButton("KAYDET")
        self.send_btn = QPushButton("GÖNDER")
        self.start_btn = QPushButton("BAŞLAT")
        self.revert_btn = QPushButton("GERİ GEL")
        self.send_btn.setEnabled(False)  # önizleme yapılana kadar kilitli
        self.start_btn.setEnabled(False)  # GÖNDER'den bağımsız; yalnız MOD 2 aktifken açılır
                                          # (control_window._sync_mode_buttons yönetir)
        self.start_btn.setStyleSheet(
            "QPushButton{font-weight:800;color:#fff;background:#0b2a4a;"
            "border:2px solid #2d679a;}QPushButton:hover{background:#14426e;}"
            "QPushButton:disabled{color:#555;background:#111;border:1px solid #333;}")

        btn_row = QWidget()
        btn_lay = QHBoxLayout(btn_row)
        btn_lay.setContentsMargins(0, 0, 0, 0)
        btn_lay.setSpacing(6)
        btn_lay.addWidget(self.preview_btn, 1)
        btn_lay.addWidget(self.send_btn, 1)
        btn_lay.addWidget(self.start_btn, 1)
        btn_lay.addWidget(self.revert_btn, 1)

        form.addRow("Max Alt", self.max_alt)
        form.addRow("Min Alt", self.min_alt)
        form.addRow("Speed", self.speed)
        form.addRow("Wind Dir", self.wind_dir)
        form.addRow("Wind Speed", self.wind_speed)
        form.addRow("Dive Angle", self.dive_angle)
        form.addRow(self.auto_wind, self.auto_wind_status)

        # ── Camera section ───────────────────────────────────────────────
        cam_group = QGroupBox("Camera")
        cam_group.setStyleSheet(
            "QGroupBox{color:#c084fc;font-weight:700;border:1px solid #3f3f46;"
            "padding-top:14px;margin-top:6px;}"
            "QGroupBox::title{subcontrol-origin:margin;left:6px;padding:0 4px;}")
        cam_form = QFormLayout(cam_group)
        cam_form.setSpacing(2)

        self.cam_combo = QComboBox()
        self.cam_combo.addItems(["NONE", "IMX258_USB", "SIM_CAM", "HQ_6MM_WIDE",
                                  "HQ_16MM_TELE", "SIM_480P", "HQ_6MM_480P", "HQ_16MM_480P"])
        self.cam_combo.setStyleSheet(
            "QComboBox{color:#d4d4d8;background:#18181b;border:1px solid #3f3f46;"
            "padding:2px 4px;font-size:9pt;}"
            "QComboBox::drop-down{border:none;}"
            "QComboBox QAbstractItemView{background:#18181b;color:#d4d4d8;}")
        cfg = self.state.qr_camera_config
        sel = cfg.get("SELECTED_CAM", "HQ_6MM_WIDE")
        idx = self.cam_combo.findText(str(sel))
        if idx >= 0:
            self.cam_combo.setCurrentIndex(idx)
        cam_form.addRow("Selected", self.cam_combo)

        self.cam_roi = QCheckBox()
        self.cam_roi.setChecked(bool(cfg.get("DINAMIK_ROI_GOSTER", True)))
        self.cam_roi.setStyleSheet("color:#d4d4d8;background:transparent;")
        cam_form.addRow("Dinamik ROI", self.cam_roi)

        self.cam_margin = _NoWheelSpinBox()
        self.cam_margin.setRange(0, 100)
        self.cam_margin.setDecimals(2)
        self.cam_margin.setValue(float(cfg.get("SEARCH_MARGIN", 1.8)))
        cam_form.addRow("Search Margin", self.cam_margin)

        form.addRow(cam_group)

        form.addRow(btn_row)

        self._blinks_left = 0
        self._loading = True
        self._apply_saved_to_ui()
        self._loading = False

        self._blink_timer = QTimer(self)
        self._blink_timer.setInterval(90)
        self._blink_timer.timeout.connect(self._blink_save_button)

        # ── Autowind dynamic update timer (1 Hz) ─────────────────────────
        self._wind_timer = QTimer(self)
        self._wind_timer.setInterval(1000)
        self._wind_timer.timeout.connect(self._poll_wind)
        self._wind_timer.start()

        self.auto_wind.stateChanged.connect(self._on_auto_wind_toggled)
        for w in [
            self.max_alt,
            self.min_alt,
            self.speed,
            self.wind_dir,
            self.wind_speed,
            self.dive_angle,
        ]:
            w.valueChanged.connect(self._on_editor_changed)
        self.auto_wind.stateChanged.connect(self._on_editor_changed)
        # Camera widgets: değişince state'e kaydet
        self.cam_combo.currentTextChanged.connect(self._save_camera_config)
        self.cam_roi.stateChanged.connect(self._save_camera_config)
        self.cam_margin.valueChanged.connect(self._save_camera_config)
        # KAYDET/GÖNDER/GERİ GEL bağlantıları control_window'da (durum makinesi orada).

        # Apply initial autowind border
        self._on_auto_wind_toggled()

    def _num(self, lo, hi, val):
        w = _NoWheelSpinBox()  # scroll ile kazara değer değişmesin (kritik QR paramları)
        w.setRange(lo, hi)
        w.setValue(val)
        return w

    def _save(self):
        wind_dir = self.state.own_aircraft.wind_dir if self.auto_wind.isChecked() else float(self.wind_dir.value())
        params = QrParams(
            max_alt=float(self.max_alt.value()),
            min_alt=float(self.min_alt.value()),
            speed=float(self.speed.value()),
            wind_dir=float(wind_dir),
            wind_speed=float(self.wind_speed.value()),
            dive_angle=float(self.dive_angle.value()),
            auto_wind=1 if self.auto_wind.isChecked() else 0,
        )
        self.state.save_qr_params(params)
        self.state.save()
        self.event_bus.qr_saved.emit(params.to_dict())
        self.preview_btn.setStyleSheet("")

    def _save_camera_config(self) -> None:
        """Camera bölümü değişince state'e anında kaydet."""
        cam = self.cam_combo.currentText()
        if cam == "NONE":
            cfg = {"SELECTED_CAM": "NONE", "DINAMIK_ROI_GOSTER": False, "SEARCH_MARGIN": 0.0}
        else:
            cfg = {
                "SELECTED_CAM": cam,
                "DINAMIK_ROI_GOSTER": self.cam_roi.isChecked(),
                "SEARCH_MARGIN": float(self.cam_margin.value()),
            }
        self.state.qr_camera_config = cfg
        self.state.save()

    def _revert(self) -> None:
        """Kaydedilmemiş değişiklikleri geri al: sol QrParams editörlerini son
        kayıtlıya döndür ve KAYDET dirty göstergesini temizle. (Sağ TCP slider'ları
        control_window üzerinden QrSliderWidget.revert_staged() ile geri alınır.)"""
        self._blinks_left = 0
        if self._blink_timer.isActive():
            self._blink_timer.stop()
        self._loading = True
        try:
            self._apply_saved_to_ui()
        finally:
            self._loading = False
        self.preview_btn.setStyleSheet("")

    def mark_dirty(self) -> None:
        """Dışarıdan (TCP slider staged olunca) KAYDET'i blink/uyarı durumuna sok."""
        self._on_editor_changed()

    def current_inputs(self) -> dict:
        """Editör değerlerini QRMissionInputs alan adlarıyla döndür (önizleme hesabı için).
        target_lat/lon control_window'da state'ten eklenir. wind_dir = _save ile aynı auto-wind mantığı."""
        wind_dir = self.state.own_aircraft.wind_dir if self.auto_wind.isChecked() else float(self.wind_dir.value())
        return {
            "dive_angle": float(self.dive_angle.value()),
            "max_alt": float(self.max_alt.value()),
            "min_alt": float(self.min_alt.value()),
            "wind_dir": float(wind_dir),
            "wind_speed": float(self.wind_speed.value()),
            "speed": float(self.speed.value()),
        }

    # ── Autowind: dinamik rüzgar takibi (1 Hz) ──────────────────────────
    def _poll_wind(self) -> None:
        if not self.auto_wind.isChecked():
            return
        own = self.state.own_aircraft
        wd = float(getattr(own, "wind_dir", 0) or 0)
        ws = float(getattr(own, "wind_speed", 0) or 0)
        self._loading = True
        try:
            self.wind_dir.setValue(wd)
            self.wind_speed.setValue(ws)
        finally:
            self._loading = False
        self.auto_wind_status.setText(f"auto  {wd:.0f}° / {ws:.1f} m/s")

    def _on_auto_wind_toggled(self) -> None:
        on = self.auto_wind.isChecked()
        border = GREEN_BORDER if on else NORMAL_BORDER
        self.wind_dir.setStyleSheet(border)
        self.wind_speed.setStyleSheet(border)
        self.wind_dir.setReadOnly(on)
        self.wind_speed.setReadOnly(on)
        if on:
            self._poll_wind()
        self.auto_wind_status.setText("auto" if on else "manual")

    def _apply_saved_to_ui(self) -> None:
        p = self.state.qr_params
        self.max_alt.setValue(float(p.max_alt))
        self.min_alt.setValue(float(p.min_alt))
        self.speed.setValue(float(p.speed))
        self.wind_dir.setValue(float(p.wind_dir))
        self.wind_speed.setValue(float(p.wind_speed))
        self.dive_angle.setValue(float(p.dive_angle))
        self.auto_wind.setChecked(bool(int(p.auto_wind)))
        self.auto_wind_status.setText("auto" if self.auto_wind.isChecked() else "manual")

    def _on_editor_changed(self, *args) -> None:
        if self._loading:
            return
        self._blinks_left = 4
        if not self._blink_timer.isActive():
            self._blink_timer.start()
        self.edited.emit()

    def _blink_save_button(self) -> None:
        if self._blinks_left <= 0:
            self._blink_timer.stop()
            self.preview_btn.setStyleSheet("border: 2px solid #2d679a;")
            return

        if self._blinks_left % 2 == 0:
            self.preview_btn.setStyleSheet("border: 2px solid #8bbcff;")
        else:
            self.preview_btn.setStyleSheet("border: 2px solid #1b2d3f;")
        self._blinks_left -= 1
