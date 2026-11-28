"""Portable data-directory paths for the anafarta_pyqt application.

All data that was previously scattered under ~/Videos/anafarta* is now
relative to the application directory itself, so the whole folder can be
copied to another computer and work immediately.

Layout:
  anafarta_pyqt/
    ├── tiles/          ← tile cache (ESRI/OSM map tiles)
    ├── recordings/     ← GStreamer .ts recordings
    ├── leaflet/        ← static leaflet files (already here)
    ├── config/         ← settings.json (already here)
    └── ...
"""

from __future__ import annotations

import os
from pathlib import Path

# ── Application root directory (the anafarta_pyqt folder itself) ─────
APP_DIR = Path(__file__).resolve().parent

# ── Tile cache ──────────────────────────────────────────────────────
# Online'ken gezilen bölgeler otomatik cache'e düşer,
# offline'ken cache'den okunur.
TILES_DIR = APP_DIR / "tiles"

# ── Video recordings ────────────────────────────────────────────────
# GStreamer filesink'in .ts kayıtları buraya yazılır.
RECORDINGS_DIR = APP_DIR / "recordings"

# ── Config ──────────────────────────────────────────────────────────
CONFIG_DIR = APP_DIR / "config"


def ensure_dirs() -> None:
    """Create all data directories if they don't exist."""
    TILES_DIR.mkdir(parents=True, exist_ok=True)
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
