"""
Ham MAVLink çıkış hedefleri — Mission Planner'ın "Output" sekmesi gibi.

Uçaktan alınan MAVLink byte akışı, YKI JSON broadcast'inden (unified_broadcaster.py)
tamamen BAĞIMSIZ olarak, burada tanımlı her aktif hedefe byte-perfect UDP ile
iletilir (bkz. vehicle_link.py _rx_loop → state.output_destinations).

Her çıkış PASİF başlar. Kullanıcı "BAŞLAT" butonu ile elle aktif eder.
Aktif olunca backend'de command_enabled de otomatik True olur.
"DURDUR" ile kapatılır.
"""

from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from PyQt6.QtCore import pyqtSignal, Qt

_INPUT_STYLE = (
    "color: #fff; background: #09090b; border: 1px solid #3f3f46;"
    " font-size: 9pt; padding: 2px 6px;"
)

_BTN_START = (
    "QPushButton{font-weight:700;font-size:8pt;color:#7bd389;background:#0d1a0d;"
    "border:1px solid #7bd389;border-radius:3px;padding:0 6px;}"
    "QPushButton:hover{background:#142214;}"
    "QPushButton:disabled{color:#444;background:#111;border-color:#333;}"
)

_BTN_STOP = (
    "QPushButton{font-weight:700;font-size:8pt;color:#ef476f;background:#1a0d0d;"
    "border:1px solid #ef476f;border-radius:3px;padding:0 6px;}"
    "QPushButton:hover{background:#3d0c0c;}"
    "QPushButton:disabled{color:#444;background:#111;border-color:#333;}"
)


class OutputSection(QWidget):
    """Ham MAVLink çıkış hedefleri listesi (IP | Port | Etiket | BAŞLAT | DURDUR | Sil).

    `destinations_changed` sinyali her ekle/sil/değişiklikte güncel listeyi
    (dict listesi: label/ip/port/enabled/command_enabled) yayınlar."""

    destinations_changed = pyqtSignal(list)

    def __init__(self, destinations=None, parent=None):
        super().__init__(parent)
        self._rows = []  # (label_edit, ip_edit, port_edit, start_btn, stop_btn, status_lbl, row_widget)
        self._loading = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMaximumHeight(160)
        scroll.setStyleSheet(
            "QScrollArea{background:#09090b;border:1px solid #3f3f46;}"
            "QScrollBar:vertical{width:8px;background:#09090b;}"
            "QScrollBar::handle:vertical{background:#3f3f46;min-height:20px;}"
            "QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0;}"
        )
        self._scroll_content = QWidget()
        self._scroll_content.setStyleSheet("background: transparent;")
        self._scroll_layout = QVBoxLayout(self._scroll_content)
        self._scroll_layout.setContentsMargins(4, 4, 4, 4)
        self._scroll_layout.setSpacing(3)
        self._scroll_layout.addStretch()
        scroll.setWidget(self._scroll_content)
        layout.addWidget(scroll)

        add_row = QHBoxLayout()
        add_row.addStretch()
        self.add_btn = QPushButton("+ Add Out")
        self.add_btn.setFixedSize(112, 26)
        self.add_btn.setStyleSheet(
            "QPushButton{font-weight:800;font-size:8.5pt;color:#7bd389;background:#0d1a0d;"
            "border:1px solid #7bd389;border-radius:3px;padding:0 6px;}"
            "QPushButton:hover{background:#142214;}"
        )
        self.add_btn.clicked.connect(lambda: self._add_row(enabled=False))
        add_row.addWidget(self.add_btn)
        add_row.addStretch()
        layout.addLayout(add_row)

        self._loading = True
        for d in (destinations or []):
            self._add_row(d.get("label", ""), d.get("ip", ""), d.get("port", 0), enabled=False)
        self._loading = False
        self._emit_changed()  # state'i pasif olarak güncelle

    # ── Row management ───────────────────────────────────────────────
    def _add_row(self, label="", ip="", port=0, enabled=False) -> None:
        row_widget = QWidget()
        row_widget.setStyleSheet("background: transparent;")
        row_layout = QHBoxLayout(row_widget)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(3)

        label_edit = QLineEdit(str(label))
        label_edit.setPlaceholderText("Etiket")
        label_edit.setFixedWidth(90)
        label_edit.setStyleSheet(_INPUT_STYLE)

        ip_edit = QLineEdit(str(ip))
        ip_edit.setPlaceholderText("IP")
        ip_edit.setStyleSheet(_INPUT_STYLE)

        port_edit = QLineEdit(str(int(port)) if port else "")
        port_edit.setPlaceholderText("Port")
        port_edit.setFixedWidth(60)
        port_edit.setStyleSheet(_INPUT_STYLE)

        # Durum etiketi (aktif/pasif)
        status_lbl = QLabel("PASİF" if not enabled else "AKTİF")
        status_lbl.setFixedWidth(42)
        status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if enabled:
            status_lbl.setStyleSheet(
                "color:#7bd389;font-size:8pt;font-weight:700;background:transparent;"
            )
        else:
            status_lbl.setStyleSheet(
                "color:#52525b;font-size:8pt;background:transparent;"
            )

        start_btn = QPushButton("BAŞLAT")
        start_btn.setFixedSize(52, 22)
        start_btn.setStyleSheet(_BTN_START)
        start_btn.setEnabled(not enabled)

        stop_btn = QPushButton("DURDUR")
        stop_btn.setFixedSize(52, 22)
        stop_btn.setStyleSheet(_BTN_STOP)
        stop_btn.setEnabled(enabled)

        def on_start():
            start_btn.setEnabled(False)
            stop_btn.setEnabled(True)
            status_lbl.setText("AKTİF")
            status_lbl.setStyleSheet(
                "color:#7bd389;font-size:8pt;font-weight:700;background:transparent;"
            )
            self._emit_changed()

        def on_stop():
            start_btn.setEnabled(True)
            stop_btn.setEnabled(False)
            status_lbl.setText("PASİF")
            status_lbl.setStyleSheet(
                "color:#52525b;font-size:8pt;background:transparent;"
            )
            self._emit_changed()

        start_btn.clicked.connect(on_start)
        stop_btn.clicked.connect(on_stop)

        rm_btn = QPushButton("×")
        rm_btn.setFixedSize(22, 22)
        rm_btn.setStyleSheet(
            "QPushButton { font-weight: 900; font-size: 11pt;"
            " color: #ef476f; background: #1a0d0d;"
            " border: 1px solid #ef476f; }"
            "QPushButton:hover { background: #3d0c0c; color: #fff; }"
        )
        rm_btn.clicked.connect(lambda _, rw=row_widget: self._remove_row(rw))

        row_layout.addWidget(label_edit)
        row_layout.addWidget(ip_edit, 1)
        row_layout.addWidget(port_edit)
        row_layout.addWidget(status_lbl)
        row_layout.addWidget(start_btn)
        row_layout.addWidget(stop_btn)
        row_layout.addWidget(rm_btn)

        for w in (label_edit, ip_edit, port_edit):
            w.editingFinished.connect(self._emit_changed)

        self._scroll_layout.insertWidget(self._scroll_layout.count() - 1, row_widget)
        self._rows.append((label_edit, ip_edit, port_edit, start_btn, stop_btn, status_lbl, row_widget))
        self._emit_changed()

    def _remove_row(self, row_widget: QWidget) -> None:
        for i, (_, _, _, _, _, _, rw) in enumerate(self._rows):
            if rw is row_widget:
                self._scroll_layout.removeWidget(rw)
                rw.deleteLater()
                del self._rows[i]
                break
        self._emit_changed()

    # ── Data access ──────────────────────────────────────────────────
    def get_destinations(self) -> list:
        out = []
        for label_edit, ip_edit, port_edit, start_btn, stop_btn, status_lbl, _ in self._rows:
            ip = ip_edit.text().strip()
            try:
                port = int(port_edit.text().strip())
            except ValueError:
                continue
            if not ip or not (1 <= port <= 65535):
                continue
            is_active = stop_btn.isEnabled()  # DURDUR enabled = aktif
            out.append({
                "label": label_edit.text().strip(),
                "ip": ip,
                "port": port,
                "enabled": is_active,
                "command_enabled": is_active,  # aktif = komut da aktif
            })
        return out

    def _emit_changed(self) -> None:
        if self._loading:
            return
        self.destinations_changed.emit(self.get_destinations())
