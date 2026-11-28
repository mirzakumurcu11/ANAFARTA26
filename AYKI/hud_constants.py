"""Mission Planner HUD — modernised colour, font, and proportion constants."""

from PyQt6.QtGui import QColor

# ── Sky / Ground (modern dark military palette) ────────────────────
C_SKY_TOP    = QColor("#0a1628")
C_SKY_HOR    = QColor("#1a3550")
C_GND_HOR    = QColor("#3a2a1a")
C_GND_BOT    = QColor("#1a1008")

# ── HUD foreground ─────────────────────────────────────────────────
C_HUD        = QColor("#d0e8ff")
C_HUD_DIM    = QColor("#506070")
C_AIRCRAFT   = QColor(220, 255, 80, 20)
C_TARGET     = QColor("#00e050")
# Off-scale target markers (speed/alt tapes, xtrack/turn max).
C_TARGET_DIM = QColor("#ff00ff")   # bright magenta
# Ground-course marker on the heading tape. Was #1a1a2e (near-black → invisible
# against the black HUD); now a visible magenta, distinct from the green
# target-heading marker.
C_COURSE     = QColor("#ff4fd8")
C_RED        = QColor("#ff3040")
C_ORANGE     = QColor("#ff9500")
C_YELLOW     = QColor("#ffd60a")

# ── Overlays ───────────────────────────────────────────────────────
C_OVERLAY    = QColor(40, 20, 30, 45)
C_WHITE_SOFT = QColor(180, 220, 240, 255)
C_ALT_GROUND = QColor(80, 180, 140, 90)
C_BLACK      = QColor("#080c14")

# ── Message severity ───────────────────────────────────────────────
C_MSG_SEV = {
    0: QColor("#ff3040"), 1: QColor("#ff3040"),
    2: QColor("#ff6b6b"), 3: QColor("#ff6b6b"),
    4: QColor("#ffd60a"), 5: QColor("#ffd60a"),
    6: QColor("#90b8d0"), 7: QColor("#607080"),
}

# ── Special ────────────────────────────────────────────────────────
C_NO_LINK_BG     = QColor(200, 10, 10, 40)
C_NO_LINK_BANNER = QColor(160, 10, 10, 180)
C_NO_LINK_TEXT   = QColor("#ff4040")
C_VSI            = QColor("#2090d0")
C_AOA_RED        = QColor("#e04040")
C_AOA_YELLOW     = QColor("#e0c030")
C_AOA_GREEN      = QColor("#30c040")
C_AOA_BLUE       = QColor("#2080d0")

# ── Thresholds ─────────────────────────────────────────────────────
VIBE_YELLOW_THRESH = 30.0
VIBE_RED_THRESH    = 60.0
EKF_YELLOW_THRESH  = 0.5
EKF_RED_THRESH     = 0.8
LINK_BAR_HIGH = 80
LINK_BAR_MID  = 50
LINK_BAR_LOW  = 20

# ── Font ───────────────────────────────────────────────────────────
# Uygulama geneli tek font (app_fonts.UI_FONT_FAMILY ile aynı).
from app_fonts import UI_FONT_FAMILY as FONT_FAMILY_MP  # noqa: E402,F401
REF_H = 375.0

# ── Labels ─────────────────────────────────────────────────────────
GPS_LABELS = {
    0: "GPS: No GPS", 1: "GPS: No Fix", 2: "GPS: 2D Fix",
    3: "GPS: 3D Fix", 4: "GPS: 3D dgps", 5: "GPS: rtk Float",
    6: "GPS: rtk Fixed",
}

HDG_LABELS = {
    0: "N", 45: "NE", 90: "E", 135: "SE",
    180: "S", 225: "SW", 270: "W", 315: "NW",
}
