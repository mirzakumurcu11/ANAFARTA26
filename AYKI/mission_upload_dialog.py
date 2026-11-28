"""
Mission Planner'daki ProgressReporterDialogue'un PyQt6 karşılığı.

Görev yükleme (upload) sırasında ilerleme çubuğu, WP bazında durum metni
ve iptal butonu gösteren modal bir dialog.

Kullanım:
    dlg = MissionUploadDialog(parent, total_wp_count)
    dlg.upload_started.connect(worker_fn)   # worker_fn(dlg) -> thread'te çalışır
    dlg.exec()  # modal, upload bitene kadar bekler
"""

from __future__ import annotations

import threading
from typing import Callable, Optional

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ui_scale import scale, scale_pt


class MissionUploadDialog(QDialog):
    """Modal ilerleme dialog'u — görev yükleme durumunu gösterir."""

    # Kullanıcı iptal ettiğinde tetiklenir (çarpı veya İptal butonu)
    cancelled_by_user = pyqtSignal()

    # Worker thread'ten UI'ya sinyaller (queued connection ile thread-safe)
    _progress_signal = pyqtSignal(int, str)   # (percent 0-100, status_text)
    _done_signal = pyqtSignal(bool, str)       # (success, message)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        total_wp: int = 0,
        title: str = "Görev Yükleniyor",
    ) -> None:
        super().__init__(parent)
        self._total_wp = total_wp
        self._cancelled = False
        self._finished = False
        self._lock = threading.Lock()

        self.setWindowTitle(title)
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.CustomizeWindowHint
            | Qt.WindowType.WindowTitleHint
        )
        self.setMinimumWidth(scale(420))
        self.setModal(True)

        self._build_ui()
        self._connect_signals()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(scale(16), scale(14), scale(16), scale(14))
        layout.setSpacing(scale(10))

        # ── Üst satır: başlık + çarpı (iptal/kapat) ──
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)

        self._title_label = QLabel("Görev yükleniyor...")
        self._title_label.setStyleSheet(
            f"font-size:{scale_pt(11)}pt;font-weight:700;color:#e0e0e0;"
        )
        top.addWidget(self._title_label)
        top.addStretch()

        self._close_btn = QPushButton("✕")
        self._close_btn.setFixedSize(scale(28), scale(28))
        self._close_btn.setStyleSheet(
            "QPushButton{font-size:14pt;color:#aaa;background:transparent;border:none;}"
            "QPushButton:hover{color:#fff;background:#c0392b;border-radius:4px;}"
        )
        self._close_btn.setToolTip("İptal et / Kapat")
        top.addWidget(self._close_btn)
        layout.addLayout(top)

        # ── Durum metni (hangi WP yükleniyor) ──
        self._status_label = QLabel("Hazırlanıyor...")
        self._status_label.setStyleSheet(
            f"font-size:{scale_pt(9.5)}pt;color:#b0b0b0;padding:2px 0;"
        )
        self._status_label.setWordWrap(True)
        layout.addWidget(self._status_label)

        # ── İlerleme çubuğu ──
        self._progress = QProgressBar()
        self._progress.setMinimum(0)
        self._progress.setMaximum(100)
        self._progress.setValue(0)
        self._progress.setTextVisible(True)
        self._progress.setFormat("%p%")
        self._progress.setFixedHeight(scale(22))
        self._progress.setStyleSheet(
            "QProgressBar{"
            "border:1px solid #555;border-radius:3px;"
            "background:#2a2a2a;text-align:center;"
            f"font-size:{scale_pt(9)}pt;color:#ccc;"
            "}"
            "QProgressBar::chunk{"
            "background:qlineargradient(x1:0,y1:0,x2:1,y2:0,"
            "stop:0 #1a7a2a,stop:1 #2ecc71);"
            "border-radius:2px;"
            "}"
        )
        layout.addWidget(self._progress)

        # ── Alt buton satırı ──
        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.addStretch()

        self._cancel_btn = QPushButton("İptal")
        self._cancel_btn.setFixedSize(scale(80), scale(30))
        self._cancel_btn.setStyleSheet(
            "QPushButton{"
            f"font-size:{scale_pt(9)}pt;font-weight:600;"
            "color:#e0e0e0;background:#555;border:1px solid #777;border-radius:4px;"
            "}"
            "QPushButton:hover{background:#c0392b;border-color:#e74c3c;}"
        )
        bottom.addWidget(self._cancel_btn)
        layout.addLayout(bottom)

        self.setStyleSheet(
            "QDialog{background:#1e1e1e;border:1px solid #444;border-radius:6px;}"
        )

    def _connect_signals(self) -> None:
        self._close_btn.clicked.connect(self._on_close)
        self._cancel_btn.clicked.connect(self._on_close)
        self._progress_signal.connect(self._apply_progress)
        self._done_signal.connect(self._apply_done)

    # ── Public API (worker thread'ten çağrılır) ──────────────────────────

    def update_progress(self, percent: int, status: str) -> None:
        """Worker thread'ten çağrılır — ilerleme ve durum metnini günceller."""
        self._progress_signal.emit(percent, status)

    def mark_done(self, success: bool, message: str) -> None:
        """Worker thread'ten çağrılır — işlem bitti."""
        self._done_signal.emit(success, message)

    def is_cancelled(self) -> bool:
        """Worker thread'ten periyodik kontrol — kullanıcı iptal etti mi?"""
        with self._lock:
            return self._cancelled

    # ── Internal slots (main thread) ────────────────────────────────────

    def _apply_progress(self, percent: int, status: str) -> None:
        self._progress.setValue(percent)
        self._status_label.setText(status)

    def _apply_done(self, success: bool, message: str) -> None:
        self._finished = True
        self._progress.setValue(100 if success else self._progress.value())
        self._status_label.setText(message)
        if success:
            self._progress.setStyleSheet(
                "QProgressBar{"
                "border:1px solid #555;border-radius:3px;"
                "background:#2a2a2a;text-align:center;"
                f"font-size:{scale_pt(9)}pt;color:#ccc;"
                "}"
                "QProgressBar::chunk{"
                "background:qlineargradient(x1:0,y1:0,x2:1,y2:0,"
                "stop:0 #1a6a2a,stop:1 #27ae60);"
                "border-radius:2px;"
                "}"
            )
            self._title_label.setText("✓ Görev Yüklendi")
            self._title_label.setStyleSheet(
                f"font-size:{scale_pt(11)}pt;font-weight:700;color:#2ecc71;"
            )
            # Başarılıysa kısa süre gösterip kapat
            QTimer.singleShot(1200, self.accept)
        else:
            self._progress.setStyleSheet(
                "QProgressBar{"
                "border:1px solid #555;border-radius:3px;"
                "background:#2a2a2a;text-align:center;"
                f"font-size:{scale_pt(9)}pt;color:#ccc;"
                "}"
                "QProgressBar::chunk{"
                "background:#c0392b;border-radius:2px;"
                "}"
            )
            self._title_label.setText("✗ Hata")
            self._title_label.setStyleSheet(
                f"font-size:{scale_pt(11)}pt;font-weight:700;color:#e74c3c;"
            )
            self._cancel_btn.setText("Kapat")
            self._cancel_btn.setStyleSheet(
                "QPushButton{"
                f"font-size:{scale_pt(9)}pt;font-weight:600;"
                "color:#e0e0e0;background:#555;border:1px solid #777;border-radius:4px;"
                "}"
                "QPushButton:hover{background:#666;}"
            )
            self._close_btn.setToolTip("Kapat")

    def _on_close(self) -> None:
        if self._finished:
            self.reject()
        else:
            with self._lock:
                self._cancelled = True
            self._status_label.setText("İptal ediliyor...")
            self._cancel_btn.setEnabled(False)
            self._close_btn.setEnabled(False)
            self.cancelled_by_user.emit()

    def closeEvent(self, event) -> None:
        """Çarpıya basınca iptal et (bitmediyse) veya kapat (bittiyse)."""
        self._on_close()
        if not self._finished:
            event.ignore()  # worker bitene kadar kapatma
        else:
            event.accept()