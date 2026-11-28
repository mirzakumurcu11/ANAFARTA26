from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from data_types import QrParams


class QrParamWindow(QWidget):
    def __init__(self, state, event_bus, parent=None):
        super().__init__(parent, Qt.WindowType.Popup)
        self.state = state
        self.event_bus = event_bus
        self.resize(320, 420)

        form = QFormLayout(self)

        self.max_alt = self._num(0, 2000, 100)
        self.min_alt = self._num(0, 2000, 30)
        self.speed = self._num(0, 300, 20)
        self.wind_dir = self._num(0, 360, 270)
        self.wind_speed = self._num(0, 100, 5)
        self.dive_angle = self._num(0, 90, 45)

        self.auto_wind = QCheckBox("Auto Wind")
        self.auto_wind_status = QLabel("manual")

        # ── QR koordinat kaynağı (QR_COORDS) ──────────────────────────
        # QR_SOURCE: 0=Bekleme, 1=Arayüz (lat/lon buradan), 2=Sunucu
        self.qr_source = QComboBox()
        self.qr_source.addItems(["0 - Bekleme", "1 - Arayüz", "2 - Sunucu"])
        self.qr_lat_in = self._coord()
        self.qr_lon_in = self._coord()

        self.save_btn = QPushButton("Save")

        form.addRow("QR Source", self.qr_source)
        form.addRow("QR Lat", self.qr_lat_in)
        form.addRow("QR Lon", self.qr_lon_in)
        form.addRow("Max Alt", self.max_alt)
        form.addRow("Min Alt", self.min_alt)
        form.addRow("Speed", self.speed)
        form.addRow("Wind Dir", self.wind_dir)
        form.addRow("Wind Speed", self.wind_speed)
        form.addRow("Dive Angle", self.dive_angle)
        form.addRow(self.auto_wind, self.auto_wind_status)
        form.addRow(self.save_btn)

        self._blinks_left = 0
        self._loading = True
        self._apply_saved_to_ui()
        self._loading = False

        self._blink_timer = QTimer(self)
        self._blink_timer.setInterval(90)
        self._blink_timer.timeout.connect(self._blink_save_button)

        self.auto_wind.stateChanged.connect(lambda: self.auto_wind_status.setText("auto" if self.auto_wind.isChecked() else "manual"))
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
        self.qr_source.currentIndexChanged.connect(self._on_qr_source_changed)
        self.qr_source.currentIndexChanged.connect(self._on_editor_changed)
        self.qr_lat_in.valueChanged.connect(self._on_editor_changed)
        self.qr_lon_in.valueChanged.connect(self._on_editor_changed)
        self.save_btn.clicked.connect(self._save)

    def _num(self, lo, hi, val):
        w = QDoubleSpinBox()
        w.setRange(lo, hi)
        w.setValue(val)
        return w

    def _coord(self):
        w = QDoubleSpinBox()
        w.setDecimals(7)
        w.setRange(-180.0, 180.0)
        w.setValue(0.0)
        return w

    def _on_qr_source_changed(self, *args) -> None:
        # Lat/Lon yalnızca Arayüz modunda (1) elle girilir
        manual = self.qr_source.currentIndex() == 1
        self.qr_lat_in.setEnabled(manual)
        self.qr_lon_in.setEnabled(manual)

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
        # QR koordinat kaynağı + (Arayüz modunda) elle girilen koordinatlar
        self.state.qr_source = int(self.qr_source.currentIndex())
        if self.state.qr_source == 1:
            self.state.qr_lat = float(self.qr_lat_in.value())
            self.state.qr_lon = float(self.qr_lon_in.value())
        self.state.save()
        self.event_bus.qr_saved.emit(params.to_dict())
        self.save_btn.setStyleSheet("")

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
        self.qr_source.setCurrentIndex(int(getattr(self.state, "qr_source", 0)))
        self.qr_lat_in.setValue(float(getattr(self.state, "qr_lat", 0.0) or 0.0))
        self.qr_lon_in.setValue(float(getattr(self.state, "qr_lon", 0.0) or 0.0))
        self._on_qr_source_changed()

    def _on_editor_changed(self, *args) -> None:
        if self._loading:
            return
        self._blinks_left = 4
        if not self._blink_timer.isActive():
            self._blink_timer.start()

    def _blink_save_button(self) -> None:
        if self._blinks_left <= 0:
            self._blink_timer.stop()
            self.save_btn.setStyleSheet("border: 2px solid #2d679a;")
            return

        if self._blinks_left % 2 == 0:
            self.save_btn.setStyleSheet("border: 2px solid #8bbcff;")
        else:
            self.save_btn.setStyleSheet("border: 2px solid #1b2d3f;")
        self._blinks_left -= 1

