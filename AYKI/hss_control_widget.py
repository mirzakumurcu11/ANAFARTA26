"""
PyQt6 HSS control widget — parameter sliders + thin log.
Embedded in control_window's HSS page.

Slider altyapısı slider.py'deki yeniden kullanılabilir TuningSlider'dır
(native QSlider + QDoubleSpinBox). Bu modül yalnızca bölüm başlığı, log ve
HSS panel kompozisyonunu sağlar.
"""
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from slider import TuningSlider
from app_fonts import FONT_STACK

# ── App-theme-matching colors ──
BG = "#111318"
BG2 = "#09090B"
INPUT_BG = "#0d0f14"

ACCENT = "#2d679a"
ACCENT_BRIGHT = "#4a9fd4"
SUCCESS = "#4ade80"
WARNING = "#fbbf24"
DANGER = "#f87171"
PURPLE = "#a855f7"

TXT = "#FAFAFA"
TXT_SECONDARY = "#A1A1AA"
TXT_MUTED = "#71717A"

BORDER = "#3F3F46"


class HssSectionHeader(QWidget):
    """Prominent section header with colored accent bar — app themed."""

    def __init__(self, title: str, color: str, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 14, 12, 6)
        layout.setSpacing(8)

        bar = QFrame()
        bar.setFixedSize(4, 20)
        bar.setStyleSheet(f"background: {color}; border: none;")
        layout.addWidget(bar)

        lbl = QLabel(title)
        lbl.setStyleSheet(
            f"color: {TXT}; font-size: 13px; font-weight: 800;"
            f"background: transparent; border: none;"
        )
        layout.addWidget(lbl)
        layout.addStretch()


class HssLogWidget(QWidget):
    """Thin HSS system log on the right side — app themed."""

    def __init__(self, title: str = "HSS LOG", parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        header = QWidget()
        header_lay = QHBoxLayout(header)
        header_lay.setContentsMargins(8, 8, 8, 4)
        header_lay.setSpacing(6)

        hdr = QLabel(title)
        hdr.setStyleSheet(
            f"color: {TXT}; font-size: 13px; font-weight: 800;"
            f"background: transparent; border: none;"
        )
        header_lay.addWidget(hdr)
        header_lay.addStretch()

        clear_btn = QPushButton("CLEAR")
        clear_btn.setFixedSize(60, 20)
        clear_btn.setStyleSheet(
            f"QPushButton {{"
            f" color: {DANGER}; background: transparent;"
            f" border: 1px solid {BORDER}; font-size: 8px; font-weight: 700;"
            f" padding: 1px 6px;"
            f"}}"
            f"QPushButton:hover {{ background: #1a0000; }}"
        )
        clear_btn.clicked.connect(lambda: self._log.clear())
        header_lay.addWidget(clear_btn)

        layout.addWidget(header)

        self._log = QTextEdit()
        self._log.setReadOnly(True)
        self._log.setStyleSheet(
            f"QTextEdit {{"
            f" color: {TXT}; background: {BG2};"
            f" border: 2px solid {BORDER};"
            f" font-family: {FONT_STACK}; font-size: 12px;"
            f" padding: 6px;"
            f"}}"
        )
        self._log.setMinimumWidth(240)
        layout.addWidget(self._log)

    def append(self, text: str, tag: str = "info") -> None:
        from datetime import datetime
        ts = datetime.now().strftime("%H:%M:%S")
        color_map = {
            "success": SUCCESS,
            "error": DANGER,
            "warning": WARNING,
            "info": ACCENT_BRIGHT,
        }
        col = color_map.get(tag, TXT)
        self._log.append(f'<span style="color:{TXT_MUTED}">[{ts}]</span> '
                         f'<span style="color:{col}">{text}</span>')


class HssControlWidget(QWidget):
    """Complete HSS section: sliders (left) + thin log (right)."""

    def __init__(self, tcp_client, parent=None):
        super().__init__(parent)
        self._tcp = tcp_client
        self._sliders: dict[str, TuningSlider] = {}
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self._build_ui()
        self._connect_signals()

    def _build_ui(self) -> None:
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ── LEFT: Scrollable sliders ──────────────────────────────────
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setStyleSheet(
            f"QScrollArea {{ background: {BG2}; border: none; }}"
        )
        left_container = QWidget()
        left_container.setStyleSheet(f"background: {BG2};")
        left_lay = QVBoxLayout(left_container)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(2)

        # ── FORCES section ────────────────────────────────────────────
        left_lay.addWidget(HssSectionHeader("FORCE PARAMETERS", ACCENT_BRIGHT))
        for cfg in [
            ("HSS_REPULSION", 1, 50, 0.5, "", 1, ACCENT_BRIGHT),
            ("FENCE_REPULSION", 1, 80, 0.5, "", 1, ACCENT_BRIGHT),
            ("GOAL_ATTRACTION", 1, 50, 0.5, "", 1, ACCENT_BRIGHT),
            ("REPULSION_THRESHOLD", 0.1, 5, 0.1, "", 2, ACCENT_BRIGHT),
        ]:
            self._add_slider(left_lay, *cfg)

        # ── DETECTION section ─────────────────────────────────────────
        left_lay.addWidget(HssSectionHeader("DETECTION RANGES", PURPLE))
        for cfg in [
            ("MIN_DETECTION_RANGE", 20, 200, 5, "m", 0, PURPLE),
            ("MAX_DETECTION_RANGE", 100, 500, 10, "m", 0, PURPLE),
            ("HSS_SAFETY_MARGIN", 0, 100, 5, "m", 0, PURPLE),
            ("HSS_RADIUS_MULTIPLIER", 1.0, 3.0, 0.1, "x", 1, PURPLE),
        ]:
            self._add_slider(left_lay, *cfg)

        # ── ESCAPE section ────────────────────────────────────────────
        left_lay.addWidget(HssSectionHeader("ESCAPE MANEUVER", WARNING))
        for cfg in [
            ("GUIDED_ESCAPE_DISTANCE", 50, 300, 5, "m", 0, WARNING),
            ("GUIDED_MIN_DURATION", 0.5, 5, 0.1, "s", 1, WARNING),
            ("HSS_DISABLE_ALTITUDE", 20, 100, 5, "m", 0, WARNING),
            ("FENCE_CRITICAL_DISTANCE", 10, 100, 5, "m", 0, WARNING),
        ]:
            self._add_slider(left_lay, *cfg)

        left_lay.addStretch()
        left_scroll.setWidget(left_container)

        # ── RIGHT: Thin HSS log ──────────────────────────────────────
        self._log = HssLogWidget()
        self._log.setMaximumWidth(320)

        outer.addWidget(left_scroll, 3)
        outer.addWidget(self._log, 1)

    def _add_slider(self, layout, name, mn, mx, step, unit, decimals, color) -> None:
        s = TuningSlider(name, mn, mx, step, decimals, color, unit=unit)
        layout.addWidget(s)
        self._sliders[name] = s

    def _connect_signals(self) -> None:
        self._tcp.all_received.connect(self._on_all_data)
        for slider in self._sliders.values():
            slider.value_changed.connect(self._on_slider_changed)

    def _on_slider_changed(self, name: str, value: float) -> None:
        if not self._tcp.is_connected:
            return
        result = self._tcp.set_param(name, value, "hss")
        if result and result.get("status") == "ok":
            self._log.append(f"✓ [HSS] {name} = {value}", "success")
        else:
            msg = result.get("message", "Hata") if result else "Bağlı değil"
            self._log.append(f"✗ {name}: {msg}", "error")

    def _on_all_data(self, data: dict) -> None:
        if not data or data.get("status") != "ok":
            return
        params = data.get("params", {})
        for name, slider in self._sliders.items():
            if name in params:
                try:
                    slider.set_value(float(params[name]))
                except (TypeError, ValueError):
                    pass

    @property
    def log_widget(self) -> HssLogWidget:
        return self._log
