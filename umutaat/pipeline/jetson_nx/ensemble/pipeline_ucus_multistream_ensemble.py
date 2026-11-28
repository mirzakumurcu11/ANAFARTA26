"""
pipeline_ucus.py — MIPI-CSI Kamera GStreamer Pipeline Modülü
─────────────────────────────────────────────────────────────
Ana kod (jetson_nx_v1.py) tarafından CAMERA_INPUT=True olduğunda import edilir.

Sadece bu modülün sorumluluğu:
  build_and_run_pipeline() fonksiyonunu sağlamak.

Tüm konfigürasyon sabitleri (SENSOR_WIDTH, ENABLE_RECORDING, vb.) ve paylaşılan
global nesneler (g_data, data_lock, udp_lock, vb.) ana koddan sys.modules aracılığıyla
dinamik olarak okunur. Bu sayede ana kodda bir sabit değiştirildiğinde pipeline'a
anında yansır ve dairesel import (circular import) oluşmaz.

Pipeline Şeması:
  nvarguscamerasrc → nvvideoconvert (flip) → capsfilter → nvstreammux → tee_main
                                                               │
                 ┌─────────────────────────────────────────────┼──────────────────────────────────┐
                 ▼                                             ▼                                  ▼
     BRANCH 1: AI (720p)                         BRANCH 2: QR (1080p)           BRANCH 3: OSD+Stream (480p)
     q_ai → ai_scaler → caps_ai_720p             q_qr → qr_convert              q_disp → disp_scaler
     → roi_cropper → nvinfer → fakesink_ai        → qr_caps → qr_to_sys          → caps_disp_480 → nvdsosd
     [PROBE 1: YOLO detection]                    → qr_caps_sys → fakesink_qr    → encoder → mpegtsmux
                                                  [PROBE 2: QR decode]           → tee_post_mux
                                                                                    │         │
                                                                                 udpsink   filesink
"""

import sys
import os
import time

import gi
gi.require_version('Gst', '1.0')
from gi.repository import GLib, Gst

from datetime import datetime

# ──────────────────────────────────────────────────────────────────────────────
# ANA KODDAN BAĞLAM ÇÖZÜMLEME (Context Resolution)
# ──────────────────────────────────────────────────────────────────────────────
# Pipeline çalışırken ana modülün global nesnelerine erişmek için kullanılır.
# Bu fonksiyon her probe çağrısında değil, sadece build_and_run_pipeline()
# başlangıcında bir kez çağrılarak değişkenler yerel referanslara atanır.

def _get_main():
    """Ana modülün (jetson_nx_v1) sys.modules referansını döner."""
    main_mod = sys.modules.get('jetson_nx_v1') or sys.modules.get('__main__')
    if main_mod is None:
        raise RuntimeError("[pipeline_ucus] Ana modül bulunamadı! "
                           "'jetson_nx_v1' sys.modules içinde yok.")
    return main_mod


def build_and_run_pipeline():
    """
    MIPI-CSI kamera kaynaklı GStreamer pipeline'ını kurar ve çalıştırır.
    GLib.MainLoop() içinde çalışır; EOS/ERROR/Ctrl+C ile geri döner.

    Tüm yapılandırma sabitleri ve paylaşılan nesneler ana modülden okunur.
    """
    m = _get_main()

    # ── Ana modülden paylaşılan nesneleri al ──────────────────────────────────
    # Sabitler
    SENSOR_ID           = m.SENSOR_ID
    SENSOR_WIDTH        = m.SENSOR_WIDTH
    SENSOR_HEIGHT       = m.SENSOR_HEIGHT
    SENSOR_FPS          = m.SENSOR_FPS
    CAMERA_FLIP         = m.CAMERA_FLIP
    MUXER_WIDTH         = m.MUXER_WIDTH
    MUXER_HEIGHT        = m.MUXER_HEIGHT
    QR_SCALE            = m.QR_SCALE
    COMMON_WIDTH        = m.COMMON_WIDTH
    COMMON_HEIGHT       = m.COMMON_HEIGHT
    STREAM_WIDTH        = m.STREAM_WIDTH
    STREAM_HEIGHT       = m.STREAM_HEIGHT
    PGIE_CONFIG_FILE    = m.PGIE_CONFIG_FILE
    PGIE_CONFIG_FILE_S  = getattr(m, "PGIE_CONFIG_FILE_S", m.PGIE_CONFIG_FILE)
    PGIE_CONFIG_FILE_N  = getattr(m, "PGIE_CONFIG_FILE_N", m.PGIE_CONFIG_FILE)
    LABELS_FILE         = m.LABELS_FILE
    ENABLE_RECORDING    = m.ENABLE_RECORDING
    RECORDING_DIR       = m.RECORDING_DIR
    UDP_STREAM_OUT_IP   = m.UDP_STREAM_OUT_IP
    UDP_STREAM_OUT_IP2  = m.UDP_STREAM_OUT_IP2
    UDP_VIDEO_PORT      = m.UDP_VIDEO_PORT
    UDP_VIDEO_PORT2     = m.UDP_VIDEO_PORT2
    UDP_DATA_PORT       = m.UDP_DATA_PORT

    # Probe fonksiyonları — ana modülde tanımlı
    ai_sink_pad_buffer_probe  = m.ai_sink_pad_buffer_probe
    qr_sink_pad_buffer_probe  = m.qr_sink_pad_buffer_probe
    osd_sink_pad_buffer_probe = m.osd_sink_pad_buffer_probe
    bus_call                  = m.bus_call
    parse_labels              = m.parse_labels
    make_element              = m.make_element

    # Paylaşılan durum
    m.CLASS_LABELS = parse_labels(LABELS_FILE)

    if not m._gst_initialized:
        Gst.init(None)
        m._gst_initialized = True

    pipeline = Gst.Pipeline()

    if ENABLE_RECORDING and not os.path.exists(RECORDING_DIR):
        os.makedirs(RECORDING_DIR)

    # ── ELEMENT OLUŞTURMA ─────────────────────────────────────────────────────

    # Giriş: MIPI-CSI Kamera (nvarguscamerasrc)
    source   = make_element("nvarguscamerasrc", "src")
    cam_flip = make_element("nvvideoconvert", "cam_flip")
    cam_flip.set_property("flip-method", CAMERA_FLIP)
    caps_src  = make_element("capsfilter", "caps_src")
    streammux = make_element("nvstreammux", "mux")
    tee_main  = make_element("tee", "splitter")

    # Branch 1: AI YOLO (720p)
    queue_ai     = make_element("queue", "q_ai")
    ai_scaler    = make_element("nvvideoconvert", "ai_scaler")
    caps_ai_720p = make_element("capsfilter", "caps_ai_720p")
    roi_cropper  = make_element("nvvideoconvert", "roi_cropper")
    pgie_s       = make_element("nvinfer", "pgie_s")  # YOLO11-S birincil (gie-unique-id=1)
    pgie_n       = make_element("nvinfer", "pgie_n")  # YOLO11-N doğrulayıcı (gie-unique-id=2)
    fakesink_ai  = make_element("fakesink", "ai_sink")

    # Branch 2: QR (1080p — GRAY8 sistem belleğine çekilir)
    queue_qr   = make_element("queue", "q_qr")
    queue_qr.set_property("leaky", 2)
    queue_qr.set_property("max-size-buffers", 1)
    qr_convert  = make_element("nvvideoconvert", "qr_convert")
    qr_caps     = make_element("capsfilter", "qr_caps")
    qr_to_sys   = make_element("nvvideoconvert", "qr_to_sys")
    qr_to_sys.set_property("compute-hw", 1)
    qr_caps_sys = make_element("capsfilter", "qr_caps_sys")
    fakesink_qr = make_element("fakesink", "qr_sink")
    fakesink_qr.set_property("sync", False)

    # Branch 3: OSD + Stream (480p)
    queue_disp      = make_element("queue", "q_disp")
    queue_disp.set_property("leaky", 2)
    queue_disp.set_property("max-size-buffers", 1)
    disp_scaler     = make_element("nvvideoconvert", "disp_scaler")
    caps_disp_480   = make_element("capsfilter", "caps_disp_480p")
    nvosd           = make_element("nvdsosd", "osd")
    nvvidconv_post  = make_element("nvvideoconvert", "conv_post")
    caps_enc        = make_element("capsfilter", "caps_enc")
    encoder         = make_element("nvv4l2h264enc", "enc")
    h264parse       = make_element("h264parse", "parse")
    mpegtsmux       = make_element("mpegtsmux", "mux_ts")
    tee_post_mux    = make_element("tee", "tee_post_mux")
    queue_udp      = make_element("queue", "q_udp")
    queue_udp.set_property("leaky", 2)
    queue_udp.set_property("max-size-buffers", 1)
    sink_udp       = make_element("udpsink", "sink_udp")

    queue_udp2     = make_element("queue", "q_udp2")
    queue_udp2.set_property("leaky", 2)
    queue_udp2.set_property("max-size-buffers", 1)
    sink_udp2      = make_element("udpsink", "sink_udp2")

    if ENABLE_RECORDING:
        queue_file = make_element("queue", "q_file")
        sink_file  = make_element("filesink", "sink_file")

    # roi_cropper referansını ana modüle geri yaz (update_cropper için gerekli)
    m.g_roi_cropper_element = roi_cropper

    # ── YAPILANDIRMA ──────────────────────────────────────────────────────────

    source.set_property('sensor-id', SENSOR_ID)
    caps_src.set_property('caps', Gst.Caps.from_string(
        f"video/x-raw(memory:NVMM), width={SENSOR_WIDTH}, height={SENSOR_HEIGHT}, "
        f"framerate={SENSOR_FPS}/1, format=NV12, flip-method={CAMERA_FLIP}"
    ))

    streammux.set_property('width', MUXER_WIDTH)
    streammux.set_property('height', MUXER_HEIGHT)
    streammux.set_property('batch-size', 1)
    streammux.set_property('live-source', 1)
    streammux.set_property('batched-push-timeout', 25000)

    caps_ai_720p.set_property("caps", Gst.Caps.from_string(
        f"video/x-raw(memory:NVMM), width={COMMON_WIDTH}, height={COMMON_HEIGHT}"
    ))
    roi_cropper.set_property("src-crop", f"0:0:{COMMON_WIDTH}:{COMMON_HEIGHT}")
    pgie_s.set_property('config-file-path', PGIE_CONFIG_FILE_S)
    pgie_n.set_property('config-file-path', PGIE_CONFIG_FILE_N)
    print(f"[PIPELINE-UCUS-MS] Ensemble PGIE_S={PGIE_CONFIG_FILE_S}")
    print(f"[PIPELINE-UCUS-MS] Ensemble PGIE_N={PGIE_CONFIG_FILE_N}")

    # Branch 2: NV12 → GRAY8 + QR_SCALE (VIC), sonra NVMM → sistem belleği
    _qr_w = int(MUXER_WIDTH * QR_SCALE)
    _qr_h = int(MUXER_HEIGHT * QR_SCALE)
    qr_caps.set_property('caps', Gst.Caps.from_string(
        f"video/x-raw(memory:NVMM), format=GRAY8, width={_qr_w}, height={_qr_h}"
    ))
    qr_caps_sys.set_property('caps', Gst.Caps.from_string(
        f"video/x-raw, format=GRAY8, width={_qr_w}, height={_qr_h}"
    ))

    caps_disp_480.set_property("caps", Gst.Caps.from_string(
        f"video/x-raw(memory:NVMM), width={STREAM_WIDTH}, height={STREAM_HEIGHT}"
    ))
    caps_enc.set_property('caps', Gst.Caps.from_string(
        f"video/x-raw(memory:NVMM), format=I420, width={STREAM_WIDTH}, height={STREAM_HEIGHT}"
    ))
    encoder.set_property('bitrate', 4000000)
    encoder.set_property('preset-level', 1)
    encoder.set_property('insert-sps-pps', True)
    encoder.set_property('iframeinterval', 15)

    sink_udp.set_property('host', UDP_STREAM_OUT_IP)
    sink_udp.set_property('port', UDP_VIDEO_PORT)
    sink_udp.set_property('sync', False)
    sink_udp.set_property('qos', False)

    sink_udp2.set_property('host', UDP_STREAM_OUT_IP2)
    sink_udp2.set_property('port', UDP_VIDEO_PORT2)
    sink_udp2.set_property('sync', False)
    sink_udp2.set_property('qos', False)

    if ENABLE_RECORDING:
        ts = datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
        out_file = os.path.join(RECORDING_DIR, f"mission_{ts}.ts")
        sink_file.set_property('location', out_file)
        sink_file.set_property('sync', False)
        print(f"[RECORDING] Çıkış dosyası: {out_file}")

    # ── PİPELINE'A EKLE ───────────────────────────────────────────────────────
    for el in [
        source, cam_flip, caps_src, streammux, tee_main,
        queue_ai, ai_scaler, caps_ai_720p, roi_cropper, pgie_s, pgie_n, fakesink_ai,
        queue_qr, qr_convert, qr_caps, qr_to_sys, qr_caps_sys, fakesink_qr,
        queue_disp, disp_scaler, caps_disp_480, nvosd,
        nvvidconv_post, caps_enc, encoder, h264parse,
        mpegtsmux, tee_post_mux, queue_udp, sink_udp, queue_udp2, sink_udp2
    ]:
        pipeline.add(el)

    if ENABLE_RECORDING:
        pipeline.add(queue_file)
        pipeline.add(sink_file)

    # ── BAĞLANTILAMA ──────────────────────────────────────────────────────────

    # Giriş zinciri: CSI kamera → mux
    source.link(cam_flip)
    cam_flip.link(caps_src)
    caps_src.get_static_pad("src").link(
        streammux.request_pad_simple("sink_0")
    )
    streammux.link(tee_main)

    # Branch 1: AI
    tee_main.request_pad_simple("src_%u").link(queue_ai.get_static_pad("sink"))
    queue_ai.link(ai_scaler)
    ai_scaler.link(caps_ai_720p)
    caps_ai_720p.link(roi_cropper)
    roi_cropper.link(pgie_s)
    pgie_s.link(pgie_n)
    pgie_n.link(fakesink_ai)

    # Branch 2: QR
    tee_main.request_pad_simple("src_%u").link(queue_qr.get_static_pad("sink"))
    queue_qr.link(qr_convert)
    qr_convert.link(qr_caps)
    qr_caps.link(qr_to_sys)
    qr_to_sys.link(qr_caps_sys)
    qr_caps_sys.link(fakesink_qr)

    # Branch 3: OSD + Stream
    tee_main.request_pad_simple("src_%u").link(queue_disp.get_static_pad("sink"))
    queue_disp.link(disp_scaler)
    disp_scaler.link(caps_disp_480)
    caps_disp_480.link(nvosd)
    nvosd.link(nvvidconv_post)
    nvvidconv_post.link(caps_enc)
    caps_enc.link(encoder)
    encoder.link(h264parse)
    h264parse.link(mpegtsmux)
    mpegtsmux.link(tee_post_mux)
    tee_post_mux.request_pad_simple("src_%u").link(queue_udp.get_static_pad("sink"))
    queue_udp.link(sink_udp)
    tee_post_mux.request_pad_simple("src_%u").link(queue_udp2.get_static_pad("sink"))
    queue_udp2.link(sink_udp2)

    if ENABLE_RECORDING:
        tee_post_mux.request_pad_simple("src_%u").link(queue_file.get_static_pad("sink"))
        queue_file.link(sink_file)

    # ── PROBE EKLE ────────────────────────────────────────────────────────────
    fakesink_ai.get_static_pad("sink").add_probe(
        Gst.PadProbeType.BUFFER, ai_sink_pad_buffer_probe, 0
    )
    fakesink_qr.get_static_pad("sink").add_probe(
        Gst.PadProbeType.BUFFER, qr_sink_pad_buffer_probe, 0
    )
    nvosd.get_static_pad("sink").add_probe(
        Gst.PadProbeType.BUFFER, osd_sink_pad_buffer_probe, 0
    )

    # ── GLib ANA DÖNGÜSÜ ─────────────────────────────────────────────────────
    loop = GLib.MainLoop()
    m._glib_loop = loop  # SIGINT handler bu referansla loop.quit() yapabilir
    bus = pipeline.get_bus()
    bus.add_signal_watch()
    bus.connect("message", bus_call, loop)

    print("=" * 62)
    print("  UAV AUTONOMOUS SYSTEM V1 — CSI KAMERA GİRİŞİ")
    print(f"  Video Girişi  : MIPI-CSI Sensör {SENSOR_ID} ({SENSOR_WIDTH}x{SENSOR_HEIGHT}@{SENSOR_FPS}fps)")
    print(f"  Video Çıkışı  : UDP {UDP_STREAM_OUT_IP}:{UDP_VIDEO_PORT} + {UDP_STREAM_OUT_IP2}:{UDP_VIDEO_PORT2}")
    print(f"  Veri Portu    : {UDP_DATA_PORT} (RX: Mod & PID | TX: HEDEF @ 20Hz)")
    print("=" * 62)

    pipeline.set_state(Gst.State.PLAYING)
    try:
        loop.run()
    except KeyboardInterrupt:
        m._user_exit = True
    except Exception as e:
        print(f"[PIPELINE-UCUS] Hata: {e}")
    finally:
        pipeline.set_state(Gst.State.NULL)
        print("[PIPELINE-UCUS] Durduruldu.")
        del pipeline
