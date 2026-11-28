from datetime import datetime, timezone
import json

from PyQt6.QtCore import QTimer, QUrl
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QWidget


class FooterBar(QWidget):
    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.state = state

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)
        self.aircraft_label = QLabel("aircraft gps : --:--:--")
        self.internet_label = QLabel("internet gps : --:--:--")
        layout.addWidget(self.aircraft_label)
        layout.addStretch(1)
        layout.addWidget(self.internet_label)

        self.aircraft_timer = QTimer(self)
        self.aircraft_timer.setInterval(1000)
        self.aircraft_timer.timeout.connect(self._update_aircraft_time)
        self.aircraft_timer.start()

        # ── Async HTTP — never blocks the UI ──────────────────────────────
        self._http = QNetworkAccessManager(self)
        self._pending = False  # guard against overlapping requests

        self.internet_timer = QTimer(self)
        self.internet_timer.setInterval(500)
        self.internet_timer.timeout.connect(self._fetch_internet_time)
        self.internet_timer.start()

    def _update_aircraft_time(self):
        own = self.state.own_aircraft
        # Only show aircraft time when we have valid GPS data (lat/lon non-zero
        # and timestamp comes from actual telemetry, not fallback).
        if own.timestamp_ms > 0 and (abs(own.lat) > 0.0001 or abs(own.lon) > 0.0001):
            dt = datetime.fromtimestamp(own.timestamp_ms / 1000.0, tz=timezone.utc)
            dt_local = dt.astimezone()
            self.aircraft_label.setText(f"aircraft gps : {dt_local.strftime('%H:%M:%S')}")
        else:
            self.aircraft_label.setText("aircraft gps : --:--:--")

    # ── Async internet time (non-blocking) ───────────────────────────────

    def _fetch_internet_time(self):
        if self._pending:
            return  # skip this tick — last request still in flight
        self._pending = True

        req = QNetworkRequest(QUrl("https://worldtimeapi.org/api/timezone/Etc/UTC"))
        req.setRawHeader(b"User-Agent", b"AnafartaControl/1.0")
        req.setTransferTimeout(2000)

        reply = self._http.get(req)
        # Lambda reply'ı default argüman olarak tutar; eğer C++ tarafı
        # reply'ı erken silerse ölü nesneye erişim RuntimeError fırlatır.
        # sender() ile canlı QObject almak yerine, handler içinde try/except
        # zaten var — ama lambda'nın kendisi de tetiklenirken reply ölüyse
        # patlamasın diye no-arg lambda + sender() kullanıyoruz.
        reply.finished.connect(self._on_time_reply)

    def _on_time_reply(self, *args):
        # Sinyal no-arg connected; reply'ı sender() ile al. Eğer C++ tarafı
        # reply'ı çoktan silmişse sender() None döner — güvenli çık.
        reply = self.sender()
        if reply is None:
            self._pending = False
            return
        self._pending = False
        # Önce sinyali disconnect et — reply silindikten sonra tekrar
        # tetiklenirse lambda ölü nesneye erişip crash olmasın.
        try:
            reply.finished.disconnect()
        except (TypeError, RuntimeError):
            pass
        try:
            if reply.error() == QNetworkReply.NetworkError.NoError:
                payload = json.loads(reply.readAll().data().decode("utf-8"))
                dt_str = payload.get("datetime", "")
                dt_utc = datetime.fromisoformat(dt_str)
                dt_local = dt_utc.astimezone()
                self.internet_label.setText(f"internet gps : {dt_local.strftime('%H:%M:%S')}")
            else:
                # Primary failed — try Google Date header as fallback
                self._fetch_google_fallback()
        except RuntimeError:
            pass  # C++ object already deleted
        except Exception:
            try:
                self._fetch_google_fallback()
            except Exception:
                pass
        finally:
            try:
                reply.deleteLater()
            except RuntimeError:
                pass

    def _fetch_google_fallback(self):
        req = QNetworkRequest(QUrl("https://www.google.com"))
        req.setRawHeader(b"User-Agent", b"AnafartaControl/1.0")
        req.setTransferTimeout(1500)

        reply = self._http.head(req)
        reply.finished.connect(self._on_google_reply)

    def _on_google_reply(self, *args):
        reply = self.sender()
        if reply is None:
            return
        # Önce sinyali disconnect et — reply silindikten sonra tekrar
        # tetiklenirse lambda ölü nesneye erişip crash olmasın.
        try:
            reply.finished.disconnect()
        except (TypeError, RuntimeError):
            pass
        try:
            if reply.error() == QNetworkReply.NetworkError.NoError:
                date_header = reply.rawHeader(b"Date").data().decode("utf-8")
                dt_utc = datetime.strptime(date_header, "%a, %d %b %Y %H:%M:%S %Z")
                dt_local = dt_utc.replace(tzinfo=timezone.utc).astimezone()
                self.internet_label.setText(f"internet gps : {dt_local.strftime('%H:%M:%S')}")
        except RuntimeError:
            pass  # C++ object already deleted
        except Exception:
            pass
        finally:
            try:
                reply.deleteLater()
            except RuntimeError:
                pass

    def stop(self):
        self.aircraft_timer.stop()
        self.internet_timer.stop()

