"""Throttled enemy list — updates at max 5 Hz to prevent UI freezes.

The incoming enemy stream runs at 10-20 Hz.  Every set_data() call used to
clear() + addItem() for every enemy, which triggers O(n) Qt layout events
per item and freezes the UI with 3+ enemies.  Now we:
  • Buffer incoming data and rebuild the list at most every 200 ms.
  • Pause layout / signals during the rebuild so only ONE layout pass runs.
  • Reuse existing QListWidgetItem objects when possible.
  • Keep the scroll position stable across updates.
"""
from typing import List

from PyQt6.QtCore import QTimer, pyqtSignal
from PyQt6.QtWidgets import QListWidget, QListWidgetItem

from data_types import Enemy, OwnAircraft
from geo_math import distance_m

# ── Throttle: UI'ı en fazla 5 Hz güncelle (200 ms) ──────────────────
_REFRESH_MS = 200


class EnemyListView(QListWidget):
    enemy_selected = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._enemies: List[Enemy] = []
        self._own = OwnAircraft()
        self._pending = False

        self.itemClicked.connect(self._on_item_clicked)

        # Throttle timer — flushes buffered data at most every _REFRESH_MS
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._flush)

    def set_data(self, own: OwnAircraft, enemies: List[Enemy]) -> None:
        """Buffer latest data; the actual UI update is throttled."""
        self._own = own
        self._enemies = list(enemies)
        if not self._pending:
            self._pending = True
            self._timer.start(_REFRESH_MS)

    def _flush(self) -> None:
        """Rebuild the list widget — called at most every _REFRESH_MS ms."""
        self._pending = False

        # Sort by distance
        rows = []
        for enemy in self._enemies:
            d = distance_m(self._own.lat, self._own.lon, enemy.lat, enemy.lon)
            rows.append((d, enemy))
        rows.sort(key=lambda x: x[0])

        # ── Preserve vertical scroll position ──────────────────────
        vbar = self.verticalScrollBar()
        old_scroll = vbar.value() if vbar else 0
        at_bottom = vbar and old_scroll >= (vbar.maximum() - 2)

        # ── Block signals & layout during rebuild ──────────────────
        self.blockSignals(True)
        self.setUpdatesEnabled(False)

        try:
            existing = self.count()
            needed = len(rows)

            # Remove excess items
            while self.count() > needed:
                self.takeItem(self.count() - 1)

            # Update or create items
            for i, (d, enemy) in enumerate(rows):
                text = (
                    f"ID {enemy.team_id} | d={d:.0f}m | "
                    f"lat={enemy.lat:.6f} lon={enemy.lon:.6f} "
                    f"alt={enemy.alt:.1f} hdg={enemy.heading:.1f}"
                )
                if i < existing:
                    item = self.item(i)
                    item.setText(text)
                    item.setData(32, enemy.team_id)
                else:
                    item = QListWidgetItem(text)
                    item.setData(32, enemy.team_id)
                    self.addItem(item)
        finally:
            self.setUpdatesEnabled(True)
            self.blockSignals(False)

        # Restore scroll
        if vbar:
            if at_bottom:
                vbar.setValue(vbar.maximum())
            else:
                vbar.setValue(min(old_scroll, vbar.maximum()))

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        enemy_id = int(item.data(32))
        self.enemy_selected.emit(enemy_id)

