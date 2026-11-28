from typing import List

from data_types import Enemy


class EnemiesLayer:
    """Adapter: pushes the enemy list into the native map widget."""

    def __init__(self, map_widget):
        self.map = map_widget

    def update(self, enemies: List[Enemy]) -> None:
        payload = [
            {
                "id": e.team_id,
                "lat": e.lat,
                "lon": e.lon,
                "alt": e.alt,
                "heading": e.heading,
                "inside": e.inside_cone,
                "speed": e.speed,
            }
            for e in enemies
        ]
        self.map.updateEnemies(payload)
