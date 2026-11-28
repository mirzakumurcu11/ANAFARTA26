"""
PyQt6 enemy list + blacklist widget — embedded in control_window's ENEMY GEOMETRY.
App-theme-consistent: matches control_window's dark QGroupBox style.
Connects to the shared YkiTcpClient for live data from ykiGorev.
"""
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QPainter
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app_fonts import UI_FONT_FAMILY, FONT_STACK

# ── App-theme-matching colors ──
BG = "#111318"
BG2 = "#09090B"
INPUT_BG = "#0d0f14"
BORDER = "#3F3F46"

TXT = "#FAFAFA"
MUTED = "#71717A"

GREEN = "#4ade80"
AMBER = "#fbbf24"
RED = "#f87171"
GOLD = "#fde047"
PURPLE = "#c084fc"

REASON_COLORS = {
    "FAST": RED,
    "SLOW": PURPLE,
    "ESCAPE": AMBER,
    "NO_CORNER": "#fb923c",
    "": MUTED,
}
REASON_LABELS = {
    "FAST": "ÇOK HIZLI",
    "SLOW": "ÇOK YAVAŞ",
    "ESCAPE": "KAÇIŞ",
    "NO_CORNER": "KISTIRILAMAZ",
    "": "—",
}


def _score_color(s: float | None) -> str:
    if s is None:
        return MUTED
    if s < 0.33:
        return RED
    if s < 0.60:
        return AMBER
    return GREEN


class ScoreBar(QWidget):
    """A small painted score bar widget — square, app-themed."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._score: float | None = None
        self._gated = False
        self.setMinimumHeight(20)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_score(self, score: float | None, gated: bool = False) -> None:
        self._score = score
        self._gated = gated
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        w = self.width()
        h = self.height()

        track_h = 6
        track_y = (h - track_h) // 2

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(INPUT_BG))
        p.drawRect(0, track_y, w, track_h)

        if self._gated or self._score is None:
            p.setPen(QColor(MUTED))
            p.setFont(QFont(UI_FONT_FAMILY, 8))
            p.drawText(8, 0, w - 16, h, Qt.AlignmentFlag.AlignVCenter, "skor yok")
            p.end()
            return

        col = QColor(_score_color(self._score))
        fill_w = max(4, int(w * self._score))
        p.setBrush(col)
        p.drawRect(0, track_y, fill_w, track_h)

        p.setPen(QColor(TXT))
        p.setFont(QFont(UI_FONT_FAMILY, 9, QFont.Weight.Bold))
        p.drawText(0, 0, w - 6, h,
                   Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   f"{self._score:.3f}")
        p.end()


class EnemyListWidget(QWidget):
    """Live enemy target list + blacklist, driven by YkiTcpClient."""

    def __init__(self, tcp_client, state=None, parent=None):
        super().__init__(parent)
        self._tcp = tcp_client
        self._state = state
        self.setObjectName("enemyListPanel")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self._targets: list = []
        self._blacklist_ids: list = []
        self._blacklist_reasons: dict = {}
        self._best_id: int | None = None
        self._best_score: float | None = None

        self._build_ui()
        self._connect_signals()

        # Initial poll timer — targets come from TCP signals
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(500)
        self._poll_timer.timeout.connect(self._poll)
        self._poll_timer.start()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(5)

        # ── Connection status bar ──────────────────────────────────────
        status_bar = QWidget()
        sb_lay = QHBoxLayout(status_bar)
        sb_lay.setContentsMargins(6, 4, 6, 4)
        sb_lay.setSpacing(5)

        self._conn_dot = QLabel("●")
        self._conn_dot.setStyleSheet(f"color: {AMBER}; font-size: 10px; background: transparent;")
        self._conn_label = QLabel("BAĞLANIYOR")
        self._conn_label.setStyleSheet(
            f"color: {AMBER}; font-weight: 700; font-size: 11px;"
            f"background: transparent;"
        )
        sb_lay.addWidget(self._conn_dot)
        sb_lay.addWidget(self._conn_label)
        sb_lay.addStretch()
        root.addWidget(status_bar)

        # ── Best target hero card ──────────────────────────────────────
        self._hero_card = QFrame()
        self._hero_card.setStyleSheet(
            f"QFrame {{ background: {BG}; border: 2px solid {GOLD}; }}"
        )
        hero_lay = QHBoxLayout(self._hero_card)
        hero_lay.setContentsMargins(10, 6, 10, 6)

        hero_left = QVBoxLayout()
        hero_left.setSpacing(1)
        hero_best_lbl = QLabel("EN IYI HEDEF")
        hero_best_lbl.setStyleSheet(
            f"color: {GOLD}; font-size: 9px; font-weight: 700;"
            f"background: transparent;"
        )
        self._hero_id = QLabel("—")
        self._hero_id.setStyleSheet(
            f"color: {TXT}; font-size: 18px; font-weight: 800;"
            f"font-family: {FONT_STACK}; background: transparent;"
        )
        hero_left.addWidget(hero_best_lbl)
        hero_left.addWidget(self._hero_id)

        hero_right = QVBoxLayout()
        hero_right.setSpacing(1)
        hero_score_lbl = QLabel("SKOR")
        hero_score_lbl.setStyleSheet(
            f"color: {MUTED}; font-size: 9px; font-weight: 700;"
            f"background: transparent;"
        )
        hero_score_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._hero_score = QLabel("—")
        self._hero_score.setStyleSheet(
            f"color: {GOLD}; font-size: 32px; font-weight: 800;"
            f"font-family: {FONT_STACK}; background: transparent;"
        )
        self._hero_score.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        hero_right.addWidget(hero_score_lbl)
        hero_right.addWidget(self._hero_score)

        hero_lay.addLayout(hero_left)
        hero_lay.addStretch()
        hero_lay.addLayout(hero_right)
        root.addWidget(self._hero_card)

        # ── Active targets section ─────────────────────────────────────
        targets_header = QWidget()
        th_lay = QHBoxLayout(targets_header)
        th_lay.setContentsMargins(0, 6, 0, 2)
        th_lay.setSpacing(6)
        lbl_t = QLabel("AKTIF HEDEFLER")
        lbl_t.setStyleSheet(
            f"color: {GREEN}; font-size: 11px; font-weight: 800;"
            f"background: transparent;"
        )
        self._lbl_tcount = QLabel("0")
        self._lbl_tcount.setStyleSheet(
            f"color: {MUTED}; font-size: 11px; font-weight: 800; background: transparent;"
        )
        th_lay.addWidget(lbl_t)
        th_lay.addStretch()
        th_lay.addWidget(self._lbl_tcount)
        root.addWidget(targets_header)

        self._targets_scroll = QScrollArea()
        self._targets_scroll.setWidgetResizable(True)
        self._targets_scroll.setStyleSheet(
            f"QScrollArea {{ background: {BG2}; border: none; }}"
        )
        self._targets_container = QWidget()
        self._targets_container.setStyleSheet(f"background: {BG2};")
        self._targets_layout = QVBoxLayout(self._targets_container)
        self._targets_layout.setContentsMargins(0, 0, 0, 0)
        self._targets_layout.setSpacing(3)
        self._targets_layout.addStretch()
        self._targets_scroll.setWidget(self._targets_container)
        root.addWidget(self._targets_scroll, 2)

        # ── Blacklist section ──────────────────────────────────────────
        bl_header = QWidget()
        blh_lay = QHBoxLayout(bl_header)
        blh_lay.setContentsMargins(0, 8, 0, 2)
        blh_lay.setSpacing(6)
        lbl_b = QLabel("BLACKLIST")
        lbl_b.setStyleSheet(
            f"color: {RED}; font-size: 11px; font-weight: 800;"
            f"background: transparent;"
        )
        self._lbl_bcount = QLabel("0")
        self._lbl_bcount.setStyleSheet(
            f"color: {RED}; font-size: 11px; font-weight: 800; background: transparent;"
        )
        blh_lay.addWidget(lbl_b)
        blh_lay.addStretch()
        blh_lay.addWidget(self._lbl_bcount)
        bl_perm = QLabel("kalici — yaris boyu skora girmez")
        bl_perm.setStyleSheet(
            f"color: {MUTED}; font-size: 8px; background: transparent;"
        )
        root.addWidget(bl_header)
        root.addWidget(bl_perm)

        self._bl_scroll = QScrollArea()
        self._bl_scroll.setWidgetResizable(True)
        self._bl_scroll.setStyleSheet(
            f"QScrollArea {{ background: {BG2}; border: none; }}"
        )
        self._bl_container = QWidget()
        self._bl_container.setStyleSheet(f"background: {BG2};")
        self._bl_layout = QVBoxLayout(self._bl_container)
        self._bl_layout.setContentsMargins(0, 0, 0, 0)
        self._bl_layout.setSpacing(3)
        self._bl_layout.addStretch()
        self._bl_scroll.setWidget(self._bl_container)
        root.addWidget(self._bl_scroll, 1)

    def _connect_signals(self) -> None:
        self._tcp.targets_received.connect(self._on_targets)
        self._tcp.connected.connect(self._on_connection)

    def _on_connection(self, connected: bool) -> None:
        if connected:
            self._conn_dot.setStyleSheet(f"color: {GREEN}; font-size: 10px; background: transparent;")
            self._conn_label.setText("CANLI")
            self._conn_label.setStyleSheet(
                f"color: {GREEN}; font-weight: 700; font-size: 11px;"
                f"background: transparent;"
            )
        else:
            self._conn_dot.setStyleSheet(f"color: {RED}; font-size: 10px; background: transparent;")
            self._conn_label.setText("BAGLI DEGIL")
            self._conn_label.setStyleSheet(
                f"color: {RED}; font-weight: 700; font-size: 11px;"
                f"background: transparent;"
            )
            self._clear_ui()

    def _poll(self) -> None:
        """Fallback poll if signals aren't firing."""
        if not self._tcp.is_connected:
            return
        # The TCP client polls automatically — we just ensure UI syncs
        pass

    def _on_targets(self, data: dict) -> None:
        if not data:
            return
        targets = data.get("targets", [])
        bl = data.get("blacklist", {})
        self._best_id = data.get("best_id")
        self._best_score = data.get("best_score")

        # ── AUTO modda YKI'nin sectigi dusmani state'e yansit ──────
        if self._state is not None and self._best_id is not None:
            self._state.auto_target_enemy_id = int(self._best_id)

        self._blacklist_ids = bl.get("blacklisted_ids", [])
        self._blacklist_reasons = bl.get("reasons", {})

        # Filter active targets
        self._targets = [t for t in targets if t.get("status") in ("scored", "alt_gated", "no_feat")]
        self._targets.sort(
            key=lambda t: (t.get("score") is not None, t.get("score") or -1),
            reverse=True,
        )
        self._render()

    def _clear_ui(self) -> None:
        self._hero_id.setText("—")
        self._hero_score.setText("—")
        self._hero_score.setStyleSheet(
            f"color: {MUTED}; font-size: 32px; font-weight: 800;"
            f"font-family: {FONT_STACK}; background: transparent;"
        )
        self._lbl_tcount.setText("0")
        self._lbl_bcount.setText("0")
        self._clear_layout(self._targets_layout)
        self._clear_layout(self._bl_layout)

    def _clear_layout(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                self._clear_layout(item.layout())
        # Re-add stretch
        layout.addStretch()

    def _render(self) -> None:
        if self._best_score is not None:
            self._hero_id.setText(f"#{self._best_id}")
            self._hero_score.setText(f"{self._best_score:.3f}")
            self._hero_score.setStyleSheet(
                f"color: {_score_color(self._best_score)}; font-size: 32px; font-weight: 800;"
                f"font-family: {FONT_STACK}; background: transparent;"
            )
        else:
            self._hero_id.setText("—")
            self._hero_score.setText("—")
            self._hero_score.setStyleSheet(
                f"color: {MUTED}; font-size: 32px; font-weight: 800;"
                f"font-family: {FONT_STACK}; background: transparent;"
            )

        # Targets
        self._clear_layout(self._targets_layout)
        for t in self._targets:
            is_best = (t["id"] == self._best_id and t.get("score") is not None)
            self._add_target_card(t, is_best)
        self._lbl_tcount.setText(str(len(self._targets)))

        # Blacklist
        self._clear_layout(self._bl_layout)
        for eid in self._blacklist_ids:
            reason = self._blacklist_reasons.get(str(eid), self._blacklist_reasons.get(eid, ""))
            self._add_bl_card(eid, reason)
        self._lbl_bcount.setText(str(len(self._blacklist_ids)))

    def _add_target_card(self, t: dict, is_best: bool) -> None:
        gated = t.get("status") == "alt_gated"
        border_col = GOLD if is_best else BORDER
        border_w = "2px" if is_best else "1px"

        card = QFrame()
        card.setStyleSheet(
            f"QFrame {{ background: {BG}; border: {border_w} solid {border_col}; }}"
        )
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(8, 4, 8, 6)
        card_lay.setSpacing(3)

        top = QHBoxLayout()
        top.setSpacing(6)
        id_lbl = QLabel(f"#{t['id']}")
        id_lbl.setStyleSheet(
            f"color: {GOLD if is_best else TXT}; font-size: 16px; font-weight: 800;"
            f"font-family: {FONT_STACK}; background: transparent;"
        )
        top.addWidget(id_lbl)
        if is_best:
            best_badge = QLabel("EN IYI")
            best_badge.setStyleSheet(
                f"color: {GOLD}; font-size: 9px; font-weight: 700;"
                f"background: transparent;"
            )
            top.addWidget(best_badge)
        if gated:
            gated_badge = QLabel("IRTIFA DISI")
            gated_badge.setStyleSheet(
                f"color: {AMBER}; background: #1a1400; font-size: 9px;"
                f"font-weight: 700; padding: 1px 5px; border: 1px solid {AMBER};"
            )
            top.addWidget(gated_badge)
        top.addStretch()

        add_bl_btn = QPushButton("Kara Liste")
        add_bl_btn.setFixedSize(55, 18)
        add_bl_btn.setStyleSheet(
            f"QPushButton {{"
            f" color: {TXT}; background: transparent;"
            f" border: 1px solid {BORDER}; font-size: 8px; font-weight: 600;"
            f" padding: 0px 4px;"
            f"}}"
            f"QPushButton:hover {{ color: {RED}; border-color: {RED}; }}"
        )
        add_bl_btn.clicked.connect(lambda _, eid=t['id']: self._tcp.add_blacklist(eid))
        top.addWidget(add_bl_btn)

        card_lay.addLayout(top)

        # ── Info row: ALT · SPD · DIST ──────────────────────────────────
        info_row = QHBoxLayout()
        info_row.setSpacing(8)
        alt_s = f"⬆{t.get('alt',0):.0f}m" if t.get('alt') is not None else "—"
        spd_s = f"→{t.get('speed',0):.1f}" if t.get('speed') is not None else "—"
        dist_s = f"◎{t.get('distance',0):.0f}m" if t.get('distance') is not None else "—"
        for txt, clr in [(alt_s, GREEN), (spd_s, "#60a5fa"), (dist_s, AMBER)]:
            lbl = QLabel(txt)
            lbl.setStyleSheet(
                f"color: {clr}; font-size: 10px; font-weight: 600;"
                f"background: transparent;"
            )
            info_row.addWidget(lbl)
        info_row.addStretch()
        card_lay.addLayout(info_row)

        bar = ScoreBar()
        bar.set_score(t.get("score"), gated)
        card_lay.addWidget(bar)

        self._targets_layout.insertWidget(self._targets_layout.count() - 1, card)

    def _add_bl_card(self, eid: int, reason: str) -> None:
        col = REASON_COLORS.get(reason, MUTED)
        card = QFrame()
        card.setStyleSheet(f"QFrame {{ background: {BG}; border: 1px solid {BORDER}; }}")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(8, 4, 8, 6)
        card_lay.setSpacing(3)

        row = QHBoxLayout()
        row.setSpacing(6)
        id_lbl = QLabel(f"#{eid}")
        id_lbl.setStyleSheet(
            f"color: {TXT}; font-size: 16px; font-weight: 800;"
            f"font-family: {FONT_STACK}; background: transparent;"
        )
        row.addWidget(id_lbl)

        badge = QLabel(REASON_LABELS.get(reason, reason or "—"))
        badge.setStyleSheet(
            f"color: #09090B; background: {col}; font-size: 9px;"
            f"font-weight: 700; padding: 1px 7px;"
        )
        row.addWidget(badge)
        row.addStretch()
        card_lay.addLayout(row)

        bottom = QHBoxLayout()
        bottom.setSpacing(4)
        perm_lbl = QLabel("KALICI - bir daha skora girmez")
        perm_lbl.setStyleSheet(f"color: {MUTED}; font-size: 8px; background: transparent;")
        bottom.addWidget(perm_lbl)
        bottom.addStretch()

        remove_btn = QPushButton("Cikar")
        remove_btn.setFixedSize(50, 20)
        remove_btn.setStyleSheet(
            f"QPushButton {{"
            f" color: {TXT}; background: transparent;"
            f" border: 1px solid {BORDER}; font-size: 8px; font-weight: 600;"
            f" padding: 0px 4px;"
            f"}}"
            f"QPushButton:hover {{ color: {RED}; border-color: {RED}; }}"
        )
        remove_btn.clicked.connect(lambda: self._tcp.remove_blacklist(eid))
        bottom.addWidget(remove_btn)
        card_lay.addLayout(bottom)

        self._bl_layout.insertWidget(self._bl_layout.count() - 1, card)
