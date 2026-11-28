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
     BRANCH 1: AI (720p)                         BRANCH 2: QR (1280x720)        BRANCH 3: OSD+Stream (480p)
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
    QR_INFER_WIDTH      = m.QR_INFER_WIDTH
    QR_INFER_HEIGHT     = m.QR_INFER_HEIGHT
    COMMON_WIDTH        = m.COMMON_WIDTH
    COMMON_HEIGHT       = m.COMMON_HEIGHT
    STREAM_WIDTH        = m.STREAM_WIDTH
    STREAM_HEIGHT       = m.STREAM_HEIGHT
    PGIE_CONFIG_FILE    = m.PGIE_CONFIG_FILE
    PGIE_QR_CONFIG_FILE = m.PGIE_QR_CONFIG_FILE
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
    stamp_mux_src_pad_probe   = m.stamp_mux_src_pad_probe
    cropper_src_pad_buffer_probe = m.cropper_src_pad_buffer_probe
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

    # Branch 1: AI YOLO (720p) — valve_ai mode-gates TRT (0/1 ON, 2/3/4 DROP)
    # drop=False until PLAYING so CAPS negotiate through nvinfer; mode applied after.
    valve_ai     = make_element("valve", "valve_ai")
    valve_ai.set_property("drop", False)
    queue_ai     = make_element("queue", "q_ai")
    # leaky AI: slow TRT must not back-pressure tee (else UDP stream stalls)
    queue_ai.set_property("leaky", 2)
    queue_ai.set_property("max-size-buffers", 2)
    ai_scaler    = make_element("nvvideoconvert", "ai_scaler")
    caps_ai_720p = make_element("capsfilter", "caps_ai_720p")
    roi_cropper  = make_element("nvvideoconvert", "roi_cropper")
    pgie         = make_element("nvinfer", "pgie")
    fakesink_ai  = make_element("fakesink", "ai_sink")
    fakesink_ai.set_property("sync", False)

    # Branch 2: QR YOLO (1280x720) → GRAY8 WeChat — valve_qr mode 2 only
    valve_qr     = make_element("valve", "valve_qr")
    valve_qr.set_property("drop", False)  # CAPS negotiate; mode applied after PLAYING
    queue_qr     = make_element("queue", "q_qr")
    queue_qr.set_property("leaky", 2)
    queue_qr.set_property("max-size-buffers", 1)
    qr_scaler    = make_element("nvvideoconvert", "qr_scaler")
    caps_qr_720p = make_element("capsfilter", "caps_qr_720p")
    pgie_qr      = make_element("nvinfer", "pgie_qr")
    qr_to_gray   = make_element("nvvideoconvert", "qr_to_gray")
    qr_caps      = make_element("capsfilter", "qr_caps")
    qr_to_sys    = make_element("nvvideoconvert", "qr_to_sys")
    qr_to_sys.set_property("compute-hw", 1)
    qr_caps_sys  = make_element("capsfilter", "qr_caps_sys")
    fakesink_qr  = make_element("fakesink", "qr_sink")
    fakesink_qr.set_property("sync", False)

    # Branch 3: OSD + Stream (480p) — leaky like working ucus_multistream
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

    # roi_cropper / valve referanslarını ana modüle geri yaz
    m.g_roi_cropper_element = roi_cropper
    m.g_valve_ai = valve_ai
    m.g_valve_qr = valve_qr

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
    pgie.set_property('config-file-path', PGIE_CONFIG_FILE)
    pgie.set_property('unique-id', 1)

    # Branch 2: NVMM 1280x720 → QR YOLO → GRAY8 system
    caps_qr_720p.set_property("caps", Gst.Caps.from_string(
        f"video/x-raw(memory:NVMM), width={QR_INFER_WIDTH}, height={QR_INFER_HEIGHT}"
    ))
    pgie_qr.set_property('config-file-path', PGIE_QR_CONFIG_FILE)
    pgie_qr.set_property('unique-id', 2)  # must differ from AI pgie (UID 1)
    qr_caps.set_property('caps', Gst.Caps.from_string(
        f"video/x-raw(memory:NVMM), format=GRAY8, "
        f"width={QR_INFER_WIDTH}, height={QR_INFER_HEIGHT}"
    ))
    qr_caps_sys.set_property('caps', Gst.Caps.from_string(
        f"video/x-raw, format=GRAY8, width={QR_INFER_WIDTH}, height={QR_INFER_HEIGHT}"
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
        valve_ai, queue_ai, ai_scaler, caps_ai_720p, roi_cropper, pgie, fakesink_ai,
        valve_qr, queue_qr, qr_scaler, caps_qr_720p, pgie_qr,
        qr_to_gray, qr_caps, qr_to_sys, qr_caps_sys, fakesink_qr,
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

    # Branch 1: AI (valve-gated)
    tee_main.request_pad_simple("src_%u").link(valve_ai.get_static_pad("sink"))
    valve_ai.link(queue_ai)
    queue_ai.link(ai_scaler)
    ai_scaler.link(caps_ai_720p)
    caps_ai_720p.link(roi_cropper)
    roi_cropper.link(pgie)
    pgie.link(fakesink_ai)

    # Branch 2: QR YOLO → GRAY8 (valve-gated)
    tee_main.request_pad_simple("src_%u").link(valve_qr.get_static_pad("sink"))
    valve_qr.link(queue_qr)
    queue_qr.link(qr_scaler)
    qr_scaler.link(caps_qr_720p)
    caps_qr_720p.link(pgie_qr)
    pgie_qr.link(qr_to_gray)
    qr_to_gray.link(qr_caps)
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
    streammux.get_static_pad("src").add_probe(
        Gst.PadProbeType.BUFFER, stamp_mux_src_pad_probe, 0
    )
    roi_cropper.get_static_pad("src").add_probe(
        Gst.PadProbeType.BUFFER, cropper_src_pad_buffer_probe, 0
    )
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
    # Wait for CAPS/state with valves open, then apply mode
    pipeline.get_state(5 * Gst.SECOND)
    if hasattr(m, "set_ai_branch_enabled") and hasattr(m, "YOLO_VALVE_MODES"):
        m.set_ai_branch_enabled(int(m.g_data.active_mode) in m.YOLO_VALVE_MODES)
    if hasattr(m, "set_qr_branch_enabled") and hasattr(m, "QR_VALVE_MODES"):
        m.set_qr_branch_enabled(int(m.g_data.active_mode) in m.QR_VALVE_MODES)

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
