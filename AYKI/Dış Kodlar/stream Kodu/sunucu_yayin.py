#!/usr/bin/env python3
"""BAĞIMSIZ (standalone) SUNUCU YAYINLAYICI — arayüz YOK.

Kullanım:
    python sunucu_yayin.py

Ne yapar:
  • Birden fazla GİRİŞ dinler (UDP TS + RTSP) ve tuşla aralarında GEÇİŞ yapar.
  • Aktif girişi tee ile BÖLEREK birden fazla ÇIKIŞ pipeline'ına basar:
      - UDP  : ham MPEG-TS kopyası — arayüzdeki RELAY ile AYNI  (stream_udp.py)
      - RTSP : H.264 → RTSP sunucusu (ör. MediaMTX)              (stream_rtsp.py)
  • Bitrate izleme + isteğe bağlı otomatik failover (stream_viewer.py deseni).
  • TÜM ayarlar bu dosyanın üstündeki SABİTLERDEDİR — düzenle, yeniden başlat,
    efektif olur (başka config dosyası YOK).

Tuşlar:
  1..9 : aktif girişi seç
  u    : UDP çıkışlarını AÇ/KAPA (tümü, valve ile — yeniden kurma yok)
  r    : RTSP çıkışlarını AÇ/KAPA (tümü)
  a    : otomatik failover AÇ/KAPA
  q    : çık
"""

import sys
import time
import threading

import gi
gi.require_version('Gst', '1.0')
from gi.repository import Gst, GLib

from stream_udp import (
    make_udp_ts_source,
    add_udp_output_branch,
    set_udp_output_enabled,
)
from stream_rtsp import (
    make_rtsp_source,
    add_rtsp_output_branch,
    set_rtsp_output_enabled,
)


# ══ AYARLAR (düzenle → python sunucu_yayin.py ile yeniden başlat) ════════════

# ── GİRİŞLER ─────────────────────────────────────────────────────────────────
# UDP TS girişleri: (port, başlangıçta aktif mi)
UDP_INPUTS = [
    (5425, True),   # Jetson ikinci yayın portu
]
# RTSP girişleri: (uri, başlangıçta aktif mi)
RTSP_INPUTS = [
    # ('rtsp://192.168.1.50:8554/kamera', True),
]

# ── ÇIKIŞLAR ─────────────────────────────────────────────────────────────────
# UDP çıkışları (RELAY ile aynı — ham TS): (ip, port, başlangıçta açık mı)
UDP_OUTPUTS = [
    ('235.10.10.10', 10025, True),
    # ('192.168.10.60', 5450, True),
]
# RTSP çıkışları (rtspclientsink → MediaMTX vb.): (uri, başlangıçta açık mı)
RTSP_OUTPUTS = [
    # ('rtsp://192.168.1.60:8554/yayin', True),
]

# ── ANAHTARLAMA / İZLEME ─────────────────────────────────────────────────────
START_INPUT_IDX = 0          # açılışta seçili giriş
AUTO_FAILOVER = False        # kopan girişten otomatik olarak canlı girişe geç
TIMEOUT_SEC = 0.5            # bu süre veri yoksa giriş "KOPMUŞ" sayılır
BITRATE_WINDOW_SEC = 1.0     # bitrate hesap penceresi
AUTO_SWITCH_COOLDOWN_SEC = 1.0  # otomatik geçişler arası min. süre (flap önler)
STATUS_INTERVAL_SEC = 2.5    # terminal durum satırı aralığı
# ═════════════════════════════════════════════════════════════════════════════

Gst.init(None)

# ── Giriş / çıkış durumu ─────────────────────────────────────────────────────
inputs = []            # [{'kind','label','sel_pad','d','enabled'}]
byte_counts = []       # giriş başına sayaç bayt
last_buffer = []       # giriş başına son veri zamanı (monotonic)
bitrate_kbps = []      # giriş başına hesaplanan bitrate
bitrate_window_start = [0.0]
active = [0]           # seçili giriş indeksi
last_status_print = [0.0]
last_auto_switch = [0.0]

udp_outputs_on = [True]
rtsp_outputs_on = [True]

pipeline = Gst.Pipeline.new('sunucu_yayin')
sel = Gst.ElementFactory.make('input-selector', 'sel_in')
tee = Gst.ElementFactory.make('tee', 'out_tee')
tee.set_property('allow-not-linked', True)
for e in (sel, tee):
    pipeline.add(e)
sel.link(tee)


def on_input_probe(pad, info, idx):
    """Giriş kollarından gelen her baytı sayar (bitrate + canlılık)."""
    buf = info.get_buffer()
    if buf:
        byte_counts[idx] += buf.get_size()
    last_buffer[idx] = time.monotonic()
    return Gst.PadProbeReturn.OK


# ── Girişleri kur ────────────────────────────────────────────────────────────
try:
    for port, enabled in UDP_INPUTS:
        idx = len(inputs)
        d = make_udp_ts_source(pipeline, sel, port, idx)
        d['q_meter'].get_static_pad('sink').add_probe(
            Gst.PadProbeType.BUFFER, on_input_probe, idx)
        inputs.append({'kind': 'UDP', 'label': f'udp:{port}',
                       'sel_pad': d['sel_pad'], 'd': d, 'enabled': bool(enabled)})
        byte_counts.append(0)
        last_buffer.append(0.0)
        bitrate_kbps.append(0.0)

    for uri, enabled in RTSP_INPUTS:
        idx = len(inputs)
        d = make_rtsp_source(pipeline, sel, uri, idx)
        d['queue'].get_static_pad('src').add_probe(
            Gst.PadProbeType.BUFFER, on_input_probe, idx)
        inputs.append({'kind': 'RTSP', 'label': f'rtsp:{uri}',
                       'sel_pad': d['sel_pad'], 'd': d, 'enabled': bool(enabled)})
        byte_counts.append(0)
        last_buffer.append(0.0)
        bitrate_kbps.append(0.0)
except Exception as e:
    print(f'[SUNUCU] Giriş kurulum hatası: {e}', file=sys.stderr)
    sys.exit(1)

if not inputs:
    print('[SUNUCU] Giriş tanımlanmamış — UDP_INPUTS / RTSP_INPUTS sabitlerine '
          'en az bir giriş ekle.', file=sys.stderr)
    sys.exit(1)

# ── Çıkış dallarını kur (tee'den BÖLÜNEN bağımsız pipeline'lar) ─────────────
udp_branches = []
for ip, port, enabled in UDP_OUTPUTS:
    try:
        b = add_udp_output_branch(
            pipeline, tee, ip, port, enabled=enabled, tag=f'u{len(udp_branches)}')
        udp_branches.append(b)
        print(f'[SUNUCU] UDP çıkışı hazır: {ip}:{port} '
              f'({"AÇIK" if enabled else "KAPALI"})')
    except Exception as e:
        print(f'[SUNUCU] UDP çıkışı kurulamadı {ip}:{port} — {e}', file=sys.stderr)

rtsp_branches = []
for uri, enabled in RTSP_OUTPUTS:
    try:
        b = add_rtsp_output_branch(
            pipeline, tee, uri, enabled=enabled, tag=f'r{len(rtsp_branches)}')
        if b is not None:
            rtsp_branches.append(b)
            print(f'[SUNUCU] RTSP çıkışı hazır: {uri} '
                  f'({"AÇIK" if enabled else "KAPALI"})')
    except Exception as e:
        print(f'[SUNUCU] RTSP çıkışı kurulamadı {uri} — {e}', file=sys.stderr)


# ── Yardımcılar ──────────────────────────────────────────────────────────────
def input_alive(idx, t):
    return t - last_buffer[idx] < TIMEOUT_SEC


def update_bitrates():
    t = time.monotonic()
    elapsed = t - bitrate_window_start[0]
    if elapsed < BITRATE_WINDOW_SEC:
        return
    for i in range(len(inputs)):
        bitrate_kbps[i] = (byte_counts[i] * 8 / 1000) / elapsed
        byte_counts[i] = 0
    bitrate_window_start[0] = t


def switch_to(idx, reason='manuel'):
    idx = int(idx) % len(inputs)
    pad = inputs[idx]['sel_pad']
    sel.set_property('active-pad', pad)
    active[0] = idx
    print(f'\r[SUNUCU] Giriş → {idx + 1} {inputs[idx]["label"]} ({reason})',
          flush=True)


def toggle_udp_outputs():
    udp_outputs_on[0] = not udp_outputs_on[0]
    for b in udp_branches:
        set_udp_output_enabled(b, udp_outputs_on[0])
    state = 'AÇIK' if udp_outputs_on[0] else 'KAPALI'
    print(f'\r[SUNUCU] UDP çıkışları: {state} ({len(udp_branches)} dal)', flush=True)


def toggle_rtsp_outputs():
    rtsp_outputs_on[0] = not rtsp_outputs_on[0]
    for b in rtsp_branches:
        set_rtsp_output_enabled(b, rtsp_outputs_on[0])
    state = 'AÇIK' if rtsp_outputs_on[0] else 'KAPALI'
    print(f'\r[SUNUCU] RTSP çıkışları: {state} ({len(rtsp_branches)} dal)', flush=True)


def toggle_auto_failover():
    global AUTO_FAILOVER
    AUTO_FAILOVER = not AUTO_FAILOVER
    print(f'\r[SUNUCU] Otomatik failover: {"AÇIK" if AUTO_FAILOVER else "KAPALI"}',
          flush=True)


def print_status():
    t = time.monotonic()
    if t - last_status_print[0] < STATUS_INTERVAL_SEC:
        return
    last_status_print[0] = t
    act = active[0]
    parts = []
    for i, inp in enumerate(inputs):
        mark = '*' if i == act else ' '
        alive = 'OK' if input_alive(i, t) else 'KOPUK'
        parts.append(f'{mark}{i + 1}:{inp["label"]} '
                     f'{bitrate_kbps[i]:.0f}kbps/{alive}')
    print('\r[SUNUCU] ' + ' | '.join(parts) +
          f' | UDP Çıkış={"AÇIK" if udp_outputs_on[0] else "KAPALI"}'
          f' | RTSP Çıkış={"AÇIK" if rtsp_outputs_on[0] else "KAPALI"}'
          f' | Failover={"AÇIK" if AUTO_FAILOVER else "KAPALI"}',
          flush=True)


def watchdog():
    """Bitrate + canlılık + (açıksa) otomatik failover."""
    update_bitrates()
    t = time.monotonic()
    if AUTO_FAILOVER and not input_alive(active[0], t) and \
            (t - last_auto_switch[0]) >= AUTO_SWITCH_COOLDOWN_SEC:
        n = len(inputs)
        for j in range(1, n + 1):
            cand = (active[0] + j) % n
            if inputs[cand]['enabled'] and input_alive(cand, t):
                switch_to(cand, 'oto: koptu')
                last_auto_switch[0] = t
                break
    print_status()
    return True


# ── Çapraz-platform tuş okuma (Linux: termios/tty, Windows: msvcrt) ──────────
def _getch():
    try:
        import msvcrt
        return msvcrt.getwch()
    except ImportError:
        pass
    import termios
    import tty
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        return sys.stdin.read(1)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def key_listener():
    while True:
        try:
            ch = _getch()
        except Exception:
            time.sleep(0.1)
            continue
        if ch in ('q', 'Q', '\x03'):
            GLib.idle_add(loop.quit)
            break
        elif ch.isdigit() and 1 <= int(ch) <= len(inputs):
            GLib.idle_add(lambda i=int(ch) - 1: switch_to(i) or False)
        elif ch in ('u', 'U'):
            GLib.idle_add(lambda: toggle_udp_outputs() or False)
        elif ch in ('r', 'R'):
            GLib.idle_add(lambda: toggle_rtsp_outputs() or False)
        elif ch in ('a', 'A'):
            GLib.idle_add(lambda: toggle_auto_failover() or False)


# ── Başlat ───────────────────────────────────────────────────────────────────
if active[0] >= len(inputs):
    active[0] = 0
switch_to(active[0], 'başlangıç')
pipeline.set_state(Gst.State.PLAYING)

loop = GLib.MainLoop()
GLib.timeout_add(500, watchdog)
threading.Thread(target=key_listener, daemon=True).start()

print('[SUNUCU] Girişler:')
for i, inp in enumerate(inputs):
    print(f'  {i + 1}. {inp["label"]} ({inp["kind"]})')
print('[SUNUCU] Tuşlar: 1..9 giriş seç | u UDP çıkış | r RTSP çıkış | '
      'a failover | q çık')
print(f'[SUNUCU] Otomatik failover: {"AÇIK" if AUTO_FAILOVER else "KAPALI"}')
print(f'[SUNUCU] UDP çıkışları: {"AÇIK" if udp_outputs_on[0] else "KAPALI"} '
      f'({len(udp_branches)} dal)')
print(f'[SUNUCU] RTSP çıkışları: {"AÇIK" if rtsp_outputs_on[0] else "KAPALI"} '
      f'({len(rtsp_branches)} dal)')

try:
    loop.run()
except KeyboardInterrupt:
    pass
finally:
    print('\n[SUNUCU] Kapatılıyor...')
    pipeline.set_state(Gst.State.NULL)
