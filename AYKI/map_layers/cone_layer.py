class ConeLayer:
    """Adapter: cone polygon drawn by the native map widget."""

    def __init__(self, map_widget):
        self.map = map_widget

    def update(self, coords, has_enemy_inside: bool, low_altitude: bool) -> None:
        if not coords:
            self.map.setCone(None)
            return
        color = "#ff3f3f" if has_enemy_inside else "#ffffff"
        fill_opacity = 0.0 if low_altitude else 0.25
        self.map.setCone({"coords": coords, "color": color, "fillOpacity": fill_opacity})
