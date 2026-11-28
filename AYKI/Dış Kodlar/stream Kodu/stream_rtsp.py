#!/usr/bin/env python3
"""RTSP pipeline parçaları — sunucu_yayin.py'nin kütüphanesi.

  • make_rtsp_source()      : RTSP kameradan H.264 al
                             (rtspsrc → rtph264depay → h264parse → seçici)
  • add_rtsp_output_branch(): H.264'ü bir RTSP sunucusuna (ör. MediaMTX) bas
                             (rtspclientsink — gst-rtsp-server paketi gerekir)

Eksik eklenti durumları çökme ÜRETMEZ: çıkış dalı kurulamazsa uyarı basılır
ve None döner; sunucu_yayin.py diğer çıkışlarla devam eder.
Tüm ayarlar en üstteki sabitlerden gelir.
"""

import gi
gi.require_version('Gst', '1.0')
from gi.repository import Gst


# ══ AYARLAR (düzenle → yeniden başlat) ═══════════════════════════════════════
# rtspsrc gecikme tamponu (ms).
RTSP_LATENCY_MS = 300
# Taşıma protokolü bitmask'i: 0x1=UDP, 0x2=UDP-multicast, 0x4=TCP.
RTSP_PROTOCOLS = 0x4
# Kaynak koptuğunda rtspsrc'nin yeniden deneme aralığı (sn).
RTSP_RECONNECT_SEC = 5
# Kaynak tarafı non-leaky kuyruk zaman sınırı (yalnızca güvenlik).
RTSP_SRC_QUEUE_MAX_TIME_NS = 400 * Gst.MSECOND
# Çıkış (rtspclientsink) kuyruğu: paket düşürmez.
RTSP_OUT_QUEUE_MAX_TIME_NS = 500 * Gst.MSECOND
# ═════════════════════════════════════════════════════════════════════════════


def make_rtsp_source(pipeline, selector, uri, idx=0):
    """RTSP URI'den H.264 al → input-selector'a bağla.

    rtspsrc pad'leri DİNAMİKTİR: 'pad-added' sinyalinde rtph264depay'a
    bağlanır. H.264 dışı (ses vb.) pad'ler yoksayılır.
    Dönen dict: {'src', 'depay', 'parse', 'queue', 'sel_pad', 'uri'}
    """
    src = Gst.ElementFactory.make('rtspsrc', f'rtspsrc_{idx}')
    if src is None:
        raise RuntimeError('rtspsrc kurulamadı (gst-plugins-good gerekli)')
    src.set_property('location', str(uri))
    try:
        src.set_property('latency', RTSP_LATENCY_MS)
    except Exception:
        pass
    try:
        src.set_property('protocols', RTSP_PROTOCOLS)
    except Exception:
        pass
    try:
        src.set_property('do-rtcp', True)
    except Exception:
        pass

    depay = Gst.ElementFactory.make('rtph264depay', f'rtph264depay_{idx}')
    parse = Gst.ElementFactory.make('h264parse', f'h264parse_{idx}')
    parse.set_property('config-interval', -1)

    queue = Gst.ElementFactory.make('queue', f'q_rtsp_{idx}')
    queue.set_property('max-size-buffers', 5)
    queue.set_property('max-size-bytes', 0)
    queue.set_property('max-size-time', RTSP_SRC_QUEUE_MAX_TIME_NS)
    queue.set_property('leaky', 0)

    for e in (src, depay, parse, queue):
        if e is None:
            raise RuntimeError(f'rtsp kaynak elemanı kurulamadı ({uri})')
        pipeline.add(e)

    depay.link(parse)
    parse.link(queue)

    def on_pad_added(_src, pad):
        try:
            if pad.is_linked():
                return
            depay_sink = depay.get_static_pad('sink')
            if depay_sink is None or depay_sink.is_linked():
                return
            pad.link(depay_sink)
        except Exception:
            pass  # tekrar pad gelirse sessizce geç

    src.connect('pad-added', on_pad_added)

    sel_pad = selector.request_pad_simple(f'sink_{idx}')
    sel_pad.set_property('always-ok', True)
    queue.get_static_pad('src').link(sel_pad)

    return {'src': src, 'depay': depay, 'parse': parse, 'queue': queue,
            'sel_pad': sel_pad, 'uri': str(uri)}


def add_rtsp_output_branch(pipeline, tee, uri, enabled=True, tag='rtsp'):
    """tee → queue → valve → rtspclientsink (RTSP sunucusuna yayın).

    Hedef sunucu (ör. MediaMTX / mediamtx) çalışıyor olmalı.
    rtspclientsink gst-rtsp-server paketinden gelir; kurulu değilse dal
    kurulmaz ve None döner (program çökmez, diğer çıkışlar devam eder).
    """
    if not uri:
        return None

    queue = Gst.ElementFactory.make('queue', f'q_rtspout_{tag}')
    queue.set_property('max-size-buffers', 0)
    queue.set_property('max-size-bytes', 0)
    queue.set_property('max-size-time', RTSP_OUT_QUEUE_MAX_TIME_NS)
    queue.set_property('leaky', 0)

    valve = Gst.ElementFactory.make('valve', f'valve_rtspout_{tag}')
    valve.set_property('drop', not bool(enabled))

    sink = Gst.ElementFactory.make('rtspclientsink', f'rtspclientsink_{tag}')
    if sink is None:
        print('[RTSP] rtspclientsink YOK (gst-rtsp-server paketi gerekli) → '
              f'RTSP çıkışı ATLANDI: {uri}', file=__import__('sys').stderr)
        return None
    sink.set_property('location', str(uri))
    try:
        sink.set_property('sync', False)
    except Exception:
        pass

    for e in (queue, valve, sink):
        pipeline.add(e)

    tee_pad = tee.request_pad_simple('src_%u')
    if tee_pad.link(queue.get_static_pad('sink')) != Gst.PadLinkReturn.OK:
        raise RuntimeError(f'tee → rtsp çıkışı bağlanamadı ({uri})')
    queue.link(valve)
    valve.link(sink)

    for e in (queue, valve, sink):
        e.sync_state_with_parent()

    return {'queue': queue, 'valve': valve, 'sink': sink,
            'tee_pad': tee_pad, 'uri': str(uri)}


def set_rtsp_output_enabled(branch, enabled):
    """RTSP çıkış dalını valve ile aç/kapa (yeniden kurma YOK)."""
    if branch is None:
        return
    try:
        branch['valve'].set_property('drop', not bool(enabled))
    except Exception:
        pass
