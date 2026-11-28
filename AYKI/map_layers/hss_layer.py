from typing import List

from data_types import Hss


class HssLayer:
    """Adapter: HSS zones drawn by the native map widget."""

    def __init__(self, map_widget):
        self.map = map_widget

    def update(self, hss_items: List[Hss], active: bool, own_lat: float = 0.0, own_lon: float = 0.0) -> None:
        """Always draw HSS zones on the map — never hide them.

        When `active` is False (HSS mode OFF), zones render in yellow.
        When `active` is True  (HSS mode ON),  zones render in red.
        """
        payload = [
            {
                "id": h.hss_id,
                "lat": h.lat,
                "lon": h.lon,
                "radius": h.radius,
                "active": bool(active),
            }
            for h in hss_items
        ]
        self.map.setHss(payload)
