from __future__ import annotations


MODE_LOCK = "lock"
MODE_QR = "qr"
MODE_HSS = "hss"
MODE_NONE = "none"
MODE_BEKLE = "bekle"


def _set_all_modes_off(state) -> None:
    state.lock_enabled = False
    state.qr_mode = False
    state.hss_visible = False
    state.none_mode = False
    state.bekle_mode = False


def set_mode_enabled(state, mode: str, enabled: bool) -> None:
    """Enable/disable one primary mode with single-active rule.

    When any primary mode is enabled, short 0/1 force override is cleared.
    YOLO MANUEL (kilitlenme_mod=1) does NOT clear follow state — the user
    must explicitly select an enemy to start follow, clicking an enemy
    on the map triggers it immediately.
    """
    if mode not in {MODE_LOCK, MODE_QR, MODE_HSS, MODE_NONE, MODE_BEKLE}:
        return

    if enabled:
        km = int(getattr(state, "kilitlenme_mod", 0) or 0)
        state.follow_forced_short0 = False
        state.short_mod_force = None
        _set_all_modes_off(state)
        if mode == MODE_LOCK:
            state.lock_enabled = True
            if km != 1:
                # AUTO (0) veya ilk açılış: follow'u temizle, YKI yönetsin
                state.follow_active = False
                state.followed_enemy_id = None
            # MANUEL (1): follow state korunur, kullanıcı haritadan seçer
        elif mode == MODE_QR:
            state.qr_mode = True
            state.follow_active = False
            state.followed_enemy_id = None
        elif mode == MODE_HSS:
            state.hss_visible = True
            state.follow_active = False
            state.followed_enemy_id = None
        elif mode == MODE_NONE:
            state.none_mode = True
            state.follow_active = False
            state.followed_enemy_id = None
        elif mode == MODE_BEKLE:
            state.bekle_mode = True
            state.follow_active = False
            state.followed_enemy_id = None
        return

    if mode == MODE_LOCK:
        state.lock_enabled = False
        # YOLO kapandı → follow + seçili düşmanı temizle
        state.follow_active = False
        state.followed_enemy_id = None
        state.selected_enemy_id = None
    elif mode == MODE_QR:
        state.qr_mode = False
    elif mode == MODE_HSS:
        state.hss_visible = False
    elif mode == MODE_NONE:
        state.none_mode = False
    elif mode == MODE_BEKLE:
        state.bekle_mode = False

    # Hiçbir mod aktif değilse default BEKLE (MOD 4 + gerçek standby WP)
    if not (state.lock_enabled or state.qr_mode or state.hss_visible or state.none_mode or state.bekle_mode):
        state.bekle_mode = True


def set_short_mod_force(state, code: int, enabled: bool) -> None:
    """Enable/disable independent short override for direct MOD 0/1 output."""
    if code not in (0, 1):
        return

    if enabled:
        state.follow_active = False
        state.followed_enemy_id = None
        state.follow_forced_short0 = False
        state.short_mod_force = int(code)
        _set_all_modes_off(state)
    elif state.short_mod_force == int(code):
        state.follow_forced_short0 = False
        state.short_mod_force = None
        # Hiçbir mod aktif değilse default BEKLE (MOD 4 + gerçek standby WP)
        if not (state.lock_enabled or state.qr_mode or state.hss_visible or state.none_mode or state.bekle_mode):
            state.bekle_mode = True


def set_follow_tracking(state, active: bool, enemy_id: int | None) -> None:
    """Apply follow selection — YOLO mode stays active, MOD=0/1 based on cone.

    When follow starts:  force YOLO mode on, save previous mode for restore.
    When follow ends:    keep YOLO mode on (don't revert to previous mode).
    """
    if not active or enemy_id is None or int(enemy_id) < 0:
        # ── Follow ended → stay in YOLO mode ────────────────────────────
        state.follow_active = False
        state.followed_enemy_id = None
        state.follow_forced_short0 = False
        if state.short_mod_force == 0:
            state.short_mod_force = None
        # Keep lock_enabled = True — stay in YOLO after follow
        state.lock_enabled = True
        return

    # ── Follow started → engage YOLO mode, let cone decide 0/1 ────────
    enemy_id_int = int(enemy_id)
    state.follow_active = True
    state.followed_enemy_id = enemy_id_int
    state.selected_enemy_id = enemy_id_int
    # Don't set short_mod_force — let lock_enabled + enemy_in_cone drive 0/1
    state.follow_forced_short0 = False
    _set_all_modes_off(state)
    state.lock_enabled = True  # YOLO - 0/1 ON in QT UI


def get_mode_state(state) -> dict:
    return {
        MODE_LOCK: bool(state.lock_enabled),
        MODE_QR: bool(state.qr_mode),
        MODE_HSS: bool(state.hss_visible),
        MODE_NONE: bool(state.none_mode),
        MODE_BEKLE: bool(getattr(state, "bekle_mode", False)),
        "short0": getattr(state, "short_mod_force", None) == 0,
        "short1": getattr(state, "short_mod_force", None) == 1,
        "kilitlenme_mod": int(getattr(state, "kilitlenme_mod", 0)),
    }


def compute_mod_message(state) -> int:
    """Compute outgoing MOD_MESAJI from centralized state.

    Priority:
    1) short force override: 0 or 1
    2) none mode: 4
    3) qr: 2
    4) hss: 3
    5) YOLO MANUEL (kilitlenme_mod=1) + enemy NOT selected → NONE (4)
    6) lock/follow + enemy in cone: 1 (suppressed when own altitude < 10 m)
    7) lock/follow default: 0
    8) Hiçbir şey aktif değilse default NONE (4)
    """
    short_force = getattr(state, "short_mod_force", None)
    if short_force in (0, 1):
        return int(short_force)

    if bool(getattr(state, "none_mode", False)):
        return 4
    if bool(getattr(state, "bekle_mode", False)):
        return 4
    if state.qr_mode:
        return 2
    if state.hss_visible:
        return 3

    # ── YOLO MANUEL: düşman seçilmemişse NONE (4) ──────────────────
    km = int(getattr(state, "kilitlenme_mod", 0) or 0)
    if state.lock_enabled and km == 1:
        follow_on = bool(state.follow_active and state.followed_enemy_id is not None)
        if not follow_on:
            return 4  # MANUEL ama düşman seçilmedi → NONE

    own_alt = float(getattr(getattr(state, "own_aircraft", None), "alt", 0.0) or 0.0)
    follow_on = bool(state.follow_active and state.followed_enemy_id is not None)
    if (state.lock_enabled or follow_on) and state.enemy_in_cone and own_alt >= 10.0:
        return 1
    if state.lock_enabled or follow_on:
        return 0
    # Hiçbir şey aktif değilse default MOD 4 (STANDBY)
    return 4
