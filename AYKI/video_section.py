"""Video control strip — start/stop, REC, multicast NIC/IP, embed/popup.

Single-row compact strip: dot | port | iface | mcast IP | START/STOP | POPOUT | REC | path.
No QSpinBox anywhere — plain QLineEdit for port entry.
"""
import ipaddress
import sys

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtNetwork import QNetworkInterface
from paths import APP_DIR, RECORDINGS_DIR
from PyQt6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSizePolicy,
    QWidget,
    QWidgetAction,
)
from ui_scale import scale

# Fixed height for every widget in the strip so they align (reference px —
# scale() is applied at each usage site, matching the rest of the app, so
# the strip's own content shrinks/grows with the panel it's embedded in).
_ROW_H = 26


def _is_multicast(ip: str) -> bool:
    """True if ip is an IPv4 multicast group (224.0.0.0/4).

    Never raises — any bad/empty input is treated as "not multicast" so the
    caller falls back to plain unicast instead of crashing.
    """
    try:
        return bool(ipaddress.ip_address(ip).is_multicast)
    except Exception:
        return False

_BTN_START_STYLE = (
    "QPushButton { font-weight: 800; font-size: 8pt;"
    " color: #7bd389; background: #0a1a0a;"
    " border: 2px solid #7bd389; border-radius: 0px; padding: 0 6px; }"
    "QPushButton:hover { background: #0f2a0f; }"
)
_BTN_STOP_STYLE = (
    "QPushButton { font-weight: 800; font-size: 8pt;"
    " color: #ef476f; background: #1a0000;"
    " border: 2px solid #ef476f; border-radius: 0px; padding: 0 6px; }"
    "QPushButton:hover { background: #2a0000; }"
)
_BTN_BLUE = (
    "QPushButton { font-weight: 800; font-size: 8pt;"
    " color: #ffffff; background: #0b2a4a;"
    " border: 2px solid #2d679a; border-radius: 0px; padding: 0 6px; }"
    "QPushButton:hover { background: #14426e; }"
)
_REC_OFF_STYLE = (
    "QPushButton { font-weight: 800; font-size: 8pt;"
    " color: #7bd389; background: #0a1a0a;"
    " border: 2px solid #7bd389; border-radius: 0px; padding: 0 6px; }"
    "QPushButton:hover { background: #0f2a0f; }"
)
_REC_ON_STYLE = (
    "QPushButton { font-weight: 800; font-size: 8pt;"
    " color: #ff3f3f; background: #1a0000;"
    " border: 2px solid #ff3f3f; border-radius: 0px; padding: 0 6px; }"
    "QPushButton:hover { background: #2a0000; }"
)
_PORT_EDIT_STYLE = (
    "QLineEdit { font-size: 8pt; font-weight: 700;"
    " color: #e0e0e0; background: #111;"
    " border: 2px solid #3f3f46; border-radius: 0px; padding: 0 4px; }"
    "QLineEdit:focus { border-color: #2d679a; }"
)


class VideoSection(QWidget):
    """Control panel + status dot for the shared VideoManager.

    Multiple instances may exist (one in Control, one in MAP+); they all
    drive the same singleton manager.
    """

    popup_requested = pyqtSignal(bool)

    def __init__(self, video_manager, parent=None, show_popup_toggle: bool = True):
        super().__init__(parent)
        self.vm = video_manager

        # ── Single row layout ─────────────────────────────────────────
        row = QHBoxLayout(self)
        row.setContentsMargins(scale(2), scale(2), scale(2), scale(2))
        row.setSpacing(scale(3))

        # Listen port A — primary
        self.port_a_edit = QLineEdit("5425")
        self.port_a_edit.setFixedSize(scale(58), scale(_ROW_H))
        self.port_a_edit.setStyleSheet(_PORT_EDIT_STYLE)
        self.port_a_edit.setToolTip("Stream A UDP port")
        self.port_a_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.port_a_edit)

        # Listen port B — secondary (0 = disabled)
        self.port_b_edit = QLineEdit("5430")
        self.port_b_edit.setFixedSize(scale(58), scale(_ROW_H))
        self.port_b_edit.setStyleSheet(_PORT_EDIT_STYLE)
        self.port_b_edit.setToolTip("Stream B UDP port (0 = single-stream)")
        self.port_b_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.port_b_edit)

        # Multicast NIC selector — the join interface, i.e. the GStreamer
        # equivalent of ffplay's localaddr=<ip>. Lists live interfaces via
        # QNetworkInterface so nothing is hardcoded; read in _on_start_clicked.
        self.iface_combo = QComboBox()
        self.iface_combo.setFixedSize(scale(110), scale(_ROW_H))
        self.iface_combo.setStyleSheet(_PORT_EDIT_STYLE.replace("QLineEdit", "QComboBox"))
        self.iface_combo.setToolTip("Multicast NIC (join interface) = ffplay localaddr")
        self._populate_interfaces()
        row.addWidget(self.iface_combo)

        # Rescan button — re-reads live interfaces (dropdown is otherwise
        # filled once at construction and never refreshes on its own).
        self.iface_rescan_btn = QPushButton("⟳")
        self.iface_rescan_btn.setFixedSize(scale(20), scale(_ROW_H))
        self.iface_rescan_btn.setStyleSheet(
            "QPushButton { font-size: 9pt; font-weight: 800; color: #aaa;"
            " background: #111; border: 2px solid #3f3f46; border-radius: 0px;"
            " padding: 0 2px; } QPushButton:hover { background: #222; }")
        self.iface_rescan_btn.setToolTip("Rescan network interfaces")
        self.iface_rescan_btn.clicked.connect(self._on_iface_rescan)
        row.addWidget(self.iface_rescan_btn)

        # Multicast group IP — UI ONLY for now, not wired to vm.start()
        # yet. Defaults to the known stream group; editable for portability.
        self.mcast_ip_edit = QLineEdit("235.10.10.10")
        self.mcast_ip_edit.setFixedSize(scale(96), scale(_ROW_H))
        self.mcast_ip_edit.setStyleSheet(_PORT_EDIT_STYLE)
        self.mcast_ip_edit.setToolTip("Multicast group IP (224.0.0.0/4; else plain unicast)")
        self.mcast_ip_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.mcast_ip_edit)

        # Switch button
        self.switch_btn = QPushButton("\u21c4")
        self.switch_btn.setFixedSize(scale(26), scale(_ROW_H))
        self.switch_btn.setToolTip("Switch A\u2194B")
        self.switch_btn.setStyleSheet(_BTN_BLUE)
        self.switch_btn.clicked.connect(self._on_switch_clicked)
        row.addWidget(self.switch_btn)

        # Auto-switch mode cycle: 1=prefer S1, 2=prefer S2, A=best, X=off
        self._auto_modes = ["1", "2", "A", "X"]
        self._auto_mode_idx = 2  # start at "A" (Auto)
        self._mode_btn = QPushButton("A")
        self._mode_btn.setFixedSize(scale(26), scale(_ROW_H))
        self._mode_btn.setToolTip(
            "1=auto+prefer S1 | 2=auto+prefer S2 | A=auto best | X=manual")
        self._mode_btn.setStyleSheet(_BTN_BLUE)
        self._mode_btn.clicked.connect(self._on_mode_cycle)
        row.addWidget(self._mode_btn)

        # Dropdown ▼ for bitrate threshold config
        self._thresh_btn = QPushButton("\u25bc")
        self._thresh_btn.setFixedSize(scale(20), scale(_ROW_H))
        self._thresh_btn.setStyleSheet(
            "QPushButton { font-size: 6pt; font-weight: 800; color: #aaa; background: #111; border: 2px solid #3f3f46; border-radius: 0px; padding: 0 2px; } QPushButton:hover { background: #222; }")
        self._thresh_btn.setToolTip("Bitrate threshold ayarları")
        self._thresh_btn.clicked.connect(self._show_threshold_menu)
        row.addWidget(self._thresh_btn)

        # START / STOP — same height as port edit
        self.start_btn = QPushButton("START")
        self.start_btn.setFixedSize(scale(64), scale(_ROW_H))
        self.start_btn.setStyleSheet(_BTN_START_STYLE)
        self.start_btn.clicked.connect(self._on_start_clicked)
        row.addWidget(self.start_btn)

        # Popout toggle
        if show_popup_toggle:
            self.popup_btn = QPushButton("⇱")
            self.popup_btn.setFixedSize(scale(32), scale(_ROW_H))
            self.popup_btn.setCheckable(True)
            self.popup_btn.setToolTip("Popout / Embed video")
            self.popup_btn.setStyleSheet(_BTN_BLUE)
            self.popup_btn.toggled.connect(self._on_popup_toggled)
            row.addWidget(self.popup_btn)
        else:
            self.popup_btn = None

        row.addStretch(1)

        # REC button — green border, "REC" text
        self.rec_btn = QPushButton("REC")
        self.rec_btn.setFixedSize(scale(44), scale(_ROW_H))
        self.rec_btn.setCheckable(True)
        self.rec_btn.setToolTip("Record to file")
        self.rec_btn.setStyleSheet(_REC_OFF_STYLE)
        self.rec_btn.toggled.connect(self._on_rec_toggled)
        row.addWidget(self.rec_btn)

        # Record path label — always shows relative path from app root
        try:
            _rel = RECORDINGS_DIR.relative_to(APP_DIR)
            _display = str(_rel) + "/"
        except ValueError:
            _display = str(RECORDINGS_DIR) + "/"
        self.rec_path_label = QLabel(_display)
        self.rec_path_label.setStyleSheet("color: #777; font-size: 7pt;")
        self.rec_path_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.rec_path_label.setFixedHeight(scale(_ROW_H))
        row.addWidget(self.rec_path_label)

        # ── Bind manager signals ───────────────────────────────────────
        self.vm.status_changed.connect(self._on_status)
        self.vm.started.connect(self._on_started)
        self.vm.stopped.connect(self._on_stopped)
        self.vm.record_state_changed.connect(self._on_rec_state)
        self.vm.stream_switched.connect(self._on_stream_switched)
        self.vm.bitrate_updated.connect(self._on_bitrate_border)

        # Bitrate state for active-port border coloring
        self._last_s1_kbps = 0.0
        self._last_s2_kbps = 0.0

        # Sync highlight if already running (e.g. MAP+ opened after stream started)
        if self.vm.is_running():
            self._highlight_active(self.vm.active_stream())

    def _populate_interfaces(self):
        """(Re)fill the NIC dropdown from live QNetworkInterface data.

        Only interfaces that are up, running, and multicast-capable are
        listed, since those are the only ones that could ever join a
        multicast group. The previously selected interface name is kept
        selected if it still exists after the rescan.

        Fully defensive: any Qt/enumeration error leaves the dropdown as-is
        rather than propagating out of __init__ / the rescan handler.
        """
        try:
            prev = self.iface_combo.currentData()
            self.iface_combo.clear()
            want = (QNetworkInterface.InterfaceFlag.IsUp
                    | QNetworkInterface.InterfaceFlag.IsRunning
                    | QNetworkInterface.InterfaceFlag.CanMulticast)
            for iface in QNetworkInterface.allInterfaces():
                try:
                    flags = iface.flags()
                    if (flags & want) != want:
                        continue
                    ips = [e.ip().toString() for e in iface.addressEntries()
                           if not e.ip().toString().startswith("fe80")]
                    label = f"{iface.name()} ({ips[0]})" if ips else iface.name()
                    self.iface_combo.addItem(label, iface.name())
                except Exception:
                    continue  # skip this NIC, keep scanning the rest
            if prev:
                idx = self.iface_combo.findData(prev)
                if idx >= 0:
                    self.iface_combo.setCurrentIndex(idx)
        except Exception as e:
            print(f"[VideoSection] interface scan failed: {e}", file=sys.stderr)

    def _on_iface_rescan(self):
        """Rescan button → refresh the NIC dropdown. Never raises."""
        try:
            self._populate_interfaces()
        except Exception as e:
            print(f"[VideoSection] iface rescan failed: {e}", file=sys.stderr)

    # ── slots ─────────────────────────────────────────────────────────
    def _on_switch_clicked(self):
        if not self.vm.is_running():
            return
        other = 1 - self.vm.active_stream()
        self.vm.switch_stream(other)

    def _on_start_clicked(self):
        if self.vm.is_running():
            self.vm.stop()
        else:
            try:
                port_a = int(self.port_a_edit.text().strip() or 5425)
            except ValueError:
                port_a = 5425
            try:
                port_b = int(self.port_b_edit.text().strip() or 0)
            except ValueError:
                port_b = 0

            # Multicast grup IP + NIC alanlarını oku. Herhangi bir hata
            # (silinmiş widget, beklenmedik değer) eski davranışa düşsün:
            # multicast'siz düz unicast start — çökme yok.
            try:
                # Grup IP: geçerli bir 224.0.0.0/4 adresi ise o gruba katıl,
                # değilse (boş / 0.0.0.0 / unicast) düz udpsrc dinle.
                mcast_ip = self.mcast_ip_edit.text().strip()
                mcast_group = mcast_ip if _is_multicast(mcast_ip) else None
                # NIC dropdown: currentData() arayüzün ADI'dır (ffplay'deki
                # localaddr=<ip> ile aynı arayüz; GStreamer multicast-iface IP
                # değil AD ister). Seçim yoksa None → kernel varsayılan rota.
                mcast_iface = self.iface_combo.currentData() or None
            except Exception as e:
                print(f"[VideoSection] mcast field read failed: {e}",
                      file=sys.stderr)
                mcast_group = None
                mcast_iface = None

            self.vm.start(port_a, port_b, default_stream=0,
                           multicast_group_a=mcast_group,
                           multicast_iface_a=mcast_iface)

    def _on_popup_toggled(self, checked: bool):
        if self.popup_btn is not None:
            self.popup_btn.setText("⇲" if checked else "⇱")
            self.popup_btn.setToolTip("Embed" if checked else "Popout")
        self.popup_requested.emit(checked)

    def _on_rec_toggled(self, checked: bool):
        if checked and not self.vm.is_running():
            self.rec_btn.blockSignals(True)
            self.rec_btn.setChecked(False)
            self.rec_btn.blockSignals(False)
            return
        self.vm.set_record_enabled(checked)

    # ── manager signals → UI ──────────────────────────────────────────
    def _on_started(self, port_a: int, port_b: int):
        self.start_btn.setText("STOP")
        self.start_btn.setStyleSheet(_BTN_STOP_STYLE)
        self.port_a_edit.setText(str(port_a))
        self.port_b_edit.setText(str(port_b) if port_b else "0")
        self._highlight_active(0)

    def _on_stream_switched(self, idx: int):
        self._highlight_active(idx)

    def _on_mode_cycle(self):
        """Cycle auto-switch mode: 1 → 2 → A → X → 1 ..."""
        self._auto_mode_idx = (self._auto_mode_idx + 1) % len(self._auto_modes)
        mode = self._auto_modes[self._auto_mode_idx]
        self._mode_btn.setText(mode)
        self.vm.set_switch_mode(mode)

    def _on_bitrate_border(self, s1: float, s2: float):
        """Store bitrate values and re-color the active port border."""
        self._last_s1_kbps = s1
        self._last_s2_kbps = s2
        self._highlight_active(self.vm.active_stream())

    def _bitrate_color(self, kbps: float) -> str:
        """Map bitrate to border color using vm thresholds."""
        green, yellow = self.vm.bitrate_thresholds()
        if kbps >= green:
            return "#00ff44"
        elif kbps >= yellow:
            return "#e9c46a"
        return "#ef476f"

    def _show_threshold_menu(self):
        """Open a dropdown with editable bitrate thresholds per mode."""
        try:
            green, yellow = self.vm.bitrate_thresholds()
        except Exception:
            return  # manager not fully initialized yet, silently ignore
        menu = QMenu(self)

        for label, tooltip in [("1", "Stream 1 preferred"),
                                ("2", "Stream 2 preferred"),
                                ("A", "Auto best stream")]:
            row_w = QWidget()
            row_l = QHBoxLayout(row_w)
            row_l.setContentsMargins(6, 2, 6, 2)
            row_l.setSpacing(4)

            lbl = QLabel(label)
            lbl.setFixedWidth(scale(14))
            lbl.setStyleSheet("color: #fff; font-weight: 800; font-size: 8pt;")
            row_l.addWidget(lbl)

            g_edit = QLineEdit(str(green))
            g_edit.setFixedSize(scale(44), scale(20))
            g_edit.setStyleSheet(_PORT_EDIT_STYLE)
            g_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
            g_edit.setToolTip(f"{tooltip} — green threshold (kbps)")
            row_l.addWidget(QLabel("G:"))
            row_l.addWidget(g_edit)

            y_edit = QLineEdit(str(yellow))
            y_edit.setFixedSize(scale(44), scale(20))
            y_edit.setStyleSheet(_PORT_EDIT_STYLE)
            y_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
            y_edit.setToolTip(f"{tooltip} — yellow threshold (kbps)")
            row_l.addWidget(QLabel("Y:"))
            row_l.addWidget(y_edit)

            def make_callback(ge=g_edit, ye=y_edit):
                def apply():
                    try:
                        g = int(ge.text().strip() or 1200)
                        y = int(ye.text().strip() or 600)
                        self.vm.set_bitrate_thresholds(g, y)
                        # Update all edit fields to stay in sync
                        green2, yellow2 = self.vm.bitrate_thresholds()
                        ge.setText(str(green2))
                        ye.setText(str(yellow2))
                    except ValueError:
                        pass
                return apply

            g_edit.editingFinished.connect(make_callback())
            y_edit.editingFinished.connect(make_callback())

            action = QWidgetAction(menu)
            action.setDefaultWidget(row_w)
            menu.addAction(action)

        menu.exec(self._thresh_btn.mapToGlobal(
            self._thresh_btn.rect().bottomLeft()))

    def _highlight_active(self, idx: int):
        """Highlight active port with bitrate-quality border color."""
        kbps = self._last_s1_kbps if idx == 0 else self._last_s2_kbps
        border = self._bitrate_color(kbps)
        active_style = (
            "QLineEdit { font-size: 8pt; font-weight: 700;"
            " color: #ffffff; background: #0d2a0d;"
            f" border: 3px solid {border}; border-radius: 0px; padding: 0 4px; }}"
        )
        inactive_style = _PORT_EDIT_STYLE
        if idx == 0:
            self.port_a_edit.setStyleSheet(active_style)
            self.port_b_edit.setStyleSheet(inactive_style)
        else:
            self.port_a_edit.setStyleSheet(inactive_style)
            self.port_b_edit.setStyleSheet(active_style)

    def _on_stopped(self):
        self.start_btn.setText("START")
        self.start_btn.setStyleSheet(_BTN_START_STYLE)
        self.rec_btn.blockSignals(True)
        self.rec_btn.setChecked(False)
        self.rec_btn.setStyleSheet(_REC_OFF_STYLE)
        self.rec_btn.blockSignals(False)
        self._last_s1_kbps = 0.0
        self._last_s2_kbps = 0.0

    def _on_status(self, msg: str, is_error: bool):
        pass  # status now shown via port border color and mode button

    def _on_rec_state(self, active: bool, path: str):
        self.rec_btn.blockSignals(True)
        self.rec_btn.setChecked(active)
        self.rec_btn.blockSignals(False)
        self.rec_btn.setStyleSheet(_REC_ON_STYLE if active else _REC_OFF_STYLE)
        if active and path:
            self.rec_path_label.setText(path)
        else:
            try:
                _rel = RECORDINGS_DIR.relative_to(APP_DIR)
                self.rec_path_label.setText(str(_rel) + "/")
            except ValueError:
                self.rec_path_label.setText(str(RECORDINGS_DIR) + "/")

    def set_popup_button_state(self, popped: bool):
        """Called by host after it (re)opens or closes the popup window."""
        if self.popup_btn is None:
            return
        self.popup_btn.blockSignals(True)
        self.popup_btn.setChecked(popped)
        self.popup_btn.setText("⇲" if popped else "⇱")
        self.popup_btn.blockSignals(False)
