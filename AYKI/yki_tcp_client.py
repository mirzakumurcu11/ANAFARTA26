"""
Shared TCP client for ykiGorev (port 5555).
All embedded panels share a single connection via this singleton-style client.

Protocol: 4-byte big-endian length prefix + JSON payload.

Dayanıklılık:
  - Poll loop kopma anında bağlantıyı kalıcı kapatmaz, otomatik yeniden bağlanır.
  - Exponential backoff: 1s → 2s → 4s → ... → max 30s.
  - TCP keepalive aktif (kopuk bağlantılar daha hızlı tespit edilir).
  - Geçici poll hatalarında (timeout) 3 kez tekrar dener, sonra kopma sayar.
"""
import json
import socket
import struct
import threading
import time
from typing import Optional

from PyQt6.QtCore import QObject, pyqtSignal


class YkiTcpClient(QObject):
    """Singleton TCP client shared by all embedded panels.

    Signals (all emitted on the Qt main thread via invokeMethod / queued):
      connected       — bool, True when a connection is established
      error_occurred  — str, human-readable error
      targets_received — dict, raw GET_TARGETS response
      all_received    — dict, raw GET_ALL response
    """

    connected = pyqtSignal(bool)
    error_occurred = pyqtSignal(str)
    targets_received = pyqtSignal(dict)
    all_received = pyqtSignal(dict)
    reconnecting = pyqtSignal(bool)  # True: auto-reconnect başladı, False: bitti

    POLL_INTERVAL = 0.5        # seconds between GET_TARGETS ↔ GET_ALL
    RECONNECT_BASE = 1.0       # initial reconnect delay (seconds)
    RECONNECT_MAX = 30.0       # max reconnect delay
    POLL_MAX_RETRIES = 3       # transient hatalarda tekrar sayısı

    def __init__(self, parent=None):
        super().__init__(parent)
        self._host = "127.0.0.1"
        self._port = 5555
        self._sock: Optional[socket.socket] = None
        self._lock = threading.Lock()
        self._stop = False
        self._thread: Optional[threading.Thread] = None
        self._is_connected = False
        self._auto_reconnect = True  # poll loop kopunca otomatik bağlan

    # ── public API ────────────────────────────────────────────────────────

    @property
    def is_connected(self) -> bool:
        return self._is_connected

    @property
    def is_reconnecting(self) -> bool:
        return self._auto_reconnect and not self._is_connected and not self._stop

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        return self._port

    def connect_to_server(self, host: str, port: int) -> bool:
        """Blocking connect attempt. Returns True on success."""
        with self._lock:
            self._disconnect_internal()
            self._host = host
            self._port = port
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.settimeout(3.0)
                # TCP keepalive — kopuk bağlantıyı ~60sn'de tespit eder
                s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                # Linux'ta daha agresif keepalive (her 10sn'de bir probe, 3 kez)
                try:
                    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 10)
                    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 5)
                    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)
                except (AttributeError, OSError):
                    pass  # Windows'ta TCP_KEEPIDLE yok, varsayılan keepalive yeterli
                s.connect((host, port))
                s.settimeout(10.0)
                self._sock = s
                self._is_connected = True
                self._stop = False
                self._auto_reconnect = True
                self._thread = threading.Thread(target=self._poll_loop, daemon=True)
                self._thread.start()
                self.connected.emit(True)
                return True
            except Exception as e:
                self._sock = None
                self._is_connected = False
                self.error_occurred.emit(f"Bağlantı hatası: {e}")
                self.connected.emit(False)
                return False

    def disconnect(self) -> None:
        self._auto_reconnect = False  # kullanıcı bilerek kopardı, tekrar bağlanma
        with self._lock:
            self._disconnect_internal()
        self.connected.emit(False)

    def send_command(self, cmd: dict) -> Optional[dict]:
        """Send a command and return the response dict, or None on failure.
        Timeout veya geçici hatalarda bağlantıyı koparmaz — sadece None döner."""
        with self._lock:
            if not self._is_connected or self._sock is None:
                return None
            try:
                self._send_msg(cmd)
                return self._recv_msg()
            except (socket.timeout, TimeoutError):
                # Geçici: sunucu cevap vermedi ama bağlantı hala açık olabilir
                return None
            except (ConnectionResetError, ConnectionAbortedError,
                    BrokenPipeError, OSError) as e:
                self._is_connected = False
                self._sock = None
                self.error_occurred.emit(f"Bağlantı koptu: {e}")
                self.connected.emit(False)
                return None
            except Exception as e:
                self._is_connected = False
                self._sock = None
                self.error_occurred.emit(f"Bağlantı hatası: {e}")
                self.connected.emit(False)
                return None

    def send_command_async(self, cmd: dict) -> None:
        """Fire-and-forget — reads and discards response to keep socket buffer
        clean so the poll loop's request/response ordering is not corrupted."""
        with self._lock:
            if not self._is_connected or self._sock is None:
                return
            try:
                self._send_msg(cmd)
                self._recv_msg()  # consume response, prevent poll-loop desync
            except Exception:
                self._is_connected = False
                self._sock = None
                self.connected.emit(False)

    def get_targets(self) -> Optional[dict]:
        return self.send_command({"cmd": "GET_TARGETS"})

    def get_all(self) -> Optional[dict]:
        return self.send_command({"cmd": "GET_ALL"})

    def remove_blacklist(self, eid: int) -> None:
        self.send_command_async({"cmd": "REMOVE_BLACKLIST", "id": eid})

    def add_blacklist(self, eid: int) -> None:
        self.send_command_async({"cmd": "ADD_BLACKLIST", "id": eid})

    def set_param(self, name: str, value, target: str = "hss") -> Optional[dict]:
        return self.send_command({"cmd": "SET", "name": name, "value": value, "target": target})

    def apply_preset(self, preset: str) -> Optional[dict]:
        return self.send_command({"cmd": "PRESET", "preset": preset})

    def qr_plane_defaults(self) -> Optional[dict]:
        """Plane paramlarını AP'den çekip QR varsayılanlarına döndürür.

        Sunucu isteği anında onaylar (ack); asıl değerler birkaç saniye içinde
        GET_ALL poll'u ile slider'lara yansır.  Bu yüzden cevap beklemeye gerek
        yok — fire-and-forget yeterli.  send_command() gibi lock'ta bloke olup
        poll loop'la yarışmaz, böylece TCP kopması riski ortadan kalkar."""
        self.send_command_async({"cmd": "QR_PLANE_DEFAULTS"})
        return {"status": "ok"}

    def enable_hss(self) -> Optional[dict]:
        return self.send_command({"cmd": "ENABLE_HSS"})

    def disable_hss(self) -> Optional[dict]:
        return self.send_command({"cmd": "DISABLE_HSS"})

    def ping(self) -> Optional[dict]:
        return self.send_command({"cmd": "PING"})

    # ── internals ─────────────────────────────────────────────────────────

    def _disconnect_internal(self) -> None:
        self._stop = True
        if self._sock:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None
        self._is_connected = False

    def _send_msg(self, data: dict) -> None:
        msg = json.dumps(data).encode("utf-8")
        self._sock.sendall(struct.pack(">I", len(msg)) + msg)

    def _recv_msg(self) -> dict:
        raw_len = b""
        while len(raw_len) < 4:
            chunk = self._sock.recv(4 - len(raw_len))
            if not chunk:
                raise ConnectionError("Bağlantı koptu")
            raw_len += chunk
        msg_len = struct.unpack(">I", raw_len)[0]
        data = b""
        while len(data) < msg_len:
            chunk = self._sock.recv(min(8192, msg_len - len(data)))
            if not chunk:
                raise ConnectionError("Bağlantı koptu")
            data += chunk
        return json.loads(data.decode("utf-8"))

    def _poll_loop(self) -> None:
        """Background thread: periodically fetch targets + all data.
        Kopma anında otomatik reconnect (exponential backoff)."""
        fail_count = 0
        while not self._stop:
            # ── GET_TARGETS ──────────────────────────────────────────
            ok = False
            for retry in range(self.POLL_MAX_RETRIES):
                try:
                    with self._lock:
                        if not self._is_connected or self._sock is None:
                            break
                        self._send_msg({"cmd": "GET_TARGETS"})
                        targets = self._recv_msg()
                        self.targets_received.emit(targets)
                        ok = True
                        break
                except (socket.timeout, TimeoutError):
                    if retry < self.POLL_MAX_RETRIES - 1:
                        time.sleep(0.3)
                        continue
                except (ConnectionResetError, ConnectionAbortedError,
                        BrokenPipeError, OSError):
                    break
                except Exception:
                    break

            if not ok or not self._is_connected:
                if self._try_reconnect():
                    fail_count = 0
                else:
                    fail_count += 1
                continue

            time.sleep(0.3)

            # ── GET_ALL ─────────────────────────────────────────────
            ok = False
            for retry in range(self.POLL_MAX_RETRIES):
                try:
                    with self._lock:
                        if not self._is_connected or self._sock is None:
                            break
                        self._send_msg({"cmd": "GET_ALL"})
                        all_data = self._recv_msg()
                        self.all_received.emit(all_data)
                        ok = True
                        break
                except (socket.timeout, TimeoutError):
                    if retry < self.POLL_MAX_RETRIES - 1:
                        time.sleep(0.3)
                        continue
                except (ConnectionResetError, ConnectionAbortedError,
                        BrokenPipeError, OSError):
                    break
                except Exception:
                    break

            if not ok or not self._is_connected:
                if self._try_reconnect():
                    fail_count = 0
                else:
                    fail_count += 1
                continue

            fail_count = 0
            time.sleep(self.POLL_INTERVAL)

    def _try_reconnect(self) -> bool:
        """Bağlantıyı kapatıp exponential backoff ile yeniden dene.
        _auto_reconnect False ise veya _stop True ise deneme.
        Returns True if reconnected."""
        if not self._auto_reconnect or self._stop:
            self._handle_poll_disconnect()
            return False

        # Eski soketi temizle
        with self._lock:
            self._is_connected = False
            if self._sock:
                try:
                    self._sock.close()
                except Exception:
                    pass
                self._sock = None

        self.reconnecting.emit(True)
        delay = self.RECONNECT_BASE
        while not self._stop and self._auto_reconnect:
            try:
                self.error_occurred.emit(
                    f"TCP koptu, {delay:.0f}s sonra yeniden deneniyor...")
            except Exception:
                pass

            # Bekle (her saniye _stop kontrolü ile)
            waited = 0.0
            while waited < delay and not self._stop:
                time.sleep(0.5)
                waited += 0.5
            if self._stop or not self._auto_reconnect:
                self._handle_poll_disconnect()
                return False

            # Bağlanmayı dene
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.settimeout(5.0)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                try:
                    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 10)
                    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 5)
                    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)
                except (AttributeError, OSError):
                    pass
                s.connect((self._host, self._port))
                s.settimeout(10.0)
                with self._lock:
                    self._sock = s
                    self._is_connected = True
                self.reconnecting.emit(False)
                self.connected.emit(True)
                self.error_occurred.emit("TCP yeniden bağlandı.")
                return True
            except Exception:
                delay = min(delay * 2, self.RECONNECT_MAX)

        self.reconnecting.emit(False)
        self._handle_poll_disconnect()
        return False

    def _handle_poll_disconnect(self) -> None:
        """Poll loop tespit ettiği kopmayı UI'a bildir, poll'u durdur."""
        self._is_connected = False
        self._stop = True  # poll loop'tan çık
        try:
            if self._sock:
                self._sock.close()
        except Exception:
            pass
        self._sock = None
        try:
            self.connected.emit(False)
        except Exception:
            pass
