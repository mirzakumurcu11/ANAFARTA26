"""
VehicleLink — standalone direct MAVLink link to the aircraft (replaces the
Mission Planner bridge).

Old architecture:  Aircraft --MAVLink--> Mission Planner --JSON/UDP--> PyQt
New architecture:  Aircraft --MAVLink/UDP--> VehicleLink --(EventBus)--> PyQt

VehicleLink is a drop-in peer of the old `UdpListener` own-telemetry path plus the
Mission-Planner half of `UnifiedBroadcaster`.  It speaks to the *exact same*
EventBus signals so the rest of the UI is unchanged:

  IN  : decoded MAVLink telemetry  -> state.set_own_aircraft() + own_aircraft_updated
        mission download           -> waypoints_updated
        STATUSTEXT                 -> statustext
        heartbeat presence/timeout -> link_changed
  OUT : event_bus.mp_command_send(dict) -> encoded MAVLink command / mission op

Threading:
  * One RX thread owns recv_match() and dispatches every inbound message.  It
    fills the OwnAircraft accumulator (emitted ~10 Hz), the mission request/ack
    queues, and the mission-download buffer.
  * Simple commands (arm/mode/speed/alt) send directly; every conn.mav.* send is
    guarded by a Lock (the seq counter / send buffer is shared).
  * Multi-step ops (read_wp / upload_mission / go_wp) run in short-lived worker
    threads that coordinate with the RX thread via thread-safe queues — never on
    the Qt main thread.
  * Qt marshals signal emissions from these threads to the main thread via queued
    connections (same pattern the old UdpListener used).
"""

from __future__ import annotations

import dataclasses
import math
import select
import socket
import threading
import time
from collections import deque
from typing import Optional

from PyQt6.QtCore import QObject, pyqtSignal

from app_state import AppState
from data_types import OwnAircraft
from event_bus import EventBus
from hud_constants import VIBE_RED_THRESH

try:
    from pymavlink import mavutil
    _HAVE_MAVLINK = True
except Exception:  # pragma: no cover - pymavlink should be installed
    mavutil = None
    _HAVE_MAVLINK = False

# ── SYS_STATUS sensor-health chain, in Mission Planner's exact priority
# order with MP's exact warning strings (CurrentState.cs ~L2963). MP surfaces
# only ONE sensor warning at a time (single messageHigh, highest priority);
# we mirror that. Built defensively via getattr so a dialect missing a
# constant simply skips that entry.
_SENSOR_HEALTH_CHAIN = []
_PREARM_BIT = 0
_MOTOR_BIT = 0
if _HAVE_MAVLINK:
    _M = mavutil.mavlink
    for _attr, _label in (
        ("MAV_SYS_STATUS_SENSOR_GPS", "Bad GPS Health"),
        ("MAV_SYS_STATUS_SENSOR_3D_GYRO", "Bad Gyro Health"),
        ("MAV_SYS_STATUS_SENSOR_3D_ACCEL", "Bad Accel Health"),
        ("MAV_SYS_STATUS_SENSOR_3D_MAG", "Bad Compass Health"),
        ("MAV_SYS_STATUS_SENSOR_ABSOLUTE_PRESSURE", "Bad Baro Health"),
        ("MAV_SYS_STATUS_SENSOR_LASER_POSITION", "Bad LiDAR Health"),
        ("MAV_SYS_STATUS_SENSOR_OPTICAL_FLOW", "Bad OptFlow Health"),
        ("MAV_SYS_STATUS_SENSOR_VISION_POSITION", "Bad Vision Position"),
        ("MAV_SYS_STATUS_TERRAIN", "Bad or No Terrain Data"),
        ("MAV_SYS_STATUS_GEOFENCE", "Geofence Breach"),
        ("MAV_SYS_STATUS_AHRS", "Bad AHRS"),
        ("MAV_SYS_STATUS_SENSOR_RC_RECEIVER", "NO RC Receiver"),
        ("MAV_SYS_STATUS_SENSOR_BATTERY", "Bad Battery"),
        ("MAV_SYS_STATUS_SENSOR_PROXIMITY", "Bad Proximity"),
        ("MAV_SYS_STATUS_SENSOR_SATCOM", "Bad SatCom"),
        ("MAV_SYS_STATUS_SENSOR_DIFFERENTIAL_PRESSURE", "Bad Airspeed Health"),
    ):
        _bit = getattr(_M, _attr, None)
        if _bit:
            _SENSOR_HEALTH_CHAIN.append((_bit, _label))
    _PREARM_BIT = getattr(_M, "MAV_SYS_STATUS_PREARM_CHECK", 0) or 0
    _MOTOR_BIT = getattr(_M, "MAV_SYS_STATUS_SENSOR_MOTOR_OUTPUTS", 0) or 0


class VehicleLink(QObject):
    """Direct MAVLink connection to the aircraft over a user-supplied link string."""

    # Mirror of event_bus.link_changed for any local listeners.
    link_changed = pyqtSignal(bool)
    error_occurred = pyqtSignal(str)
    # ── Discovered devices on the link (Mission Planner cihaz listesi gibi) ──
    # Aynı hattan gelen her sysid için: {"sysid": int, "compid": int,
    # "type": str}.  UI hedef-seçim combo'sunu doldurmak için kullanılır.
    sysids_updated = pyqtSignal(list)

    HEARTBEAT_TIMEOUT = 5.0      # s without a vehicle HEARTBEAT -> link lost
    #  ArduPilot HEARTBEAT ~1 Hz; telsiz/UDP jitter'ında 2-3 heartbeat kaybı
    #  normaldir. 3 sn çok agresifti (sahte kopma). 5 sn daha toleranslı.
    EMIT_INTERVAL = 0.1          # own_aircraft_updated emit throttle (10 Hz)
    DEBUG_INTERVAL = 1.0         # mp_json_in_text telemetry summary throttle (1 Hz)

    def __init__(
        self,
        state: AppState,
        event_bus: EventBus,
        conn_string: str = "udpin:0.0.0.0:14550",
        gcs_sysid: int = 255,
        parent=None,
    ):
        super().__init__(parent)
        self.state = state
        self.event_bus = event_bus
        self.conn_string = conn_string
        self.gcs_sysid = int(gcs_sysid)
        self._baud = 0   # 0 = use pymavlink default (115200)

        # ── Hedef araç seçimi (aynı hattaki farklı sysid'ler arasından) ──
        # None = Otomatik (ilk ARAÇ heartbeat'ine kilitlen). int = yalnız o
        # sysid'in telemetrisini işle; diğer tüm cihazlar (tracker, başka
        # uçak, GCS) yok sayılır → haritada zıplama olmaz.
        _saved_target = int(getattr(state, "mav_target_system", 0) or 0)
        self._selected_sysid: Optional[int] = _saved_target or None
        # Hat üzerinde görülen cihazlar: sysid -> {"sysid","compid","type","last"}
        self._seen: dict = {}
        self._last_prune = 0.0
        self.DEVICE_STALE_SEC = 8.0   # bu süre heartbeat görülmeyen cihaz listeden düşer

        self._conn = None
        self._send_lock = threading.Lock()   # guards all conn.mav.* sends
        self._rx_thread: Optional[threading.Thread] = None
        self._running = False
        self._connected = False
        self._streams_requested = False

        self._last_hb = 0.0
        self._last_target_rx = 0.0  # kilitli araçtan gelen SON mesaj (herhangi tip)
        self._last_emit = 0.0
        self._last_debug = 0.0
        self._last_data = 0.0   # son MAVLink mesajı zamanı (No Data uyarısı için)
        self._no_data_warned = False

        # ── Link quality (Mission Planner ile birebir aynı) ──────────────
        # MP:  her 5 sn'de decay 0.8, seq gap = lost, her paket = notlost.
        # Sinyal = notlost / (notlost + lost) * 100
        self._pkt_ok = 0.0          # packetsnotlost (decayed)
        self._pkt_lost = 0.0        # packetslost (decayed)
        self._pkt_decay_ts = 0.0    # son 5 sn decay zamanı
        self._pkt_seq_last = {}     # (sysid,compid) → son seq
        self._link_quality = 100.0

        # ── OwnAircraft accumulator (built up from several MAVLink msgs) ──
        self._acc = OwnAircraft()
        self._amsl_alt = 0.0   # uçağın güncel MSL irtifası (m) — DO_SET_HOME için

        # ── Mission protocol coordination (filled by the RX thread) ──────
        self._mission_req_q: deque = deque()          # seqs requested by vehicle (upload)
        self._mission_ack = {"ack": None}             # MISSION_ACK type (upload)
        self._dl = {"count": None, "items": {}}       # download buffer
        self._upload_cancel = threading.Event()       # kullanıcı iptal sinyali
        self._upload_lock = threading.Lock()          # aynı anda tek upload

        # ── Health/warning edge-detection state (center-screen HUD msgs) ──
        # Edge-triggered: only emits the moment a problem *newly* appears.
        # Must be seeded with the first real reading, otherwise ~0 = all-1s
        # in Python two's complement → every sensor is flagged as bad on
        # the very first SYS_STATUS (false "Bad X Health" spam).
        self._prev_unhealthy_sensors: Optional[int] = None
        self._prev_ekf_bad: Optional[set] = None
        self._prev_vibe_bad: Optional[bool] = None
        self._prev_internal_err = False

        # ── Active-warning refresh (keeps HUD messages alive) ─────────
        # While a condition persists, we re-emit the warning every
        # WARNING_REFRESH_INTERVAL seconds so the HUD's time-based expiry
        # never drops it.  When the condition resolves, re-emission stops
        # and the message naturally fades after the HUD's ~8 s timeout.
        self._active_warnings: set = set()      # warning text strings currently active
        self._last_warning_refresh = 0.0
        self.WARNING_REFRESH_INTERVAL = 3.0      # re-emit active warnings every 3 s
        self._last_vibe_warn = 0.0

        # ── Raw MAVLink output forwarding (byte-perfect UDP passthrough,
        # independent of the YKI JSON broadcaster).
        # Socket is bound once (ephemeral port) so destination GCSes can
        # reply to the source port — enabling bidirectional command bridge.
        # Non-blocking for synchronous read-after-write (matches MP's
        # ProcessMirrorStream pattern).
        self._out_sock: Optional[socket.socket] = None
        self._out_sock_lock = threading.Lock()  # guards _out_sock create/send/recv

    # ── public API ───────────────────────────────────────────────────────

    @property
    def is_connected(self) -> bool:
        return self._connected

    def set_conn_string(self, conn_string: str, gcs_sysid: Optional[int] = None, baud: int = 0) -> None:
        """Reconnect with a new link string (called from the Communication UI)."""
        self.conn_string = conn_string
        self._baud = int(baud) if baud and baud > 0 else 0
        if gcs_sysid is not None:
            self.gcs_sysid = int(gcs_sysid)
        self.restart()

    def set_target_sysid(self, sysid: Optional[int]) -> None:
        """Kilitlenilecek araç sysid'sini seç (UI hedef combo'sundan çağrılır).

        None / 0 = Otomatik (ilk gelen ARAÇ heartbeat'ine kilitlen).
        >0        = yalnız o sysid'in telemetrisini işle.

        Bağlantı yeniden kurulmaz — mevcut hat üzerinde canlı olarak hedef
        değiştirilir: eski kilit bırakılır, biriktirilen telemetri sıfırlanır,
        seçilen aracın bir sonraki heartbeat'inde yeni kilit oturur."""
        new_sel = int(sysid) if sysid else None
        if new_sel == self._selected_sysid:
            return
        self._selected_sysid = new_sel
        # Mevcut kilidi bırak → RX thread bir sonraki uygun heartbeat'te
        # yeni hedefe kilitlenip akışları yeniden ister (target_system tek
        # attribute yazımı = atomik, thread-safe).  Accumulator'ı sıfırlamıyoruz
        # ki geçiş anında harita (0,0)'a zıplamasın — yeni aracın telemetrisi
        # alanları kademeli olarak üzerine yazar.  Bağlantı durumu da elle
        # düşürülmez; seçilen araç yoksa heartbeat-timeout zaten devreye girer.
        conn = self._conn
        if conn is not None:
            conn.target_system = 0
            conn.target_component = 0
        self._streams_requested = False

    def _active_target(self) -> Optional[int]:
        """Şu an kilitli olduğumuz araç sysid'si (yoksa None)."""
        conn = self._conn
        if conn is None:
            return None
        ts = int(getattr(conn, "target_system", 0) or 0)
        return ts or None

    # ── device discovery (hat üzerindeki sysid'leri topla) ─────────────────

    @staticmethod
    def _mav_type_name(type_id: int) -> str:
        """MAV_TYPE_* sabitini kısa okunur etikete çevir (ör. 1 -> FIXED_WING)."""
        try:
            e = mavutil.mavlink.enums["MAV_TYPE"].get(int(type_id))
            if e is not None:
                return e.name.replace("MAV_TYPE_", "")
        except Exception:
            pass
        return f"TYPE {int(type_id)}"

    # Otopilot komponenti — bir aracın "asıl" tipini (FIXED_WING vb.) bu belirler.
    _COMP_AUTOPILOT1 = 1  # MAV_COMP_ID_AUTOPILOT1

    def _note_device(self, msg, now: float) -> None:
        """Bir heartbeat'ten cihazı kaydet; liste değişirse UI'ya yayınla.

        Bir sysid'in birden fazla komponenti olabilir (otopilot + ADS-B alıcısı
        + gimbal…), her biri kendi tipiyle heartbeat atar.  Combo'da sysid başına
        TEK giriş gösteririz ve etiketi OTOPİLOT komponentiyle sabitleriz —
        aksi halde etiket 'SYS1 · FIXED_WING ↔ ADSB' arasında titriyordu."""
        src = int(msg.get_srcSystem())
        if src == self.gcs_sysid:
            return  # kendimizi listeleme
        comp = int(msg.get_srcComponent())
        is_ap = (comp == self._COMP_AUTOPILOT1)
        type_str = self._mav_type_name(getattr(msg, "type", 0))

        prev = self._seen.get(src)
        if prev is None:
            # İlk kez görülen sysid — ne tip görülürse onunla başla.
            self._seen[src] = {
                "sysid": src, "compid": comp, "type": type_str,
                "last": now, "ap_seen": is_ap,
            }
            self._emit_sysids()
            return

        prev["last"] = now  # canlılık (prune için) her komponentle tazelenir
        # Otopilot tipini bir kez kilitlediysek, ikincil komponentler (ADS-B,
        # gimbal…) etiketi DEĞİŞTİRMESİN → titreme biter.
        if prev.get("ap_seen") and not is_ap:
            return
        # Otopilot heartbeat'i geldiyse etiketi ona göre sabitle; yoksa henüz
        # otopilot görülmediği için ilk görülen tipi koru.
        if is_ap:
            prev["ap_seen"] = True
            prev["compid"] = comp
            if prev["type"] != type_str:
                prev["type"] = type_str
                self._emit_sysids()

    def _prune_devices(self, now: float) -> None:
        """Uzun süredir heartbeat görülmeyen cihazları listeden düşür."""
        if now - self._last_prune < 1.0:
            return
        self._last_prune = now
        stale = [s for s, d in self._seen.items()
                 if now - d.get("last", 0.0) > self.DEVICE_STALE_SEC]
        if stale:
            for s in stale:
                self._seen.pop(s, None)
            self._emit_sysids()

    def _emit_sysids(self) -> None:
        devices = [
            {"sysid": d["sysid"], "compid": d["compid"], "type": d["type"]}
            for d in sorted(self._seen.values(), key=lambda x: x["sysid"])
        ]
        try:
            self.sysids_updated.emit(devices)
        except Exception:
            pass

    def start(self) -> None:
        if self._running:
            return
        if not _HAVE_MAVLINK:
            self.error_occurred.emit("pymavlink yüklü değil (pip install pymavlink)")
            return
        self._running = True
        self._streams_requested = False
        self._rx_thread = threading.Thread(target=self._rx_loop, daemon=True, name="VehicleLinkRx")
        self._rx_thread.start()

    def stop(self) -> None:
        self._running = False
        conn = self._conn
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        if self._rx_thread and self._rx_thread.is_alive() and \
                threading.current_thread() is not self._rx_thread:
            self._rx_thread.join(timeout=1.5)
        self._rx_thread = None
        self._conn = None
        # ── Reset all per-connection state for a clean reconnect ──────
        self._streams_requested = False
        self._last_hb = 0.0
        self._last_target_rx = 0.0
        self._last_emit = 0.0
        self._last_debug = 0.0
        self._last_data = 0.0
        self._no_data_warned = False
        self._acc = OwnAircraft()
        self._amsl_alt = 0.0
        self._mission_req_q.clear()
        self._mission_ack = {"ack": None}
        self._dl = {"count": None, "items": {}}
        self._pkt_ok = 0.0
        self._pkt_lost = 0.0
        self._pkt_decay_ts = 0.0
        self._pkt_seq_last.clear()
        self._link_quality = 100.0
        self._upload_cancel.clear()
        self._prev_unhealthy_sensors = None
        self._prev_ekf_bad = None
        self._prev_vibe_bad = None
        self._last_vibe_warn = 0.0
        self._active_warnings.clear()
        self._last_warning_refresh = 0.0
        # Keşfedilen cihaz listesini temizle (seçili hedef KORUNUR — bir sonraki
        # bağlantıda aynı sysid'e otomatik kilitlensin diye _selected_sysid'e
        # dokunulmaz). UI combo'su boşalsın diye boş liste yayınla.
        self._seen.clear()
        self._last_prune = 0.0
        self._emit_sysids()
        if self._out_sock is not None:
            try:
                self._out_sock.close()
            except Exception:
                pass
            self._out_sock = None
        # Out RX thread will exit on next recvfrom (socket closed) or
        # _running=False check.
        self._set_connected(False)

    def restart(self) -> None:
        """Always stop + start unconditionally — was_running is unreliable
        because stop() already sets _running=False."""
        self.stop()
        # Only start if we have a non-empty conn_string set.
        if self.conn_string:
            self.start()

    # shutdown-registry compatibility (registry probes close/cleanup/stop)
    def close(self) -> None:
        self.stop()

    def cleanup(self) -> None:
        self.stop()

    # ── connection / link state ───────────────────────────────────────────

    def _set_connected(self, value: bool) -> None:
        if value == self._connected:
            return
        self._connected = value
        self.link_changed.emit(value)
        try:
            self.event_bus.link_changed.emit(value)
        except Exception:
            pass
        try:
            if value:
                self.event_bus.interface_log.emit(6, "Uçağa bağlandı")
            else:
                self.event_bus.interface_log.emit(4, "Uçak bağlantısı koptu")
        except Exception:
            pass

    def _rx_loop(self) -> None:
        try:
            kwargs = dict(
                source_system=self.gcs_sysid,
                autoreconnect=True,
            )
            if self._baud > 0:
                kwargs["baud"] = self._baud
            self._conn = mavutil.mavlink_connection(self.conn_string, **kwargs)
        except Exception as e:
            self.error_occurred.emit(f"MAVLink bağlantısı kurulamadı ({self.conn_string}): {e}")
            self._running = False
            self._set_connected(False)
            return

        # ── Soket RX tamponunu büyüt (Mission Planner'ın yaptığı gibi) ──────
        # Yoğun telemetri (10-15 Hz) + OUT yönlendirme sırasında RX thread anlık
        # gecikirse çekirdeğin varsayılan (küçük) UDP tamponu taşar ve paket
        # düşer.  Seyrek 1 Hz'lik HEARTBEAT istatistiksel olarak en çok düşen
        # paket olur → 5 sn'lik timeout tetiklenip "kop-bağlan" (flapping)
        # yapardı.  Tamponu 4 MB'a çıkarmak bu kaybı önler.  (Serial'de port bir
        # pyserial nesnesidir; setsockopt'u olmadığından hasattr ile atlanır.)
        try:
            _sock = getattr(self._conn, "port", None)
            if _sock is not None and hasattr(_sock, "setsockopt"):
                _sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
        except Exception:
            pass

        last_hb_sent = 0.0
        while self._running:
            now = time.time()

            # GCS heartbeat ~1 Hz (so the autopilot knows a GCS is present)
            if now - last_hb_sent > 1.0:
                self._send_gcs_heartbeat()
                last_hb_sent = now

            # Keşfedilen cihaz listesini periyodik olarak temizle (heartbeat'i
            # kesilen sysid'ler UI combo'sundan düşsün).
            self._prune_devices(now)

            # ── Link-lost monitörü ─────────────────────────────────────────
            # Canlılık ölçütü: kilitli araçtan gelen HERHANGİ mesaj (sadece
            # 1 Hz HEARTBEAT değil).  Böylece heartbeat kaybolup pozisyon/
            # attitude akmaya devam ederken hat DÜŞMEZ (eski davranış 5 sn'lik
            # heartbeat boşluğunda "kop-bağlan" yapıyordu).  Kilitli araçtan
            # gerçekten hiç mesaj gelmediğinde (gerçek kopma) tetiklenir.
            if self._connected and self._last_target_rx > 0 and \
                    (now - self._last_target_rx) > self.HEARTBEAT_TIMEOUT:
                # Teşhis: son heartbeat ve son telemetri boşluklarını yaz.
                # data_gap küçük + hb_gap büyükse → hat sağlam ama heartbeat
                # bize ulaşmıyor (mavproxy/mavrouter köprüsü / sysid).
                try:
                    hb_gap = now - self._last_hb if self._last_hb else -1.0
                    data_gap = now - self._last_data if self._last_data else -1.0
                    self.event_bus.interface_log.emit(
                        4, f"Link kaybı: hedef {self._active_target()} "
                           f"{now - self._last_target_rx:.1f}s sessiz "
                           f"(son HB {hb_gap:.1f}s, son veri {data_gap:.1f}s önce)"
                    )
                except Exception:
                    pass
                self._streams_requested = False
                if self._conn is not None:
                    self._conn.target_system = 0
                    self._conn.target_component = 0
                self._set_connected(False)

            # ── "No Data" warning (Mission Planner style) ──────────
            # If connected but no MAVLink message received for >= 5 s,
            # emit a red STATUSTEXT warning.  Only warns once per gap;
            # resets when data resumes.
            _NO_DATA_SEC = 5.0
            if self._connected and self._last_data > 0 and (now - self._last_data) > _NO_DATA_SEC:
                if not self._no_data_warned:
                    self._no_data_warned = True
                    try:
                        gap = int(now - self._last_data)
                        self.event_bus.statustext.emit(
                            2, f"WARNING  No Data for {gap} seconds"
                        )
                    except Exception:
                        pass

            try:
                msg = self._conn.recv_match(blocking=True, timeout=0.5)
            except Exception:
                msg = None
            if msg is None:
                continue

            # Valid message received — reset no-data state.
            self._last_data = now
            self._no_data_warned = False

            # ── Link quality: MP ile birebir ──
            try:
                sysid = int(msg.get_srcSystem())
                compid = int(msg.get_srcComponent())
                # Yalnız KİLİTLİ aracın paketlerini say — başka cihazların
                # (tracker, diğer pixhawk) ayrı seq akışı sinyal kalitesini
                # bozmasın.  Kilit yoksa (henüz latch olmadıysa) sayma.
                _lq_target = self._active_target()
                if _lq_target is not None and sysid == _lq_target:
                    hdr = getattr(msg, '_header', None)
                    seq = int(getattr(hdr, 'seq', getattr(msg, '_seq', -1)))
                    key = (sysid, compid)
                    # Her 5 sn'de 0.8 decay (MP: packetlosttimer.AddSeconds(5))
                    if now - self._pkt_decay_ts >= 5.0:
                        self._pkt_decay_ts = now
                        self._pkt_ok *= 0.8
                        self._pkt_lost *= 0.8
                    if seq >= 0 and key in self._pkt_seq_last:
                        last_seq = self._pkt_seq_last[key]
                        expected = (last_seq + 1) % 0x100
                        # MP: packetSeqNo != expected && packetSeqNo != recvpacketcount
                        if seq != expected and seq != last_seq:
                            if seq < (last_seq + 1):
                                num_lost = 0x100 - expected + seq
                            else:
                                num_lost = seq - expected
                            self._pkt_lost += num_lost
                    self._pkt_ok += 1
                    self._pkt_seq_last[key] = seq
                    denom = self._pkt_ok + self._pkt_lost
                    if denom > 0:
                        self._link_quality = min(100.0, self._pkt_ok / denom * 100.0)
            except Exception:
                pass

            try:
                self._forward_raw(msg)
            except Exception:
                pass

            try:
                self._handle_msg(msg, time.time())
            except Exception:
                continue

    def _send_gcs_heartbeat(self) -> None:
        if self._conn is None:
            return
        try:
            with self._send_lock:
                self._conn.mav.heartbeat_send(
                    mavutil.mavlink.MAV_TYPE_GCS,
                    mavutil.mavlink.MAV_AUTOPILOT_INVALID,
                    0, 0, 0,
                )
        except Exception:
            pass

    def _forward_raw(self, msg) -> None:
        """Ham MAVLink mesaj byte'larini state.output_destinations'daki her
        aktif hedefe UDP ile byte-perfect ilet.

        Mission Planner'in ProcessMirrorStream'i gibi: once telemetriyi
        gonder, hemen ardindan non-blocking okuma yap, gelen komutlari
        ucaga ilet.  Tek thread, senkron — MP ile birebir ayni mimari."""
        dests = self.state.output_destinations
        if not dests:
            return
        try:
            raw = msg.get_msgbuf()
        except Exception:
            return
        with self._out_sock_lock:
            if self._out_sock is None:
                try:
                    self._out_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    self._out_sock.setblocking(False)
                    self._out_sock.bind(("", 0))
                except Exception:
                    return
            # Forward path: telemetriyi tum aktif hedeflere gonder
            for d in dests:
                if not d.get("enabled", True):
                    continue
                ip = d.get("ip")
                port = d.get("port")
                if not ip or not port:
                    continue
                try:
                    self._out_sock.sendto(raw, (ip, int(port)))
                except Exception:
                    pass

            # Reverse path: OUT'tan gelen komutlari ucaga ilet
            # MP'nin ProcessMirrorStream'inde oldugu gibi non-blocking
            # okuma — select() ile veri var mi kontrol edilir.
            try:
                while select.select([self._out_sock], [], [], 0)[0]:
                    try:
                        data, _addr = self._out_sock.recvfrom(4096)
                    except (BlockingIOError, socket.timeout):
                        break
                    if not data:
                        break
                    self._bridge_forward(data)
            except Exception:
                pass

    def _bridge_forward(self, raw: bytes) -> None:
        """OUT hedefinden gelen ham MAVLink byte'larini ucaga ilet.
        Komut filtresi: command_enabled=False ise sadece HEARTBEAT ve
        guvenli mesajlar iletilir."""
        cmd_enabled = any(d.get("command_enabled", False)
                          for d in self.state.output_destinations)
        if not cmd_enabled:
            msgid = self._msgid_from_bytes(raw)
            if msgid != self._MAVLINK_MSG_ID_HEARTBEAT and msgid in self._BLOCKED_MSG_IDS:
                return
        conn = self._conn
        if conn is None:
            return
        try:
            with self._send_lock:
                conn.write(raw)
        except Exception:
            pass

    # ── Out socket reverse-path helpers ──────────────────────────────────

    _MAVLINK_MSG_ID_HEARTBEAT = 0

    _BLOCKED_MSG_IDS = frozenset({
        11,   # SET_MODE
        44,   # MISSION_COUNT             (mission yazma — uçağa yeni görev)
        73,   # MISSION_ITEM_INT          (mission yazma)
        76,   # COMMAND_LONG (MAV_CMD)
        77,   # COMMAND_INT
        110,  # FILE_TRANSFER_PROTOCOL
        183,  # GPS_RTCM_DATA (injection)
        300,  # MISSION_WRITE_PARTIAL_LIST
        # NOT: OKUMA işlemleri bloklanmaz (uçak durumunu DEĞİŞTİRMEZ, sadece cevap tetikler):
        #      PARAM_REQUEST_READ (20), PARAM_REQUEST_LIST (21),
        #      MISSION_REQUEST_LIST (43), MISSION_REQUEST_INT (51), MISSION_REQUEST (40).
        #      YKI command kapalıyken bile param/waypoint OKUYABİLMELİ (VARSAYILAN/seed).
    })

    @staticmethod
    def _msgid_from_bytes(data: bytes) -> int:
        """Extract MAVLink message ID from raw bytes (v1 or v2 header)."""
        if len(data) < 6:
            return -1
        if data[0] == 0xFE:   # MAVLink v1: msgid at byte 5
            return data[5]
        if data[0] == 0xFD:   # MAVLink v2: msgid at bytes 7-9 (uint24 LE)
            if len(data) < 10:
                return -1
            return data[7] | (data[8] << 8) | (data[9] << 16)
        return -1

    # ── inbound dispatch ──────────────────────────────────────────────────

    def _handle_msg(self, msg, now: float) -> None:
        t = msg.get_type()

        if t == "HEARTBEAT":
            self._handle_heartbeat(msg, now)
            return

        # ── sysid filtresi: yalnız KİLİTLİ araçtan gelen telemetriyi işle ──
        # Aynı UDP/TCP/serial hattından (mavproxy/mavrouter köprüsü, anten
        # tracker, başka pixhawk) farklı sysid'li mesajlar akabilir.  Bunları
        # ortak accumulator'a yazmak haritada uçak<->tracker zıplamasına yol
        # açıyordu.  Heartbeat dışındaki her mesajı hedef sysid'e göre süz.
        target = self._active_target()
        if target is None:
            return  # henüz bir araca kilitlenmedik
        try:
            if int(msg.get_srcSystem()) != target:
                return  # başka bir cihaz — yok say
            # Ayrıca yalnız OTOPİLOT komponentinden (kilitli target_component =
            # compid 1) gelen mesajları işle.  Aynı sysid'deki ADS-B / companion /
            # gimbal kendi mesajlarını gönderebilir; bir companion'ın kendi
            # GLOBAL_POSITION_INT'i gibi nadir bir paket araç durumunu
            # kirletmesin.  (target_component henüz 0 ise compid'e bakma.)
            tgt_comp = int(getattr(self._conn, "target_component", 0) or 0)
            if tgt_comp and int(msg.get_srcComponent()) != tgt_comp:
                return  # aynı araçta başka komponent — yok say
        except Exception:
            return

        # Kilitli araçtan HERHANGİ bir mesaj = hat canlı.  Bağlantı canlılığını
        # yalnız 1 Hz HEARTBEAT'e değil, bu yüksek hızlı telemetriye de bağlarız
        # (aşağıdaki timeout monitörü _last_target_rx'i kullanır) — böylece
        # heartbeat kaybolsa bile pozisyon/attitude akarken hat düşmez.
        self._last_target_rx = now

        if t == "GLOBAL_POSITION_INT":
            self._acc.lat = msg.lat / 1e7
            self._acc.lon = msg.lon / 1e7
            self._acc.alt = msg.relative_alt / 1000.0   # home'a göre (gösterim)
            self._amsl_alt = msg.alt / 1000.0           # MSL (DO_SET_HOME için)
            self._acc.heading = (msg.hdg / 100.0) % 360.0 if msg.hdg != 65535 else self._acc.heading
            self._maybe_emit(now)
            return
        if t == "ATTITUDE":
            self._acc.roll = math.degrees(msg.roll)
            self._acc.pitch = math.degrees(msg.pitch)
            self._acc.yaw = math.degrees(msg.yaw) % 360.0
            self._maybe_emit(now)
            return
        if t == "VFR_HUD":
            self._acc.airspeed = msg.airspeed
            self._acc.groundspeed = msg.groundspeed
            self._acc.climb = msg.climb
            self._acc.throttle = float(msg.throttle)
            self._acc.heading = msg.heading % 360.0
            self._maybe_emit(now)
            return
        if t == "WIND":  # ArduPilot
            self._acc.wind_dir = msg.direction % 360.0
            self._acc.wind_speed = msg.speed
            return
        if t == "SYS_STATUS":
            self._acc.battery_voltage = msg.voltage_battery / 1000.0 if msg.voltage_battery != 65535 else 0.0
            self._acc.battery_current = msg.current_battery / 100.0 if msg.current_battery != -1 else 0.0
            self._acc.battery_remaining = float(msg.battery_remaining) if msg.battery_remaining != -1 else 0.0
            # CPU load (0-1000 → %). HUD shows "CPU" warning at >= 100 %.
            self._acc.cpu_load = float(msg.load) / 10.0
            self._check_sensor_health(msg)
            return
        if t == "GPS_RAW_INT":
            self._acc.gps_fix_type = int(msg.fix_type)
            self._acc.satellites_visible = int(msg.satellites_visible)
            # Course over ground (cog: cdeg, 65535 = unknown) → heading tape
            if msg.cog != 65535:
                self._acc.ground_course = float(msg.cog) / 100.0
            if getattr(msg, "eph", 65535) != 65535:
                self._acc.gps_hdop = float(msg.eph) / 100.0
            return
        if t == "SYSTEM_TIME":
            # MP: date1 = new DateTime(1970,1,1,0,0,0,Utc).AddMilliseconds(time_unix_usec/1000)
            tus = float(getattr(msg, "time_unix_usec", 0) or 0)
            # Geçerli Unix epoch: 2001-09-09 = 1e9 saniye = 1e15 mikrosaniye
            if tus >= 1_000_000_000_000_000:
                self._acc.gps_time = tus / 1_000_000.0
            return
        if t == "HOME_POSITION":
            self._acc.home_lat = float(msg.latitude) / 1e7
            self._acc.home_lon = float(msg.longitude) / 1e7
            self._acc.home_alt = float(msg.altitude) / 1000.0
            return
        if t == "NAV_CONTROLLER_OUTPUT":
            self._acc.dist_to_wp = float(msg.wp_dist)
            self._acc.nav_roll = float(msg.nav_roll)
            self._acc.nav_pitch = float(msg.nav_pitch)
            # Cross-track error (m) → top-left xtrack indicator; nav_bearing
            # (deg) → target-heading marker on the heading tape.
            self._acc.xtrack_error = float(msg.xtrack_error)
            self._acc.target_heading = float(msg.nav_bearing) % 360.0
            # ── Target alt/airspeed — mirrors Mission Planner's
            # CurrentState.cs: target = target*0.5 + round(current+error)*0.5
            alt_error = float(msg.alt_error)
            aspd_error = float(msg.aspd_error) / 100.0
            self._acc.target_alt = self._acc.target_alt * 0.5 + round(self._acc.alt + alt_error, 0) * 0.5
            base_speed = self._acc.airspeed if self._acc.airspeed else self._acc.groundspeed
            self._acc.target_speed = self._acc.target_speed * 0.5 + round(base_speed + aspd_error, 0) * 0.5
            return
        if t == "VIBRATION":
            self._acc.vibex = float(msg.vibration_x)
            self._acc.vibey = float(msg.vibration_y)
            self._acc.vibez = float(msg.vibration_z)
            self._check_vibe_warning(now)
            return
        if t == "EKF_STATUS_REPORT":
            self._acc.ekf_status = max(
                float(msg.velocity_variance), float(msg.pos_horiz_variance),
                float(msg.pos_vert_variance), float(msg.compass_variance),
                float(msg.terrain_alt_variance),
            )
            self._check_ekf_warnings(msg)
            return
        if t == "MISSION_CURRENT":
            self._acc.wp_no = int(msg.seq)
            self._maybe_emit(now)
            return
        if t == "STATUSTEXT":
            text = msg.text.decode("utf-8", "ignore") if isinstance(msg.text, (bytes, bytearray)) else str(msg.text)
            sev = int(msg.severity)
            try:
                self.event_bus.statustext.emit(sev, text)
            except Exception:
                pass
            # ── Detect FAILSAFE from STATUSTEXT ─────────────────────
            # ArduPilot sends "FAILSAFE 0x..." via STATUSTEXT when a
            # failsafe triggers.  Set the flag so the HUD banner shows.
            if "FAILSAFE" in text.upper():
                self._acc.failsafe = True
                # Also emit as interface_log so it appears in the
                # ARAYÜZ panel with the reason text.
                try:
                    self.event_bus.interface_log.emit(sev, text)
                except Exception:
                    pass
            # Clear failsafe on "Failsafe cleared" or similar
            if "FAILSAFE" in text.upper() and ("CLEAR" in text.upper() or "END" in text.upper()):
                self._acc.failsafe = False
            return

        # ── mission protocol (filled for the worker threads) ──
        if t in ("MISSION_REQUEST", "MISSION_REQUEST_INT"):
            self._mission_req_q.append(int(msg.seq))
            return
        if t == "MISSION_ACK":
            self._mission_ack["ack"] = int(msg.type)
            return
        if t == "MISSION_COUNT":
            self._dl["count"] = int(msg.count)
            return
        if t in ("MISSION_ITEM_INT", "MISSION_ITEM"):
            self._dl["items"][int(msg.seq)] = msg
            return

    def _handle_heartbeat(self, msg, now: float) -> None:
        src = int(msg.get_srcSystem())
        comp = int(msg.get_srcComponent())

        # ── Cihaz keşfi: hattaki HER sysid'i kaydet (tracker/GCS dahil) ──
        # UI hedef-seçim combo'su bu listeden dolar; kullanıcı hangi cihazın
        # orada olduğunu görüp doğru sysid'i seçebilsin.
        self._note_device(msg, now)

        # ── Bu heartbeat hedef araca mı ait? ──────────────────────────────
        sel = self._selected_sysid
        if sel is not None:
            # Kullanıcı belirli bir sysid seçti — yalnız o sysid'i kabul et.
            if src != sel:
                return
        else:
            # Otomatik: araç olmayan heartbeat'leri (GCS, anten tracker, gimbal,
            # geçersiz otopilot = ADS-B vb.) kilit için yok say.
            if msg.type in (
                mavutil.mavlink.MAV_TYPE_GCS,
                mavutil.mavlink.MAV_TYPE_ANTENNA_TRACKER,
                mavutil.mavlink.MAV_TYPE_GIMBAL,
            ):
                return
            if msg.autopilot == mavutil.mavlink.MAV_AUTOPILOT_INVALID:
                return
            if self._conn.target_system and src != self._conn.target_system:
                return  # a different vehicle on the same link — ignore

        # Hedef sysid'den gelen HER heartbeat (hangi komponent olursa) hattı
        # canlı tutar — timeout monitörü _last_target_rx'i kullanır.
        self._last_hb = now
        self._last_target_rx = now

        # ── Uçuş durumu & kilit YALNIZ otopilot komponentinden (compid 1) ──
        # Aynı sysid'de ADS-B / gimbal / companion gibi ikincil komponentler de
        # heartbeat atar; onların custom_mode'u gerçek uçuş modu DEĞİL —
        # mode_string_v10 onu "0x00000004" gibi çöpe çevirir ve HUD MANUAL ile
        # çöp arasında titrer.  Ayrıca kilidi (target_component) yanlış
        # komponente oturtmak komut/stream yönlendirmesini bozardı.  Bu yüzden
        # mode/armed/failsafe ve kilit sadece otopilot heartbeat'inden alınır.
        if comp != self._COMP_AUTOPILOT1:
            return

        # Kilidi otopilot komponentine (yeniden) oturt; değiştiyse akışları iste.
        conn = self._conn
        if conn is not None and (
            int(getattr(conn, "target_system", 0) or 0) != src
            or int(getattr(conn, "target_component", 0) or 0) != comp
        ):
            conn.target_system = src
            conn.target_component = comp
            self._streams_requested = False
            self._request_streams()

        self._acc.mode = mavutil.mode_string_v10(msg)
        self._acc.armed = bool(msg.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED)

        # ── Failsafe detection from heartbeat system_status ──────────
        # MAV_STATE_CRITICAL (5) / MAV_STATE_EMERGENCY (6) → failsafe
        M = mavutil.mavlink
        fs = int(msg.system_status) in (
            getattr(M, "MAV_STATE_CRITICAL", 5),
            getattr(M, "MAV_STATE_EMERGENCY", 6),
        )
        if fs and not self._acc.failsafe:
            self._acc.failsafe = True
            try:
                self.event_bus.interface_log.emit(2, "FAILSAFE (system_status)")
            except Exception:
                pass
        elif not fs:
            self._acc.failsafe = False

        if not self._connected:
            self._set_connected(True)
            self._request_streams()
        self._maybe_emit(now)

    def _request_streams(self) -> None:
        """Ask the autopilot to stream the messages we need (MP did this implicitly)."""
        if self._streams_requested or self._conn is None:
            return
        self._streams_requested = True
        M = mavutil.mavlink
        rates = [
            (M.MAVLINK_MSG_ID_ATTITUDE, 15),
            (M.MAVLINK_MSG_ID_GLOBAL_POSITION_INT, 10),
            (M.MAVLINK_MSG_ID_VFR_HUD, 10),
            (M.MAVLINK_MSG_ID_SYS_STATUS, 2),
            (M.MAVLINK_MSG_ID_GPS_RAW_INT, 2),
            (M.MAVLINK_MSG_ID_NAV_CONTROLLER_OUTPUT, 5),
            (M.MAVLINK_MSG_ID_VIBRATION, 2),
            (M.MAVLINK_MSG_ID_EKF_STATUS_REPORT, 2),
            # HOME_POSITION streamed at 1 Hz so any GCS mirrored off our
            # OUT (e.g. Mission Planner) always gets home — otherwise MP
            # reports "failed to update home location".
            (getattr(M, "MAVLINK_MSG_ID_HOME_POSITION", 242), 1),
            (getattr(M, "MAVLINK_MSG_ID_SYSTEM_TIME", 2), 1),     # GPS UTC saat
        ]
        for msg_id, hz in rates:
            try:
                self._cmd(M.MAV_CMD_SET_MESSAGE_INTERVAL, float(msg_id), float(int(1e6 / hz)))
            except Exception:
                pass
        # Fallback for firmware that ignores SET_MESSAGE_INTERVAL.
        try:
            with self._send_lock:
                self._conn.mav.request_data_stream_send(
                    self._conn.target_system, self._conn.target_component,
                    M.MAV_DATA_STREAM_ALL, 10, 1,
                )
        except Exception:
            pass

    # ── health/warning detection (center-screen HUD messages) ──────────────
    # Edge-triggered: only emits a message the moment a problem *newly*
    # appears, so a 2 Hz stream doesn't spam the same warning forever.

    def _check_sensor_health(self, msg) -> None:
        present = int(msg.onboard_control_sensors_present)
        enabled = int(msg.onboard_control_sensors_enabled)
        health = int(msg.onboard_control_sensors_health)

        # ── Prearm / safety indicators (drive HUD icon+text, not warnings) ──
        # MP CurrentState: prearm OK when it passes OR isn't enabled.
        if _PREARM_BIT:
            self._acc.prearm_status = (
                bool(health & _PREARM_BIT) or not bool(enabled & _PREARM_BIT)
            )
        # MP: safety engaged when motor outputs are present but disabled.
        if _MOTOR_BIT:
            self._acc.safety_active = (
                bool(present & _MOTOR_BIT) and not bool(enabled & _MOTOR_BIT)
            )

        # ── Autopilot internal errors (MP shows these prominently) ──
        err = int(getattr(msg, "errors_count1", 0)) | (int(getattr(msg, "errors_count2", 0)) << 16)
        if err and not self._prev_internal_err:
            try:
                self.event_bus.interface_log.emit(2, f"InternalError 0x{err:X}")
            except Exception:
                pass
        self._prev_internal_err = bool(err)

        unhealthy = present & enabled & ~health
        # Seed on first reading — don't flag pre-existing conditions as "new"
        # (avoids a burst of stale warnings the moment the link comes up).
        if self._prev_unhealthy_sensors is None:
            self._prev_unhealthy_sensors = unhealthy
            return
        newly_bad = unhealthy & ~self._prev_unhealthy_sensors
        newly_good = self._prev_unhealthy_sensors & ~unhealthy
        self._prev_unhealthy_sensors = unhealthy
        # Emit newly-appeared warnings (edge-triggered) and track them
        for bit, message in _SENSOR_HEALTH_CHAIN:
            if newly_bad & bit:
                self._active_warnings.add(message)
                try:
                    self.event_bus.interface_log.emit(3, message)
                except Exception:
                    pass
                break  # MP shows only the highest-priority one
        # Emit "cleared" notices for problems that just resolved
        for bit, message in _SENSOR_HEALTH_CHAIN:
            if newly_good & bit:
                self._active_warnings.discard(message)
                try:
                    self.event_bus.interface_log.emit(6, message + " - OK")
                except Exception:
                    pass

    def _check_ekf_warnings(self, msg) -> None:
        """EKF text warnings — matches Mission Planner's EKF_STATUS_REPORT
        handler EXACTLY (CurrentState.cs ~L2652): ONLY the five variance
        thresholds (>= 1.0) raise a messageHigh warning.

        The EKF status FLAGS (attitude / pos_horiz / const_pos / uninitialized)
        drive ONLY the coloured EKF indicator in MP — the corresponding
        messageHigh lines are commented out there — so we must NOT surface
        them as text.  Emitting them produced the bogus "EKF Dead Reckoning /
        Position Bad / Not Initialized / Attitude Bad" warnings that never
        appear in Mission Planner (normal on the ground / pre-GPS)."""
        problems = {
            "ERROR: velocity variance":      float(msg.velocity_variance)   >= 1.0,
            "ERROR: compass variance":       float(msg.compass_variance)    >= 1.0,
            "ERROR: pos horiz variance":     float(msg.pos_horiz_variance)  >= 1.0,
            "ERROR: pos vert variance":      float(msg.pos_vert_variance)   >= 1.0,
            "ERROR: terrain alt variance":   float(msg.terrain_alt_variance) >= 1.0,
        }
        bad_now = {name for name, is_bad in problems.items() if is_bad}
        # Seed on first reading.
        if self._prev_ekf_bad is None:
            self._prev_ekf_bad = bad_now
            return
        newly_bad = bad_now - self._prev_ekf_bad
        newly_good = self._prev_ekf_bad - bad_now
        for name in newly_bad:
            self._active_warnings.add(name)
            try:
                self.event_bus.interface_log.emit(3, name)
            except Exception:
                pass
        for name in newly_good:
            self._active_warnings.discard(name)
            try:
                self.event_bus.interface_log.emit(6, name + " - OK")
            except Exception:
                pass
        self._prev_ekf_bad = bad_now

    def _check_vibe_warning(self, now: float) -> None:
        vm = max(abs(self._acc.vibex), abs(self._acc.vibey), abs(self._acc.vibez))
        bad = vm > VIBE_RED_THRESH
        # Seed on first reading.
        if self._prev_vibe_bad is None:
            self._prev_vibe_bad = bad
            return
        if bad and not self._prev_vibe_bad and (now - self._last_vibe_warn) > 5.0:
            self._active_warnings.add("Bad Vibration")
            try:
                self.event_bus.interface_log.emit(3, "Bad Vibration")
            except Exception:
                pass
            self._last_vibe_warn = now
        elif not bad and self._prev_vibe_bad:
            self._active_warnings.discard("Bad Vibration")
            try:
                self.event_bus.interface_log.emit(6, "Bad Vibration - OK")
            except Exception:
                pass
        self._prev_vibe_bad = bad

    def _maybe_emit(self, now: float) -> None:
        if now - self._last_emit < self.EMIT_INTERVAL:
            return
        self._last_emit = now

        a = self._acc

        # ── Derived fields updated just before each emit ─────────────────
        # Turn rate — matches Mission Planner's CurrentState.turnrate EXACTLY
        # (roll[deg] * g / groundspeed); feeds the HUD top-left turn indicator
        # (same ±6 clamp / /12 scale as MP's HUD).
        a.turn_rate = (a.roll * 9.80665 / a.groundspeed) if a.groundspeed > 1.0 else 0.0

        # Link quality (%) — rolling estimate from MAVLink seq-gap loss.
        # Uses time-based 0.8/s decay (mirrors MP's MAVLinkInterface);
        # the decay is applied every ~1 s but scaled by actual dt so the
        # estimate matches MP's fixed-1Hz-timer behaviour even when our
        # emit loop runs at slightly irregular intervals.
        a.link_quality = round(self._link_quality, 0)

        # Battery alerts (proxy from remaining %; 0 = unknown → no alert).
        rem = a.battery_remaining
        a.critical_voltage_alert = 0.0 < rem <= 10.0
        a.low_voltage_alert = 0.0 < rem <= 20.0

        # ── Periodic warning refresh (keeps HUD messages alive) ────────
        # While a health condition persists, re-emit the warning text every
        # WARNING_REFRESH_INTERVAL seconds.  The HUD's time-based expiry
        # (~8 s) only clears messages whose timestamps have aged out, so
        # fresh re-emissions keep persistent problems visible indefinitely.
        # When the condition resolves (tracked in _check_*), the warning is
        # removed from _active_warnings and stops refreshing → natural fade.
        if (now - self._last_warning_refresh) >= self.WARNING_REFRESH_INTERVAL:
            self._last_warning_refresh = now
            for msg in sorted(self._active_warnings):
                try:
                    self.event_bus.interface_log.emit(3, msg)
                except Exception:
                    pass

        # Fresh copy each emit (consumers may keep the reference). replace()
        # copies EVERY field, so newly-populated status (failsafe, xtrack,
        # link_quality, prearm, …) always propagates — no silent drops.
        own = dataclasses.replace(a, timestamp_ms=int(now * 1000))
        self.state.set_own_aircraft(own)
        self.event_bus.own_aircraft_updated.emit(own)

        if now - self._last_debug >= self.DEBUG_INTERVAL:
            self._last_debug = now
            self.event_bus.mp_json_in_text.emit(
                "MAVLINK -> QT (telemetry)\n"
                f"mode={own.mode} armed={own.armed}\n"
                f"lat={own.lat:.7f} lon={own.lon:.7f} alt={own.alt:.1f}\n"
                f"roll={own.roll:.1f} pitch={own.pitch:.1f} yaw={own.yaw:.1f}\n"
                f"as={own.airspeed:.1f} gs={own.groundspeed:.1f} hdg={own.heading:.0f}\n"
                f"batt={own.battery_voltage:.1f}V {own.battery_remaining:.0f}% "
                f"gps_fix={own.gps_fix_type} sats={own.satellites_visible}"
            )

    # ── outbound: command dispatch (event_bus.mp_command_send) ─────────────

    def on_command(self, cmd: dict) -> None:
        """Translate a UI command dict into MAVLink. Connect this to
        event_bus.mp_command_send (done by main.py)."""
        if not isinstance(cmd, dict):
            return

        c = str(cmd.get("command", "")).lower()

        # set_home: bağlı değilken de sessizce geç (mission planning)
        if c == "set_home":
            if self._conn is not None:
                lat = float(cmd.get("lat", 0))
                lon = float(cmd.get("lon", 0))
                if abs(lat) > 0.01 and abs(lon) > 0.01:
                    alt = float(cmd.get("alt", 0))
                    self._cmd(mavutil.mavlink.MAV_CMD_DO_SET_HOME, 0, 0, 0, 0, lat, lon, alt)
            return

        if self._conn is None:
            self.error_occurred.emit("Komut gönderilemedi: uçak bağlı değil")
            return

        M = mavutil.mavlink
        try:
            if c == "arm":
                self._cmd(M.MAV_CMD_COMPONENT_ARM_DISARM, 1)
            elif c == "disarm":
                self._cmd(M.MAV_CMD_COMPONENT_ARM_DISARM, 0)
            elif c == "force_disarm":
                # Magic number 21196 = force disarm (ArduPilot)
                self._cmd(M.MAV_CMD_COMPONENT_ARM_DISARM, 0, 21196)
            elif c == "set_mode":
                self._set_mode(str(cmd.get("mode", "")))
            elif c == "change_speed":
                # GUIDED'da güvenilir çalışan tip GROUNDSPEED'tir (p1=1) —
                # Jetson'daki GUIDED_SPEED_TYPE=1 ile aynı. p1=0 (airspeed)
                # hava hızı sensörü yoksa FC tarafından sessizce yok sayılır;
                # fly-to sonrası uçak GUIDED'da kaldığından hız komutu
                # "çalışmıyor" gibi görünüyordu (bug). speed_type opsiyonel.
                speed_type = int(cmd.get("speed_type", 1))
                self._cmd(M.MAV_CMD_DO_CHANGE_SPEED, speed_type, float(cmd.get("speed", 0)))
            elif c == "change_alt":
                # Match MP: DO_CHANGE_ALTITUDE(p1=alt, p2=GLOBAL_RELATIVE_ALT)
                self._cmd(M.MAV_CMD_DO_CHANGE_ALTITUDE,
                          float(cmd.get("alt", 0)),
                          float(M.MAV_FRAME_GLOBAL_RELATIVE_ALT))
            elif c == "go_wp":
                self._run_worker(self._do_go_wp, int(cmd.get("wp", 0)))
            elif c == "fly_to":
                self._run_worker(self._do_fly_to,
                                 float(cmd.get("lat", 0.0)),
                                 float(cmd.get("lon", 0.0)),
                                 float(cmd.get("alt", 0.0)))
            elif c == "read_wp":
                self._run_worker(self._do_read_wp)
            elif c == "upload_mission":
                items = list(cmd.get("items", []) or [])
                if items:
                    self._run_worker(self._do_upload_mission, items)
            elif c == "qr_start":
                self._run_worker(self._do_qr_start, float(cmd.get("target_alt", 100.0)))
            else:
                return
            self.event_bus.outgoing_json_text.emit(
                f"QT -> MAVLINK (command)\n{cmd}"
            )
        except Exception as e:
            self.error_occurred.emit(f"Komut hatası ({c}): {e}")

    # keep a connectable alias
    _on_command = on_command

    def _cmd(self, command, p1=0, p2=0, p3=0, p4=0, p5=0, p6=0, p7=0) -> None:
        conn = self._conn
        if conn is None:
            return
        with self._send_lock:
            conn.mav.command_long_send(
                conn.target_system, conn.target_component, command, 0,
                float(p1), float(p2), float(p3), float(p4), float(p5), float(p6), float(p7),
            )

    def _set_mode(self, mode_str: str) -> None:
        conn = self._conn
        if conn is None or not mode_str:
            return
        try:
            mapping = conn.mode_mapping() or {}
        except Exception:
            mapping = {}
        mode_id = mapping.get(mode_str.upper())
        if mode_id is None:
            self.error_occurred.emit(f"Bilinmeyen uçuş modu: {mode_str}")
            return
        with self._send_lock:
            conn.set_mode(mode_id)

    def _run_worker(self, fn, *args) -> None:
        threading.Thread(target=fn, args=args, daemon=True).start()

    def _on_upload_cancel(self) -> None:
        """Kullanıcı upload dialog'unda iptal etti → worker thread'e sinyal."""
        self._upload_cancel.set()

    # ── outbound: multi-step mission operations (worker threads) ───────────

    def _do_go_wp(self, wp: int) -> None:
        M = mavutil.mavlink
        self._cmd(M.MAV_CMD_DO_SET_MISSION_CURRENT, int(wp))
        time.sleep(0.2)  # let the MAVLink frames separate (matches MP)
        self._set_mode("AUTO")

    def _do_fly_to(self, lat: float, lon: float, alt: float) -> None:
        """GUIDED moduna geç ve uçağı (lat, lon, alt) noktasına yönlendir.

        ArduPlane GUIDED'da güvenilir hedefleme için DO_REPOSITION (COMMAND_INT)
        kullanılır; irtifa glideslope beklemeden GUIDED_CHANGE_ALTITUDE ile
        anında tutturulur (bkz. stuff/ykiGorev6.py _send_reposition)."""
        try:
            self._do_fly_to_inner(lat, lon, alt)
        except Exception as e:
            self.error_occurred.emit(f"fly_to hatası: {e}")

    def _do_fly_to_inner(self, lat: float, lon: float, alt: float) -> None:
        conn = self._conn
        if conn is None:
            return
        M = mavutil.mavlink
        rel = M.MAV_FRAME_GLOBAL_RELATIVE_ALT
        # 1) GUIDED moduna geç
        self._set_mode("GUIDED")
        time.sleep(0.2)  # mod geçişi MAVLink frame'lerini ayırsın
        # 2) DO_REPOSITION — hedef noktaya git
        with self._send_lock:
            conn.mav.command_int_send(
                conn.target_system, conn.target_component,
                rel, M.MAV_CMD_DO_REPOSITION,
                0, 0,          # current, autocontinue
                -1,            # p1: hız (-1 = mevcut hızı koru)
                0,             # p2: bitmask (0 = varsayılan)
                0,             # p3: loiter yarıçapı (0 = WP_LOITER_RAD param)
                0,             # p4: yaw
                int(lat * 1e7), int(lon * 1e7), float(alt),
            )
        # 3) GUIDED_CHANGE_ALTITUDE — hedef irtifayı anında tuttur (varsa)
        ga = getattr(M, "MAV_CMD_GUIDED_CHANGE_ALTITUDE", None)
        if ga is not None:
            with self._send_lock:
                conn.mav.command_int_send(
                    conn.target_system, conn.target_component,
                    rel, ga,
                    0, 0,      # current, autocontinue
                    0, 0, 0, 0,
                    0, 0, float(alt),
                )
        self.event_bus.outgoing_json_text.emit(
            f"MAVLINK fly_to → GUIDED goto ({lat:.7f}, {lon:.7f}, {alt:.0f}m)"
        )

    def _do_upload_mission(self, items: list) -> None:
        """Görev yükleme — Mission Planner / MAVLink mission protokolü.

        Protokolde AKIŞI UÇAK yönetir; GCS sadece istenen item'i yollar:
          1. GCS → MISSION_COUNT(total)
          2. Uçak → MISSION_REQUEST(_INT)(seq)
          3. GCS → MISSION_ITEM_INT(seq)
          4. Son item → Uçak → MISSION_ACK(ACCEPTED)

        UDP paket kaybına dayanıklılık (MP tarzı):
        - MISSION_REQUEST kaybolursa → bir sonraki beklenen item (highest_sent+1)
          PROAKTİF gönderilir. Uçak zaten onu bekliyordur, direkt işler.
        - Bu da işe yaramazsa 5 deneme sonra MISSION_COUNT yeniden gönderilir
          (tüm süreç restart — MP'nin yaptığı gibi).
        - 60sn hiç ilerleme olmazsa temiz timeout."""
        # ── Concurrent upload guard ──────────────────────────────────────
        if not self._upload_lock.acquire(blocking=False):
            self.event_bus.upload_done.emit(
                False, "Zaten bir görev yüklemesi devam ediyor")
            return
        try:
            self._do_upload_mission_locked(items)
        finally:
            self._upload_lock.release()

    def _do_upload_mission_locked(self, items: list) -> None:
        conn = self._conn
        if conn is None:
            self.event_bus.upload_done.emit(False, "Uçak bağlı değil")
            return
        if getattr(conn, "target_system", 0) == 0:
            self.event_bus.upload_done.emit(
                False, "Uçak sysid'si belirsiz — önce bağlantı kurun")
            return

        M = mavutil.mavlink
        self._mission_req_q.clear()
        self._mission_ack["ack"] = None
        self._upload_cancel.clear()

        total = len(items)
        if total == 0:
            self.event_bus.upload_done.emit(False, "Boş görev — yüklenecek WP yok")
            return

        ACCEPTED = M.MAV_MISSION_ACCEPTED
        PER_REQ_TIMEOUT = 1.5     # MISSION_REQUEST bekleme süresi (s)
        PROGRESS_TIMEOUT = 60.0   # hiç ilerleme olmazsa maksimum süre (s)

        highest_sent = -1         # gönderilmiş en yüksek seq
        consecutive_pokes = 0     # kaç kez üst üste poke yapıldı
        MAX_POKES_BEFORE_RESTART = 5  # bu kadar poke'dan sonra COUNT restart

        def _send_count() -> None:
            with self._send_lock:
                conn.mav.mission_count_send(
                    conn.target_system, conn.target_component, total, 0)

        def _send_item(seq: int) -> None:
            it = items[seq]
            with self._send_lock:
                conn.mav.mission_item_int_send(
                    conn.target_system, conn.target_component, seq,
                    int(it.get("frame", 6)), int(it.get("cmd", 16)),
                    1 if seq == 0 else 0, 1,
                    float(it.get("param1", 0)), float(it.get("param2", 0)),
                    float(it.get("param3", 0)), float(it.get("param4", 0)),
                    int(float(it.get("lat", 0)) * 1e7),
                    int(float(it.get("lon", 0)) * 1e7),
                    float(it.get("alt", 0)), 0,
                )

        self.event_bus.upload_progress.emit(0, f"Görev yükleniyor ({total} WP)...")

        # 1) MISSION_COUNT gönder
        _send_count()
        last_progress_ts = time.time()
        last_rx = last_progress_ts

        # 2) Ana döngü — uçak akışı yönetir
        while True:
            if self._upload_cancel.is_set():
                self.event_bus.upload_done.emit(
                    False, f"Kullanıcı iptal etti — {highest_sent + 1}/{total} WP")
                return

            now = time.time()

            # ── MISSION_ACK kontrolü ──
            ack = self._mission_ack["ack"]
            if ack is not None:
                if ack == ACCEPTED:
                    self.event_bus.upload_progress.emit(
                        100, f"✓ Görev yüklendi ({total} WP)")
                    self.event_bus.upload_done.emit(
                        True, f"Görev başarıyla yüklendi ({total} WP)")
                    self.event_bus.outgoing_json_text.emit(
                        f"MAVLINK mission upload OK — {total} item")
                    return
                # Hata ACK'i
                self._mission_ack["ack"] = None
                if highest_sent < 0 and (now - last_progress_ts) < PROGRESS_TIMEOUT:
                    _send_count()
                    last_rx = now
                    consecutive_pokes = 0
                    continue
                self.event_bus.upload_done.emit(
                    False, f"Uçak görevi reddetti (ack={ack})")
                self.event_bus.outgoing_json_text.emit(
                    f"MAVLINK mission upload FAIL (ack={ack})")
                return

            # ── MISSION_REQUEST bekle ──
            try:
                seq = self._mission_req_q.popleft()
            except IndexError:
                # Hiç ilerleme yok → timeout kontrolü
                if (now - last_progress_ts) >= PROGRESS_TIMEOUT:
                    self.event_bus.upload_done.emit(
                        False,
                        f"Uçak yanıt vermiyor — {highest_sent + 1}/{total} WP "
                        f"(zaman aşımı)")
                    self.event_bus.outgoing_json_text.emit(
                        "MAVLINK mission upload FAIL (timeout)")
                    return

                # PER_REQ_TIMEOUT doldu → poke (kayıp paketi kurtar)
                if (now - last_rx) >= PER_REQ_TIMEOUT:
                    consecutive_pokes += 1
                    if consecutive_pokes >= MAX_POKES_BEFORE_RESTART:
                        # Çok fazla poke işe yaramadı → COUNT restart (MP gibi)
                        _send_count()
                        consecutive_pokes = 0
                        self.event_bus.upload_progress.emit(
                            0, "🔄 Bağlantı yenileniyor...")
                    elif highest_sent < 0:
                        # Daha hiç item gönderilmedi → COUNT yeniden
                        _send_count()
                        self.event_bus.upload_progress.emit(
                            0, "⏳ Uçak yanıtı bekleniyor...")
                    else:
                        # KRİTİK: bir sonraki beklenen item'i PROAKTİF gönder.
                        # MISSION_REQUEST kaybolduysa uçak zaten bu item'i
                        # bekliyordur, direkt işler. Uçak daha gerideyse
                        # (önceki item de kaybolduysa) ignore edip tekrar
                        # isteyecektir → bir sonraki döngüde hallolur.
                        next_seq = highest_sent + 1
                        if next_seq < total:
                            _send_item(next_seq)
                            self.event_bus.upload_progress.emit(
                                int((highest_sent + 1) * 100 / total),
                                f"⏳ Beklenen gönderiliyor... ({highest_sent + 2}/{total})")
                        else:
                            # Tüm item'ler gönderildi, sonuncuyu tekrar yolla
                            _send_item(total - 1)
                    last_rx = now
                else:
                    time.sleep(0.02)
                continue

            # Geçersiz seq → yok say
            if seq < 0 or seq >= total:
                continue

            # ── İstenen item'i gönder ──
            _send_item(seq)
            last_rx = now
            consecutive_pokes = 0   # başarılı iletişim → poke sayacı sıfırla

            if seq > highest_sent:
                highest_sent = seq
                last_progress_ts = now   # ilerleme → timeout sayacı sıfırla
                name = str(items[seq].get("name", f"WP{seq}"))
                self.event_bus.upload_progress.emit(
                    int((seq + 1) * 100 / total), f"{name} ({seq + 1}/{total})")

    def _do_read_wp(self) -> None:
        conn = self._conn
        if conn is None:
            return
        self._dl = {"count": None, "items": {}}

        with self._send_lock:
            conn.mav.mission_request_list_send(conn.target_system, conn.target_component, 0)

        # wait for MISSION_COUNT
        t0 = time.time()
        while self._dl["count"] is None and time.time() - t0 < 5.0:
            time.sleep(0.02)
        count = self._dl["count"]
        if not count:
            with self._send_lock:
                conn.mav.mission_ack_send(conn.target_system, conn.target_component, 0, 0)
            self.event_bus.outgoing_json_text.emit("MAVLINK read_wp: 0 waypoint")
            return

        # request each item (with light retry)
        for i in range(count):
            tries = 0
            while i not in self._dl["items"] and tries < 5:
                with self._send_lock:
                    conn.mav.mission_request_int_send(conn.target_system, conn.target_component, i, 0)
                ti = time.time()
                while i not in self._dl["items"] and time.time() - ti < 1.0:
                    time.sleep(0.02)
                tries += 1

        with self._send_lock:
            conn.mav.mission_ack_send(conn.target_system, conn.target_component, 0, 0)

        # build the same waypoints[] shape the 37005 packet used to carry
        wps = []
        for i in range(count):
            m = self._dl["items"].get(i)
            if m is None:
                continue
            if m.get_type() == "MISSION_ITEM_INT":
                lat = m.x / 1e7
                lon = m.y / 1e7
            else:  # MISSION_ITEM (floats)
                lat = m.x
                lon = m.y
            wps.append({
                "seq": int(m.seq),
                "cmd": int(m.command),
                "frame": int(m.frame),
                "current": int(m.current),
                "lat": lat,
                "lon": lon,
                "alt": float(m.z),
                "param1": float(m.param1),
                "param2": float(m.param2),
                "param3": float(m.param3),
                "param4": float(m.param4),
            })

        self.state.waypoints = wps
        self.event_bus.waypoints_updated.emit(wps)
        self.event_bus.outgoing_json_text.emit(f"MAVLINK read_wp: {len(wps)} waypoint alındı")

    # ── QR BAŞLAT (operatör dalış tetiği): AUTO → loiter → tırman → QR dalış ──

    QR_ALT_BAND = 3.0            # irtifa toleransı (m)
    QR_CLIMB_RESEND_SEC = 5.0    # DO_CHANGE_ALTITUDE yeniden gönderme (s)

    def _find_loiter_seq(self):
        """Waypoint listesinde LOITER (cmd=17) WP'sinin seq'ini bul.
        Bulamazsa None doner."""
        wps = self.state.waypoints or []
        for w in wps:
            if w.get("cmd") == 17:
                return int(w.get("seq", 5))
        return None

    def _do_qr_start(self, target_alt: float) -> None:
        """QR BAŞLAT (operatör dalış tetiği). Akış: set AUTO → loiter →
        do change alt (target_alt'a tırman + bekle) → QR dalışı."""
        conn = self._conn
        if conn is None:
            self.event_bus.interface_log.emit(2, "QR BAŞLAT: uçak bağlı değil")
            return
        M = mavutil.mavlink

        standby_seq = self._find_loiter_seq()
        if standby_seq is None:
            self.event_bus.interface_log.emit(2, "QR BASLAT: Loiter WP bulunamadi! Mission yuklenmemis olabilir.")
            return
        qr_start_seq = standby_seq + 1  # loiter'dan sonraki ilk WP = QR dalis

        # ── 1) AUTO + standby loiter'a konumlan ──
        self.event_bus.interface_log.emit(
            6, f"QR BAŞLAT: AUTO + mission current → seq {standby_seq}")
        self._set_mode("AUTO")
        time.sleep(0.2)
        for _ in range(3):
            with self._send_lock:
                conn.mav.mission_set_current_send(
                    conn.target_system, conn.target_component, standby_seq)
            time.sleep(0.05)

        # ── 2) Tırman ve bekle ──
        self.event_bus.interface_log.emit(6, f"QR: {target_alt:.0f}m irtifaya tırmanılıyor...")

        def _send_climb():
            self._cmd(M.MAV_CMD_DO_CHANGE_ALTITUDE,
                      float(target_alt), float(M.MAV_FRAME_GLOBAL_RELATIVE_ALT))

        _send_climb()
        last_cmd = time.monotonic()
        deadline = last_cmd + 120.0

        while time.monotonic() < deadline:
            if not self._running:
                return
            gps = self._acc
            if abs(gps.alt - target_alt) <= self.QR_ALT_BAND:
                self.event_bus.interface_log.emit(
                    6, f"QR: irtifa sağlandı {gps.alt:.1f}m (hedef {target_alt:.0f}±{self.QR_ALT_BAND})")
                break
            if time.monotonic() - last_cmd >= self.QR_CLIMB_RESEND_SEC:
                self.event_bus.interface_log.emit(
                    6, f"QR: irtifa {self.QR_CLIMB_RESEND_SEC:.0f}s'de sağlanmadı → yeniden gönderiliyor")
                _send_climb()
                last_cmd = time.monotonic()
            time.sleep(0.5)
        else:
            self.event_bus.interface_log.emit(2, "QR BAŞLAT: irtifa timeout (120s)")
            return

        # ── 3) loiter+1'e geç = QR DALIŞINI başlat ──
        self.event_bus.interface_log.emit(6, f"QR: mission current → seq {qr_start_seq} (DALIŞ)")
        for _ in range(3):
            with self._send_lock:
                conn.mav.mission_set_current_send(
                    conn.target_system, conn.target_component, qr_start_seq)
            time.sleep(0.05)

        self.event_bus.interface_log.emit(6, "QR BAŞLAT: tamam — uçak QR dalışına başladı")
