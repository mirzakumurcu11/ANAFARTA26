from data_types import OwnAircraft


class OwnAircraftLayer:
    """Adapter: pushes own-aircraft position into the native map widget."""

    def __init__(self, map_widget):
        self.map = map_widget

    def update(self, own: OwnAircraft) -> None:
        self.update_at(own, own.lat, own.lon)

    def update_at(self, own: OwnAircraft, lat: float, lon: float) -> None:
        self.map.updateOwn({"lat": lat, "lon": lon, "yaw": own.yaw})
