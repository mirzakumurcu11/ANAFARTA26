#!/usr/bin/env python3
"""UDP (MPEG-TS) pipeline parçaları — sunucu_yayin.py'nin kütüphanesi.

stream_relay.py ile AYNI desen:
  • Her fonksiyon bir pipeline parçası (branch) kurar.
  • Sıkıştırılmış TS taşıyan kuyruklar ASLA paket düşürmez
    (mid-GOP düşürme = IDR'a kadar kalıcı bozulma üretir).
  • Tüm ayarlar en üstteki sabitlerden gelir; dosyayı düzenleyip
    yeniden başlatınca efektif olur.
"""

import gi
gi.require_version('Gst', '1.0')
from gi.repository import Gst


# ══ AYARLAR (düzenle → yeniden başlat) ═══════════════════════════════════════
# udpsrc (giriş) tamponu — patlamalı TS paketlerini yutar, jitter azalır.
UDP_SRC_BUFFER_BYTES = 2 * 1024 * 1024
# Giriş seçici kolu: non-leaky; zaman sınırı yalnızca güvenlik.
SRC_QUEUE_MAX_TIME_NS = 400 * Gst.MSECOND
# Meter (bitrate ölçüm) kolu: küçük + leaky — yalnızca sayar, çözmez.
METER_QUEUE_BUFFERS = 2
# Çıkış (relay) kuyruğu: paket düşürmez (bozuk H.264 önlenir).
OUT_QUEUE_MAX_TIME_NS = 500 * Gst.MSECOND
# udpsink SO_SNDBUF.
OUT_UDP_BUFFER_BYTES = 2 * 1024 * 1024
# 7 × 188 = 1316 bayt/datagram → MTU-güvenli, IP fragmantasyonu yok.
TS_ALIGNMENT = 7
# ═════════════════════════════════════════════════════════════════════════════


def make_udp_ts_source(pipeline, selector, port, idx=0):
    """UDP portundan ham MPEG-TS al → seçiciye bağla.

    stream_viewer.py'nin make_input deseniyle AYNI:
      udpsrc → tee ─┬→ meter kolu (her zaman boşalır → udpsrc pasif pad'de
                    │            asla tıkanmaz, bitrate ölçülür)
                    └→ non-leaky seçici kolu → input-selector

    Dönen dict: {'src', 'tee', 'q_meter', 'meter', 'q_sel', 'sel_pad'}
    """
    src = Gst.ElementFactory.make('udpsrc', f'udpsrc_{idx}')
    if src is None:
        raise RuntimeError(f'udpsrc kurulamadı (giriş {idx})')
    src.set_property('port', int(port))
    try:
        src.set_property('buffer-size', UDP_SRC_BUFFER_BYTES)
    except Exception:
        pass

    tee_in = Gst.ElementFactory.make('tee', f'tee_in_{idx}')
    tee_in.set_property('allow-not-linked', True)

    q_meter = Gst.ElementFactory.make('queue', f'q_meter_{idx}')
    q_meter.set_property('max-size-buffers', METER_QUEUE_BUFFERS)
    q_meter.set_property('leaky', 2)
    meter = Gst.ElementFactory.make('fakesink', f'meter_{idx}')
    meter.set_property('sync', False)
    meter.set_property('async', False)

    q_sel = Gst.ElementFactory.make('queue', f'q_sel_{idx}')
    q_sel.set_property('max-size-buffers', 5)
    q_sel.set_property('max-size-bytes', 0)
    q_sel.set_property('max-size-time', SRC_QUEUE_MAX_TIME_NS)
    q_sel.set_property('leaky', 0)

    for e in (src, tee_in, q_meter, meter, q_sel):
        if e is None:
            raise RuntimeError(f'udp kaynak elemanı kurulamadı (giriş {idx})')
        pipeline.add(e)

    src.link(tee_in)
    tee_in.link(q_meter)
    q_meter.link(meter)

    tee_pad = tee_in.request_pad_simple('src_%u')
    tee_pad.link(q_sel.get_static_pad('sink'))

    sel_pad = selector.request_pad_simple(f'sink_{idx}')
    sel_pad.set_property('always-ok', True)
    q_sel.get_static_pad('src').link(sel_pad)

    return {'src': src, 'tee': tee_in, 'q_meter': q_meter, 'meter': meter,
            'q_sel': q_sel, 'sel_pad': sel_pad, 'port': int(port)}


def add_udp_output_branch(pipeline, tee, host, port, enabled=True, tag='udp'):
    """tee → queue → valve → tsparse(1316 hizalama) → udpsink.

    Arayüzdeki RELAY ile AYNI çıkış: ham MPEG-TS'nin birebir kopyası.
    Valve sayesinde pipeline yeniden kurulmadan aç/kapa yapılır.
    Non-leaky kuyruk: mid-GOP paket düşürme uzak oynatıcıda kalıcı
    artefakt üretir — paket düşürmek yerine kısa süre bekletilir.
    """
    queue = Gst.ElementFactory.make('queue', f'q_out_{tag}')
    queue.set_property('max-size-buffers', 0)
    queue.set_property('max-size-bytes', 0)
    queue.set_property('max-size-time', OUT_QUEUE_MAX_TIME_NS)
    queue.set_property('leaky', 0)

    valve = Gst.ElementFactory.make('valve', f'valve_out_{tag}')
    valve.set_property('drop', not bool(enabled))

    parse = Gst.ElementFactory.make('tsparse', f'tsparse_out_{tag}')
    parse.set_property('set-timestamps', True)
    try:
        parse.set_property('alignment', TS_ALIGNMENT)
    except Exception:
        pass  # eski GStreamer'da alignment yoksa yut

    sink = Gst.ElementFactory.make('udpsink', f'udpsink_out_{tag}')
    sink.set_property('host', str(host))
    sink.set_property('port', int(port))
    sink.set_property('sync', False)
    sink.set_property('qos', False)
    sink.set_property('async', False)
    try:
        sink.set_property('buffer-size', OUT_UDP_BUFFER_BYTES)
    except Exception:
        pass

    for e in (queue, valve, parse, sink):
        if e is None:
            raise RuntimeError(f'udp çıkış elemanı kurulamadı ({host}:{port})')
        pipeline.add(e)

    tee_pad = tee.request_pad_simple('src_%u')
    if tee_pad.link(queue.get_static_pad('sink')) != Gst.PadLinkReturn.OK:
        raise RuntimeError(f'tee → udp çıkışı bağlanamadı ({host}:{port})')

    queue.link(valve)
    valve.link(parse)
    parse.link(sink)

    for e in (queue, valve, parse, sink):
        e.sync_state_with_parent()

    return {'queue': queue, 'valve': valve, 'parse': parse, 'sink': sink,
            'tee_pad': tee_pad, 'host': str(host), 'port': int(port)}


def set_udp_output_enabled(branch, enabled):
    """UDP çıkış dalını valve ile aç/kapa (yeniden kurma YOK)."""
    if branch is None:
        return
    try:
        branch['valve'].set_property('drop', not bool(enabled))
    except Exception:
        pass
