"""Link status bar — 4G, UBI, RFD, ELRS, CUAV (UDP 14660).
Sadece sinyal göstergesi — toggle / config panel yok."""

from __future__ import annotations

import json
import socket
import threading
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import QWidget

from app_fonts import UI_FONT_FAMILY

# ── Sabit renkler ──────────────────────────────────────────────────
_C_GREEN  = QColor("#7bd389")
_C_YELLOW = QColor("#e9c46a")
_C_RED    = QColor("#ef476f")
_C_GRAY   = QColor("#555555")
_C_DIM    = QColor("#444444")
_C_BAR_BG = QColor("#18181b")
_C_BORDER = QColor("#3f3f46")
_C_BG     = QColor(9, 9, 11, 210)
_C_TX     = QColor("#60a5fa")
_C_WHITE  = QColor("#d4d4d8")

# ── Link isim eşleştirmesi (JSON name → kısa gösterim) ────────────
_NAME_MAP: Dict[str, str] = {
    "Ubiquiti":  "UBI",
    "RFD900x":   "RFD",
    "4G":        "4G",
    "CUAV P8":   "CUAV",
    "ELRS":      "ELRS",
}
_DISPLAY_ORDER: List[str] = ["Ubiquiti", "RFD900x", "4G", "CUAV P8", "ELRS"]


def _quality_color(pct: float) -> QColor:
    """0-100 quality_pct → yeşil (iyi) → sarı → kırmızı (kötü)."""
    t = max(0.0, min(100.0, pct)) / 100.0
    if t >= 0.66:
        return _C_GREEN
    elif t >= 0.33:
        return _C_YELLOW
    else:
        return _C_RED


class LinkStatusBar(QWidget):
    """5 link: UBI, RFD, 4G, CUAV, ELRS — sinyal kalitesi göstergesi."""

    _repaint_requested = pyqtSignal()

    def __init__(self, state: Any = None, parent: Optional[QWidget] = None):
        try:
            super().__init__(parent)
        except Exception:
            QWidget.__init__(self, parent)
        self.state = state
        self._links: List[dict] = []
        self._sock: Optional[socket.socket] = None
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._dying = False

        self.setFixedSize(182, 5 * 28)
        self._repaint_requested.connect(self.update)

    # ── Public API ───────────────────────────────────────────────────

    def start(self, port: int = 14660) -> None:
        """UDP 14660 dinlemeye başla."""
        try:
            if self._running:
                return
            self._running = True
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._sock.settimeout(0.1)
            try:
                self._sock.bind(("0.0.0.0", port))
            except OSError as e:
                print(f"[LinkStatus] bind error ({port}): {e}")
                self._running = False
                return
            self._thread = threading.Thread(target=self._rx_loop, daemon=True)
            self._thread.start()
        except Exception as e:
            print(f"[LinkStatus] start error: {e}")

    def stop(self) -> None:
        """UDP dinlemeyi durdur, kaynakları temizle."""
        try:
            self._dying = True
            self._running = False
            sock = self._sock
            self._sock = None
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            thread = self._thread
            self._thread = None
            if thread is not None and thread.is_alive() and \
                    threading.current_thread() is not thread:
                try:
                    thread.join(timeout=0.5)
                except Exception:
                    pass
        except Exception:
            pass

    # ── UDP RX ──────────────────────────────────────────────────────

    def _rx_loop(self) -> None:
        while True:
            try:
                if not self._running or self._dying:
                    break
            except Exception:
                break
            sock = None
            try:
                sock = self._sock
            except Exception:
                break
            if sock is None:
                break
            try:
                data, _ = sock.recvfrom(65536)
                if not data:
                    continue
                root = json.loads(data.decode("utf-8", "ignore"))
                links = root.get("links")
                if isinstance(links, list):
                    self._links = [lk for lk in links if isinstance(lk, dict)]
                if self._running and not self._dying:
                    try:
                        self._repaint_requested.emit()
                    except Exception:
                        pass
            except socket.timeout:
                continue
            except OSError:
                break
            except Exception:
                continue

    # ── Paint ───────────────────────────────────────────────────────

    def paintEvent(self, _: Any) -> None:
        try:
            self._do_paint()
        except RuntimeError:
            pass

    def _do_paint(self) -> None:
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            w, h = self.width(), self.height()

            # Arka plan
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_C_BG)
            p.drawRect(self.rect())

            n = len(_DISPLAY_ORDER)
            row_h = h / float(n)
            pad_x = 5
            name_w = 26
            bar_h = 10
            gap = 4
            font_name = QFont(UI_FONT_FAMILY, 9, QFont.Weight.Bold)
            font_status = QFont(UI_FONT_FAMILY, 7, QFont.Weight.Bold)

            data_by_name: Dict[str, dict] = {}
            try:
                for lk in self._links:
                    if isinstance(lk, dict):
                        data_by_name[str(lk.get("name", ""))] = lk
            except Exception:
                pass

            for i, full_name in enumerate(_DISPLAY_ORDER):
                try:
                    lk = data_by_name.get(full_name, {})
                    status = str(lk.get("status", "DOWN")).upper()
                    quality = float(lk.get("quality_pct", 0.0) or 0.0)
                    active_tx = bool(lk.get("active_tx", False))
                    short = _NAME_MAP.get(full_name, full_name[:3])

                    y_base = i * row_h

                    # ── Renk seçimi ─────────────────────────────
                    if status == "NOT_INCLUDED":
                        fg = name_c = bar_c = _C_DIM
                    elif status == "DOWN":
                        fg = name_c = bar_c = _C_RED
                    else:  # UP
                        name_c = _quality_color(quality)
                        bar_c = name_c
                        fg = _C_WHITE

                    # ── Active TX yıldızı ──────────────────────
                    name_display = "*" + short if active_tx else short

                    # ── İsim ────────────────────────────────────
                    p.setFont(font_name)
                    p.setPen(name_c)
                    p.drawText(pad_x, int(y_base), name_w, int(row_h),
                               Qt.AlignmentFlag.AlignVCenter, name_display)

                    # ── Kalite barı ─────────────────────────────
                    status_txt_w = p.fontMetrics().horizontalAdvance("99%")
                    bx = pad_x + name_w + gap
                    bar_w = int(w - bx - pad_x - status_txt_w - 8)
                    by = int(y_base + (row_h - bar_h) / 2.0)

                    if status == "NOT_INCLUDED":
                        # Boş gri bar
                        p.setPen(Qt.PenStyle.NoPen)
                        p.setBrush(_C_BAR_BG)
                        p.drawRect(bx, by, bar_w, bar_h)
                    else:
                        # Bar arka plan
                        p.setPen(Qt.PenStyle.NoPen)
                        p.setBrush(_C_BAR_BG)
                        p.drawRect(bx, by, bar_w, bar_h)
                        # Doluluk (UP için quality, DOWN için 0)
                        fill_w = 0
                        if status != "DOWN":
                            clamped = min(100.0, max(0.0, quality))
                            fill_w = int(bar_w * clamped / 100.0)
                        if fill_w > 0:
                            p.setBrush(bar_c)
                            p.drawRect(bx, by, fill_w, bar_h)

                    # Bar çerçevesi
                    p.setPen(QPen(_C_BORDER, 1))
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.drawRect(bx, by, bar_w, bar_h)

                    # ── Status metni ─────────────────────────────
                    status_x = bx + bar_w + 4
                    if status == "NOT_INCLUDED":
                        status_txt = "N/A"
                    elif status == "DOWN":
                        status_txt = "DOWN"
                    else:
                        status_txt = f"{quality:.0f}%"
                    p.setFont(font_status)
                    p.setPen(fg)
                    p.drawText(status_x, int(y_base),
                               int(w - status_x - pad_x), int(row_h),
                               Qt.AlignmentFlag.AlignVCenter, status_txt)

                    # ── Satır altı çizgisi ─────────────────────
                    if i < n - 1:
                        p.setPen(QPen(_C_BORDER, 1))
                        p.drawLine(pad_x, int(y_base + row_h),
                                   w - pad_x, int(y_base + row_h))

                except Exception:
                    pass  # tek satır çökerse diğerleri çizilmeye devam etsin

        finally:
            try:
                p.end()
            except Exception:
                pass
