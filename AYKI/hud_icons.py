"""Mission Planner HUD icon cache — loads PNGs as QPixmap lazily.

Uses lazy loading: QPixmap objects are created only on first access,
not at import time, so no QApplication is required at module load.

Usage:
    from hud_icons import HudIcons
    pix = HudIcons.batt_4   # returns QPixmap (lazy-loaded, cached)
"""

import os
from PyQt6.QtGui import QPixmap

_IMAGES_DIR = os.path.join(os.path.dirname(__file__), "images")
_cache: dict = {}


def _load(name: str) -> QPixmap:
    """Load a PNG and cache the QPixmap."""
    if name not in _cache:
        path = os.path.join(_IMAGES_DIR, name)
        _cache[name] = QPixmap(path) if os.path.exists(path) else QPixmap()
    return _cache[name]


# Mapping of HudIcons attribute names → PNG filenames
_ICON_MAP = {
    "batt_1": "batt_1.png",
    "batt_2": "batt_2.png",
    "batt_3": "batt_3.png",
    "batt_4": "batt_4.png",
    "batt_red": "batt_red.png",
    "batt_yellow": "batt_yellow.png",
    "ekf_green": "ekf_green.png",
    "ekf_red": "ekf_red.png",
    "ekf_yellow": "ekf_yellow.png",
    "vibe_green": "vibe_green.png",
    "vibe_red": "vibe_red.png",
    "vibe_yellow": "vibe_yellow.png",
    "prearm_green": "prearm_green.png",
    "prearm_red": "prearm_red.png",
    "nogps_wide": "nogps_wide.png",
    "nofix_wide": "nofix_wide.png",
    "fix2d_wide": "2dfix_wide.png",
    "fix3d_wide": "3dfix_wide.png",
    "fix3ddgps_wide": "3ddgps_wide.png",
    "rtkfloat_wide": "rtkfloat_wide.png",
    "rtkfixed_wide": "rtkfixed_wide.png",
    "unknown": "unknown.png",
}


class _LazyIconsMeta(type):
    """Metaclass that lazy-loads QPixmap on first attribute access."""

    def __getattr__(cls, name: str):
        if name in _ICON_MAP:
            return _load(_ICON_MAP[name])
        raise AttributeError(f"type object 'HudIcons' has no attribute '{name}'")

    def __setattr__(cls, name: str, value) -> None:
        if name in _ICON_MAP:
            raise AttributeError(f"Cannot set HudIcons.{name}")
        super().__setattr__(name, value)


class HudIcons(metaclass=_LazyIconsMeta):
    """Static cache of all HUD icons — mirrors HUDT.Designer.cs properties.

    All icons are loaded lazily and cached globally.
    Access like: HudIcons.batt_4, HudIcons.ekf_green, etc.
    """

    _GPS_ICON_NAMES = {
        0: "nogps_wide",
        1: "nofix_wide",
        2: "fix2d_wide",
        3: "fix3d_wide",
        4: "fix3ddgps_wide",
        5: "rtkfloat_wide",
        6: "rtkfixed_wide",
    }

    @classmethod
    def gps_icon(cls, fix_type: int) -> QPixmap:
        """Return GPS status icon for a given fix type (0-6)."""
        name = cls._GPS_ICON_NAMES.get(fix_type, "unknown")
        return _load(_ICON_MAP[name])

    @classmethod
    def battery_icon(cls, remaining_pct: float) -> QPixmap:
        """Return battery icon for remaining percentage."""
        if remaining_pct > 75:
            return _load(_ICON_MAP["batt_4"])
        elif remaining_pct > 50:
            return _load(_ICON_MAP["batt_3"])
        elif remaining_pct > 25:
            return _load(_ICON_MAP["batt_2"])
        return _load(_ICON_MAP["batt_1"])
