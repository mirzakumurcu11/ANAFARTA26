"""Comprehensive shutdown — runs cleanup regardless of how the app exits.

Hooks installed:
    * QApplication.aboutToQuit  (normal Qt exit)
    * atexit                    (interpreter exit, including SystemExit)
    * SIGINT / SIGTERM          (Ctrl-C or kill)
    * sys.excepthook            (uncaught exception kills the GUI thread)

All registered components are stopped in reverse dependency order. Each
gets its `cleanup()`, `close()`, or `stop()` method called — whichever
exists first wins. After component shutdown we verify that the well-
known UDP ports are actually free; if any are still bound, we report
which one so it's obvious which subsystem leaked.
"""
from __future__ import annotations

import atexit
import signal
import socket
import sys
import threading
from typing import Any, Dict, Iterable, List

_REGISTRY: Dict[str, Any] = {}
_REGISTRY_ORDER: List[str] = []
_CLEANED = False
_LOCK = threading.Lock()
_INSTALLED = False

# Ports we know this app uses; verified-freed after shutdown for diagnostics.
# Filled in by install_signal_handlers(state) at startup.
_KNOWN_UDP_PORTS: List[int] = []


def register(name: str, obj: Any) -> None:
    """Register a component for shutdown. Last registered = stopped first."""
    if name in _REGISTRY:
        # Replace but preserve order of original registration.
        _REGISTRY[name] = obj
        return
    _REGISTRY[name] = obj
    _REGISTRY_ORDER.append(name)


def register_known_ports(ports: Iterable[int]) -> None:
    """Tell shutdown which UDP ports to verify are free at exit."""
    for p in ports:
        try:
            p = int(p)
        except Exception:
            continue
        if p > 0 and p not in _KNOWN_UDP_PORTS:
            _KNOWN_UDP_PORTS.append(p)


# ── component shutdown order ────────────────────────────────────────────
# Anything not in this list gets stopped last (LIFO from registration).
_PRIORITY_ORDER = [
    "control_window",
    "map_plus_window",
    "video_popup",
    "video_manager",     # video pipeline releases udpsrc port
    "tracker",
    "hud_widget",        # native HUD (no longer binds a UDP port)
    "udp_listener",      # binds own/enemy ports
    "broadcaster",
    "servo_sender",
    "instance_lock",     # close last so duplicate launches are blocked until done
    "state",             # save settings last
]


def _ordered_keys() -> List[str]:
    seen = set()
    out: List[str] = []
    for k in _PRIORITY_ORDER:
        if k in _REGISTRY and k not in seen:
            out.append(k)
            seen.add(k)
    # Anything else, in reverse registration order.
    for k in reversed(_REGISTRY_ORDER):
        if k not in seen:
            out.append(k)
            seen.add(k)
    return out


def _stop_one(name: str, obj: Any) -> None:
    # Guard: Qt C++ wrapper may already be deleted by parent-child cascade.
    try:
        _exists = obj is not None
    except RuntimeError:
        return  # wrapped C/C++ object already deleted

    if name == "state":
        try:
            if hasattr(obj, "save"):
                obj.save()
        except Exception as e:
            print(f"[shutdown] state.save failed: {e}", file=sys.stderr)
        return

    if name == "instance_lock":
        try:
            if hasattr(obj, "shutdown"):
                try:
                    obj.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass
            obj.close()
        except Exception as e:
            print(f"[shutdown] instance_lock close failed: {e}", file=sys.stderr)
        return

    for m in ("cleanup", "close", "stop"):
        try:
            method = getattr(obj, m, None)
        except RuntimeError:
            return  # C++ wrapper already deleted
        if callable(method):
            try:
                method()
            except Exception as e:
                print(f"[shutdown] {name}.{m}() failed: {e}", file=sys.stderr)
            return


def _verify_ports_free() -> None:
    """Probe each known UDP port; print a warning if it's still bound."""
    leaked: List[int] = []
    for port in _KNOWN_UDP_PORTS:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", port))
        except OSError:
            leaked.append(port)
        finally:
            try:
                s.close()
            except Exception:
                pass
    if leaked:
        print(f"[shutdown] WARNING: UDP ports still bound after cleanup: "
              f"{leaked}", file=sys.stderr)
    else:
        if _KNOWN_UDP_PORTS:
            print(f"[shutdown] verified free: {_KNOWN_UDP_PORTS}",
                  file=sys.stderr)


def cleanup() -> None:
    """Idempotent: safe to call from multiple shutdown paths."""
    global _CLEANED
    with _LOCK:
        if _CLEANED:
            return
        _CLEANED = True

    keys = _ordered_keys()
    for k in keys:
        obj = _REGISTRY.get(k)
        if obj is None:
            continue
        _stop_one(k, obj)

    _REGISTRY.clear()
    _REGISTRY_ORDER.clear()
    _verify_ports_free()


# ── exit hooks ──────────────────────────────────────────────────────────
def _on_signal(signum, _frame):
    print(f"[shutdown] signal {signum} received", file=sys.stderr)
    cleanup()
    # Re-raise the default disposition so the OS sees the exit.
    try:
        signal.signal(signum, signal.SIG_DFL)
    except Exception:
        pass
    # On Qt apps, exit via the app loop if possible.
    try:
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None:
            app.quit()
            return
    except Exception:
        pass
    sys.exit(0)


def _on_excepthook(exc_type, exc_value, exc_tb):
    # Qt C++ wrapper'ı Python'dan önce silindiğinde (örn. QNetworkReply
    # finished sinyali geldikten sonra deleteLater sırasında parent cascade
    # reply'ı çoktan yok etmiş olabilir) "wrapped C/C++ object of type X
    # has been deleted" RuntimeError fırlar. Bu ZARARSIZ bir durumdur —
    # uygulama sağlıklı çalışmaya devam edebilir. Eski davranış bu hatada
    # cleanup() çağırıp tüm componentleri (udp_listener, vehicle_link,
    # script terminal, ...) durduruyor ve process'i exit ediyordu — bu da
    # uçakla bağlantının aniden kopmasına neden oluyordu. Bu tür Qt wrapper
    # hatalarında app'i öldürme, sadece logla.
    if exc_type is RuntimeError and exc_value is not None:
        msg = str(exc_value)
        if ("wrapped C/C++ object" in msg
                or "has been deleted" in msg
                or "Internal C++ object" in msg):
            print(f"[shutdown] ignored benign Qt wrapper RuntimeError: "
                  f"{exc_value}", file=sys.stderr)
            import traceback
            traceback.print_exception(exc_type, exc_value, exc_tb)
            return  # app'i öldürme — çalışmaya devam et

    print(f"[shutdown] uncaught {exc_type.__name__}: {exc_value}",
          file=sys.stderr)
    import traceback
    traceback.print_exception(exc_type, exc_value, exc_tb)
    cleanup()
    sys.__excepthook__(exc_type, exc_value, exc_tb)


def install_exit_hooks() -> None:
    """Install atexit + signal + excepthook hooks. Idempotent."""
    global _INSTALLED
    if _INSTALLED:
        return
    _INSTALLED = True

    atexit.register(cleanup)

    # SIGINT / SIGTERM — only register on the main thread on Windows.
    if threading.current_thread() is threading.main_thread():
        for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            sig = getattr(signal, sig_name, None)
            if sig is None:
                continue
            try:
                signal.signal(sig, _on_signal)
            except (ValueError, OSError):
                # Not allowed on this platform/thread.
                pass

    sys.excepthook = _on_excepthook
