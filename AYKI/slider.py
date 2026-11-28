"""
Yeniden kullanılabilir tuning slider widget'ı.

Native QSlider + QDoubleSpinBox tabanlı, HssSlider (custom-paint) altyapısına
bağımlı DEĞİL. Slider gereken her yerden şöyle import edilir:

    from slider import TuningSlider, DANGER, SUCCESS, WARNING, ACCENT_BRIGHT

    s = TuningSlider("HIZ", 0.0, 30.0, step=0.5, color=DANGER,
                     display_name="HIZ (m/s)")
    s.set_value(12.5)
    s.value_changed.connect(lambda name, val: print(name, val))
    val = s.value()

Davranış:
  • Slider tam sayı domain'de çalışır (position = value / step) → ondalık
    adımlar kayıpsız ve sürüklerken pürüzsüz.
  • Sürükleme sırasında sadece spinbox canlı güncellenir; value_changed
    slider BIRAKILINCA emit edilir (gereksiz spam yok).
  • Klavye / tıklama / tekerlek / spinbox girişi ANINDA emit eder.
  • Değerler adıma "snap" ve [min, max] aralığına clamp edilir.
"""
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QSlider,
    QVBoxLayout,
    QWidget,
)

# ── App-theme renk paleti ─────────────────────────────────────────────────
BG            = "#111318"
BG2           = "#09090b"
INPUT_BG      = "#0d0f14"
BORDER        = "#3f3f46"
TXT           = "#fafafa"
TXT_SECONDARY = "#a1a1aa"
TXT_MUTED     = "#71717a"
ACCENT        = "#2d679a"
ACCENT_BRIGHT = "#4a9fd4"
SUCCESS       = "#4ade80"
WARNING       = "#fbbf24"
DANGER        = "#f87171"
PURPLE        = "#a855f7"


def slider_qss(color: str) -> str:
    """Bir QSlider için app-temalı stylesheet (verilen vurgu rengiyle)."""
    return (
        "QSlider { min-height: 20px; }"
        f"QSlider::groove:horizontal {{"
        f" height: 6px; background: {INPUT_BG};"
        f" border: 1px solid {BORDER}; border-radius: 3px;"
        f"}}"
        f"QSlider::sub-page:horizontal {{"
        f" background: {color}; border: 1px solid {color}; border-radius: 3px;"
        f"}}"
        f"QSlider::add-page:horizontal {{"
        f" background: {INPUT_BG}; border: 1px solid {BORDER}; border-radius: 3px;"
        f"}}"
        f"QSlider::handle:horizontal {{"
        f" background: {color}; width: 16px; margin: -6px 0;"
        f" border: 2px solid {INPUT_BG}; border-radius: 4px;"
        f"}}"
        f"QSlider::handle:horizontal:hover {{ background: #ffffff; }}"
    )


def spin_qss(color: str) -> str:
    """Bir QDoubleSpinBox için app-temalı stylesheet (verilen vurgu rengiyle)."""
    return (
        f"QDoubleSpinBox {{"
        f" color: {color}; background: {INPUT_BG};"
        f" border: 2px solid {BORDER};"
        f" font-family: 'Space Grotesk','Bahnschrift','Segoe UI';"
        f" font-size: 12px; font-weight: 700;"
        f" padding: 3px 6px;"
        f"}}"
        f"QDoubleSpinBox:focus {{ border-color: {color}; }}"
        f"QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{"
        f" width: 16px; background: #18181b; border: none;"
        f"}}"
        f"QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {{"
        f" background: #27272a;"
        f"}}"
        f"QDoubleSpinBox::up-arrow {{"
        f" width: 0; height: 0; border-left: 4px solid transparent;"
        f" border-right: 4px solid transparent; border-bottom: 5px solid {color};"
        f"}}"
        f"QDoubleSpinBox::down-arrow {{"
        f" width: 0; height: 0; border-left: 4px solid transparent;"
        f" border-right: 4px solid transparent; border-top: 5px solid {color};"
        f"}}"
    )


def _auto_decimals(step: float) -> int:
    """Adım büyüklüğünden ondalık basamak sayısını türet (0.05 → 2, 1 → 0)."""
    s = f"{step:.10f}".rstrip("0").rstrip(".")
    return len(s.split(".")[1]) if "." in s else 0


class _NoWheelSlider(QSlider):
    """Fare tekerleğini YOK SAYAR → yanlışlıkla scroll değeri BOZMAZ; wheel event
    üst QScrollArea'ya geçer (panel kayar, değer sabit kalır). Kritik uçuş
    paramları scroll ile kazara değişmesin diye (klavye/sürükleme/spinbox aktif)."""
    def wheelEvent(self, event):
        event.ignore()


class _NoWheelSpinBox(QDoubleSpinBox):
    """Fare tekerleğini YOK SAYAR → yanlışlıkla scroll değeri BOZMAZ (bkz. _NoWheelSlider)."""
    def wheelEvent(self, event):
        event.ignore()


class TuningSlider(QWidget):
    """Tek satır: label + QDoubleSpinBox (üst) + native QSlider (alt).

    Args:
        name:         Parametre kimliği (value_changed sinyalinde gönderilir).
        min_val:      Alt sınır.
        max_val:      Üst sınır.
        step:         Adım büyüklüğü (slider ve spinbox için).
        decimals:     Gösterilecek ondalık basamak; None ise step'ten türetilir.
        color:        Vurgu rengi (hex).
        display_name: Etikette gösterilecek metin; boşsa name kullanılır.
        unit:         Değerin yanına eklenecek birim (örn. "m", "°", "s"); boşsa gizli.
    """

    value_changed = pyqtSignal(str, float)

    def __init__(self, name, min_val, max_val, step=1.0, decimals=None,
                 color=ACCENT_BRIGHT, display_name="", unit="", parent=None):
        super().__init__(parent)
        self.name = name
        self._min = float(min_val)
        self._max = float(max_val)
        self._step = float(step)
        self._decimals = _auto_decimals(self._step) if decimals is None else int(decimals)
        self._syncing = False
        self._last_emitted = None  # aynı değeri iki kez göndermeyi engeller

        # tam sayı slider domain'i: position = round(value / step)
        self._imin = int(round(self._min / self._step))
        self._imax = int(round(self._max / self._step))

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 6, 12, 6)
        root.setSpacing(4)

        # ── üst satır: label + spinbox ──
        top = QHBoxLayout()
        top.setSpacing(8)
        self._label = QLabel((display_name or name).replace("_", " "))
        self._label.setStyleSheet(
            f"color: {TXT}; font-size: 12px; font-weight: 600;"
            f"background: transparent; border: none;"
        )
        top.addWidget(self._label)
        top.addStretch()

        self._spin = _NoWheelSpinBox()
        self._spin.setRange(self._min, self._max)
        self._spin.setSingleStep(self._step)
        self._spin.setDecimals(self._decimals)
        self._spin.setValue(self._min)
        self._spin.setFixedWidth(96)
        self._spin.setKeyboardTracking(False)  # sadece Enter/focus-out'ta emit
        self._spin.setStyleSheet(spin_qss(color))
        top.addWidget(self._spin)

        if unit:
            unit_lbl = QLabel(unit)
            unit_lbl.setStyleSheet(
                f"color: {TXT_MUTED}; font-size: 10px; font-weight: 600;"
                f"background: transparent; border: none;"
            )
            top.addWidget(unit_lbl)

        root.addLayout(top)

        # ── slider ──
        self._slider = _NoWheelSlider(Qt.Orientation.Horizontal)
        self._slider.setRange(self._imin, self._imax)
        self._slider.setValue(self._imin)
        self._slider.setSingleStep(1)
        self._slider.setPageStep(max(1, (self._imax - self._imin) // 20))
        self._slider.setStyleSheet(slider_qss(color))
        root.addWidget(self._slider)

        self._slider.valueChanged.connect(self._on_slider)
        self._slider.sliderReleased.connect(self._on_slider_released)
        self._spin.valueChanged.connect(self._on_spin)

    # ── value helpers ─────────────────────────────────────────────────────

    def _quantize(self, v: float) -> float:
        v = max(self._min, min(self._max, v))
        v = round(v / self._step) * self._step
        return round(v, self._decimals)

    def _to_pos(self, v: float) -> int:
        return max(self._imin, min(self._imax, int(round(v / self._step))))

    def value(self) -> float:
        """Geçerli değer (adıma snap edilmiş)."""
        return round(self._spin.value(), self._decimals)

    def is_editing(self) -> bool:
        """Kullanıcı şu an bu slider'la etkileşimde mi? (sürüklüyor veya spinbox
        odakta). Canlı TCP poll'lerinin kullanıcının değerini ezmesini önlemek
        için çağıranlar bunu kullanabilir."""
        return self._slider.isSliderDown() or self._spin.hasFocus()

    def _emit(self, v: float) -> None:
        """value_changed'i yalnızca değer gerçekten değiştiyse yayınla.
        (Bir mouse etkileşimi hem valueChanged hem sliderReleased tetikleyebilir;
        bu de-dup ikinci gönderimi engeller.)"""
        if self._last_emitted is not None and abs(v - self._last_emitted) < 1e-9:
            return
        self._last_emitted = v
        self.value_changed.emit(self.name, v)

    def set_value(self, value: float, emit: bool = False) -> None:
        """Slider + spinbox'ı senkronla. emit=True ise value_changed yayınlar.

        Kullanıcı slider'ı aktif sürüklerken çağrılırsa yok sayılır (handle
        parmağın altından kaçmasın)."""
        if self._slider.isSliderDown():
            return
        v = self._quantize(float(value))
        self._syncing = True
        try:
            self._spin.setValue(v)
            self._slider.setValue(self._to_pos(v))
        finally:
            self._syncing = False
        self._last_emitted = v  # dışarıdan/TCP set → gönderim referansını güncelle
        if emit:
            self.value_changed.emit(self.name, v)

    # ── slider handlers ───────────────────────────────────────────────────

    def _on_slider(self, ipos: int) -> None:
        if self._syncing:
            return
        v = round(ipos * self._step, self._decimals)
        self._syncing = True
        try:
            self._spin.setValue(v)  # canlı görsel güncelleme
        finally:
            self._syncing = False
        # handle sürükleniyorsa emit'i bırakışa ertele, aksi halde anında emit
        if not self._slider.isSliderDown():
            self._emit(v)

    def _on_slider_released(self) -> None:
        if self._syncing:
            return
        v = round(self._slider.value() * self._step, self._decimals)
        self._emit(v)

    # ── spinbox handler ───────────────────────────────────────────────────

    def _on_spin(self, val: float) -> None:
        if self._syncing:
            return
        v = self._quantize(val)
        self._syncing = True
        try:
            self._slider.setValue(self._to_pos(v))
            if abs(self._spin.value() - v) > 1e-9:
                self._spin.setValue(v)  # step'e snap et
        finally:
            self._syncing = False
        self._emit(v)
