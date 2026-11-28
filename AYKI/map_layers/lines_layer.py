from typing import Optional


class LinesLayer:
    """Adapter: nearest / follow lines drawn by the native map widget."""

    def __init__(self, map_widget):
        self.map = map_widget

    def set_nearest(self, coords: Optional[list], dist_m: float = 0.0) -> None:
        self.map.setNearestLine(coords, dist_m)

    def set_follow(self, coords: Optional[list], dist_m: float = 0.0) -> None:
        self.map.setFollowLine(coords, dist_m)
