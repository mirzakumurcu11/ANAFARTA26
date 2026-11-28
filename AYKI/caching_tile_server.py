"""Lokal HTTP tile proxy — Mission Planner mantığında offline cache.

Davranış:
  1. Gelen tile isteğini önce disk cache'de ara.
  2. Cache'de varsa → direkt döndür (offline çalışır).
  3. Cache'de yoksa → upstream'den indir, cache'e yaz, döndür.
  4. Upstream'e erişim yoksa (offline) → 204 No Content (Leaflet boş gösterir).

Cache yapısı:
  anafarta_pyqt/tiles/{z}/{x}/{y}.png

Kullanım:
  tile_server = TileServer(port=8088)
  tile_server.start()
  ...
  tile_server.stop()
"""

from __future__ import annotations

import http.server
import os
import socket
import socketserver
import threading
import time
import urllib.request
from pathlib import Path
from typing import Optional

from paths import TILES_DIR

# ── Sessizce handle edilebilir hatalar (Leaflet istek iptali vs.) ────
_SILENT_EXCEPTIONS = (
    ConnectionAbortedError,
    ConnectionResetError,
    BrokenPipeError,
    socket.timeout,
    OSError,  # socket.error vs.
)

# ── Varsayılan upstream tile kaynağı (ESRI World Imagery — uydu) ──────
# Mission Planner'ın kullandığıyla aynı kaynak.
DEFAULT_UPSTREAM = (
    "https://server.arcgisonline.com/ArcGIS/rest/services/"
    "World_Imagery/MapServer/tile/{z}/{y}/{x}"
)
DEFAULT_USER_AGENT = "anafarta-gcs/1.0"

# Tile cache ana dizini — anafarta_pyqt/tiles/
CACHE_DIR = TILES_DIR

# Leaflet statik dosyaları — uygulama dizininde
_LEAFLET_DIR = Path(__file__).resolve().parent / "leaflet"
_LEAFLET_MIME = {
    ".js": "application/javascript",
    ".css": "text/css",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".html": "text/html; charset=utf-8",
}

# ── Thread-safe file write lock ────────────────────────────────────────
# Anahtar: tile cache path (string), değer: threading.Lock
# Böylece aynı tile'a iki istek aynı anda yazmaz → corrupted PNG önlenir.
_TILE_LOCKS: dict[str, threading.Lock] = {}
_TILE_LOCKS_LOCK = threading.Lock()


def _get_tile_lock(cache_path: str) -> threading.Lock:
    with _TILE_LOCKS_LOCK:
        lock = _TILE_LOCKS.get(cache_path)
        if lock is None:
            lock = threading.Lock()
            _TILE_LOCKS[cache_path] = lock
        return lock


class CachingTileHandler(http.server.BaseHTTPRequestHandler):
    """HTTP handler: cache'den oku, yoksa upstream'den indir ve cache'le.
    Ayrıca /leaflet/* yolundaki statik dosyaları da serve eder (offline leaflet)."""

    # Upstream URL template (override edilebilir, örn. OSM veya MapTiler)
    upstream: str = DEFAULT_UPSTREAM
    user_agent: str = DEFAULT_USER_AGENT

    def log_message(self, fmt, *args):
        """Sus — console'u kirletme."""
        pass

    # ── Sadece GET isteği handle et ──────────────────────────────────
    def do_GET(self):
        try:
            self._do_GET_impl()
        except _SILENT_EXCEPTIONS:
            pass

    def _do_GET_impl(self):
        # ── Leaflet statik dosyaları /leaflet/leaflet.js vb. ─────────
        if self.path.startswith("/leaflet/"):
            rel = self.path[len("/leaflet/"):].split("?")[0]  # strip ?ver gibi query
            if ".." in rel or "/" in rel or "\\" in rel:
                self._respond(403, b"")
                return
            file_path = _LEAFLET_DIR / rel
            if file_path.is_file():
                data = file_path.read_bytes()
                ext = file_path.suffix.lower()
                mime = _LEAFLET_MIME.get(ext, "application/octet-stream")
                # Statik dosyalar (map.html/leaflet.js/css) uzun cache'lenmez;
                # aksi halde WebEngine disk cache'i eski map.html'i tutar ve
                # degisiklikler ekrana yansimaz.  Tile'lar (asagida) immutable.
                self._respond(200, data, content_type=mime, no_cache=True)
            else:
                self._respond(404, b"")
            return
        # Path: /{z}/{x}/{y}.png   veya   /{z}/{y}/{x}.png
        parts = self.path.strip("/").split("/")
        if len(parts) != 3 or not parts[2].endswith(".png"):
            self._respond(404, b"")
            return
        try:
            z = int(parts[0])
            x = int(parts[1])
            y = int(parts[2][:-4])
        except ValueError:
            self._respond(404, b"")
            return

        # Yol: ESRI {z}/{y}/{x} formatında, ama cache'de {z}/{x}/{y}.png
        # Normalizasyon: ESRI y'si = tile Y, x = tile X
        cache_path = CACHE_DIR / str(z) / str(x) / f"{y}.png"
        cache_path_str = str(cache_path)

        # 1. Cache hit — atomic read, no lock needed.
        if cache_path.is_file():
            try:
                data = cache_path.read_bytes()
                if len(data) > 100:  # valid PNG is always > 100 bytes
                    self._respond(200, data, cache_hit=True)
                    return
            except OSError:
                pass  # corrupted file — fall through to re-download

        # 2. Upstream'den fetch + lock'la cache'le.
        #    Lock sadece aynı tile'a ikinci istek aynı anda indirmesin diye.
        lock = _get_tile_lock(cache_path_str)
        acquired = lock.acquire(timeout=8)
        if not acquired:
            self._respond(204, b"")
            return
        try:
            # Double-check: lock'u alana kadar başka thread cache'e yazmış olabilir.
            if cache_path.is_file():
                try:
                    data = cache_path.read_bytes()
                    if len(data) > 100:
                        self._respond(200, data, cache_hit=True)
                        return
                except OSError:
                    pass

            url = self.upstream.format(z=z, y=y, x=x)
            req = urllib.request.Request(
                url, headers={"User-Agent": self.user_agent},
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                # ESRI doğru Content-Type döndürmezse cache'leme (error page olabilir)
                ct = resp.headers.get("Content-Type", "")
                if ct and "image" not in ct and "octet-stream" not in ct:
                    self._respond(204, b"")
                    return
                data = resp.read()
            if len(data) < 100:
                # Invalid tile data — don't cache garbage
                self._respond(204, b"")
                return
            # Atomic write: önce .tmp, sonra rename → yarı yazılmış dosya olmaz.
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_path.with_suffix(f".{os.getpid()}.tmp")
            try:
                tmp.write_bytes(data)
                tmp.rename(cache_path)
            except OSError:
                # Another thread may have written it already — that's fine.
                try:
                    tmp.unlink()
                except OSError:
                    pass
            self._respond(200, data)
        except Exception:
            # Offline + cache yok → 204 (Leaflet boş tile gösterir)
            self._respond(204, b"")
        finally:
            lock.release()

    # ── Response helper ───────────────────────────────────────────────
    def _respond(self, status: int, data: bytes, *,
                 cache_hit: bool = False,
                 content_type: str = "image/png",
                 no_cache: bool = False):
        try:
            self.send_response(status)
            if status == 200:
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                if no_cache:
                    self.send_header("Cache-Control", "no-cache, must-revalidate")
                else:
                    self.send_header("Cache-Control", "public, max-age=31536000")
                if content_type == "image/png":
                    self.send_header("X-Cache", "HIT" if cache_hit else "MISS")
            self.end_headers()
            if status == 200 and data:
                self.wfile.write(data)
        except _SILENT_EXCEPTIONS:
            pass


class _ReusableTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class TileServer:
    """Start/stop kontrollü, shutdown kaydına uygun tile proxy server."""

    def __init__(self, port: int = 8088,
                 upstream: Optional[str] = None):
        self.port = port
        if upstream is not None:
            CachingTileHandler.upstream = upstream
        self._srv: Optional[_ReusableTCPServer] = None
        self._thread: Optional[threading.Thread] = None

    # ── Public API ────────────────────────────────────────────────────

    def start(self):
        if self._srv is not None:
            return
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        self._srv = _ReusableTCPServer(
            ("127.0.0.1", self.port), CachingTileHandler,
        )
        self._thread = threading.Thread(
            target=self._srv.serve_forever, daemon=True,
        )
        self._thread.start()

    def stop(self):
        if self._srv is None:
            return
        try:
            self._srv.shutdown()
            self._srv.server_close()
        except Exception:
            pass
        self._srv = None
        self._thread = None

    # shutdown.cleanup() için alias'lar
    def cleanup(self):
        self.stop()

    def close(self):
        self.stop()
