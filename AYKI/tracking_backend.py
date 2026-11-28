from __future__ import annotations

from typing import List

from app_state import AppState
from cone_math import is_enemy_inside_cone
from data_types import Enemy
from event_bus import EventBus


class TrackingBackend:
    def __init__(self, state: AppState, event_bus: EventBus):
        self.state = state
        self.event_bus = event_bus

        self.event_bus.own_aircraft_updated.connect(lambda _own: self._refresh())
        self.event_bus.enemies_updated.connect(lambda _enemies: self._refresh())
        self.event_bus.state_changed.connect(self._on_state_changed)

    def _on_state_changed(self, tag: str) -> None:
        if tag in {"cone", "modes", "follow"}:
            self._refresh()

    def _refresh(self) -> None:
        enemies: List[Enemy] = list(self.state.enemies.values())
        own = self.state.own_aircraft

        in_cone_ids = []
        for enemy in enemies:
            inside = self.state.lock_enabled and is_enemy_inside_cone(
                enemy,
                own,
                self.state.cone_length,
                self.state.cone_fov,
                self.state.cone_back,
            )
            enemy.inside_cone = bool(inside)
            if inside:
                in_cone_ids.append(int(enemy.team_id))

        self.state.enemy_ids_in_cone = in_cone_ids
        self.state.enemy_in_cone = len(in_cone_ids) > 0
        self.event_bus.state_changed.emit("enemy_in_cone")
