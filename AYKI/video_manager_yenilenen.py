"""GStreamer-based video pipeline with tee → display / record / restream.

Pipeline topology (always-on portion):

    udpsrc port=N
      ! tsparse
      ! tee name=t
      ! [DISPLAY]  queue(leaky=0) ! tsparse ! tsdemux ! h264parse ! avdec_h264
                   ! queue(leaky=downstream) ! videoconvert
                   ! video/x-raw,format=RGB ! appsink

Optional branches added/removed dynamically (with pad-block + EOS):

      ! [RECORD]    queue ! filesink location=recordings/mission_*.ts
      ! [RESTREAM]  queue ! udpsink host=<ip> port=<port>

The display widget is a single shared QWidget owned by the manager; it
is reparented between MAP+ (embedded) and a separate popup window.
"""
import ipaddress
import os
import sys
import time
from datetime import datetime
from typing import Optional, Tuple

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import QLabel, QSizePolicy, QVBoxLayout, QWidget

from paths import RECORDINGS_DIR

# ── GStreamer (PyGObject) is optional at import time ─────────────────────
# Install on Windows:  pacman -S mingw-w64-x86_64-gst-python  (msys2)
# Or use the official GStreamer Windows builds + a PyGObject wheel.
# On Linux:    sudo apt install python3-gi gstreamer1.0-{plugins-base,plugins-good,
#                                                         plugins-bad,libav,tools}
GST_AVAILABLE = False
Gst = None
GLib = None
try:
    import gi
    gi.require_version("Gst", "1.0")
    from gi.repository import GLib as _GLib  # noqa: E402
    from gi.repository import Gst as _Gst  # noqa: E402
    Gst = _Gst
    GLib = _GLib
    Gst.init(None)
    GST_AVAILABLE = True
except Exception as _e:  # pragma: no cover
    print(f"[VideoManager] GStreamer/PyGObject not available: {_e}",
          file=sys.stderr)


# ── udpsrc alım tamponu (SO_RCVBUF) ──────────────────────────────────────
# TS/UDP video patlamalı gelir; büyük tampon jitter'ı yutup donmayı azaltır.
# NOT: Linux'ta çekirdek varsayılan üst sınırı (net.core.rmem_max, tipik
# ~208 KB) bu değerden küçükse udpsrc "Could not create a buffer of requested
# N bytes (Operation not permitted. Need net.admin privilege?)" UYARISI verir
# (ölümcül DEĞİL — yayın küçük tamponla yine akar).  Uyarıyı tamamen kaldırmak
# ve gerçek tamponu almak için yayın/alıcı Linux makinesinde:
#     sudo sysctl -w net.core.rmem_max=8388608   (kalıcı: /etc/sysctl.conf)
# Windows'ta bu sınır yoktur; büyük tampon sorunsuz verilir.
_UDP_BUFFER_SIZE = 2097152  # 2 MiB (4 MiB çoğu varsayılan Linux'ta reddediliyordu)


def _is_multicast(ip: str) -> bool:
    """224.0.0.0–239.255.255.255 aralığında mı? (RESTREAM hedefi)."""
    try:
        return ipaddress.ip_address(ip).is_multicast
    except ValueError:
        return False


# udpsink multicast gönderiminde gerekli/önerilen ayarlar. Varsayılanlar
# (ttl-mc=1, loop=True) unicast'te sorun çıkarmaz ama multicast'te:
#   - ttl-mc=1  → paket ilk hop'tan sonra switch/router'da düşebilir
#   - loop=True → host kendi gönderdiği grubu locale geri alabilir,
#                 IGMP snooping/querier eksik ağlarda flood'u tetikler
_MULTICAST_TTL = 32
_MULTICAST_IFACE = ""  # boş = otomatik; birden fazla NIC varsa arayüz adını girin (örn. "eth0")

# ── Bitrate-based failover thresholds ─────────────────────────────────
_BITRATE_THRESHOLD_KBPS = 1200   # aktif akışın sağlıklı sayılması için
_BITRATE_HYSTERESIS_KBPS = 200   # gereksiz switch'i azaltan fark eşiği
_BITRATE_WINDOW_SEC = 1.0        # bitrate hesap penceresi
_AUTO_SWITCH_COOLDOWN_SEC = 1.0  # otomatik switch'ler arası min. süre


# ── Display widget (shared, reparented between embed/popup) ──────────────
class _FrameLabel(QLabel):
    """Scales last frame to fit, keeping aspect."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet("background-color: #000;")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(320, 180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        self._last_image: Optional[QImage] = None

    def set_image(self, qimg: QImage):
        self._last_image = qimg
        try:
            self._repaint()
        except RuntimeError:
            pass  # wrapped C/C++ object already deleted

    def clear_image(self):
        self._last_image = None
        try:
            self.clear()
        except RuntimeError:
            pass  # wrapped C/C++ object already deleted

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._repaint()

    def _repaint(self):
        if self._last_image is None or self._last_image.isNull():
            return
        try:
            pix = QPixmap.fromImage(self._last_image).scaled(
                self.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.setPixmap(pix)
        except RuntimeError:
            pass  # wrapped C/C++ object already deleted


class VideoDisplayWidget(QWidget):
    """The single, shared video display surface.

    Reparent it to whichever container should host the video right now.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._label = _FrameLabel(self)
        layout.addWidget(self._label)

    def set_image(self, qimg: QImage):
        try:
            self._label.set_image(qimg)
        except RuntimeError:
            pass  # wrapped C/C++ object already deleted

    def clear(self):
        # _label C++ nesnesi reparent cascade ile silinmiş olabilir
        # (popup kapatma sırasında). Önce varlığını kontrol et.
        try:
            self._label.clear_image()
        except RuntimeError:
            pass  # wrapped C/C++ object already deleted — safe to ignore


# ── Pipeline manager ─────────────────────────────────────────────────────
class VideoManager(QObject):
    """Owns the GStreamer pipeline and the shared display widget."""

    status_changed = pyqtSignal(str, bool)          # message, is_error
    started = pyqtSignal(int, int)                  # port_a, port_b
    stopped = pyqtSignal()
    record_state_changed = pyqtSignal(bool, str)    # active, path
    restream_state_changed = pyqtSignal(bool, str, int)  # active, ip, port
    frame_dimensions = pyqtSignal(int, int)         # w, h
    stream_switched = pyqtSignal(int)               # new active stream (0 or 1)
    bitrate_updated = pyqtSignal(float, float)      # s1_kbps, s2_kbps
    surface_grab_needed = pyqtSignal()              # emitted ~15fps when surface recording

    # Cross-thread frame delivery. appsink fires on a GStreamer streaming
    # thread; emitting a pyqtSignal from there is the only safe way to
    # reach the Qt main thread — QTimer.singleShot does NOT work because
    # the calling thread has no Qt event loop, so the timer never fires.
    _new_frame = pyqtSignal(QImage)
    _new_dims = pyqtSignal(int, int)

    def __init__(self, parent=None, state=None):
        super().__init__(parent)
        self.display = VideoDisplayWidget()

        # Persisted settings (read-only reference, saved on change)
        self._state = state

        # Auto-connection across threads → Qt picks QueuedConnection,
        # marshalling the frame to the main thread where display lives.
        self._new_frame.connect(self.display.set_image)
        self._new_dims.connect(self.frame_dimensions)

        self._pipeline = None
        self._tee = None
        self._appsink = None
        self._selector = None        # input-selector for dual-stream
        self._bus_timer: Optional[QTimer] = None

        self._rec_branch: Optional[Tuple] = None  # (tee_pad, queue, sink)
        self._net_branch: Optional[Tuple] = None
        self._current_record_path: Optional[str] = None
        self._record_dir = str(RECORDINGS_DIR)

        # ── Surface (widget) recording ──────────────────────────────────
        self._surface_timer: Optional[QTimer] = None
        self._surface_fps = 15              # capture rate
        self._surface_base: Optional[str] = None
        self._surface_tmpdir: Optional[str] = None
        self._surface_frame_idx = 0
        self._surface_ffmpeg_exe: Optional[str] = None

        self._port_a = 5425
        self._port_b = 5430
        self._active_stream = 0       # 0 or 1
        self._running = False
        self._reported_dims = (0, 0)

        # Watchdog: last buffer timestamp per stream branch [stream0, stream1]
        self._last_buffer = [0.0, 0.0]
        self._watchdog_timer: Optional[QTimer] = None
        self._failover_timeout = 0.7  # seconds before auto-switch

        # ── Decode-watchdog (siyah ekran kurtarma) ───────────────────────
        # Ham TS udpsrc'ye AKARKEN decoder bir süre HİÇ kare üretmezse
        # (mid-stream keyframe kaçırma / tsdemux takılması), pipeline'ı
        # otomatik yeniden kur.  Bu, "bazen hiç alamıyorum, MAP+ aç/kapa
        # gerekiyor" davranışını elle müdahale olmadan çözer.
        self._last_frame_ts = 0.0      # son ÇÖZÜLMÜŞ kare zamanı
        self._last_any_buffer = 0.0    # tee girişine son ham TS gelme zamanı
        self._disp_watchdog_timer: Optional[QTimer] = None
        self._recover_timeout = 3.0    # veri akarken kaç sn karesiz kalınca restart
        self._restarting = False
        # Son restream hedefi — otomatik restart sonrası geri kurmak için
        self._restream_target: Optional[Tuple[str, int]] = None
        # Anti-flap / manuel öncelik: bir switch'ten (manuel veya otomatik) sonra
        # bu süre boyunca otomatik-failover TEKRAR switch yapmaz — hem ping-pong
        # önlenir hem de kullanıcının manuel seçimi hemen geri alınmaz.
        self._last_switch_ts = 0.0
        self._switch_grace = 2.0

        # ── Bitrate tracking (meter-branch probes) ───────────────────
        self._byte_counts = [0, 0]
        self._bitrate_kbps = [0.0, 0.0]
        self._bitrate_window_start = 0.0
        # -1=A (no preference), 0=Stream1 preferred, 1=Stream2 preferred
        self._preferred_stream = -1
        self._last_auto_switch = 0.0  # cooldown timestamp
        # Configurable bitrate thresholds (persisted via AppState)
        self._brate_green = 1200  # above this → green border, "healthy"
        self._brate_yellow = 600  # above this → yellow, below → red
        if self._state is not None:
            self._brate_green = int(self._state.video_green_threshold)
            self._brate_yellow = int(self._state.video_yellow_threshold)

    # ── public lifecycle ──────────────────────────────────────────────
    def is_running(self) -> bool:
        return self._running

    def start(self, port_a: int, port_b: int = 0, default_stream: int = 0) -> bool:
        """Start dual-stream pipeline. port_b=0 means single-stream mode."""
        if self._running and self._pipeline is not None:
            return True
        # Kendini onar: yarım kalmış/eski bir pipeline (önceki stop'ta hata) ya
        # da takılı _running varsa temiz başlangıç için önce yık — böylece
        # UDP portu serbest kalır ve yeni udpsrc bind edebilir.
        if self._pipeline is not None or self._running:
            self._teardown_pipeline()
            self._running = False
        if not GST_AVAILABLE:
            self.status_changed.emit(
                "GStreamer not available (install gstreamer + PyGObject)", True)
            return False

        self._port_a = int(port_a)
        self._port_b = int(port_b) if port_b else 0
        self._active_stream = int(default_stream) % 2
        now = time.time()
        self._last_buffer = [now, now]
        self._last_frame_ts = now
        self._last_any_buffer = now
        self._byte_counts = [0, 0]
        self._bitrate_kbps = [0.0, 0.0]
        self._bitrate_window_start = now
        self._last_auto_switch = now

        try:
            self._build_pipeline()
            ret = self._pipeline.set_state(Gst.State.PLAYING)
            if ret == Gst.StateChangeReturn.FAILURE:
                self.status_changed.emit("Pipeline failed to start", True)
                self._teardown_pipeline()
                return False
        except Exception as e:
            self.status_changed.emit(f"Pipeline error: {e}", True)
            print(f"[VideoManager] start failed: {e}", file=sys.stderr)
            self._teardown_pipeline()
            return False

        self._running = True
        self.started.emit(self._port_a, self._port_b)
        dual = f"+{self._port_b}" if self._port_b else ""
        self.status_changed.emit(f"LIVE udp:{self._port_a}{dual}", False)

        self._start_watchdogs()
        return True

    def _start_watchdogs(self):
        """Failover (dual-stream) + decode-recover watchdog'larını kur."""
        # Failover sadece dual-stream'de
        if self._port_b:
            if self._watchdog_timer is None:
                self._watchdog_timer = QTimer(self)
                self._watchdog_timer.setInterval(500)
                self._watchdog_timer.timeout.connect(self._watchdog)
            self._watchdog_timer.start()
        # Decode-watchdog her modda çalışır (siyah ekran kurtarma)
        if self._disp_watchdog_timer is None:
            self._disp_watchdog_timer = QTimer(self)
            self._disp_watchdog_timer.setInterval(250)
            self._disp_watchdog_timer.timeout.connect(self._display_watchdog)
        self._disp_watchdog_timer.start()

    def switch_stream(self, idx: int) -> bool:
        """Switch to stream 0 or 1. Returns True on success."""
        if not self._running or self._selector is None:
            return False
        idx = int(idx) % 2
        if idx == self._active_stream:
            return True
        pad = self._selector.get_static_pad(f'sink_{idx}')
        if pad is None:
            return False
        self._selector.set_property('active-pad', pad)
        self._active_stream = idx
        self._last_switch_ts = time.time()   # anti-flap / manuel öncelik penceresi
        self.stream_switched.emit(idx)
        self.status_changed.emit(f"Stream {idx+1} active", False)
        return True

    def active_stream(self) -> int:
        return self._active_stream

    def set_prefer_primary(self, enabled: bool):
        """Legacy: maps to preferred_stream."""
        self._preferred_stream = 0 if enabled else -1

    def prefer_primary_enabled(self) -> bool:
        return self._preferred_stream == 0

    def set_switch_mode(self, mode: str):
        """Runtime auto-switch mode.

        '1'=auto-switch ON, Stream1 priority (recover back to S1 ASAP)
        '2'=auto-switch ON, Stream2 priority
        'A'=auto-switch ON, no preference (always pick best)
        'X'=auto-switch OFF, manual only
        """
        if mode == "1":
            self._preferred_stream = 0
            self.switch_stream(0)
            if self._port_b and self._watchdog_timer is not None:
                self._watchdog_timer.start()
            self.status_changed.emit("Mode: 1 (auto, prefer S1)", False)
        elif mode == "2":
            self._preferred_stream = 1
            self.switch_stream(1)
            if self._port_b and self._watchdog_timer is not None:
                self._watchdog_timer.start()
            self.status_changed.emit("Mode: 2 (auto, prefer S2)", False)
        elif mode == "A":
            self._preferred_stream = -1
            if self._port_b and self._watchdog_timer is not None:
                self._watchdog_timer.start()
            self.status_changed.emit("Mode: A (auto, best stream)", False)
        elif mode == "X":
            if self._watchdog_timer is not None:
                self._watchdog_timer.stop()
            self.status_changed.emit("Mode: X (auto-switch OFF)", False)

    def preferred_stream(self) -> int:
        """-1=A, 0=S1, 1=S2."""
        return self._preferred_stream

    def set_bitrate_thresholds(self, green: int, yellow: int):
        """Update display/failover bitrate thresholds at runtime."""
        self._brate_green = max(yellow + 100, int(green))
        self._brate_yellow = max(100, int(yellow))
        # Persist to settings.json
        if self._state is not None:
            self._state.video_green_threshold = self._brate_green
            self._state.video_yellow_threshold = self._brate_yellow
            self._state.save()

    def bitrate_thresholds(self) -> tuple:
        """(green_kbps, yellow_kbps)."""
        return (self._brate_green, self._brate_yellow)

    def _update_bitrates(self):
        """Time-windowed bitrate calculation from meter-probe byte counts."""
        t = time.time()
        elapsed = t - self._bitrate_window_start
        if elapsed < _BITRATE_WINDOW_SEC:
            return
        for i in range(2):
            self._bitrate_kbps[i] = (self._byte_counts[i] * 8 / 1000) / elapsed
            self._byte_counts[i] = 0
        self._bitrate_window_start = t
        self.bitrate_updated.emit(self._bitrate_kbps[0], self._bitrate_kbps[1])

    def _watchdog(self):
        """Auto-failover with preferred-stream logic.

        - preferred_stream == -1 (A): always pick the healthiest stream
        - preferred_stream == 0  (1): prefer Stream 1, recover back ASAP
        - preferred_stream == 1  (2): prefer Stream 2, recover back ASAP
        - watchdog stopped        (X): no auto-switch
        """
        if not self._running or self._port_b == 0 or self._selector is None:
            return
        self._update_bitrates()
        t = time.time()

        # Grace period after manual/auto switch (anti-flap / manual priority)
        if t - self._last_switch_ts < self._switch_grace:
            return

        act = self._active_stream
        other = 1 - act
        cooled = (t - self._last_auto_switch) >= _AUTO_SWITCH_COOLDOWN_SEC
        threshold = self._brate_green
        hyst = _BITRATE_HYSTERESIS_KBPS

        # ── 1. Timeout ─────────────────────────────────────────────
        if t - self._last_buffer[act] > self._failover_timeout and \
                t - self._last_buffer[other] < self._failover_timeout:
            self.switch_stream(other)
            self._last_auto_switch = t
            self.status_changed.emit(
                f"Auto-switch → Stream {other+1} (timeout)", True)
            return

        if not cooled:
            return

        act_kbps = self._bitrate_kbps[act]
        other_kbps = self._bitrate_kbps[other]
        pref = self._preferred_stream

        # ── 2. Preferred-stream recovery ───────────────────────────
        if pref == 0:   # Mode 1: prefer Stream 1
            if act == 1 and t - self._last_buffer[0] < self._failover_timeout and \
                    self._bitrate_kbps[0] >= threshold:
                self.switch_stream(0)
                self._last_auto_switch = t
                self.status_changed.emit(
                    "Auto-switch → Stream 1 (preferred recovered)", True)
                return
            # Stream 1 degraded, try Stream 2
            if act == 0 and act_kbps < threshold and other_kbps >= threshold:
                self.switch_stream(1)
                self._last_auto_switch = t
                self.status_changed.emit(
                    "Auto-switch → Stream 2 (S1 degraded)", True)
                return

        elif pref == 1:  # Mode 2: prefer Stream 2
            if act == 0 and t - self._last_buffer[1] < self._failover_timeout and \
                    self._bitrate_kbps[1] >= threshold:
                self.switch_stream(1)
                self._last_auto_switch = t
                self.status_changed.emit(
                    "Auto-switch → Stream 2 (preferred recovered)", True)
                return
            # Stream 2 degraded, try Stream 1
            if act == 1 and act_kbps < threshold and other_kbps >= threshold:
                self.switch_stream(0)
                self._last_auto_switch = t
                self.status_changed.emit(
                    "Auto-switch → Stream 1 (S2 degraded)", True)
                return

        else:  # pref == -1: Mode A — no preference, pick best
            if act_kbps < threshold and other_kbps >= threshold:
                self.switch_stream(other)
                self._last_auto_switch = t
                self.status_changed.emit(
                    f"Auto-switch → Stream {other+1} (low bitrate)", True)
                return
            if other_kbps > act_kbps + hyst:
                self.switch_stream(other)
                self._last_auto_switch = t
                self.status_changed.emit(
                    f"Auto-switch → Stream {other+1} (better bitrate)", True)
                return

    def _display_watchdog(self):
        """Ham TS akarken decoder hiç kare üretmiyorsa pipeline'ı yeniden kur."""
        if not self._running or self._restarting or self._pipeline is None:
            return
        # Kayıt sürerken restart yapma — kaydı bölmektense siyah ekrana katlan.
        if self._rec_branch is not None:
            return
        t = time.time()
        data_flowing = (t - self._last_any_buffer) < 1.0
        no_frames = (t - self._last_frame_ts) > self._recover_timeout
        if data_flowing and no_frames:
            self._restart_pipeline()

    def _restart_pipeline(self):
        """Decode takıldığında elle MAP+ aç/kapa yerine otomatik yeniden kur."""
        self._restarting = True
        self.status_changed.emit("Video decode stalled — restarting…", True)
        # Restart sonrası relay hedefini geri kur.
        restore_net = self._restream_target
        try:
            self._remove_restream_branch_sync()
        except Exception:
            pass
        self._teardown_pipeline()
        self._running = False

        now = time.time()
        self._last_buffer = [now, now]
        self._last_frame_ts = now
        self._last_any_buffer = now
        self._byte_counts = [0, 0]
        self._bitrate_kbps = [0.0, 0.0]
        self._bitrate_window_start = now
        self._last_auto_switch = now
        try:
            self._build_pipeline()
            ret = self._pipeline.set_state(Gst.State.PLAYING)
            if ret == Gst.StateChangeReturn.FAILURE:
                self.status_changed.emit("Restart failed", True)
                self._teardown_pipeline()
                self._restarting = False
                return
            self._running = True
            self._start_watchdogs()
            self.status_changed.emit("Video restarted", False)
            if restore_net is not None:
                ip, port = restore_net
                self._add_restream_branch(ip, int(port))
        except Exception as e:
            print(f"[VideoManager] restart failed: {e}", file=sys.stderr)
            self.status_changed.emit(f"Restart error: {e}", True)
            self._teardown_pipeline()
            self._running = False
        finally:
            self._restarting = False

    def stop(self):
        if not self._running and self._pipeline is None:
            return
        if self._disp_watchdog_timer is not None:
            try: self._disp_watchdog_timer.stop()
            except Exception: pass
        # Remove dynamic branches first so they can flush cleanly.
        self._remove_record_branch_sync()
        self._remove_restream_branch_sync()
        self._teardown_surface_pipeline()
        self._teardown_pipeline()
        self._running = False
        self._restream_target = None
        self.display.clear()
        self.stopped.emit()
        self.status_changed.emit("STOPPED", False)

    # Aliases used by shutdown.cleanup()
    def cleanup(self):
        self.stop()

    def close(self):
        self.stop()

    # ── pipeline build / teardown ─────────────────────────────────────
    def _build_pipeline(self):
        # Dual-stream: udpsrc A + udpsrc B → input-selector → tee → display
        # Single-stream fallback if port_b == 0: traditional udpsrc → tee → display

        if self._port_b == 0:
            # ── Single-stream mode ──────────────────────────────────
            desc = (
                f"udpsrc name=src port={self._port_a} "
                f"  buffer-size={_UDP_BUFFER_SIZE} do-timestamp=true "
                f"  caps=video/mpegts,systemstream=true,packetsize=188 "
                f"! tsparse name=tsp set-timestamps=true "
                f"! tee name=t allow-not-linked=true "
                # Compressed TS: NON-LEAKY — dropping mid-GOP corrupts H.264 until next IDR.
                f"t. ! queue name=dispq max-size-buffers=5 max-size-bytes=0 "
                f"        max-size-time=400000000 leaky=0 "
                f"  ! tsparse name=disp_tsp set-timestamps=true "
                f"  ! tsdemux "
                f"  ! h264parse config-interval=-1 "
                f"  ! avdec_h264 discard-corrupted-frames=true "
                f"              output-corrupt=false "
                # Decoded raw-frame queue: leaky=downstream is ffplay -framedrop equivalent.
                f"  ! queue name=framq max-size-buffers=2 leaky=downstream "
                f"  ! videoconvert "
                f"  ! video/x-raw,format=RGB "
                f"  ! appsink name=app emit-signals=true sync=false drop=true "
                f"           max-buffers=2"
            )
            self._pipeline = Gst.parse_launch(desc)
            self._tee = self._pipeline.get_by_name("t")
            self._selector = None
        else:
            # ── Dual-stream mode with meter branches ─────────────
            # Per-stream: udpsrc → tsparse → tee_in → (meter→fakesink, selQ→selector)
            # Meter branch drains continuously so standby stream bitrate
            # is always measurable and udpsrc never back-pressures.
            desc = (
                # ── Stream A ──────────────────────────────────────
                f"udpsrc name=srcA port={self._port_a} "
                f"  buffer-size={_UDP_BUFFER_SIZE} do-timestamp=true "
                f"  caps=video/mpegts,systemstream=true,packetsize=188 "
                f"! tsparse name=tspA set-timestamps=true "
                f"! tee name=teeA allow-not-linked=true "
                # Meter branch A: always drain → fakesink (byte-count probe)
                f"teeA. ! queue name=mQA max-size-buffers=2 leaky=downstream "
                f"  ! fakesink name=fakeA sync=false async=false "
                # Selector branch A: NON-LEAKY compressed TS
                f"teeA. ! queue name=qA max-size-buffers=5 max-size-bytes=0 "
                f"        max-size-time=300000000 leaky=0 "
                # sync-streams=false: iki bağımsız canlı kaynağın running-time'ını
                # eşitlemeye çalışma → A↔B geçişi ANINDA olur (donma/bekleme yok).
                f"! input-selector name=sel sync-streams=false "
                # ── Stream B ──────────────────────────────────────
                f"udpsrc name=srcB port={self._port_b} "
                f"  buffer-size={_UDP_BUFFER_SIZE} do-timestamp=true "
                f"  caps=video/mpegts,systemstream=true,packetsize=188 "
                f"! tsparse name=tspB set-timestamps=true "
                f"! tee name=teeB allow-not-linked=true "
                # Meter branch B
                f"teeB. ! queue name=mQB max-size-buffers=2 leaky=downstream "
                f"  ! fakesink name=fakeB sync=false async=false "
                # Selector branch B
                f"teeB. ! queue name=qB max-size-buffers=5 max-size-bytes=0 "
                f"        max-size-time=300000000 leaky=0 "
                f"! sel. "
                # ── Output: selector → out_tee → display ──────────
                f"sel. ! tee name=t allow-not-linked=true "
                # Display compressed-TS queue: NON-LEAKY (same reason).
                f"t. ! queue name=dispq max-size-buffers=5 max-size-bytes=0 "
                f"        max-size-time=400000000 leaky=0 "
                f"  ! tsparse name=disp_tsp set-timestamps=true "
                f"  ! tsdemux "
                f"  ! h264parse config-interval=-1 "
                f"  ! avdec_h264 discard-corrupted-frames=true "
                f"              output-corrupt=false "
                # Decoded raw-frame queue: leaky=downstream is ffplay -framedrop equivalent.
                f"  ! queue name=framq max-size-buffers=2 leaky=downstream "
                f"  ! videoconvert "
                f"  ! video/x-raw,format=RGB "
                f"  ! appsink name=app emit-signals=true sync=false drop=true "
                f"           max-buffers=2"
            )
            self._pipeline = Gst.parse_launch(desc)
            self._tee = self._pipeline.get_by_name("t")
            self._selector = self._pipeline.get_by_name("sel")

            # Install meter probes on meter-queue sink pads.
            # These count EVERY byte (both active and standby streams)
            # AND record timestamps for watchdog timeout detection.
            for idx, mq_name in enumerate(["mQA", "mQB"]):
                mq = self._pipeline.get_by_name(mq_name)
                if mq is not None:
                    sink_pad = mq.get_static_pad("sink")
                    if sink_pad is not None:
                        sink_pad.add_probe(
                            Gst.PadProbeType.BUFFER,
                            self._make_meter_probe(idx))

            # Set always-ok on selector sink pads.
            # Without this, the inactive selector pad blocks its tee_in
            # branch → udpsrc back-pressures → standby bitrate = 0.
            for idx in range(2):
                sel_pad = self._selector.get_static_pad(f"sink_{idx}")
                if sel_pad is not None:
                    sel_pad.set_property("always-ok", True)

            # Set initial active stream
            self._set_active_pad(self._active_stream)

        # Tee girişine (çözülmeden önceki ham TS) probe tak → decode-watchdog
        # "veri akıyor mu?" kararı için kullanır.
        if self._tee is not None:
            tee_sink = self._tee.get_static_pad("sink")
            if tee_sink is not None:
                def _any_probe(_pad, _info):
                    self._last_any_buffer = time.time()
                    return Gst.PadProbeReturn.OK
                tee_sink.add_probe(Gst.PadProbeType.BUFFER, _any_probe)

        self._appsink = self._pipeline.get_by_name("app")
        self._appsink.connect("new-sample", self._on_new_sample)

        bus = self._pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message", self._on_bus_message)

        # We aren't running a GLib mainloop, but bus signal watch posts
        # to the default GLib context. Drive iterations from a Qt timer.
        self._bus_timer = QTimer(self)
        self._bus_timer.setInterval(50)
        self._bus_timer.timeout.connect(self._pump_glib)
        self._bus_timer.start()

    def _pump_glib(self):
        if GLib is None:
            return
        try:
            ctx = GLib.MainContext.default()
            if ctx is None:
                return
            for _ in range(20):
                if not ctx.pending():
                    break
                ctx.iteration(False)
        except Exception:
            pass  # shutdown sırasında GLib context silinmiş olabilir

    def _teardown_pipeline(self):
        if self._bus_timer is not None:
            try:
                self._bus_timer.stop()
            except Exception:
                pass
            self._bus_timer = None

        if self._pipeline is not None:
            try:
                bus = self._pipeline.get_bus()
                if bus is not None:
                    # Bus signal watch'ı KALDIR — aksi halde her start/stop'ta
                    # default GLib context'e bir watch sızar (birkaç döngü sonra
                    # "bazen hiç alamıyorum" davranışı).
                    try:
                        bus.remove_signal_watch()
                    except Exception:
                        pass
                    bus.set_flushing(True)
                # NULL'a geç ve GERÇEKTEN NULL olana kadar BEKLE.  set_state
                # asenkron olabilir; referansı beklemeden bırakırsak udpsrc UDP
                # portunu bırakmadan kalır → hızlı restart'ta yeni udpsrc port'a
                # bind EDEMEZ ("bir daha yayını alamıyorum", MAP+ aç/kapa gerekir).
                # get_state NULL'a ulaşınca hemen döner (tipik <100 ms).
                self._pipeline.set_state(Gst.State.NULL)
                self._pipeline.get_state(2 * Gst.SECOND)
            except Exception as e:
                print(f"[VideoManager] teardown error: {e}", file=sys.stderr)
            self._pipeline = None

        if self._watchdog_timer is not None:
            try: self._watchdog_timer.stop()
            except Exception: pass
            self._watchdog_timer = None

        self._tee = None
        self._appsink = None
        self._selector = None
        self._rec_branch = None
        self._net_branch = None
        self._current_record_path = None

    # ── helpers ──────────────────────────────────────────────────────
    def _make_meter_probe(self, idx: int):
        """Buffer probe on meter-queue sink: counts bytes AND timestamps.

        Runs on the GStreamer streaming thread; only touches thread-safe
        list slots — no locks needed for a single-writer-single-reader
        pattern (watchdog reads on main thread via QTimer).
        """
        def probe(_pad, info):
            buf = info.get_buffer()
            if buf:
                self._byte_counts[idx] += buf.get_size()
            self._last_buffer[idx] = time.time()
            return Gst.PadProbeReturn.OK
        return probe

    def _set_active_pad(self, idx: int):
        """Set input-selector active pad without triggering signals."""
        if self._selector is None:
            return
        pad = self._selector.get_static_pad(f'sink_{idx}')
        if pad is not None:
            self._selector.set_property('active-pad', pad)

    # ── appsink → QImage ─────────────────────────────────────────────
    # NOTE: This callback runs on the GStreamer streaming thread, not the
    # Qt main thread. The ONLY safe way to push data into Qt widgets from
    # here is via a pyqtSignal — emitting one is thread-safe and Qt will
    # auto-marshal to the main thread (QueuedConnection).
    # Do NOT call widget methods directly and do NOT use QTimer.singleShot
    # — neither works from a non-Qt thread, and the failure is silent.
    def _on_new_sample(self, sink):
        try:
            sample = sink.emit("pull-sample")
        except Exception:
            return Gst.FlowReturn.OK
        if sample is None:
            return Gst.FlowReturn.OK
        buf = sample.get_buffer()
        caps = sample.get_caps()
        if buf is None or caps is None:
            return Gst.FlowReturn.OK
        s = caps.get_structure(0)
        if s is None:
            return Gst.FlowReturn.OK
        ok_w, w = s.get_int("width")
        ok_h, h = s.get_int("height")
        if not (ok_w and ok_h) or w <= 0 or h <= 0:
            return Gst.FlowReturn.OK

        ok, mapinfo = buf.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.OK
        try:
            qimg = QImage(
                bytes(mapinfo.data), w, h, w * 3,
                QImage.Format.Format_RGB888,
            ).copy()
        finally:
            buf.unmap(mapinfo)

        # Decode-watchdog: başarılı bir kare çözüldü → zamanı işaretle.
        self._last_frame_ts = time.time()

        # Thread-safe handoff to the Qt main thread via auto/queued signal.
        self._new_frame.emit(qimg)
        if (w, h) != self._reported_dims:
            self._reported_dims = (w, h)
            self._new_dims.emit(w, h)
        return Gst.FlowReturn.OK

    # ── bus messages ──────────────────────────────────────────────────
    def _on_bus_message(self, bus, msg):
        try:
            t = msg.type
            if t == Gst.MessageType.ERROR:
                err, debug = msg.parse_error()
                text = err.message
                self.status_changed.emit(f"ERR: {text}", True)
                print(f"[VideoManager] error: {text}  detail={debug}",
                      file=sys.stderr)
            elif t == Gst.MessageType.WARNING:
                err, debug = msg.parse_warning()
                print(f"[VideoManager] warn: {err.message}  detail={debug}",
                      file=sys.stderr)
            elif t == Gst.MessageType.EOS:
                self.status_changed.emit("EOS", False)
        except Exception:
            pass  # pipeline teardown sırasında GStreamer nesneleri silinmiş olabilir

    # ── record branch (dynamic) ───────────────────────────────────────
    def set_record_enabled(self, enabled: bool) -> Optional[str]:
        if enabled and not self._running:
            self.status_changed.emit("Start stream before recording", True)
            self.record_state_changed.emit(False, "")
            return None
        if enabled and self._rec_branch is None:
            return self._add_record_branch()
        if not enabled and self._rec_branch is not None:
            self._remove_record_branch_async()
        return None

    def _add_record_branch(self) -> Optional[str]:
        try:
            os.makedirs(self._record_dir, exist_ok=True)
        except Exception as e:
            self.status_changed.emit(f"mkdir failed: {e}", True)
            return None

        ts = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        path = os.path.join(self._record_dir, f"mission_{ts}.ts")

        try:
            queue = Gst.ElementFactory.make("queue", None)
            queue.set_property("max-size-buffers", 0)
            queue.set_property("max-size-bytes", 2 * 1024 * 1024)  # 2 MiB cushion
            queue.set_property("max-size-time", 0)
            queue.set_property("leaky", 2)  # downstream: drop oldest if disk lags
            sink = Gst.ElementFactory.make("filesink", None)
            sink.set_property("location", path)
            sink.set_property("async", False)
            sink.set_property("sync", False)

            self._pipeline.add(queue)
            self._pipeline.add(sink)
            queue.link(sink)
            queue.sync_state_with_parent()
            sink.sync_state_with_parent()

            tee_pad = self._tee.request_pad_simple("src_%u")
            if tee_pad is None or tee_pad.link(queue.get_static_pad("sink")) \
                    != Gst.PadLinkReturn.OK:
                self.status_changed.emit("REC link failed", True)
                try:
                    sink.set_state(Gst.State.NULL)
                    queue.set_state(Gst.State.NULL)
                    self._pipeline.remove(sink)
                    self._pipeline.remove(queue)
                    if tee_pad is not None:
                        self._tee.release_request_pad(tee_pad)
                except Exception:
                    pass
                return None

            self._rec_branch = (tee_pad, queue, sink)
            self._current_record_path = path
            self.record_state_changed.emit(True, path)
            self.status_changed.emit(f"REC → {os.path.basename(path)}", False)
            return path
        except Exception as e:
            self.status_changed.emit(f"REC error: {e}", True)
            self.record_state_changed.emit(False, "")
            return None

    def _remove_record_branch_async(self):
        """Unlink + EOS so filesink writes a clean trailer."""
        if self._rec_branch is None:
            return
        tee_pad, queue, sink = self._rec_branch
        self._rec_branch = None
        path = self._current_record_path or ""

        def on_block(pad, _info):
            try:
                queue_sink = queue.get_static_pad("sink")
                pad.unlink(queue_sink)
                self._tee.release_request_pad(pad)
                # Push EOS into the queue → sink. This drains the pipeline
                # and ensures all buffers reach disk before we remove.
                queue_sink.send_event(Gst.Event.new_eos())
            except Exception as e:
                print(f"[VideoManager] rec unlink error: {e}", file=sys.stderr)

            def finish():
                try:
                    sink.set_state(Gst.State.NULL)
                    queue.set_state(Gst.State.NULL)
                    self._pipeline.remove(sink)
                    self._pipeline.remove(queue)
                except Exception as ex:
                    print(f"[VideoManager] rec remove error: {ex}",
                          file=sys.stderr)
                self._current_record_path = None
                self.record_state_changed.emit(False, path)
                self.status_changed.emit("REC stopped", False)
                return False  # one-shot

            # 300 ms gives filesink time to flush the EOS.
            GLib.timeout_add(300, finish)
            return Gst.PadProbeReturn.REMOVE

        tee_pad.add_probe(Gst.PadProbeType.BLOCK_DOWNSTREAM, on_block)

    def _remove_record_branch_sync(self):
        """Synchronous teardown for shutdown — may lose a few last buffers."""
        if self._rec_branch is None:
            return
        tee_pad, queue, sink = self._rec_branch
        self._rec_branch = None
        try:
            queue_sink = queue.get_static_pad("sink")
            tee_pad.unlink(queue_sink)
            queue_sink.send_event(Gst.Event.new_eos())
            # Brief wait for EOS to propagate.
            sink.get_state(200 * Gst.MSECOND)
            self._tee.release_request_pad(tee_pad)
            sink.set_state(Gst.State.NULL)
            queue.set_state(Gst.State.NULL)
            self._pipeline.remove(sink)
            self._pipeline.remove(queue)
        except Exception as e:
            print(f"[VideoManager] rec sync teardown: {e}", file=sys.stderr)
        self.record_state_changed.emit(False, self._current_record_path or "")
        self._current_record_path = None

    # ── surface (widget) recording ────────────────────────────────────
    #
    # Strategy: save grabbed frames as JPEGs in a temp directory during
    # recording, then encode them to MP4 with ffmpeg in one batch when
    # recording stops.  This is FAR more reliable than piping frames in
    # real time (which breaks if ffmpeg/Python buffer sizes disagree).
    #
    # If ffmpeg is not available, the JPEG sequence is left in the temp
    # directory so the user can convert manually.

    def start_surface_record(self, base_name: str) -> bool:
        """Begin capturing the widget surface.

        Frames are saved as JPEGs in a temp directory.  On stop they are
        encoded to MP4 via ffmpeg (if available).
        """
        if self._surface_timer is not None:
            return True  # already running
        try:
            os.makedirs(self._record_dir, exist_ok=True)
        except Exception as e:
            self.status_changed.emit(f"mkdir failed: {e}", True)
            return False

        import shutil, tempfile
        self._surface_base = base_name
        self._surface_ffmpeg_exe = shutil.which("ffmpeg")
        self._surface_frame_idx = 0
        # Temp dir for JPEG frames — cleaned up after ffmpeg runs
        self._surface_tmpdir = tempfile.mkdtemp(
            prefix="ayki_surface_", dir=self._record_dir)

        # Start grab timer — ~15 fps
        self._surface_timer = QTimer(self)
        self._surface_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._surface_timer.timeout.connect(self.surface_grab_needed.emit)
        self._surface_timer.start(int(1000.0 / self._surface_fps))

        self.status_changed.emit(
            f"Surface REC → {self._surface_base}_overlay.mp4", False)
        return True

    def push_surface_frame(self, qimg: QImage) -> None:
        """Save a grabbed frame as JPEG in the temp directory.

        Called from the main thread in response to
        :attr:`surface_grab_needed`.
        """
        if self._surface_timer is None:
            return
        if qimg is None or qimg.isNull():
            return
        try:
            w = qimg.width(); h = qimg.height()
            if w <= 0 or h <= 0:
                return
            idx = self._surface_frame_idx
            self._surface_frame_idx = idx + 1
            fname = os.path.join(self._surface_tmpdir, f"frame_{idx:06d}.jpg")
            # QImage.save is synchronous and very reliable
            qimg.save(fname, "JPEG", 85)
        except Exception:
            pass  # never crash the telemetry loop

    def stop_surface_record(self) -> Optional[str]:
        """Stop surface recording, encode JPEGs → MP4, return path."""
        # Stop the grab timer.
        if self._surface_timer is not None:
            try:
                self._surface_timer.stop()
            except RuntimeError:
                pass
            self._surface_timer = None

        tmpdir = self._surface_tmpdir
        base = self._surface_base
        ffmpeg = self._surface_ffmpeg_exe
        n_frames = self._surface_frame_idx
        self._surface_tmpdir = None
        self._surface_base = None
        self._surface_ffmpeg_exe = None
        self._surface_frame_idx = 0

        if not tmpdir or n_frames == 0:
            self.status_changed.emit("Surface REC: no frames captured", True)
            return None

        out_path = os.path.join(self._record_dir, f"{base}_overlay.mp4")

        if ffmpeg:
            # Encode JPEG sequence → MP4
            import subprocess, shutil as _shutil
            cmd = [
                ffmpeg, "-y",
                "-framerate", str(self._surface_fps),
                "-i", os.path.join(tmpdir, "frame_%06d.jpg"),
                "-c:v", "libx264",
                "-preset", "ultrafast",
                "-crf", "23",
                "-pix_fmt", "yuv420p",
                "-movflags", "+faststart",
                out_path,
            ]
            try:
                subprocess.run(cmd, check=True,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL,
                               timeout=30)
                self.status_changed.emit(
                    f"Surface REC → {os.path.basename(out_path)}"
                    f" ({n_frames} frames)", False)
            except Exception as e:
                self.status_changed.emit(
                    f"Surface rec: ffmpeg failed ({e}), JPEGs left in tmp",
                    True)
                out_path = tmpdir  # fallback: point user to temp dir
        else:
            # No ffmpeg — rename temp dir to something meaningful
            png_dir = os.path.join(self._record_dir, f"{base}_overlay_frames")
            try:
                os.rename(tmpdir, png_dir)
                tmpdir = None  # don't delete
                out_path = png_dir
            except Exception:
                out_path = tmpdir
            self.status_changed.emit(
                f"Surface REC: {n_frames} JPEGs → "
                f"{os.path.basename(out_path)}/ (no ffmpeg)", False)

        # Clean up temp dir (only if it wasn't renamed)
        if tmpdir is not None and os.path.isdir(tmpdir):
            import shutil as _shutil
            try:
                _shutil.rmtree(tmpdir, ignore_errors=True)
            except Exception:
                pass

        return out_path

    def _teardown_surface_pipeline(self) -> None:
        """Internal: force-stop surface recording (shutdown path)."""
        if self._surface_timer is not None:
            try:
                self._surface_timer.stop()
            except RuntimeError:
                pass
            self._surface_timer = None
        # Clean up temp dir without encoding
        tmpdir = self._surface_tmpdir
        if tmpdir is not None and os.path.isdir(tmpdir):
            import shutil as _shutil
            try:
                _shutil.rmtree(tmpdir, ignore_errors=True)
            except Exception:
                pass
        self._surface_tmpdir = None
        self._surface_base = None
        self._surface_ffmpeg_exe = None
        self._surface_frame_idx = 0

    def is_surface_recording(self) -> bool:
        return self._surface_timer is not None

    # ── restream branch (dynamic) ─────────────────────────────────────
    def set_restream_enabled(self, enabled: bool, ip: str, port: int):
        # If branch exists and same target → toggle valve (no rebuild).
        if self._net_branch is not None:
            target = (ip, int(port)) if (ip and port > 0 and port <= 65535) else None
            if not enabled:
                self._toggle_relay_valve(False)
                self._restream_target = None
                self.restream_state_changed.emit(False, "", 0)
                self.status_changed.emit("RESTREAM stopped", False)
                return
            elif target is not None and self._restream_target == target:
                self._toggle_relay_valve(True)
                self.restream_state_changed.emit(True, ip, int(port))
                self.status_changed.emit(f"RESTREAM → {ip}:{port}", False)
                return
            else:
                # IP/port changed — full rebuild
                self._remove_restream_branch_sync()

        if not enabled:
            self._restream_target = None
            self.restream_state_changed.emit(False, "", 0)
            self.status_changed.emit("RESTREAM stopped", False)
            return

        if not self._running:
            self.status_changed.emit("Start stream before restreaming", True)
            self.restream_state_changed.emit(False, "", 0)
            return

        if not ip or port <= 0 or port > 65535:
            self.status_changed.emit("RESTREAM: bad ip/port", True)
            self.restream_state_changed.emit(False, "", 0)
            self._restream_target = None
            return

        self._restream_target = (ip, int(port))
        self._add_restream_branch(ip, int(port))

    def _add_restream_branch(self, ip: str, port: int):
        try:
            queue = Gst.ElementFactory.make("queue", None)
            # ÖNEMLİ (25 Ağu revizyonu): leaky=downstream (2), leaky=0 DEĞİL.
            #
            # Eski varsayım "udpsink asla geri basınç yapmaz (fire-and-forget)
            # olduğundan bu kuyruk pratikte hiç dolmaz" YANLIŞ çıktı: multicast
            # hedefe (örn. 235.x.x.x) gönderirken ağ/switch tarafında IGMP
            # snooping/querier eksikse veya TTL/arayüz yanlışsa, çekirdeğin
            # gönderim tamponu dolabilir ve sendto() gerçekten YAVAŞLAYIP
            # BLOKE OLABİLİR. GstTee, bağlı olduğu pad'lere AYNI thread
            # içinde SIRAYLA push yaptığından, bu branch'teki kuyruk
            # (leaky=0 iken) dolup geri basınç uygularsa, tee'nin DISPLAY
            # dalına push'u da bloke olur → canlı görüntü donar (RESTREAM
            # sorunu, tüm sistemi kilitler).
            #
            # leaky=downstream ile: kuyruk dolduğunda (2 sn'lik pencere
            # aşılınca) EN ESKİ buffer'lar düşürülür, push ASLA bloke olmaz.
            # Bedeli: ağ gerçekten tıkanırsa RESTREAM çıktısında ara sıra
            # bozuk TS/GOP (sonraki IDR'a kadar) görülebilir — ama DISPLAY
            # branch'i bundan tamamen izole kalır ve asla donmaz. Canlı
            # operasyonel görüntünün kesintisizliği, uzak relay'in kusursuz
            # olmasından önceliklidir.
            queue.set_property("max-size-buffers", 0)
            queue.set_property("max-size-bytes", 0)
            queue.set_property("max-size-time", 2 * Gst.SECOND)
            queue.set_property("leaky", 2)  # 2 = downstream (drop, never block)

            # Valve: drop=False → relay açık.  IP/port değişmedikçe pipeline
            # yeniden kurulmaz; sadece valve.drop toggle yeterli.
            valve = Gst.ElementFactory.make("valve", None)
            valve.set_property("drop", False)

            # MTU-hizalama: tee'den gelen TS buffer'ları rastgele boyutta
            # olabilir; alignment=7 ile her buffer tam 7×188=1316 bayt olur =
            # tek UDP datagramı, IP fragmantasyonu ve parçalı kayıp yok.
            relay_parse = Gst.ElementFactory.make("tsparse", None)
            relay_parse.set_property("set-timestamps", True)
            try:
                relay_parse.set_property("alignment", 7)
            except Exception:
                pass  # eski GStreamer'da alignment yoksa yut

            sink = Gst.ElementFactory.make("udpsink", None)
            sink.set_property("host", ip)
            sink.set_property("port", port)
            sink.set_property("async", False)
            sink.set_property("sync", False)
            # Datagram başına tam 1316 bayt gönder (7 TS paketi, MTU-güvenli).
            try:
                sink.set_property("buffer-size", _UDP_BUFFER_SIZE)
            except Exception:
                pass

            # ── Multicast hedef (224.0.0.0–239.255.255.255) özel ayarları ──
            # Varsayılanlar (ttl-mc=1, loop=True) sadece unicast'te zararsız.
            # Multicast'te ttl-mc=1 paketin ilk hop'tan öteye gitmemesine,
            # loop=True ise host'un kendi gönderdiği grubu locale geri
            # almasına (IGMP snooping/querier eksik ağlarda flood riski)
            # yol açabilir.
            if _is_multicast(ip):
                try:
                    sink.set_property("ttl-mc", _MULTICAST_TTL)
                except Exception:
                    pass
                try:
                    sink.set_property("loop", False)
                except Exception:
                    pass
                if _MULTICAST_IFACE:
                    try:
                        sink.set_property("multicast-iface", _MULTICAST_IFACE)
                    except Exception:
                        pass

            self._pipeline.add(queue)
            self._pipeline.add(valve)
            self._pipeline.add(relay_parse)
            self._pipeline.add(sink)
            queue.link(valve)
            valve.link(relay_parse)
            relay_parse.link(sink)
            queue.sync_state_with_parent()
            valve.sync_state_with_parent()
            relay_parse.sync_state_with_parent()
            sink.sync_state_with_parent()

            tee_pad = self._tee.request_pad_simple("src_%u")
            if tee_pad is None or tee_pad.link(queue.get_static_pad("sink")) \
                    != Gst.PadLinkReturn.OK:
                self.status_changed.emit("RESTREAM link failed", True)
                try:
                    sink.set_state(Gst.State.NULL)
                    relay_parse.set_state(Gst.State.NULL)
                    valve.set_state(Gst.State.NULL)
                    queue.set_state(Gst.State.NULL)
                    self._pipeline.remove(sink)
                    self._pipeline.remove(relay_parse)
                    self._pipeline.remove(valve)
                    self._pipeline.remove(queue)
                    if tee_pad is not None:
                        self._tee.release_request_pad(tee_pad)
                except Exception:
                    pass
                self.restream_state_changed.emit(False, "", 0)
                return

            self._net_branch = (tee_pad, queue, valve, relay_parse, sink)
            self.restream_state_changed.emit(True, ip, port)
            self.status_changed.emit(f"RESTREAM → {ip}:{port}", False)
        except Exception as e:
            self.status_changed.emit(f"RESTREAM error: {e}", True)
            self.restream_state_changed.emit(False, "", 0)

    def _toggle_relay_valve(self, enabled: bool):
        """Quick relay toggle via valve.drop — no pipeline rebuild needed.

        Only works when the branch already exists. For IP/port changes,
        use set_restream_enabled() which does a full teardown/rebuild.
        """
        if self._net_branch is None:
            return
        # branch tuple: (tee_pad, queue, valve, relay_parse, sink)
        valve = self._net_branch[2]
        try:
            valve.set_property("drop", not enabled)
        except Exception:
            pass

    def _remove_restream_branch_sync(self):
        if self._net_branch is None:
            return
        tee_pad, queue, valve, relay_parse, sink = self._net_branch
        self._net_branch = None
        try:
            tee_pad.unlink(queue.get_static_pad("sink"))
            self._tee.release_request_pad(tee_pad)
            sink.set_state(Gst.State.NULL)
            relay_parse.set_state(Gst.State.NULL)
            valve.set_state(Gst.State.NULL)
            queue.set_state(Gst.State.NULL)
            self._pipeline.remove(sink)
            self._pipeline.remove(relay_parse)
            self._pipeline.remove(valve)
            self._pipeline.remove(queue)
        except Exception as e:
            print(f"[VideoManager] net sync teardown: {e}", file=sys.stderr)