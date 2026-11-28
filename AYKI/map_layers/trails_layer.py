import time
from collections import defaultdict, deque
from typing import Deque, Dict, List, Tuple

from data_types import Enemy


class TrailsLayer:
    """Trail history for enemy aircraft — efficient deque-based storage.

    Uses a deque per enemy so expired entries pop from the left in O(1).
    The payload is only pushed to the map widget when trails actually
    changed (new point added or expired).
    """

    def __init__(self, map_widget):
        self.map = map_widget
        self.points: Dict[int, Deque[Tuple[int, float, float]]] = defaultdict(
            lambda: deque(maxlen=1200)  # 1200 pts @ 10 Hz = 120 s
        )

    def update(self, enemies: List[Enemy], trail_seconds: float) -> None:
        now_ms = int(time.time() * 1000)
        expiry = now_ms - int(trail_seconds * 1000)

        changed = False
        current_ids = set()
        for e in enemies:
            current_ids.add(e.team_id)
            self.points[e.team_id].append((now_ms, e.lat, e.lon))
            changed = True

        # Prune expired trails and stale enemies
        for key in list(self.points.keys()):
            if key not in current_ids:
                self.points.pop(key, None)
                changed = True
            else:
                dq = self.points[key]
                while dq and dq[0][0] < expiry:
                    dq.popleft()
                    changed = True

        if not changed:
            return

        payload = {}
        for enemy_id, dq in self.points.items():
            pts = [[p[1], p[2]] for p in dq]
            if pts:
                payload[str(enemy_id)] = {"id": enemy_id, "points": pts}

        self.map.setTrails(payload)
