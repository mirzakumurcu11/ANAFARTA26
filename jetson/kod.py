#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# jetsonKodu_26_08_13:04.py
# Sürüm: 2.0 - Loglama + Sağlam Hata Yönetimi + Otomatik Kurtarma
#

import sys
import os
import time
import threading
import queue
import socket
import json
import math
import signal
import gc
import subprocess
from datetime import datetime, timezone

# ---------- LOG YÖNETİCİSİ (baştan eklenir) ----------
class LogManager:
    """
    Hem terminale hem de zaman damgalı bir log dosyasına yazma.
    Tüm print ve hata çıktıları hem ekranda hem dosyada olur.
    """
    _instance = None

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, log_dir="logs"):
        if hasattr(self, '_initialized') and self._initialized:
            return
        self._initialized = True
        os.makedirs(log_dir, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.log_file_path = os.path.join(log_dir, f"app_{timestamp}.log")
        self.log_file = open(self.log_file_path, "w", buffering=1)
        self._orig_stdout = sys.stdout
        self._orig_stderr = sys.stderr
        sys.stdout = self
        sys.stderr = self
        self._log_system_info()

    def _log_system_info(self):
        self.write("\n" + "="*80 + "\n")
        self.write(f"UYGULAMA BAŞLATILDI: {datetime.now().isoformat()}\n")
        self.write("="*80 + "\n")
        try:
            uptime = subprocess.check_output(["uptime"], text=True).strip()
            self.write(f"UPTIME: {uptime}\n")
        except:
            pass
        try:
            free = subprocess.check_output(["free", "-h"], text=True).strip()
            self.write(f"MEMORY:\n{free}\n")
        except:
            pass
        try:
            temp = subprocess.check_output(["tegrastats", "--once"], text=True).strip()
            self.write(f"TEGRASTATS: {temp}\n")
        except:
            pass
        self.write("="*80 + "\n\n")

    def write(self, msg):
        self._orig_stdout.write(msg)
        self.log_file.write(msg)

    def flush(self):
        self._orig_stdout.flush()
        self.log_file.flush()

    def close(self):
        sys.stdout = self._orig_stdout
        sys.stderr = self._orig_stderr
        self.log_file.close()

# Global log yöneticisi (main'de oluşturulur)
log_mgr = None

# ---------- ORİJİNAL KOD (GÜNCELLENMİŞ) ----------
# (Tüm import'lar ve sabitler aynen korunur, sadece sys.exit kullanımları değiştirilmiştir)

import gi
gi.require_version('Gst', '1.0')
from gi.repository import GLib, Gst

import cv2
import numpy as np

# cv2.wechat_qrcode kontrolü – sys.exit yerine RuntimeError fırlat
try:
    _test_detector = cv2.wechat_qrcode.WeChatQRCode()
    del _test_detector
except Exception:
    sys.stderr.write("ERROR: cv2.wechat_qrcode bulunamadı! opencv-contrib-python gerekli.\n")
    raise RuntimeError("cv2.wechat_qrcode yüklenemedi – opencv-contrib-python kurulu değil.")

import pyds
from pymavlink import mavutil
from geopy.distance import distance as geopy_distance
from geopy import Point

from common.bus_call import bus_call

# --- Sabitler (orijinal, değişmedi) ---
SERIAL_PORT = "/dev/ttyACM0"
CONNECTION_STRING = "udpin:0.0.0.0:14540"
BAUD_RATE = 115200
YOLO_PROJECT_DISTANCE = 200
INTIKAL_PROJECT_DISTANCE_M = 40

YOLO_PROJECT_DIST_DYNAMIC = 0.0
YOLO_PROJECT_DIST_MIN     = 120.0
YOLO_PROJECT_DIST_MAX     = 250.0
YOLO_PROJECT_DIST_GAIN    = 1.2
YOLO_LOCK_DISTANCE = 70
MAX_FLIGHT_ALT = 200
MIN_FLIGHT_ALT = 30
YOLO_LOCK_COMMAND_INTERVAL = 0.1

UDP_DATA_IP_YKI = '192.168.1.60'
UDP_DATA_IP_JETSON = '192.168.1.12'
UDP_STREAM_OUT_IP  = '235.10.10.10'   # kullanıcı değiştirmiş
UDP_STREAM_OUT_IP2 = '192.168.10.60'
UDP_DATA_PORT = 5009
UDP_VIDEO_PORT = 10025                 # değişiklik
UDP_VIDEO_PORT2 = 5430

IS_JETSON_NX       = True
ENABLE_MULTISTREAM = False
CAMERA_INPUT       = True
SITL_CONNECTION    = True

UDP_INPUT_PORT = 5601
INPUT_WIDTH = 1920
INPUT_HEIGHT = 1080
INPUT_FPS = 60

JETSON_NAME = "nvidia" if IS_JETSON_NX else "siha"

ENABLE_RECORDING = False
RECORDING_DIR = f"/home/{JETSON_NAME}/Videos"

PGIE_CONFIG_FILE = f"/home/{JETSON_NAME}/Documents/config_infer_primary_yolo11_S.txt"
PGIE_QR_CONFIG_FILE = f"/home/{JETSON_NAME}/Documents/config_infer_primary_yoloV8.txt"
LABELS_FILE = f"/home/{JETSON_NAME}/Documents/labels.txt"

SENSOR_ID     = 0
SENSOR_WIDTH  = 1920
SENSOR_HEIGHT = 1080
SENSOR_FPS    = 60
CAMERA_FLIP   = 2

sys.modules['jetson_nx_v1'] = sys.modules[__name__]
sys.modules['jetson_super_v1'] = sys.modules[__name__]

MAX_FLIGHT_SPEED     = 25.0
MIN_FLIGHT_SPEED     = 13.0
YOLO_BBOX_FAR        = 1.0
YOLO_BBOX_NEAR_SPEED = 7.0
YOLO_BBOX_NEAR_YAW   = 7.0
YOLO_YAW_RATE_P_FAR   = 14.0
YOLO_YAW_RATE_P_NEAR  = 2.0
SPEED_SLEW       = 3.0
YOLO_LOCK_CHASE_MARGIN_SPEED_UP = 3.0
YOLO_LOCK_CHASE_MARGIN_SPEED_DOWN = -4.0

REPOSITION_ALT_OFFSET       = 0.0
REPOSITION_ALT_OFFSET_DEFAULT = 0.0
REPOSITION_ALT_INTERVAL_DEFAULT = 0.5
REPOSITION_ALT_OFFSET_PERCENT = 5.0
YOLO_BBOX_NEAR_REPOSITION_ALT_OFFSET = 5.0

TURN_SPEED_BANK_MAX = 45.0
TURN_SPEED_REDUCE   = 0.30

TECS_PARAM_NAMES = [
    "TECS_CLMB_MAX",
    "TECS_PITCH_MAX",
    "TECS_PITCH_MIN",
    "TECS_SINK_MAX",
    "TECS_SINK_MIN",
    "TECS_SPDWEIGHT",
    "TECS_VERT_ACC",
    "PTCH_LIM_MIN_DEG",
    "PTCH_LIM_MAX_DEG",
]
TECS_PARAM_KEYS = TECS_PARAM_NAMES + [f"{p}_DEFAULT" for p in TECS_PARAM_NAMES]
TECS_LOCK_DEFAULTS = {
    "TECS_CLMB_MAX": 15.0,
    "TECS_PITCH_MAX": 25.0,
    "TECS_PITCH_MIN": -30.0,
    "TECS_SINK_MAX": 15.0,
    "TECS_SINK_MIN": 4.0,
    "TECS_SPDWEIGHT": 2.0,
    "TECS_VERT_ACC": 10.0,
    "PTCH_LIM_MIN_DEG": -35.0,
    "PTCH_LIM_MAX_DEG": 35.0,
}
TECS_DEFAULT_VALUES = {
    "TECS_CLMB_MAX": 5.0,
    "TECS_PITCH_MAX": 20.0,
    "TECS_PITCH_MIN": -25.0,
    "TECS_SINK_MAX": 10.0,
    "TECS_SINK_MIN": 2.0,
    "TECS_SPDWEIGHT": 1.0,
    "TECS_VERT_ACC": 7.0,
    "PTCH_LIM_MIN_DEG": -25.0,
    "PTCH_LIM_MAX_DEG": 20.0,
}

TECS_REQUEST_Q_SIZE     = 16
TECS_VERIFY_INTERVAL_S  = 1.0
TECS_VERIFY_TIMEOUT_S   = 0.5
TECS_VERIFY_MAX_FAIL    = 3
TECS_VERIFY_MAX_MISS    = 3
TECS_STABLE_S           = 1.0

MUXER_WIDTH = 1920
MUXER_HEIGHT = 1080
COMMON_WIDTH = 1280
COMMON_HEIGHT = 720
STREAM_WIDTH = 640
STREAM_HEIGHT = 480
SCALE_X = STREAM_WIDTH / COMMON_WIDTH
SCALE_Y = STREAM_HEIGHT / COMMON_HEIGHT

ENABLE_DYNAMIC_ROI = True
SHOW_ROI_RECT = True
ROI_PADDING = 150
SCAN_TIMEOUT = 0.5
TARGET_ASPECT_RATIO = MUXER_WIDTH / MUXER_HEIGHT
MIN_CROP_CHANGE = 10

QR_INFER_WIDTH = 1280
QR_INFER_HEIGHT = 720
QR_SCALE_X = STREAM_WIDTH / QR_INFER_WIDTH
QR_SCALE_Y = STREAM_HEIGHT / QR_INFER_HEIGHT

QR_FRAME_SKIP_INTERVAL = 3
QR_DET_EXPAND_PX = 50

LOCK_TIME_TARGET = 4.0
LOCK_TOLERANCE = 0.2
TARGET_MIN_COVERAGE = 5.0
LOCK_DISPLAY_DURATION = 10.0

TRACKER_GATE_IOU     = 0.10
TRACKER_GATE_PX      = 250.0
TRACKER_COAST_MAX_S  = 0.8
TRACKER_REACQUIRE_FRAMES = 3
TRACK_STALE_S        = 0.5
LOST_BEARING_HOLD_S  = 2.0
LOCK_MAX_BEARING_DEV = 60.0

LOCK_BOX_X = int(COMMON_WIDTH * 0.25)
LOCK_BOX_Y = int(COMMON_HEIGHT * 0.10)
LOCK_BOX_W = int(COMMON_WIDTH * 0.50)
LOCK_BOX_H = int(COMMON_HEIGHT * 0.80)

OSD_SYNC_TIMEOUT_S = 0.15
FRAME_LABEL_MAX_ENTRIES = 64

YOLO_VALVE_MODES = (0, 1)
QR_VALVE_MODES = (2,)

HEARTBEAT_TIMEOUT_S = 3.0

QR_PLAN_ORDER = ["wp1", "wp2", "wp3", "wp4"]
QR_CMD_ID = {"NAV_WAYPOINT": 16, "NAV_LOITER_UNLIM": 17, "NAV_CONTINUE_AND_CHANGE_ALT": 30}
QR_MISSION_MT = mavutil.mavlink.MAV_MISSION_TYPE_MISSION
QR_FC_OP_INTERVAL = 15.0
QR_WP_MAX_RETRY = 3
QR_RESTORE_DELAY_SEC = 5.0
QR_RESTORE_VERIFY_MAX_ATTEMPTS = 3
QR_RESTORE_VERIFY_TIMEOUT_S    = 0.5
QR_RESTORE_VERIFY_TOL          = 1e-6
QR_KAPI_DEFAULTS = {"heading_tol": 25.0, "mesafe": 40.0, "irtifa_tol": 15.0}
QR_PLANE_BACKUP_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qr_plane_backup.json")

PIPELINE_RETRY_DELAY = 3.0
MAX_RESTARTS = 10   # yeni eklenen sınır

# --- GLOBAL DEĞİŞKENLER (orijinal) ---
data_lock = threading.Lock()

class SharedData:
    def __init__(self):
        self.detections = []
        self.roi_rect = (0, 0, COMMON_WIDTH, COMMON_HEIGHT)
        self.is_zoomed = False
        self.active_mode = 4
        self.last_qr_text = ""
        self.vehicle = None
        self.qr_static_roi = None
        self.qr_search_roi = None
        self.qr_box = None
        self.qr_corners = None
        self.qr_text = ""
        self.last_valid_frame_time = 0.0
        self.lock_start_time = 0.0
        self.lock_current_duration = 0.0
        self.last_target_percent = 0.0
        self.is_locking = False
        self.lock_achieved = False
        self.lock_achieved_time = 0.0
        self.lock_end_time_float = 0.0
        self.lock_invalid_accumulated = 0.0
        self.last_processing_time = 0.0

g_data = SharedData()
g_roi_cropper_element = None
g_valve_ai = None
g_valve_qr = None
g_qr_last_yolo_ts = 0.0
g_qr_mode2_since = 0.0

class FrameLabelStore:
    def __init__(self, max_entries=FRAME_LABEL_MAX_ENTRIES):
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._entries = {}
        self._crop_by_label = {}
        self._frame_nums = {}
        self._max = max_entries
        self.sync_timeouts = 0
        self.sync_matches = 0

    @staticmethod
    def make_key(source_id, buf_pts):
        return (int(source_id), int(buf_pts))

    def _evict_unlocked(self):
        while len(self._entries) > self._max:
            self._entries.pop(next(iter(self._entries)), None)
        while len(self._crop_by_label) > self._max:
            self._crop_by_label.pop(next(iter(self._crop_by_label)), None)
        while len(self._frame_nums) > self._max * 2:
            self._frame_nums.pop(next(iter(self._frame_nums)), None)

    def _ensure_unlocked(self, key):
        e = self._entries.get(key)
        if e is None:
            e = {
                "frame_num": self._frame_nums.get(key, 0),
                "detections": [],
                "roi_rect": (0, 0, COMMON_WIDTH, COMMON_HEIGHT),
                "is_zoomed": False,
                "qr_static_roi": None,
                "qr_search_roi": None,
                "qr_box": None,
                "qr_corners": None,
                "qr_text": "",
                "ready_ai": False,
                "ready_qr": False,
                "ai_ts": 0.0,
                "qr_ts": 0.0,
            }
            self._entries[key] = e
            self._evict_unlocked()
        elif key in self._frame_nums and not e["frame_num"]:
            e["frame_num"] = self._frame_nums[key]
        return e

    def stamp(self, key, frame_num):
        with self._lock:
            self._frame_nums[key] = int(frame_num)
            if key in self._entries:
                self._entries[key]["frame_num"] = int(frame_num)
            self._evict_unlocked()

    def set_crop(self, key, crop_rect):
        with self._lock:
            self._crop_by_label[key] = tuple(crop_rect)
            self._evict_unlocked()

    def get_crop(self, key, default):
        with self._lock:
            return self._crop_by_label.get(key, default)

    def put_ai(self, key, detections, roi_rect, is_zoomed):
        with self._cond:
            e = self._ensure_unlocked(key)
            e["detections"] = list(detections)
            e["roi_rect"] = tuple(roi_rect)
            e["is_zoomed"] = bool(is_zoomed)
            e["ready_ai"] = True
            e["ai_ts"] = time.time()
            self._cond.notify_all()

    def put_qr(self, key, draw_info):
        draw_info = draw_info or {}
        with self._cond:
            e = self._ensure_unlocked(key)
            e["qr_static_roi"] = draw_info.get("static_roi")
            e["qr_search_roi"] = draw_info.get("search_roi")
            e["qr_box"] = draw_info.get("qr_box")
            e["qr_corners"] = draw_info.get("qr_corners")
            e["qr_text"] = draw_info.get("qr_text", "") or ""
            e["ready_qr"] = True
            e["qr_ts"] = time.time()
            self._cond.notify_all()

    def wait_for(self, key, mode, timeout_s=OSD_SYNC_TIMEOUT_S):
        if mode != 1 and mode != 2:
            return None, True, 0
        need = "ready_ai" if mode == 1 else "ready_qr"
        ts_key = "ai_ts" if mode == 1 else "qr_ts"
        deadline = time.monotonic() + float(timeout_s)
        with self._cond:
            while True:
                e = self._entries.get(key)
                if e is not None and e.get(need):
                    self.sync_matches += 1
                    age_ms = int(max(0.0, (time.time() - e.get(ts_key, time.time())) * 1000.0))
                    out = {
                        "frame_num": e["frame_num"],
                        "detections": list(e["detections"]),
                        "roi_rect": e["roi_rect"],
                        "is_zoomed": e["is_zoomed"],
                        "qr_static_roi": e["qr_static_roi"],
                        "qr_search_roi": e["qr_search_roi"],
                        "qr_box": e["qr_box"],
                        "qr_corners": e["qr_corners"],
                        "qr_text": e["qr_text"],
                    }
                    self._entries.pop(key, None)
                    self._crop_by_label.pop(key, None)
                    return out, True, age_ms
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.sync_timeouts += 1
                    return None, False, int(float(timeout_s) * 1000.0)
                self._cond.wait(timeout=remaining)

g_frame_label_store = FrameLabelStore()
g_stamp_frame_num = 0
g_applied_crop_rect = (0, 0, COMMON_WIDTH, COMMON_HEIGHT)

yolo_results_queue = queue.Queue(maxsize=1)

g_server_time_offset = 0.0
g_server_time_initialized = False

udp_lock = threading.Lock()
mission_protocol_lock = threading.Lock()

udp_sanal_servolar = {
    "HEDEF_MERKEZ_X_SERVO": 0,
    "HEDEF_MERKEZ_Y_SERVO": 0,
    "HEDEF_YUKSEKLIK_SERVO": 0,
    "HEDEF_GENISLIK_SERVO": 0,
    "HEDEF_KILIT_AKTIF": 0,
    "MOD_MESAJI": 4,
    "QR_COORDS": {"QR_SOURCE": 0, "QR_LAT": 0.0, "QR_LON": 0.0},
    "QR_MISSION_PLAN": 0,
    "QR_DETECT_DATA": 0,
    "HEDEF_HIZ": 0,
    "HEDEF_MESAFE": 0,
    "MAX_FLIGHT_SPEED": 25.0,
    "MIN_FLIGHT_SPEED": 13.0,
    "YOLO_BBOX_FAR": 0.5,
    "YOLO_BBOX_NEAR_SPEED": 7.0,
    "YOLO_BBOX_NEAR_YAW": 7.0,
    "YOLO_BBOX_MIN_COVERAGE": 1.0,
    "SPEED_SLEW": 2.0,
    "YOLO_LOCK_CHASE_MARGIN_SPEED_UP": YOLO_LOCK_CHASE_MARGIN_SPEED_UP,
    "YOLO_LOCK_CHASE_MARGIN_SPEED_DOWN": YOLO_LOCK_CHASE_MARGIN_SPEED_DOWN,
    "SPEED_LOCK": 0,
    "FOV_HORIZONTAL": 23.5,
    "FOV_VERTICAL": 17.8,
    "HEDEF_IRT_FARK": 0.0,
    "YOLO_PROJECT_DISTANCE": 120.0,
    "YOLO_PROJECT_DIST_DYNAMIC": 0.0,
    "YOLO_PROJECT_DIST_MIN": 120.0,
    "YOLO_PROJECT_DIST_MAX": 250.0,
    "YOLO_PROJECT_DIST_GAIN": 1.2,
    "YOLO_LOCK_DISTANCE": 70.0,
    "INTIKAL_PROJECT_DISTANCE_M": 40.0,
    "QR_CAMERA_CONFIG": {"DINAMIK_ROI_GOSTER": True, "SELECTED_CAM": "HQ_6MM_WIDE", "SEARCH_MARGIN": 1.8},
    "STANDBY_WAYPOINT": -1,
    "YOLO_LOCK_COMMAND_INTERVAL": 0.1,
    "TARGET_MIN_COVERAGE": TARGET_MIN_COVERAGE,
    "YOLO_YAW_RATE_P_FAR": YOLO_YAW_RATE_P_FAR,
    "YOLO_YAW_RATE_P_NEAR": YOLO_YAW_RATE_P_NEAR,
    "YAW_RATE_MAX": 50.0,
    "YAW_RATE_MIN": 8.0,
    "YAW_DEADBAND": 2.0,
    "SPEED_CMD_INTERVAL": 1.0,
    "GUIDED_SPEED_TYPE": 1,
    "MIN_FLIGHT_ALT": 30.0,
    "MAX_FLIGHT_ALT": 200.0,
    "REPOSITION_ALT_OFFSET": REPOSITION_ALT_OFFSET,
    "REPOSITION_ALT_INTERVAL": REPOSITION_ALT_INTERVAL_DEFAULT,
    "REPOSITION_ALT_OFFSET_PERCENT": REPOSITION_ALT_OFFSET_PERCENT,
    "YOLO_BBOX_NEAR_REPOSITION_ALT_OFFSET": YOLO_BBOX_NEAR_REPOSITION_ALT_OFFSET,
    "TURN_SPEED_BANK_MAX": TURN_SPEED_BANK_MAX,
    "TURN_SPEED_REDUCE": TURN_SPEED_REDUCE,
    "TECS_CLMB_MAX": 15.0, "TECS_CLMB_MAX_DEFAULT": 5.0,
    "TECS_PITCH_MAX": 25.0, "TECS_PITCH_MAX_DEFAULT": 20.0,
    "TECS_PITCH_MIN": -30.0, "TECS_PITCH_MIN_DEFAULT": -25.0,
    "TECS_SINK_MAX": 15.0, "TECS_SINK_MAX_DEFAULT": 10.0,
    "TECS_SINK_MIN": 4.0, "TECS_SINK_MIN_DEFAULT": 2.0,
    "TECS_SPDWEIGHT": 2.0, "TECS_SPDWEIGHT_DEFAULT": 1.0,
    "TECS_VERT_ACC": 10.0, "TECS_VERT_ACC_DEFAULT": 7.0,
    "PTCH_LIM_MIN_DEG": -35.0, "PTCH_LIM_MIN_DEG_DEFAULT": -25.0,
    "PTCH_LIM_MAX_DEG": 35.0, "PTCH_LIM_MAX_DEG_DEFAULT": 20.0,
}

global_position_int_msg = None
attitude_msg = None
heartbeat_msg = None
nav_controller_msg = None
mission_current_msg = None
vfr_hud_msg = None
last_heartbeat_time = 0.0
link_ok = True
telemetry_paused = False
telemetry_idle = threading.Event()

g_frame_count = 0
g_last_fps_time = time.time()
g_current_fps = 0.0
g_last_detection_time = 0
g_current_crop_rect = (0, 0, COMMON_WIDTH, COMMON_HEIGHT)
qr_frame_counter = 0
qr_last_seen = 0.0
CLASS_LABELS = {}

_MANUAL_OFFSET_PATH = "/tmp/jetson_offset.txt"
_KILITLENME_BITIS_EK_KAYDIRMA_SN = 3 * 3600

qr_locked_base = None
qr_written_plan = None

_gst_initialized = False
_user_exit = False
_glib_loop = None

# --- YARDIMCI FONKSİYONLAR (orijinal, sys.exit'ler kaldırıldı) ---

def cleanup_old_processes():
    import subprocess
    curr_pid = os.getpid()
    curr_script = os.path.basename(__file__)
    print(f"[SYSTEM] Eski {curr_script} süreçleri temizleniyor...")
    try:
        cmd = f"pgrep -f {curr_script}"
        output = subprocess.check_output(cmd, shell=True, text=True)
        for pid_str in output.strip().split():
            try:
                pid = int(pid_str)
                if pid != curr_pid:
                    print(f"[SYSTEM] Eski süreç öldürülüyor: {pid}")
                    os.kill(pid, signal.SIGKILL)
            except:
                pass
    except subprocess.CalledProcessError:
        pass

def parse_labels(file_path):
    labels = {}
    try:
        with open(file_path, 'r') as f:
            for i, line in enumerate(f):
                labels[i] = line.strip()
    except FileNotFoundError:
        pass
    return labels

def project_gps(current_lat, current_lon, bearing_deg, distance_m):
    point = Point(current_lat, current_lon)
    destination = geopy_distance(kilometers=distance_m / 1000).destination(point, bearing_deg)
    return destination.latitude, destination.longitude

def pixel_to_ned_los(cx, cy, roll_rad, pitch_rad, yaw_rad):
    with udp_lock:
        _fov_h = float(udp_sanal_servolar.get("FOV_HORIZONTAL", 22.2))
        _fov_v = float(udp_sanal_servolar.get("FOV_VERTICAL", 16.8))
    fx = (COMMON_WIDTH / 2) / math.tan(math.radians(_fov_h / 2))
    fy = (COMMON_HEIGHT / 2) / math.tan(math.radians(_fov_v / 2))
    v = np.array([1.0,
                  (cx - COMMON_WIDTH / 2) / fx,
                  (cy - COMMON_HEIGHT / 2) / fy])
    v /= np.linalg.norm(v)
    cr, sr = math.cos(roll_rad), math.sin(roll_rad)
    cp, sp = math.cos(pitch_rad), math.sin(pitch_rad)
    cy_, sy_ = math.cos(yaw_rad), math.sin(yaw_rad)
    Rx = np.array([[1, 0, 0], [0, cr, -sr], [0, sr, cr]])
    Ry = np.array([[cp, 0, sp], [0, 1, 0], [-sp, 0, cp]])
    Rz = np.array([[cy_, -sy_, 0], [sy_, cy_, 0], [0, 0, 1]])
    v_ned = Rz @ Ry @ Rx @ v
    bearing = math.degrees(math.atan2(v_ned[1], v_ned[0])) % 360.0
    horiz = math.hypot(v_ned[0], v_ned[1])
    elevation = math.degrees(math.atan2(-v_ned[2], horiz))
    return bearing, elevation

def lock_target_speed(bbox_pct, spd_max, spd_min, bbox_far, bbox_near):
    span = bbox_near - bbox_far
    if span <= 0:
        return spd_min
    t = (bbox_pct - bbox_far) / span
    t = max(0.0, min(1.0, t))
    return spd_max + (spd_min - spd_max) * t

def det_bbox_coverage_pct(det):
    w = float(det.get("width", 0.0) or 0.0)
    h = float(det.get("height", 0.0) or 0.0)
    return max(w / COMMON_WIDTH, h / COMMON_HEIGHT) * 100.0

def filter_dets_min_coverage(dets, min_pct):
    if not dets:
        return []
    min_pct = float(min_pct)
    return [d for d in dets if det_bbox_coverage_pct(d) >= min_pct]

# make_element: sys.exit yerine RuntimeError fırlat
def make_element(factory, name):
    elm = Gst.ElementFactory.make(factory, name)
    if not elm:
        raise RuntimeError(f"GStreamer elemanı oluşturulamadı: '{factory}' ({name})")
    return elm

def haversine_metre(lat1, lon1, lat2, lon2):
    R = 6371000
    phi1 = math.radians(lat1); phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

def bearing_to_target(lat1, lon1, lat2, lon2):
    y = math.sin(math.radians(lon2 - lon1)) * math.cos(math.radians(lat2))
    x = math.cos(math.radians(lat1)) * math.sin(math.radians(lat2)) - \
        math.sin(math.radians(lat1)) * math.cos(math.radians(lat2)) * \
        math.cos(math.radians(lon2 - lon1))
    bearing = math.degrees(math.atan2(y, x))
    return (bearing + 360) % 360

def get_turn_direction(own_lat, own_lon, own_heading, enemy_lat, enemy_lon):
    target_bearing = bearing_to_target(own_lat, own_lon, enemy_lat, enemy_lon)
    delta = (target_bearing + own_heading + 360) % 360
    return 1 if delta < 180 else 0

def force_aspect_ratio(x1, y1, x2, y2, target_aspect, max_w, max_h):
    w = x2 - x1; h = y2 - y1
    if w <= 0 or h <= 0:
        return 0, 0, max_w, max_h
    cx, cy = x1 + w / 2, y1 + h / 2
    if (w / h) > target_aspect:
        new_w = w; new_h = w / target_aspect
    else:
        new_w = h * target_aspect; new_h = h
    half_w = new_w / 2; half_h = new_h / 2
    if cx - half_w < 0:
        cx = half_w
    elif cx + half_w > max_w:
        cx = max_w - half_w
    if cy - half_h < 0:
        cy = half_h
    elif cy + half_h > max_h:
        cy = max_h - half_h
    fx1 = max(0, int(cx - half_w))
    fy1 = max(0, int(cy - half_h))
    fx2 = min(max_w, int(cx + half_w))
    fy2 = min(max_h, int(cy + half_h))
    return int(fx1), int(fy1), int(fx2 - fx1), int(fy2 - fy1)

def update_cropper(crop_str):
    global g_applied_crop_rect
    if g_roi_cropper_element:
        try:
            g_roi_cropper_element.set_property("src-crop", crop_str)
            parts = [int(x) for x in str(crop_str).split(":")]
            if len(parts) == 4:
                g_applied_crop_rect = (parts[0], parts[1], parts[2], parts[3])
        except Exception:
            pass
    return False

def set_ai_branch_enabled(enabled: bool) -> bool:
    global g_valve_ai, g_current_crop_rect, g_applied_crop_rect
    if g_valve_ai is None:
        return False
    try:
        g_valve_ai.set_property("drop", not bool(enabled))
    except Exception as e:
        print(f"[VALVE] set failed: {e}", file=sys.stderr)
        return False
    if not enabled:
        g_target_tracker.reset()
        with data_lock:
            g_data.detections = []
            g_data.is_zoomed = False
            g_data.roi_rect = (0, 0, COMMON_WIDTH, COMMON_HEIGHT)
            if g_data.is_locking:
                g_data.is_locking = False
                g_data.lock_current_duration = 0.0
                g_data.lock_invalid_accumulated = 0.0
                g_data.lock_start_time = 0.0
        if g_current_crop_rect != (0, 0, COMMON_WIDTH, COMMON_HEIGHT):
            g_current_crop_rect = (0, 0, COMMON_WIDTH, COMMON_HEIGHT)
            g_applied_crop_rect = (0, 0, COMMON_WIDTH, COMMON_HEIGHT)
            if g_roi_cropper_element is not None:
                try:
                    g_roi_cropper_element.set_property(
                        "src-crop", f"0:0:{COMMON_WIDTH}:{COMMON_HEIGHT}"
                    )
                except Exception:
                    pass
        _clear_target_servos()
        udp_update_json_data("HEDEF_KILIT_AKTIF", 0)
        print("[VALVE] YOLO branch DROP (TRT off)")
    else:
        print("[VALVE] YOLO branch PASS (TRT on)")
    return False

def apply_yolo_valve_for_mode(mode: int) -> None:
    enabled = int(mode) in YOLO_VALVE_MODES
    GLib.idle_add(set_ai_branch_enabled, enabled)

def set_qr_branch_enabled(enabled: bool) -> bool:
    global g_valve_qr, g_qr_last_yolo_ts, g_qr_mode2_since
    if g_valve_qr is None:
        return False
    try:
        g_valve_qr.set_property("drop", not bool(enabled))
    except Exception as e:
        print(f"[VALVE-QR] set failed: {e}", file=sys.stderr)
        return False
    if not enabled:
        g_qr_last_yolo_ts = 0.0
        g_qr_mode2_since = 0.0
        with data_lock:
            g_data.qr_static_roi = None
            g_data.qr_search_roi = None
            g_data.qr_box = None
            g_data.qr_corners = None
            g_data.qr_text = ""
            g_data.last_qr_text = ""
        udp_update_json_data("QR_DETECT_DATA", 0)
        print("[VALVE] QR branch DROP (QR-YOLO/WeChat off)")
    else:
        g_qr_last_yolo_ts = 0.0
        g_qr_mode2_since = time.time()
        print("[VALVE] QR branch PASS (QR-YOLO/WeChat on)")
    return False

def apply_qr_valve_for_mode(mode: int) -> None:
    enabled = int(mode) in QR_VALVE_MODES
    GLib.idle_add(set_qr_branch_enabled, enabled)

def stamp_mux_src_pad_probe(pad, info, u_data):
    global g_stamp_frame_num
    gst_buffer = info.get_buffer()
    if not gst_buffer:
        return Gst.PadProbeReturn.OK
    batch_meta = pyds.gst_buffer_get_nvds_batch_meta(hash(gst_buffer))
    if not batch_meta:
        return Gst.PadProbeReturn.OK
    l_frame = batch_meta.frame_meta_list
    while l_frame is not None:
        try:
            frame_meta = pyds.NvDsFrameMeta.cast(l_frame.data)
        except StopIteration:
            break
        g_stamp_frame_num += 1
        key = g_frame_label_store.make_key(frame_meta.source_id, frame_meta.buf_pts)
        g_frame_label_store.stamp(key, g_stamp_frame_num)
        try:
            l_frame = l_frame.next
        except StopIteration:
            break
    return Gst.PadProbeReturn.OK

def cropper_src_pad_buffer_probe(pad, info, u_data):
    gst_buffer = info.get_buffer()
    if not gst_buffer:
        return Gst.PadProbeReturn.OK
    batch_meta = pyds.gst_buffer_get_nvds_batch_meta(hash(gst_buffer))
    if not batch_meta:
        return Gst.PadProbeReturn.OK
    l_frame = batch_meta.frame_meta_list
    while l_frame is not None:
        try:
            frame_meta = pyds.NvDsFrameMeta.cast(l_frame.data)
        except StopIteration:
            break
        key = g_frame_label_store.make_key(frame_meta.source_id, frame_meta.buf_pts)
        g_frame_label_store.set_crop(key, g_applied_crop_rect)
        try:
            l_frame = l_frame.next
        except StopIteration:
            break
    return Gst.PadProbeReturn.OK

def export_tracker_output(track):
    udp_update_json_data("HEDEF_KILIT_AKTIF", 1 if track else 0)
    if not track:
        return
    try:
        yolo_results_queue.put_nowait(track)
    except queue.Full:
        try:
            yolo_results_queue.get_nowait()
            yolo_results_queue.put_nowait(track)
        except Exception:
            pass

def _clear_target_servos():
    udp_update_json_data("HEDEF_MERKEZ_X_SERVO", 0)
    udp_update_json_data("HEDEF_MERKEZ_Y_SERVO", 0)
    udp_update_json_data("HEDEF_GENISLIK_SERVO", 0)
    udp_update_json_data("HEDEF_YUKSEKLIK_SERVO", 0)

def _send_reposition(vehicle, lat, lon, alt, loiter_dir=0, speed=-1):
    vehicle.mav.command_int_send(
        vehicle.target_system,
        vehicle.target_component,
        mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT,
        mavutil.mavlink.MAV_CMD_DO_REPOSITION,
        0, 0,
        speed, 0, 30, loiter_dir,
        int(lat * 1e7),
        int(lon * 1e7),
        int(alt)
    )

def udp_update_json_data(key, value):
    with udp_lock:
        udp_sanal_servolar[key] = value

def _update_server_time_offset(raw):
    global g_server_time_offset, g_server_time_initialized
    try:
        now_utc = datetime.now(timezone.utc)
        sunucu_dt = now_utc.replace(
            day=int(raw["gun"]),
            hour=int(raw["saat"]),
            minute=int(raw["dakika"]),
            second=int(raw["saniye"]),
            microsecond=int(raw.get("milisaniye", 0)) * 1000,
        )
        sunucu_zamani = sunucu_dt.timestamp()
        yerel_zaman = time.time()
        hesaplanan_offset = sunucu_zamani - yerel_zaman
        g_server_time_offset = hesaplanan_offset + (3 * 3600)
        g_server_time_initialized = True
    except Exception:
        pass

def read_manual_offset():
    try:
        with open(_MANUAL_OFFSET_PATH, "r") as f:
            content = f.read().strip()
        return float(content) if content else 0.0
    except:
        return 0.0

def ts_to_dict(ts):
    if not ts:
        ts = time.time()
    if g_server_time_initialized:
        adjusted_ts = ts + g_server_time_offset
    else:
        adjusted_ts = ts
    adjusted_ts += read_manual_offset()
    st = time.gmtime(adjusted_ts)
    return {
        "saat": st.tm_hour,
        "dakika": st.tm_min,
        "saniye": st.tm_sec,
        "milisaniye": int((adjusted_ts % 1) * 1000)
    }


# --- MAVLINK ---
def connect_vehicle():
    print("[MAVLink] Connecting to vehicle...")
    if SITL_CONNECTION:
        vehicle = mavutil.mavlink_connection(CONNECTION_STRING)
    else:
        vehicle = mavutil.mavlink_connection(SERIAL_PORT, BAUD_RATE)
    vehicle.wait_heartbeat()
    print("[MAVLink] Vehicle connection established.")
    return vehicle

def receive_telemetry_from_uav(vehicle):
    global global_position_int_msg, attitude_msg, heartbeat_msg, nav_controller_msg
    global telemetry_paused, mission_current_msg, vfr_hud_msg, last_heartbeat_time, link_ok
    while not _user_exit:
        if telemetry_paused:
            telemetry_idle.set()
            time.sleep(0.01)
            continue
        telemetry_idle.clear()
        msg = vehicle.recv_match(blocking=True, timeout=0.1)
        if link_ok and last_heartbeat_time:
            age = time.monotonic() - last_heartbeat_time
            if age > HEARTBEAT_TIMEOUT_S:
                link_ok = False
                print(f"⚠️  [LINK] İHA BAĞLANTISI KOPTU — {age:.0f}s'dir HEARTBEAT yok!", file=sys.stderr)
        if not msg:
            continue
        msg_type = msg.get_type()
        with data_lock:
            if msg_type == 'GLOBAL_POSITION_INT':
                global_position_int_msg = msg
            elif msg_type == 'ATTITUDE':
                attitude_msg = msg
            elif msg_type == 'NAV_CONTROLLER_OUTPUT':
                nav_controller_msg = msg
            elif msg_type == 'VFR_HUD':
                vfr_hud_msg = msg
            elif msg_type == 'HEARTBEAT':
                if msg.type == mavutil.mavlink.MAV_TYPE_FIXED_WING:
                    heartbeat_msg = msg
                    last_heartbeat_time = time.monotonic()
                    link_ok = True
            elif msg_type == 'MISSION_CURRENT':
                mission_current_msg = msg


# --- UDP ---
def listen_udp_port():
    global udp_sanal_servolar, qr_locked_base, qr_written_plan
    soc = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    soc.bind((UDP_DATA_IP_JETSON, UDP_DATA_PORT))
    soc.setblocking(True)
    print(f"[UDP-RX]  {UDP_DATA_IP_JETSON}:{UDP_DATA_PORT} listening...")

    yki_expected_keys = {
        "MOD_MESAJI",
        "QR_COORDS", "QR_MISSION_PLAN",
        "QR_CAMERA_CONFIG", "STANDBY_WAYPOINT",
        "INTIKAL_SPEED_MODE",
        "HEDEF_HIZ", "HEDEF_MESAFE",
        "MAX_FLIGHT_SPEED", "MIN_FLIGHT_SPEED",
        "SPEED_LOCK",
        "YOLO_BBOX_FAR", "YOLO_BBOX_NEAR_SPEED", "YOLO_BBOX_NEAR_YAW",
        "YOLO_BBOX_MIN_COVERAGE",
        "SPEED_SLEW", "YOLO_LOCK_CHASE_MARGIN_SPEED_UP", "YOLO_LOCK_CHASE_MARGIN_SPEED_DOWN",
        "HEDEF_IRT_FARK",
        "YOLO_PROJECT_DISTANCE", "YOLO_PROJECT_DIST_DYNAMIC",
        "YOLO_PROJECT_DIST_MIN", "YOLO_PROJECT_DIST_MAX", "YOLO_PROJECT_DIST_GAIN",
        "YOLO_LOCK_DISTANCE",
        "INTIKAL_PROJECT_DISTANCE_M",
        "YOLO_LOCK_COMMAND_INTERVAL",
        "FOV_HORIZONTAL", "FOV_VERTICAL",
        "YOLO_YAW_RATE_P_FAR", "YOLO_YAW_RATE_P_NEAR", "YAW_RATE_MAX", "YAW_RATE_MIN", "YAW_DEADBAND",
        "SPEED_CMD_INTERVAL", "GUIDED_SPEED_TYPE",
        "MIN_FLIGHT_ALT", "MAX_FLIGHT_ALT",
        "REPOSITION_ALT_OFFSET", "REPOSITION_ALT_INTERVAL",
        "REPOSITION_ALT_OFFSET_PERCENT", "YOLO_BBOX_NEAR_REPOSITION_ALT_OFFSET",
        "TURN_SPEED_BANK_MAX", "TURN_SPEED_REDUCE",
        *TECS_PARAM_KEYS,
        "SERVER_TIME_STRUCT",
        "TARGET_MIN_COVERAGE",
    }

    qr_last_written_legs = None
    qr_last_wp_op = 0.0
    qr_wp_wait_seq_notice = False
    qr_wp_defer_print_ts = 0.0
    qr_wp_fail_key = None
    qr_wp_fail_count = 0
    qr_dive_last_in_ts = 0.0
    qr_lock_warn_val = None

    while not _user_exit:
        try:
            data, addr = soc.recvfrom(65535)
            new_data = json.loads(data.decode('utf-8'))
            with udp_lock:
                _old_qr_plan = udp_sanal_servolar.get("QR_MISSION_PLAN", 0)
                for key in yki_expected_keys:
                    if key in new_data:
                        udp_sanal_servolar[key] = new_data[key]
                _new_qr_plan = udp_sanal_servolar.get("QR_MISSION_PLAN", 0)

            if "SERVER_TIME_STRUCT" in new_data:
                _update_server_time_offset(new_data["SERVER_TIME_STRUCT"])

            with data_lock:
                _cur_mod = g_data.active_mode
                _seq_now = mission_current_msg.seq if mission_current_msg is not None else None
            if _cur_mod == 2:
                if qr_locked_base is None:
                    _b = qr_base()
                    if _b is not None:
                        qr_locked_base = _b
                        qr_lock_warn_val = None
                        print(f"[QR-MIS] QR tabanı {_b} KİLİTLENDİ (MOD-2 boyunca sabit)")
            elif qr_locked_base is not None:
                _in_dive_now = (_seq_now is not None and
                                qr_locked_base + 1 <= _seq_now <= qr_locked_base + 4) or \
                               (time.time() - qr_dive_last_in_ts) < QR_FC_OP_INTERVAL
                if not _in_dive_now:
                    print(f"[QR-MIS] QR taban kilidi ({qr_locked_base}) AÇILDI (MOD-2 çıkışı)")
                    qr_locked_base = None

            if "QR_MISSION_PLAN" in new_data and _new_qr_plan != _old_qr_plan:
                if isinstance(_new_qr_plan, dict) and _new_qr_plan:
                    _legs = [k for k in QR_PLAN_ORDER if k in _new_qr_plan]
                    _np = len(_new_qr_plan.get("params", {}) or {})
                    print(f"[QR] ✅ YENİ QR_MISSION_PLAN alındı (UDP) → bacaklar={_legs}, params={_np}")
                else:
                    print(f"[QR] QR_MISSION_PLAN temizlendi/boş geldi: {_new_qr_plan!r}")

            if isinstance(_new_qr_plan, dict) and _new_qr_plan:
                new_legs = {k: _new_qr_plan.get(k) for k in QR_PLAN_ORDER}
                base = qr_base()
                slot_start = (base + 1) if base is not None else None
                slot_end = (base + 4) if base is not None else None

                if qr_locked_base is not None and "STANDBY_WAYPOINT" in new_data:
                    try:
                        _sw_in = int(new_data["STANDBY_WAYPOINT"])
                    except:
                        _sw_in = qr_locked_base
                    if _sw_in >= 0 and _sw_in != qr_locked_base and _sw_in != qr_lock_warn_val:
                        qr_lock_warn_val = _sw_in
                        print(f"[QR-MIS] taban {qr_locked_base}'e KİLİTLİ (MOD-2) — panelden gelen "
                              f"{_sw_in} yok sayıldı", file=sys.stderr)

                with data_lock:
                    cur_seq = mission_current_msg.seq if mission_current_msg is not None else None
                    vehicle = g_data.vehicle
                in_dive = (slot_start is not None and cur_seq is not None
                           and slot_start <= cur_seq <= slot_end)
                if in_dive:
                    qr_dive_last_in_ts = time.time()

                if (slot_start, new_legs) != qr_last_written_legs and \
                        (time.time() - qr_last_wp_op) >= QR_FC_OP_INTERVAL:
                    if base is None:
                        if not qr_wp_wait_seq_notice:
                            qr_wp_wait_seq_notice = True
                            print("[QR-MIS] STANDBY_WAYPOINT bekleniyor → WP yazımı ertelendi")
                    elif cur_seq is None:
                        if not qr_wp_wait_seq_notice:
                            qr_wp_wait_seq_notice = True
                            print("[QR-MIS] MISSION_CURRENT bekleniyor → WP yazımı ertelendi")
                    elif in_dive or (time.time() - qr_dive_last_in_ts) < QR_FC_OP_INTERVAL:
                        qr_wp_wait_seq_notice = False
                        if time.time() - qr_wp_defer_print_ts >= QR_FC_OP_INTERVAL:
                            qr_wp_defer_print_ts = time.time()
                            print(f"[QR-MIS] dalış uçuluyor/yeni çıkıldı (seq{cur_seq}) → WP yazımı ertelendi")
                    elif vehicle is not None:
                        qr_wp_wait_seq_notice = False
                        qr_last_wp_op = time.time()
                        try:
                            qr_items = _plan_to_partial_items(_new_qr_plan, slot_start)
                        except ValueError as e:
                            qr_items = None
                            qr_last_written_legs = (slot_start, new_legs)
                            print(f"[QR-MIS] plan gecersiz, WP yazımı atlandı: {e}", file=sys.stderr)
                        if qr_items and _run_isolated(_write_partial, vehicle, qr_items,
                                                      slot_start, slot_end):
                            qr_last_written_legs = (slot_start, new_legs)
                            qr_written_plan = _new_qr_plan
                            qr_wp_fail_key, qr_wp_fail_count = None, 0
                            print(f"[QR-MIS] qr {slot_start}-{slot_end} partial-write TAMAM")
                        elif qr_items:
                            _key = (slot_start, new_legs)
                            if _key != qr_wp_fail_key:
                                qr_wp_fail_key, qr_wp_fail_count = _key, 0
                            qr_wp_fail_count += 1
                            if qr_wp_fail_count >= QR_WP_MAX_RETRY:
                                qr_last_written_legs = _key
                                print(f"[QR-MIS] qr {slot_start}-{slot_end} partial-write "
                                      f"{qr_wp_fail_count} kez BAŞARISIZ → VAZGEÇİLDİ", file=sys.stderr)
                            else:
                                print(f"[QR-MIS] qr {slot_start}-{slot_end} partial-write BAŞARISIZ "
                                      f"({qr_wp_fail_count}/{QR_WP_MAX_RETRY})", file=sys.stderr)

            if "MOD_MESAJI" in new_data:
                incoming_mod = int(new_data["MOD_MESAJI"])
                with data_lock:
                    current_mod = g_data.active_mode
                if incoming_mod != current_mod and incoming_mod in (0, 1, 2, 3, 4):
                    with data_lock:
                        old_mode = g_data.active_mode
                        g_data.active_mode = incoming_mod
                    print(f"📡 [UDP→MOD] YKI'dan MOD değişikliği: {old_mode} → {incoming_mod}")
                    apply_yolo_valve_for_mode(incoming_mod)
                    apply_qr_valve_for_mode(incoming_mod)
                    g_tecs_controller.request(incoming_mod)
                    if incoming_mod == 2:
                        qr_last_written_legs = None
                        print("[QR-MIS] MOD-2 girişi → QR slotları FC'ye tazelenerek yazılacak")

            if any(k in new_data for k in TECS_PARAM_KEYS):
                with data_lock:
                    _tcs_mod = g_data.active_mode
                g_tecs_controller.request(_tcs_mod)
        except Exception as e:
            print(f"[UDP-RX] Hata: {e}", file=sys.stderr)

def udp_send_data(freq_hz=20):
    soc = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    block_time = 1.0 / freq_hz
    print(f"[UDP-TX]  {UDP_DATA_IP_YKI}:{UDP_DATA_PORT} → Transmitting at {freq_hz} Hz.")
    while not _user_exit:
        try:
            with udp_lock:
                tx_payload = {
                    "HEDEF_MERKEZ_X_SERVO": udp_sanal_servolar.get("HEDEF_MERKEZ_X_SERVO", 0),
                    "HEDEF_MERKEZ_Y_SERVO": udp_sanal_servolar.get("HEDEF_MERKEZ_Y_SERVO", 0),
                    "HEDEF_GENISLIK_SERVO": udp_sanal_servolar.get("HEDEF_GENISLIK_SERVO", 0),
                    "HEDEF_YUKSEKLIK_SERVO": udp_sanal_servolar.get("HEDEF_YUKSEKLIK_SERVO", 0),
                    "HEDEF_KILIT_AKTIF": udp_sanal_servolar.get("HEDEF_KILIT_AKTIF", 0),
                    "KILITLENME_BITIS": udp_sanal_servolar.get("KILITLENME_BITIS", 0),
                    "QR_DETECT_DATA": udp_sanal_servolar.get("QR_DETECT_DATA", 0),
                    "QR_WRITTEN_BASE": qr_locked_base if qr_locked_base is not None else -1,
                }
            with data_lock:
                tx_payload["MOD_MESAJI"] = g_data.active_mode
            message = json.dumps(tx_payload).encode('utf-8')
            soc.sendto(message, (UDP_DATA_IP_YKI, UDP_DATA_PORT))
            time.sleep(block_time)
        except Exception as e:
            print(f"[UDP-TX] Send error: {e}")
            time.sleep(1)


# --- DEEPSTREAM PROBE (orijinal, sadece make_element çağrıları güncel) ---
class TargetTracker:
    def __init__(self):
        self.reset()
    def reset(self):
        self.cx = None
        self.cy = None
        self.w = 0.0
        self.h = 0.0
        self.last_meas_time = 0.0
        self.oog_streak = 0
    @staticmethod
    def _iou(a, b):
        ix1 = max(a[0], b[0]); iy1 = max(a[1], b[1])
        ix2 = min(a[2], b[2]); iy2 = min(a[3], b[3])
        inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
        area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
        area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
        union = area_a + area_b - inter
        return inter / union if union > 0 else 0.0
    def _set_from_det(self, det, now):
        self.cx = det['left'] + det['width'] / 2
        self.cy = det['top'] + det['height'] / 2
        self.w = float(det['width'])
        self.h = float(det['height'])
        self.last_meas_time = now
    def _output(self, now, coasted):
        cx = float(min(max(self.cx, 0.0), COMMON_WIDTH))
        cy = float(min(max(self.cy, 0.0), COMMON_HEIGHT))
        return {"cx": cx, "cy": cy, "w": self.w, "h": self.h,
                "ts": now, "coasted": coasted}
    def update(self, detections, now):
        largest = max(detections, key=lambda d: d['width'] * d['height'], default=None)
        if self.cx is None:
            if largest is None:
                return None
            self._set_from_det(largest, now)
            return self._output(now, coasted=False)
        px1 = self.cx - self.w / 2; py1 = self.cy - self.h / 2
        last_box = (px1, py1, px1 + self.w, py1 + self.h)
        matched = None
        matched_area = 0.0
        for det in detections:
            dx1, dy1 = det['left'], det['top']
            dbox = (dx1, dy1, dx1 + det['width'], dy1 + det['height'])
            dcx = dx1 + det['width'] / 2
            dcy = dy1 + det['height'] / 2
            dist = math.hypot(dcx - self.cx, dcy - self.cy)
            if self._iou(last_box, dbox) >= TRACKER_GATE_IOU or dist <= TRACKER_GATE_PX:
                area = det['width'] * det['height']
                if area > matched_area:
                    matched = det
                    matched_area = area
        if matched is not None:
            self._set_from_det(matched, now)
            self.oog_streak = 0
            return self._output(now, coasted=False)
        if largest is not None:
            self.oog_streak += 1
            if self.oog_streak >= TRACKER_REACQUIRE_FRAMES:
                self._set_from_det(largest, now)
                self.oog_streak = 0
                return self._output(now, coasted=False)
        else:
            self.oog_streak = 0
        if (now - self.last_meas_time) > TRACKER_COAST_MAX_S:
            self.reset()
            if largest is not None:
                self._set_from_det(largest, now)
                return self._output(now, coasted=False)
            return None
        return self._output(now, coasted=True)

g_target_tracker = TargetTracker()

def ai_sink_pad_buffer_probe(pad, info, u_data):
    global g_last_detection_time, g_current_crop_rect
    gst_buffer = info.get_buffer()
    if not gst_buffer:
        return Gst.PadProbeReturn.OK
    batch_meta = pyds.gst_buffer_get_nvds_batch_meta(hash(gst_buffer))
    l_frame = batch_meta.frame_meta_list
    with data_lock:
        current_mode = g_data.active_mode
    if current_mode != 1:
        if g_current_crop_rect != (0, 0, COMMON_WIDTH, COMMON_HEIGHT):
            g_current_crop_rect = (0, 0, COMMON_WIDTH, COMMON_HEIGHT)
            GLib.idle_add(update_cropper, f"0:0:{COMMON_WIDTH}:{COMMON_HEIGHT}")
            with data_lock:
                g_data.roi_rect = g_current_crop_rect
                g_data.is_zoomed = False
                g_data.detections = []
        g_target_tracker.reset()
        with data_lock:
            if g_data.is_locking:
                g_data.is_locking = False
                g_data.lock_current_duration = 0.0
                g_data.lock_invalid_accumulated = 0.0
                g_data.lock_start_time = 0.0
        _clear_target_servos()
        udp_update_json_data("HEDEF_KILIT_AKTIF", 0)
        while l_frame is not None:
            try:
                frame_meta = pyds.NvDsFrameMeta.cast(l_frame.data)
            except StopIteration:
                break
            l_obj = frame_meta.obj_meta_list
            while l_obj is not None:
                try:
                    obj_meta = pyds.NvDsObjectMeta.cast(l_obj.data)
                    obj_meta.rect_params.border_width = 0
                    obj_meta.rect_params.has_bg_color = 0
                    obj_meta.text_params.font_params.font_size = 0
                    obj_meta.text_params.set_bg_clr = 0
                except StopIteration:
                    break
                try:
                    l_obj = l_obj.next
                except StopIteration:
                    break
            key = g_frame_label_store.make_key(frame_meta.source_id, frame_meta.buf_pts)
            g_frame_label_store.put_ai(
                key, [], (0, 0, COMMON_WIDTH, COMMON_HEIGHT), False
            )
            try:
                l_frame = l_frame.next
            except StopIteration:
                break
        return Gst.PadProbeReturn.OK

    while l_frame is not None:
        try:
            frame_meta = pyds.NvDsFrameMeta.cast(l_frame.data)
        except StopIteration:
            break
        key = g_frame_label_store.make_key(frame_meta.source_id, frame_meta.buf_pts)
        frame_crop = g_frame_label_store.get_crop(key, g_applied_crop_rect)
        current_roi_x, current_roi_y, current_roi_w, current_roi_h = frame_crop
        frame_detections = []
        l_obj = frame_meta.obj_meta_list
        while l_obj is not None:
            try:
                obj_meta = pyds.NvDsObjectMeta.cast(l_obj.data)
                obj_meta.rect_params.border_width = 0
                obj_meta.rect_params.has_bg_color = 0
                obj_meta.text_params.font_params.font_size = 0
                obj_meta.text_params.set_bg_clr = 0
                scale_x = current_roi_w / COMMON_WIDTH
                scale_y = current_roi_h / COMMON_HEIGHT
                real_left = current_roi_x + (obj_meta.rect_params.left * scale_x)
                real_top = current_roi_y + (obj_meta.rect_params.top * scale_y)
                real_width = obj_meta.rect_params.width * scale_x
                real_height = obj_meta.rect_params.height * scale_y
                frame_detections.append({
                    "left": real_left,
                    "top": real_top,
                    "width": real_width,
                    "height": real_height,
                    "label": obj_meta.obj_label
                })
            except StopIteration:
                break
            try:
                l_obj = l_obj.next
            except StopIteration:
                break
        with udp_lock:
            _bbox_min_cov = float(udp_sanal_servolar.get("YOLO_BBOX_MIN_COVERAGE", 1.0))
        frame_detections = filter_dets_min_coverage(frame_detections, _bbox_min_cov)
        has_yolo_detection = False
        max_area = 0.0
        min_x = min_y = max_x = max_y = 0.0
        for det in frame_detections:
            has_yolo_detection = True
            area = det["width"] * det["height"]
            if area > max_area:
                max_area = area
                min_x = det["left"]
                min_y = det["top"]
                max_x = det["left"] + det["width"]
                max_y = det["top"] + det["height"]
        target_valid = False
        current_target_percent = 0.0
        now = time.time()
        if has_yolo_detection:
            g_last_detection_time = now
            target_cx = int(min_x + (max_x - min_x) / 2)
            target_cy = int(min_y + (max_y - min_y) / 2)
            bbox_w = int(max_x - min_x)
            bbox_h = int(max_y - min_y)
            udp_update_json_data("HEDEF_MERKEZ_X_SERVO", 800 + target_cx)
            udp_update_json_data("HEDEF_MERKEZ_Y_SERVO", 800 + target_cy)
            udp_update_json_data("HEDEF_GENISLIK_SERVO", 800 + bbox_w)
            udp_update_json_data("HEDEF_YUKSEKLIK_SERVO", 800 + bbox_h)
            lb_x1, lb_y1 = LOCK_BOX_X, LOCK_BOX_Y
            lb_x2, lb_y2 = LOCK_BOX_X + LOCK_BOX_W, LOCK_BOX_Y + LOCK_BOX_H
            in_box = (lb_x1 <= target_cx <= lb_x2) and (lb_y1 <= target_cy <= lb_y2)
            with udp_lock:
                _target_min_cov = float(udp_sanal_servolar.get("TARGET_MIN_COVERAGE", TARGET_MIN_COVERAGE))
            min_w_req = int(COMMON_WIDTH * _target_min_cov / 100.0)
            min_h_req = int(COMMON_HEIGHT * _target_min_cov / 100.0)
            is_large_enough = (bbox_w >= min_w_req) or (bbox_h >= min_h_req)
            target_valid = in_box and is_large_enough
            w_ratio = bbox_w / COMMON_WIDTH
            h_ratio = bbox_h / COMMON_HEIGHT
            current_target_percent = max(w_ratio, h_ratio) * 100
            if ENABLE_DYNAMIC_ROI:
                rx1 = min_x - ROI_PADDING
                ry1 = min_y - ROI_PADDING
                rx2 = max_x + ROI_PADDING
                ry2 = max_y + ROI_PADDING
                fx, fy, fw, fh = force_aspect_ratio(
                    rx1, ry1, rx2, ry2,
                    TARGET_ASPECT_RATIO, COMMON_WIDTH, COMMON_HEIGHT
                )
                if (abs(fx - current_roi_x) > MIN_CROP_CHANGE) or \
                        (abs(fw - current_roi_w) > MIN_CROP_CHANGE):
                    g_current_crop_rect = (fx, fy, fw, fh)
                    GLib.idle_add(update_cropper, f"{fx}:{fy}:{fw}:{fh}")
        else:
            with udp_lock:
                servo_active = udp_sanal_servolar["HEDEF_MERKEZ_X_SERVO"] != 0
            if servo_active:
                _clear_target_servos()
            if (now - g_last_detection_time) > SCAN_TIMEOUT and \
                    g_current_crop_rect != (0, 0, COMMON_WIDTH, COMMON_HEIGHT):
                g_current_crop_rect = (0, 0, COMMON_WIDTH, COMMON_HEIGHT)
                GLib.idle_add(update_cropper, f"0:0:{COMMON_WIDTH}:{COMMON_HEIGHT}")
        export_tracker_output(g_target_tracker.update(frame_detections, now))
        with data_lock:
            if g_data.last_processing_time == 0.0:
                g_data.last_processing_time = now
            if not g_data.lock_achieved:
                if g_data.is_locking:
                    if not target_valid:
                        g_data.lock_invalid_accumulated += (now - g_data.last_processing_time)
                    else:
                        freeze_gap = now - g_data.last_valid_frame_time
                        if freeze_gap > LOCK_TOLERANCE:
                            g_data.lock_invalid_accumulated += freeze_gap
                    if g_data.lock_invalid_accumulated > LOCK_TOLERANCE:
                        val = g_data.lock_invalid_accumulated
                        g_data.is_locking = False
                        g_data.lock_current_duration = 0.0
                        g_data.lock_invalid_accumulated = 0.0
                        print(f"[LOCK] Lock lost (Accumulated missing time: {val:.2f}s).")
                    elif target_valid:
                        g_data.last_valid_frame_time = now
                        g_data.lock_current_duration = now - g_data.lock_start_time
                        if g_data.lock_current_duration >= LOCK_TIME_TARGET:
                            g_data.lock_achieved = True
                            g_data.lock_achieved_time = now
                            g_data.lock_end_time_float = now
                            g_data.is_locking = False
                            _kilitlenme_bitis_ts = now - _KILITLENME_BITIS_EK_KAYDIRMA_SN
                            udp_update_json_data("KILITLENME_BITIS", ts_to_dict(_kilitlenme_bitis_ts))
                            print("[LOCK] ══════════════════════════════════════")
                            print("[LOCK]  LOCK SUCCESSFUL — 4 SECONDS REACHED!")
                            print("[LOCK] ══════════════════════════════════════")
                elif target_valid:
                    g_data.is_locking = True
                    g_data.lock_start_time = now
                    g_data.lock_invalid_accumulated = 0.0
                    g_data.last_valid_frame_time = now
                    g_data.lock_current_duration = 0.0
                g_data.last_target_percent = current_target_percent
                g_data.last_processing_time = now
            g_data.detections = frame_detections
            g_data.roi_rect = frame_crop
            g_data.is_zoomed = (frame_crop[2] != COMMON_WIDTH)
        is_zoomed = (frame_crop[2] != COMMON_WIDTH)
        g_frame_label_store.put_ai(key, frame_detections, frame_crop, is_zoomed)
        try:
            l_frame = l_frame.next
        except StopIteration:
            break
    return Gst.PadProbeReturn.OK


# --- QR ALGILAMA (orijinal, sys.exit kaldırıldı) ---
QR_ROI_X_MARGIN = 0.25
QR_ROI_Y_MARGIN = 0.10
QR_SCALE = 1
_qr_detector = None
qr_first_read = False

def _yellow_roi(width, height):
    x1 = int(width * QR_ROI_X_MARGIN)
    x2 = int(width * (1.0 - QR_ROI_X_MARGIN))
    y1 = int(height * QR_ROI_Y_MARGIN)
    y2 = int(height * (1.0 - QR_ROI_Y_MARGIN))
    return x1, y1, x2, y2

def _bbox_fully_inside(box, x1, y1, x2, y2) -> bool:
    if box is None:
        return False
    bx1, by1, bx2, by2 = box
    return (
        float(bx1) >= float(x1)
        and float(by1) >= float(y1)
        and float(bx2) <= float(x2)
        and float(by2) <= float(y2)
    )

def qr_detector():
    global _qr_detector
    if _qr_detector is not None:
        return _qr_detector
    _model_search_paths = [
        "/usr/share/opencv4/wechat_qrcode",
        "/usr/local/share/opencv4/wechat_qrcode",
        "/usr/share/opencv/wechat_qrcode",
        os.path.join(os.path.dirname(__file__), "wechat_models"),
        os.path.expanduser("~/wechat_models"),
    ]
    _model_files = ["detect.prototxt", "detect.caffemodel", "sr.prototxt", "sr.caffemodel"]
    _found_model_dir = None
    for _mdir in _model_search_paths:
        if os.path.isdir(_mdir) and all(os.path.isfile(os.path.join(_mdir, f)) for f in _model_files):
            _found_model_dir = _mdir
            break
    try:
        if _found_model_dir:
            dp = os.path.join(_found_model_dir, "detect.prototxt")
            dc = os.path.join(_found_model_dir, "detect.caffemodel")
            sp = os.path.join(_found_model_dir, "sr.prototxt")
            sc = os.path.join(_found_model_dir, "sr.caffemodel")
            _qr_detector = cv2.wechat_qrcode.WeChatQRCode(dp, dc, sp, sc)
            print(f"✅ WeChat QR Detector MODELLER İLE yüklendi: {_found_model_dir}")
        else:
            _qr_detector = cv2.wechat_qrcode.WeChatQRCode()
            print("⚠️  WeChat QR Detector MODEL DOSYALARI OLMADAN yüklendi.")
    except Exception as e:
        raise RuntimeError(f"WeChat QR Detector yüklenemedi: {e}")
    return _qr_detector

def qr_detect(img_bgr, attempt_label=""):
    try:
        texts, point_arrays = qr_detector().detectAndDecode(img_bgr)
        if texts and len(texts) > 0 and texts[0]:
            pts = None
            if point_arrays is not None and len(point_arrays) > 0:
                pts = point_arrays[0].reshape(-1, 2).astype(np.float32)
            return texts[0], pts
    except Exception as e:
        print(f"❌ WeChat QR Hatası [{attempt_label}]: {e}")
    return None, None

def _qr_best_yolo_box(frame_meta):
    best = None
    best_conf = -1.0
    l_obj = frame_meta.obj_meta_list
    while l_obj is not None:
        try:
            obj_meta = pyds.NvDsObjectMeta.cast(l_obj.data)
            obj_meta.rect_params.border_width = 0
            obj_meta.rect_params.has_bg_color = 0
            obj_meta.text_params.font_params.font_size = 0
            obj_meta.text_params.set_bg_clr = 0
            conf = float(obj_meta.confidence)
            if conf > best_conf:
                left = float(obj_meta.rect_params.left)
                top = float(obj_meta.rect_params.top)
                w = float(obj_meta.rect_params.width)
                h = float(obj_meta.rect_params.height)
                best = (left, top, left + w, top + h)
                best_conf = conf
        except StopIteration:
            break
        try:
            l_obj = l_obj.next
        except StopIteration:
            break
    return best

def detect(frame, yolo_box=None):
    global qr_first_read
    draw_info = {"static_roi": None, "search_roi": None, "qr_box": None,
                 "qr_corners": None, "qr_text": ""}
    if frame is None:
        return None, draw_info
    height, width = frame.shape[:2]
    yellow = _yellow_roi(width, height)
    yx1, yy1, yx2, yy2 = yellow
    if yolo_box is not None:
        x1, y1, x2, y2 = yolo_box
        exp = int(QR_DET_EXPAND_PX)
        search_x1 = max(0, int(x1) - exp)
        search_y1 = max(0, int(y1) - exp)
        search_x2 = min(width, int(x2) + exp)
        search_y2 = min(height, int(y2) + exp)
    else:
        return None, draw_info
    if search_x2 <= search_x1 or search_y2 <= search_y1:
        return None, draw_info
    draw_info["static_roi"] = None
    draw_info["search_roi"] = (search_x1, search_y1, search_x2, search_y2)
    roi_frame = frame[search_y1:search_y2, search_x1:search_x2].copy()
    data, points = qr_detect(roi_frame, "detect")
    qr_data = None
    if data and points is not None:
        pts = points.astype(np.float32) + np.array([search_x1, search_y1], dtype=np.float32)
        qr_box = (
            float(np.min(pts[:, 0])), float(np.min(pts[:, 1])),
            float(np.max(pts[:, 0])), float(np.max(pts[:, 1])),
        )
        if not _bbox_fully_inside(qr_box, yx1, yy1, yx2, yy2):
            print(f"⚠️  QR sarı alan dışı: qr_box={qr_box}, yellow=({yx1},{yy1})→({yx2},{yy2})")
            draw_info["qr_box"] = None
            draw_info["qr_corners"] = None
            draw_info["qr_text"] = ""
            return None, draw_info
        pts_frame = pts.astype(int)
        qr_data = data
        draw_info["qr_box"] = (int(qr_box[0]), int(qr_box[1]), int(qr_box[2]), int(qr_box[3]))
        draw_info["qr_corners"] = pts_frame
        draw_info["qr_text"] = data
        if not qr_first_read:
            qr_first_read = True
            center_x = int(np.mean(pts[:, 0]))
            center_y = int(np.mean(pts[:, 1]))
            print(f"🎯 İLK QR OKUMA: '{qr_data}' | center=({center_x},{center_y})")
    return qr_data, draw_info

def qr_sink_pad_buffer_probe(pad, info, u_data):
    global qr_frame_counter, qr_last_seen, g_qr_last_yolo_ts, g_qr_mode2_since
    gst_buffer = info.get_buffer()
    if not gst_buffer:
        return Gst.PadProbeReturn.OK
    with data_lock:
        current_mode = g_data.active_mode
    if current_mode != 2:
        g_qr_mode2_since = 0.0
        g_qr_last_yolo_ts = 0.0
        with data_lock:
            g_data.qr_static_roi = None
            g_data.qr_search_roi = None
            g_data.qr_box = None
            g_data.qr_corners = None
            g_data.qr_text = ""
            g_data.last_qr_text = ""
        udp_update_json_data("QR_DETECT_DATA", 0)
        qr_last_seen = 0.0
        batch_meta = pyds.gst_buffer_get_nvds_batch_meta(hash(gst_buffer))
        if batch_meta:
            l_frame = batch_meta.frame_meta_list
            while l_frame is not None:
                try:
                    frame_meta = pyds.NvDsFrameMeta.cast(l_frame.data)
                except StopIteration:
                    break
                key = g_frame_label_store.make_key(frame_meta.source_id, frame_meta.buf_pts)
                g_frame_label_store.put_qr(key, {})
                try:
                    l_frame = l_frame.next
                except StopIteration:
                    break
        return Gst.PadProbeReturn.OK
    if g_qr_mode2_since <= 0.0:
        g_qr_mode2_since = time.time()
    batch_meta = pyds.gst_buffer_get_nvds_batch_meta(hash(gst_buffer))
    l_frame = batch_meta.frame_meta_list
    while l_frame is not None:
        try:
            frame_meta = pyds.NvDsFrameMeta.cast(l_frame.data)
        except StopIteration:
            break
        key = g_frame_label_store.make_key(frame_meta.source_id, frame_meta.buf_pts)
        draw_info = {
            "static_roi": None, "search_roi": None, "qr_box": None,
            "qr_corners": None, "qr_text": "",
        }
        qr_frame_counter += 1
        if qr_frame_counter % QR_FRAME_SKIP_INTERVAL != 0:
            g_frame_label_store.put_qr(key, draw_info)
            try:
                l_frame = l_frame.next
            except StopIteration:
                break
            continue
        try:
            yolo_box = _qr_best_yolo_box(frame_meta)
            if yolo_box is None:
                with data_lock:
                    g_data.qr_static_roi = None
                    g_data.qr_search_roi = None
                    g_data.qr_box = None
                    g_data.qr_corners = None
                    g_data.qr_text = ""
                g_frame_label_store.put_qr(key, draw_info)
                try:
                    l_frame = l_frame.next
                except StopIteration:
                    break
                continue
            yx1, yy1, yx2, yy2 = _yellow_roi(QR_INFER_WIDTH, QR_INFER_HEIGHT)
            if not _bbox_fully_inside(yolo_box, yx1, yy1, yx2, yy2):
                with data_lock:
                    g_data.qr_static_roi = None
                    g_data.qr_search_roi = None
                    g_data.qr_box = None
                    g_data.qr_corners = None
                    g_data.qr_text = ""
                g_frame_label_store.put_qr(key, draw_info)
                try:
                    l_frame = l_frame.next
                except StopIteration:
                    break
                continue
            g_qr_last_yolo_ts = time.time()
            success, map_info = gst_buffer.map(Gst.MapFlags.READ)
            if not success:
                raise RuntimeError("Gst.Buffer.map failed")
            try:
                h = QR_INFER_HEIGHT
                w = QR_INFER_WIDTH
                mapped_size = len(map_info.data)
                row_stride = mapped_size // h
                if row_stride < w:
                    raise RuntimeError(f"QR GRAY8 buffer too small: {mapped_size} bytes; need {w*h}")
                frame_gray_np = np.ndarray(
                    (h, w),
                    buffer=map_info.data,
                    dtype=np.uint8,
                    strides=(row_stride, 1),
                )
                qr_data, draw_info = detect(frame_gray_np, yolo_box=yolo_box)
            finally:
                gst_buffer.unmap(map_info)
            now = time.time()
            if qr_data:
                qr_last_seen = now
                with data_lock:
                    g_data.last_qr_text = qr_data
                udp_update_json_data("QR_DETECT_DATA", qr_data)
                print(f"[QR DETECTED] {qr_data}")
            if qr_last_seen > 0.0 and (now - qr_last_seen) >= 1.5:
                with data_lock:
                    g_data.last_qr_text = ""
                udp_update_json_data("QR_DETECT_DATA", 0)
                qr_last_seen = 0.0
        except Exception as e:
            print(f"[QR PROBE ERROR] during detection: {e}", file=sys.stderr)
        try:
            with data_lock:
                g_data.qr_static_roi = draw_info.get("static_roi")
                g_data.qr_search_roi = draw_info.get("search_roi")
                g_data.qr_box = draw_info.get("qr_box")
                g_data.qr_corners = draw_info.get("qr_corners")
                g_data.qr_text = draw_info.get("qr_text", "")
        except Exception as e:
            print(f"[QR PROBE ERROR] during drawing update: {e}", file=sys.stderr)
        g_frame_label_store.put_qr(key, draw_info)
        try:
            l_frame = l_frame.next
        except StopIteration:
            break
    return Gst.PadProbeReturn.OK


def osd_sink_pad_buffer_probe(pad, info, u_data):
    global g_frame_count, g_last_fps_time, g_current_fps
    gst_buffer = info.get_buffer()
    if not gst_buffer:
        return Gst.PadProbeReturn.OK
    current_time = time.time()
    g_frame_count += 1
    if current_time - g_last_fps_time > 1.0:
        g_current_fps = g_frame_count / (current_time - g_last_fps_time)
        g_frame_count = 0
        g_last_fps_time = current_time
    batch_meta = pyds.gst_buffer_get_nvds_batch_meta(hash(gst_buffer))
    l_frame = batch_meta.frame_meta_list
    with data_lock:
        active_mode = g_data.active_mode
        last_qr = g_data.last_qr_text
        lock_achieved = g_data.lock_achieved
        lock_achieved_time = g_data.lock_achieved_time
        lock_is_locking = g_data.is_locking
        lock_duration = g_data.lock_current_duration
        target_percent = g_data.last_target_percent
        latest_qr_static_roi = g_data.qr_static_roi
        latest_qr_search_roi = g_data.qr_search_roi
        latest_qr_box = g_data.qr_box
        latest_qr_corners = g_data.qr_corners
        latest_qr_text = g_data.qr_text
    with udp_lock:
        _qr_cam_cfg = udp_sanal_servolar.get("QR_CAMERA_CONFIG")
    dinamik_roi_goster = bool(_qr_cam_cfg.get("DINAMIK_ROI_GOSTER", True)) if isinstance(_qr_cam_cfg, dict) else True
    screen_cx = STREAM_WIDTH // 2
    screen_cy = STREAM_HEIGHT // 2
    while l_frame is not None:
        try:
            frame_meta = pyds.NvDsFrameMeta.cast(l_frame.data)
        except StopIteration:
            break
        key = g_frame_label_store.make_key(frame_meta.source_id, frame_meta.buf_pts)
        if active_mode == 2:
            synced, matched, _det_age_ms = None, True, 0
        else:
            synced, matched, _det_age_ms = g_frame_label_store.wait_for(
                key, active_mode, timeout_s=OSD_SYNC_TIMEOUT_S
            )
        current_dets = []
        roi_rect = (0, 0, COMMON_WIDTH, COMMON_HEIGHT)
        is_zoomed = False
        qr_static_roi = None
        qr_search_roi = None
        qr_box = None
        qr_corners = None
        qr_text = ""
        if active_mode == 2:
            qr_static_roi = latest_qr_static_roi
            qr_search_roi = latest_qr_search_roi
            qr_box = latest_qr_box
            qr_corners = latest_qr_corners
            qr_text = latest_qr_text or ""
        elif matched and synced is not None:
            current_dets = synced.get("detections") or []
            roi_rect = synced.get("roi_rect") or roi_rect
            is_zoomed = bool(synced.get("is_zoomed"))
            qr_static_roi = synced.get("qr_static_roi")
            qr_search_roi = synced.get("qr_search_roi")
            qr_box = synced.get("qr_box")
            qr_corners = synced.get("qr_corners")
            qr_text = synced.get("qr_text") or ""
        display_meta = pyds.nvds_acquire_display_meta_from_pool(batch_meta)
        r_g = display_meta.rect_params[0]
        r_g.left, r_g.top = 0, 0
        r_g.width, r_g.height = STREAM_WIDTH, STREAM_HEIGHT
        r_g.border_width = 2
        r_g.border_color.set(0.0, 1.0, 0.0, 1.0)
        r_g.has_bg_color = 0
        r_y = display_meta.rect_params[1]
        r_y.left = int(STREAM_WIDTH * 0.25)
        r_y.top = int(STREAM_HEIGHT * 0.10)
        r_y.width = int(STREAM_WIDTH * 0.50)
        r_y.height = int(STREAM_HEIGHT * 0.80)
        r_y.border_width = 2
        r_y.border_color.set(1.0, 1.0, 0.0, 1.0)
        r_y.has_bg_color = 0
        display_meta.num_rects = 2
        display_meta.num_lines = 0

        if active_mode == 1 and matched and current_dets:
            num_dets = len(current_dets)
            display_meta.num_rects += num_dets
            if is_zoomed and SHOW_ROI_RECT:
                display_meta.num_rects += 1
            display_meta.num_lines = min(num_dets, 4)
            rect_idx = 2
            if is_zoomed and SHOW_ROI_RECT:
                r_roi = display_meta.rect_params[rect_idx]
                r_roi.left = int(roi_rect[0] * SCALE_X)
                r_roi.top = int(roi_rect[1] * SCALE_Y)
                r_roi.width = int(roi_rect[2] * SCALE_X)
                r_roi.height = int(roi_rect[3] * SCALE_Y)
                r_roi.border_width = 2
                r_roi.border_color.set(0.0, 0.0, 1.0, 1.0)
                r_roi.has_bg_color = 0
                rect_idx += 1
            for i, det in enumerate(current_dets):
                if rect_idx >= 16:
                    break
                dx1 = int(det["left"] * SCALE_X)
                dy1 = int(det["top"] * SCALE_Y)
                dw = int(det["width"] * SCALE_X)
                dh = int(det["height"] * SCALE_Y)
                r_d = display_meta.rect_params[rect_idx]
                r_d.left, r_d.top = dx1, dy1
                r_d.width, r_d.height = dw, dh
                r_d.border_width = 3
                r_d.border_color.set(1.0, 0.0, 0.0, 1.0)
                r_d.has_bg_color = 0
                rect_idx += 1
                if i < 4:
                    ln = display_meta.line_params[i]
                    ln.x1, ln.y1 = screen_cx, screen_cy
                    ln.x2 = int(dx1 + dw / 2)
                    ln.y2 = int(dy1 + dh / 2)
                    ln.line_width = 2
                    ln.line_color.set(1.0, 1.0, 1.0, 1.0)
        elif active_mode == 2 and matched:
            rect_idx = 2
            if qr_static_roi and rect_idx < 16:
                x1, y1, x2, y2 = qr_static_roi
                r = display_meta.rect_params[rect_idx]
                r.left, r.top = int(x1 * QR_SCALE_X), int(y1 * QR_SCALE_Y)
                r.width, r.height = int((x2 - x1) * QR_SCALE_X), int((y2 - y1) * QR_SCALE_Y)
                r.border_width = 2
                r.border_color.set(1.0, 1.0, 0.0, 1.0)
                r.has_bg_color = 0
                rect_idx += 1
            if qr_search_roi and dinamik_roi_goster and rect_idx < 16:
                x1, y1, x2, y2 = qr_search_roi
                r = display_meta.rect_params[rect_idx]
                r.left, r.top = int(x1 * QR_SCALE_X), int(y1 * QR_SCALE_Y)
                r.width, r.height = int((x2 - x1) * QR_SCALE_X), int((y2 - y1) * QR_SCALE_Y)
                r.border_width = 2
                r.border_color.set(0.0, 0.0, 1.0, 1.0)
                r.has_bg_color = 0
                rect_idx += 1
            display_meta.num_rects = rect_idx
            if qr_corners is not None and len(qr_corners) == 4:
                line_idx = 0
                for i in range(4):
                    if line_idx >= 16:
                        break
                    p1 = qr_corners[i]
                    p2 = qr_corners[(i + 1) % 4]
                    ln = display_meta.line_params[line_idx]
                    ln.x1 = int(p1[0] * QR_SCALE_X)
                    ln.y1 = int(p1[1] * QR_SCALE_Y)
                    ln.x2 = int(p2[0] * QR_SCALE_X)
                    ln.y2 = int(p2[1] * QR_SCALE_Y)
                    ln.line_width = 3
                    ln.line_color.set(1.0, 0.0, 0.0, 1.0)
                    line_idx += 1
                display_meta.num_lines = line_idx
        pyds.nvds_add_display_meta_to_frame(frame_meta, display_meta)

        txt_meta = pyds.nvds_acquire_display_meta_from_pool(batch_meta)
        if active_mode == 0:
            status_str = "MODE: INTIKAL"
            status_color = (1, 0.5, 0, 1)
        elif active_mode == 1:
            status_str = "MODE: YOLO"
            status_color = (0, 1, 0, 1)
        elif active_mode == 2:
            status_str = f"MODE: QR/KAMIKAZE [{last_qr}]"
            status_color = (0, 1, 1, 1)
        elif active_mode == 3:
            status_str = "MODE: HSS KAÇINMA"
            status_color = (1, 0, 0, 1)
        else:
            status_str = "MODE: STANDBY"
            status_color = (1, 0, 1, 1)
        _osd_time = ts_to_dict(current_time)
        _osd_time["saat"] = (_osd_time["saat"] - 3) % 24
        time_str = (f"{_osd_time['saat']:02d}:{_osd_time['dakika']:02d}:"
                    f"{_osd_time['saniye']:02d}:{_osd_time['milisaniye']:03d}")
        txt_meta.num_labels = 2
        t1 = txt_meta.text_params[0]
        t1.display_text = f"[{time_str}]"
        t1.x_offset, t1.y_offset = STREAM_WIDTH - 200, 10
        t1.font_params.font_name = "Arial"
        t1.font_params.font_size = 8
        t1.font_params.font_color.set(1.0, 1.0, 1.0, 1.0)
        t1.set_bg_clr = 1
        t1.text_bg_clr.set(0.0, 0.0, 0.0, 0.8)
        t2 = txt_meta.text_params[1]
        t2.display_text = f"FPS: {int(g_current_fps)} | {status_str}"
        t2.x_offset, t2.y_offset = 100, 10
        t2.font_params.font_name = "Arial"
        t2.font_params.font_size = 8
        t2.font_params.font_color.set(*status_color)
        t2.set_bg_clr = 1
        t2.text_bg_clr.set(0.0, 0.0, 0.0, 0.8)
        pyds.nvds_add_display_meta_to_frame(frame_meta, txt_meta)

        if active_mode == 1:
            lock_txt_meta = pyds.nvds_acquire_display_meta_from_pool(batch_meta)
            lock_txt_meta.num_labels = 1
            lt = lock_txt_meta.text_params[0]
            if lock_achieved:
                elapsed_since_lock = current_time - lock_achieved_time
                if elapsed_since_lock < LOCK_DISPLAY_DURATION:
                    blink_on = int(elapsed_since_lock * 2) % 2 == 0
                    lt.display_text = "KILITLENME BASARILI!" if blink_on else " "
                    lt.font_params.font_color.set(1.0, 0.0, 0.0, 1.0)
                else:
                    with data_lock:
                        g_data.lock_achieved = False
                    lt.display_text = " "
            elif lock_is_locking:
                lt.display_text = f"KILITLENILIYOR... {lock_duration:.2f}s | HEDEF: %{target_percent:.1f}"
                lt.font_params.font_color.set(1.0, 1.0, 0.0, 1.0)
            else:
                lt.display_text = (
                    f"KILIT: Hedef Bekleniyor | HEDEF: %{target_percent:.1f} (Min: %{TARGET_MIN_COVERAGE:.0f})"
                    if current_dets else "KILIT: Hedef Bekleniyor (Hedef Yok)"
                )
                lt.font_params.font_color.set(0.7, 0.7, 0.7, 1.0)
            lt.x_offset, lt.y_offset = 10, 30
            lt.font_params.font_name = "Arial"
            lt.font_params.font_size = 8
            lt.set_bg_clr = 1
            lt.text_bg_clr.set(0.0, 0.0, 0.0, 0.8)
            pyds.nvds_add_display_meta_to_frame(frame_meta, lock_txt_meta)

        if active_mode == 2 and matched and qr_text and qr_box:
            qr_txt_meta = pyds.nvds_acquire_display_meta_from_pool(batch_meta)
            qr_txt_meta.num_labels = 1
            tp = qr_txt_meta.text_params[0]
            tp.display_text = qr_text
            tp.x_offset = int(qr_box[0] * QR_SCALE_X)
            tp.y_offset = max(0, int(qr_box[1] * QR_SCALE_Y) - 25)
            tp.font_params.font_name = "Arial"
            tp.font_params.font_size = 14
            tp.font_params.font_color.set(1.0, 0.0, 0.0, 1.0)
            tp.set_bg_clr = 1
            tp.text_bg_clr.set(0.0, 0.0, 0.0, 0.7)
            pyds.nvds_add_display_meta_to_frame(frame_meta, qr_txt_meta)

        try:
            l_frame = l_frame.next
        except StopIteration:
            break
    return Gst.PadProbeReturn.OK


# --- TECS PARAM CONTROLLER (orijinal) ---
class TECSParamController:
    def __init__(self):
        self.vehicle = None
        self._q = queue.Queue(maxsize=TECS_REQUEST_Q_SIZE)
        self._last_sent = {}
        self._pending_verify = set()
        self._verify_fail = {}
        self._verify_miss = 0
        self._cand = {}
        self._mode = -1
        self._last_verify = 0.0
        self._thread = threading.Thread(target=self._run, daemon=True, name="TECSThread")
        self._thread.start()

    def request(self, mode):
        try:
            self._q.put_nowait(int(mode))
        except queue.Full:
            pass

    def _run(self):
        while True:
            try:
                req = self._q.get(timeout=0.2)
            except queue.Empty:
                req = None
            if req is not None:
                try:
                    self._handle_mode(req)
                except Exception as e:
                    print(f"[TECS] istek hatası: {e}", file=sys.stderr)
            self._drain_verify()

    def _send_param(self, ap, val):
        self.vehicle.mav.param_set_send(
            self.vehicle.target_system, self.vehicle.target_component,
            str(ap).encode('ascii'), float(val),
            mavutil.mavlink.MAV_PARAM_TYPE_REAL32)

    def _desired_value(self, ap, lock_mode):
        key = ap if lock_mode else f"{ap}_DEFAULT"
        fallback = TECS_LOCK_DEFAULTS[ap] if lock_mode else TECS_DEFAULT_VALUES[ap]
        with udp_lock:
            raw = udp_sanal_servolar.get(key, fallback)
        try:
            return float(raw)
        except:
            return float(fallback)

    def _write(self, ap, val, tag, mode):
        try:
            self._send_param(ap, val)
        except Exception as e:
            print(f"[TECS][{tag}] {ap} YAZILAMADI: {e} (MOD {mode})", file=sys.stderr)
            return
        self._last_sent[ap] = val
        self._verify_fail.pop(ap, None)
        self._pending_verify.add(ap)
        print(f"[TECS][{tag}] {ap} = {val} yazıldı (MOD {mode})")

    def _handle_mode(self, mode):
        mode = int(mode)
        edge = (mode != self._mode)
        self._mode = mode
        if self.vehicle is None:
            return
        lock_mode = mode in (0, 1)
        tag = "KILIT" if lock_mode else "DEFAULT"
        now = time.time()
        if edge:
            self._cand.clear()
            for ap in TECS_PARAM_NAMES:
                val = self._desired_value(ap, lock_mode)
                if self._last_sent.get(ap) == val:
                    continue
                self._write(ap, val, tag, mode)
            if not lock_mode:
                self._pending_verify.clear()
            return
        if not lock_mode:
            return
        for ap in TECS_PARAM_NAMES:
            val = self._desired_value(ap, lock_mode)
            if self._last_sent.get(ap) == val:
                self._cand.pop(ap, None)
                continue
            cand = self._cand.get(ap)
            if cand is None or cand[0] != val:
                self._cand[ap] = (val, now)
                continue
            if now - cand[1] >= TECS_STABLE_S:
                self._cand.pop(ap, None)
                self._write(ap, val, tag, mode)

    def _drain_verify(self):
        if self._mode not in (0, 1):
            return
        if not self._pending_verify or self.vehicle is None:
            return
        now = time.time()
        if now - self._last_verify < TECS_VERIFY_INTERVAL_S:
            return
        self._last_verify = now
        names = sorted(self._pending_verify)
        self._pending_verify.clear()
        got = _run_isolated(_read_params, self.vehicle, names, TECS_VERIFY_TIMEOUT_S)
        if not got:
            self._verify_miss += 1
            if self._verify_miss >= TECS_VERIFY_MAX_MISS:
                self._verify_miss = 0
                print("[TECS][DOĞRULAMA] FC yanıt vermiyor → bekleyen doğrulamalar DÜŞÜRÜLDÜ", file=sys.stderr)
                return
            print("[TECS][DOĞRULAMA] ATLANDI (telemetri izolasyonu meşgul)")
            self._pending_verify.update(names)
            return
        self._verify_miss = 0
        for ap in names:
            want = self._last_sent.get(ap)
            if ap not in got or want is None:
                print(f"[TECS][DOĞRULAMA] {ap} okunamadı (timeout) → tekrar denenecek")
                self._pending_verify.add(ap)
                continue
            fc_val = got[ap]
            if abs(fc_val - float(want)) < 1e-6:
                print(f"[TECS][DOĞRULAMA] {ap} = {fc_val} ✔ FC onayladı")
                self._verify_fail.pop(ap, None)
            else:
                self._verify_fail[ap] = self._verify_fail.get(ap, 0) + 1
                if self._verify_fail[ap] >= TECS_VERIFY_MAX_FAIL:
                    print(f"[TECS][DOĞRULAMA] {ap} FC={fc_val} beklenen={want} ✘ "
                          f"{TECS_VERIFY_MAX_FAIL} kez eşleşmedi → VAZGEÇİLDİ", file=sys.stderr)
                    continue
                print(f"[TECS][DOĞRULAMA] {ap} FC={fc_val} beklenen={want} ✘ EŞLEŞMİYOR → yeniden yazılacak",
                      file=sys.stderr)
                self._last_sent.pop(ap, None)
                try:
                    self._send_param(ap, want)
                    self._last_sent[ap] = want
                    print(f"[TECS][DOĞRULAMA] {ap} yeniden yazıldı: {want}")
                except Exception as e:
                    print(f"[TECS][DOĞRULAMA] {ap} yeniden yazılamadı: {e}", file=sys.stderr)
                self._pending_verify.add(ap)

g_tecs_controller = TECSParamController()


# --- QR MISSION HELPERS (orijinal, sys.exit yok) ---

def qr_base():
    if qr_locked_base is not None:
        return qr_locked_base
    with udp_lock:
        sw = udp_sanal_servolar.get("STANDBY_WAYPOINT", -1)
    try:
        sw = int(sw)
    except:
        sw = -1
    return sw if sw >= 0 else None

def _save_qr_backup_file(backup):
    try:
        if os.path.exists(QR_PLANE_BACKUP_FILE):
            print("[QR-MIS][BACKUP] journal zaten var → üzerine yazılmadı")
            return
        tmp = QR_PLANE_BACKUP_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(backup, f)
        os.replace(tmp, QR_PLANE_BACKUP_FILE)
        print(f"[QR-MIS][BACKUP] yedek dosyaya yazıldı ({len(backup)} param)")
    except Exception as e:
        print(f"[QR-MIS][BACKUP] dosya yazılamadı: {e}", file=sys.stderr)

def _clear_qr_backup_file():
    try:
        if os.path.exists(QR_PLANE_BACKUP_FILE):
            os.remove(QR_PLANE_BACKUP_FILE)
            print("[QR-MIS][BACKUP] yedek dosyası silindi")
    except Exception as e:
        print(f"[QR-MIS][BACKUP] dosya silinemedi: {e}", file=sys.stderr)

def _load_qr_backup_file():
    if not os.path.exists(QR_PLANE_BACKUP_FILE):
        return None
    try:
        with open(QR_PLANE_BACKUP_FILE) as f:
            backup = json.load(f)
        return backup if isinstance(backup, dict) and backup else None
    except Exception as e:
        print(f"[QR-MIS][BACKUP] journal okunamadı/bozuk: {e}", file=sys.stderr)
        return None

def _restore_qr_params(vehicle, backup):
    for ap, val in (backup or {}).items():
        vehicle.mav.param_set_send(
            vehicle.target_system, vehicle.target_component,
            str(ap).encode('ascii'), float(val), mavutil.mavlink.MAV_PARAM_TYPE_REAL32)
        print(f"[QR-MIS][RESTORE] {ap} = {val}")

def _restore_qr_params_verified(vehicle, backup, tag="RESTORE"):
    pending = {str(ap): float(val) for ap, val in (backup or {}).items()}
    if not pending:
        return True
    for attempt in range(1, QR_RESTORE_VERIFY_MAX_ATTEMPTS + 1):
        print(f"[QR-MIS][{tag}] deneme {attempt}/{QR_RESTORE_VERIFY_MAX_ATTEMPTS}: "
              f"{len(pending)} param yazılıyor ({sorted(pending.keys())})")
        _restore_qr_params(vehicle, pending)
        got = _run_isolated(_read_params, vehicle, list(pending.keys()), QR_RESTORE_VERIFY_TIMEOUT_S)
        if not got:
            print(f"[QR-MIS][{tag}] deneme {attempt}: doğrulama okuması alınamadı → tekrar", file=sys.stderr)
            continue
        still_pending = {}
        for ap, want in pending.items():
            fc_val = got.get(ap)
            if fc_val is None:
                print(f"[QR-MIS][{tag}] {ap} okunamadı → tekrar", file=sys.stderr)
                still_pending[ap] = want
                continue
            if abs(float(fc_val) - want) < QR_RESTORE_VERIFY_TOL:
                print(f"[QR-MIS][{tag}] {ap} = {fc_val} ✔ FC onayladı")
            else:
                print(f"[QR-MIS][{tag}] {ap} FC={fc_val} beklenen={want} ✘ → tekrar yazılacak", file=sys.stderr)
                still_pending[ap] = want
        pending = still_pending
        if not pending:
            return True
    print(f"[QR-MIS][{tag}] ✘✘✘ RESTORE EDİLEMEDİ: {sorted(pending.keys())} "
          f"{QR_RESTORE_VERIFY_MAX_ATTEMPTS} denemede doğrulanamadı → VAZGEÇİLDİ", file=sys.stderr)
    return False

def _recover_qr_backup_file(vehicle):
    if not os.path.exists(QR_PLANE_BACKUP_FILE):
        return
    armed = False
    try:
        armed = vehicle.motors_armed()
    except:
        pass
    if armed:
        print("[QR-MIS][RECOVER] FC ARMED (uçuşta) → açılış restore ATLANDI")
        return
    backup = _load_qr_backup_file()
    if not backup:
        _clear_qr_backup_file()
        return
    print(f"[QR-MIS][RECOVER] ⚠ önceki oturum MOD-2'de kapanmış (DISARMED) → {len(backup)} param "
          f"orijinale geri yükleniyor (doğrulamalı, azami {QR_RESTORE_VERIFY_MAX_ATTEMPTS} deneme)")
    try:
        ok = _restore_qr_params_verified(vehicle, backup, tag="RECOVER")
    except Exception as e:
        print(f"[QR-MIS][RECOVER] restore hatası, dosya KORUNDU: {e}", file=sys.stderr)
        return
    if not ok:
        return
    _clear_qr_backup_file()

def _plan_to_partial_items(plan, slot_start):
    if not isinstance(plan, dict):
        raise ValueError("plan dict degil")
    items = []
    for offset, key in enumerate(QR_PLAN_ORDER):
        leg = plan.get(key)
        if not isinstance(leg, dict):
            raise ValueError(f"eksik/gecersiz bacak: {key}")
        cmd = QR_CMD_ID.get(leg.get("command"))
        if cmd is None:
            raise ValueError(f"{key}: bilinmeyen command={leg.get('command')!r}")
        lat = float(leg["lat"]); lon = float(leg["lon"]); alt = float(leg["alt"])
        if abs(lat) < 1e-6 and abs(lon) < 1e-6:
            raise ValueError(f"{key}: koordinat 0,0 (gecersiz plan)")
        if cmd == 17 and float(leg.get("radius", 0.0)) <= 0.0:
            raise ValueError(f"{key}: loiter radius yok/0")
        accept = float(leg.get("accept_radius", 0.0)) if cmd == 16 else 0.0
        p3 = float(leg.get("direction", 1)) * float(leg.get("radius", 0.0)) if cmd == 17 else 0.0
        p1 = float(leg.get("p1", 0.0)) if cmd == 30 else 0.0
        x, y = (0, 0) if cmd == 30 else (int(round(lat * 1e7)), int(round(lon * 1e7)))
        items.append({"seq": slot_start + offset, "frame": 6, "cmd": cmd,
                      "p1": p1, "p2": accept, "p3": p3, "p4": 0.0,
                      "x": x, "y": y, "z": alt})
    return items

def _set_current_repeat(vehicle, seq, n=3):
    for _ in range(n):
        vehicle.mav.mission_set_current_send(vehicle.target_system, vehicle.target_component, int(seq))
        time.sleep(0.05)

def qr_loiter_gate(plan, negative=False):
    with data_lock:
        gps = global_position_int_msg
    if not gps:
        return False
    geom = qr_written_plan if isinstance(qr_written_plan, dict) and qr_written_plan else plan
    try:
        w1 = geom["wp1"]; w2 = geom["wp2"]; w3 = geom["wp3"]
        tgt_lat = float(w1["exit_lat"]); tgt_lon = float(w1["exit_lon"])
        loiter_alt = float(w1["alt"])
        bearing = bearing_to_target(float(w2["lat"]), float(w2["lon"]),
                                    float(w3["lat"]), float(w3["lon"]))
        if negative:
            tgt_lat = 2.0 * float(w1["lat"]) - tgt_lat
            tgt_lon = 2.0 * float(w1["lon"]) - tgt_lon
            bearing += 180.0
    except:
        return False
    kapi = plan.get("kapi") if isinstance(plan.get("kapi"), dict) else {}
    hdg_tol  = float(kapi.get("heading_tol", QR_KAPI_DEFAULTS["heading_tol"]))
    dist_max = float(kapi.get("mesafe",      QR_KAPI_DEFAULTS["mesafe"]))
    alt_tol  = float(kapi.get("irtifa_tol",  QR_KAPI_DEFAULTS["irtifa_tol"]))
    if abs(gps.relative_alt / 1000.0 - loiter_alt) > alt_tol:
        return False
    if haversine_metre(gps.lat / 1e7, gps.lon / 1e7, tgt_lat, tgt_lon) > dist_max:
        return False
    return abs(((bearing - gps.hdg / 100.0 + 180.0) % 360.0) - 180.0) <= hdg_tol

def _write_partial(vehicle, items, start, end, per_item_sec=3.0):
    by_seq = {it["seq"]: it for it in items}
    if sorted(by_seq) != list(range(start, end + 1)):
        raise ValueError(f"partial seq {sorted(by_seq)} != {start}..{end}")
    vehicle.mav.mission_write_partial_list_send(
        vehicle.target_system, vehicle.target_component, start, end, QR_MISSION_MT)
    last = time.monotonic()
    while time.monotonic() - last < per_item_sec:
        m = vehicle.recv_match(type=["MISSION_REQUEST", "MISSION_REQUEST_INT", "MISSION_ACK"],
                               blocking=True, timeout=1.0)
        if m is None:
            continue
        last = time.monotonic()
        if m.get_type() == "MISSION_ACK":
            return m.type == mavutil.mavlink.MAV_MISSION_ACCEPTED
        it = by_seq.get(m.seq)
        if it is None:
            continue
        vehicle.mav.mission_item_int_send(
            vehicle.target_system, vehicle.target_component,
            it["seq"], it["frame"], it["cmd"], 0, 1,
            it["p1"], it["p2"], it["p3"], it["p4"],
            int(it["x"]), int(it["y"]), float(it["z"]), QR_MISSION_MT)
    return False

def _read_params(vehicle, names, per_param_sec=1.0):
    out = {}
    for nm in names:
        vehicle.mav.param_request_read_send(
            vehicle.target_system, vehicle.target_component, str(nm).encode('ascii'), -1)
        t0 = time.monotonic()
        while time.monotonic() - t0 < per_param_sec:
            m = vehicle.recv_match(type=["PARAM_VALUE"], blocking=True, timeout=0.3)
            if m is not None and m.param_id == nm:
                out[str(nm)] = float(m.param_value)
                break
    return out

def _apply_qr_params(vehicle, params, prev=None):
    if not isinstance(params, dict) or not params:
        return True
    prev = prev if isinstance(prev, dict) else {}
    try:
        n = 0
        for ap, val in params.items():
            if ap in prev and abs(float(val) - float(prev[ap])) < 1e-9:
                continue
            vehicle.mav.param_set_send(
                vehicle.target_system, vehicle.target_component,
                str(ap).encode('ascii'), float(val), mavutil.mavlink.MAV_PARAM_TYPE_REAL32)
            print(f"[QR-MIS][PARAM] {ap} = {val}")
            n += 1
        if n == 0:
            print("[QR-MIS][PARAM] değişen param yok (PARAM_SET atlandı)")
        return True
    except Exception as e:
        print(f"[QR-MIS][PARAM] hata: {e}", file=sys.stderr)
        return False

def _run_isolated(fn, *args):
    global telemetry_paused
    if not mission_protocol_lock.acquire(blocking=False):
        print("[QR-MIS] onceki mission islemi suruyor -> atlandi", file=sys.stderr)
        return None
    telemetry_paused = True
    try:
        if not telemetry_idle.wait(timeout=2.0):
            print("[QR-MIS] THREAD 1 idle teyit edilemedi -> islem atlandi", file=sys.stderr)
            return None
        return fn(*args)
    except Exception as e:
        print(f"[QR-MIS] hata: {e}", file=sys.stderr)
        return None
    finally:
        telemetry_paused = False
        telemetry_idle.clear()
        mission_protocol_lock.release()


class QRMissionController:
    def __init__(self):
        self.last_params = None
        self.plane_backup = _load_qr_backup_file()
        self.last_fc_op_ts = 0.0
        self.prev_seq = -1
        self.staged_params = None
        self.dive_started = False
        self.dive_armed = False
        self.restore_due_ts = None
        self.applied = self.plane_backup is not None

    def on_exit(self, vehicle):
        if self.applied and self.plane_backup:
            try:
                ok = _restore_qr_params_verified(vehicle, self.plane_backup, tag="RESTORE")
                if ok:
                    _clear_qr_backup_file()
            except Exception as e:
                print(f"[QR-MIS][RESTORE] hata, dosya KORUNDU: {e}", file=sys.stderr)
        self.last_params = None
        self.plane_backup = None
        self.staged_params = None
        self.applied = False
        self.prev_seq = -1
        self.dive_started = False
        self.dive_armed = False
        self.restore_due_ts = None

    def step(self, vehicle):
        now = time.time()
        seq = mission_current_msg.seq if mission_current_msg is not None else -1
        base = qr_base()
        if base is None:
            return
        with udp_lock:
            plan = udp_sanal_servolar.get("QR_MISSION_PLAN", 0)
        plan_ok = isinstance(plan, dict) and bool(plan)
        params = (plan.get("params") or {}) if plan_ok else {}

        if seq == base + 1:
            if plan_ok and not self.dive_armed and qr_loiter_gate(plan, negative=True):
                self.dive_armed = True
                print("[QR-MIS] negatif kapı geçildi → çıkış kapısı ARM edildi")
            if plan_ok and not self.dive_started and self.dive_armed and qr_loiter_gate(plan):
                _set_current_repeat(vehicle, base + 2)
                self.dive_started = True
                self.dive_armed = False
                print(f"[QR-MIS] loiter çıkış kapısı → MISSION_SET_CURRENT({base + 2}) (dalış)")
        elif not (base + 1 <= seq <= base + 4):
            self.dive_started = False
            self.dive_armed = False

        if plan_ok and seq == base and (now - self.last_fc_op_ts) >= QR_FC_OP_INTERVAL \
                and params != self.last_params:
            if self.plane_backup is None and params:
                self.plane_backup = _load_qr_backup_file()
            if self.plane_backup is None and params:
                bk = _run_isolated(_read_params, vehicle, list(params.keys()))
                if not bk:
                    print("[QR-MIS][BACKUP] FC paramları okunamadı → hazırlık ertelendi", file=sys.stderr)
                    return
                self.plane_backup = bk
            self.staged_params = {k: v for k, v in params.items() if k in (self.plane_backup or {})}
            self.last_params = params
            self.last_fc_op_ts = now
            print(f"[QR-MIS] plan['params'] hazırlandı ({len(self.staged_params)} param) → WP{base + 1}'de yazılacak")

        if self.prev_seq != base + 1 and seq == base + 1:
            self.restore_due_ts = None
            if self.staged_params and self.plane_backup and not self.applied:
                _save_qr_backup_file(self.plane_backup)
                if _apply_qr_params(vehicle, self.staged_params):
                    self.applied = True
                    print(f"[QR-MIS] WP{base + 1} geçişi → plane params YAZILDI")

        if self.prev_seq != base + 4 and seq == base + 4:
            if self.applied and self.plane_backup:
                self.restore_due_ts = now + QR_RESTORE_DELAY_SEC

        if self.restore_due_ts is not None and now >= self.restore_due_ts:
            self.restore_due_ts = None
            if self.applied and self.plane_backup:
                try:
                    ok = _restore_qr_params_verified(vehicle, self.plane_backup, tag="RESTORE")
                    if ok:
                        _clear_qr_backup_file()
                        self.applied = False
                        print(f"[QR-MIS] WP{base + 4} geçişi → plane params SIFIRLANDI")
                    else:
                        self.applied = False
                except Exception as e:
                    print(f"[QR-MIS][RESTORE] WP{base + 4} hata, journal KORUNDU: {e}", file=sys.stderr)

        self.prev_seq = seq


# --- MISSION LOOP (orijinal) ---
def main_mission_loop(vehicle):
    print("[MISSION] main_mission_loop initialized.")
    last_printed_dist = -1
    qr = QRMissionController()
    while not _user_exit:
        with data_lock:
            current_mode = g_data.active_mode
        if current_mode == 2:
            try:
                qr.step(vehicle)
            except Exception as e:
                print(f"[QR-MIS] step hatası: {e}", file=sys.stderr)
            time.sleep(0.1)
            continue
        else:
            qr.on_exit(vehicle)
        if current_mode != 1:
            time.sleep(0.05)
            continue
        hb_msg = heartbeat_msg
        if not hb_msg:
            print("[MISSION] Waiting for Heartbeat...")
            time.sleep(1)
            continue
        if not nav_controller_msg:
            time.sleep(0.01)
            continue
        with udp_lock:
            target_dist = float(udp_sanal_servolar.get("HEDEF_MESAFE", 0.0) or 0.0)
            _lock_distance = float(udp_sanal_servolar.get("YOLO_LOCK_DISTANCE", YOLO_LOCK_DISTANCE))
            _intikal_project_distance_m = float(udp_sanal_servolar.get("INTIKAL_PROJECT_DISTANCE_M", INTIKAL_PROJECT_DISTANCE_M))
        if target_dist <= 0.0:
            target_dist = float(nav_controller_msg.wp_dist)
        if int(target_dist) != int(last_printed_dist):
            print(f"[MISSION] Distance to target: {target_dist:.1f} m")
            last_printed_dist = target_dist
        if target_dist < _lock_distance and \
                udp_sanal_servolar["HEDEF_MERKEZ_X_SERVO"] != 0:
            print("[MISSION] ── LOCK PHASE STARTED ──")
            last_time = time.time()
            last_command_time = 0.0
            last_periodic_print_time = 0.0
            _last_target_speed = None
            _last_speed_cmd_time = 0.0
            _alt_z = None
            _last_alt_z_time = 0.0
            last_los_bearing = None
            last_los_time = 0.0
            last_lost_print_time = 0.0
            try:
                if heartbeat_msg is not None and heartbeat_msg.custom_mode != vehicle.mode_mapping().get("GUIDED"):
                    vehicle.mav.set_mode_send(
                        vehicle.target_system,
                        mavutil.mavlink.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED,
                        vehicle.mode_mapping()["GUIDED"])
                    print("[MISSION] GUIDED moda geçiliyor")
            except Exception as _mode_e:
                print(f"[MISSION] GUIDED mod hatası: {_mode_e}", file=sys.stderr)
            while True:
                with data_lock:
                    current_mode = g_data.active_mode
                if current_mode != 1:
                    print("[MISSION] Mode changed — lock cancelled.")
                    break
                track = None
                try:
                    track = yolo_results_queue.get(timeout=0.1)
                except queue.Empty:
                    _now = time.time()
                    if _now - last_lost_print_time >= 1.0:
                        print("[MISSION] Track yok / kuyruk boş — INTIKAL hız profili...")
                        last_lost_print_time = _now
                current_time = time.time()
                dt = current_time - last_time
                if dt <= 0:
                    dt = 0.001
                last_time = current_time
                if track and (current_time - track.get("ts", 0.0)) > TRACK_STALE_S:
                    track = None
                has_detection = track is not None
                is_coasted = bool(track["coasted"]) if has_detection else False
                if not has_detection:
                    print("[MISSION] Düşman kamerada değil — kilit fazından çıkılıyor, intikal devraldı.")
                    break
                if has_detection:
                    target_x = track["cx"]
                    target_y = track["cy"]
                    target_ratio = max(track["w"] / COMMON_WIDTH,
                                       track["h"] / COMMON_HEIGHT)
                else:
                    target_ratio = 0.0
                with udp_lock:
                    spd_max   = float(udp_sanal_servolar.get("MAX_FLIGHT_SPEED", MAX_FLIGHT_SPEED))
                    spd_min   = float(udp_sanal_servolar.get("MIN_FLIGHT_SPEED", MIN_FLIGHT_SPEED))
                    enemy_spd = float(udp_sanal_servolar.get("HEDEF_HIZ", 0.0) or 0.0)
                    distance  = float(udp_sanal_servolar.get("HEDEF_MESAFE", 0.0) or 0.0)
                    bbox_far  = float(udp_sanal_servolar.get("YOLO_BBOX_FAR", YOLO_BBOX_FAR))
                    bbox_near_speed = float(udp_sanal_servolar.get("YOLO_BBOX_NEAR_SPEED", YOLO_BBOX_NEAR_SPEED))
                    slew_rate = float(udp_sanal_servolar.get("SPEED_SLEW", SPEED_SLEW))
                    _chase_margin_speed_up = float(udp_sanal_servolar.get("YOLO_LOCK_CHASE_MARGIN_SPEED_UP", YOLO_LOCK_CHASE_MARGIN_SPEED_UP))
                    _chase_margin_speed_down = float(udp_sanal_servolar.get("YOLO_LOCK_CHASE_MARGIN_SPEED_DOWN", YOLO_LOCK_CHASE_MARGIN_SPEED_DOWN))
                    _bank_max = float(udp_sanal_servolar.get("TURN_SPEED_BANK_MAX", TURN_SPEED_BANK_MAX))
                    _turn_red = float(udp_sanal_servolar.get("TURN_SPEED_REDUCE", TURN_SPEED_REDUCE))
                    manual       = int(udp_sanal_servolar.get("INTIKAL_SPEED_MODE", 0)) == 1
                    speed_locked = udp_sanal_servolar.get("SPEED_LOCK", 0) == 1
                    _spd_type_temp = int(udp_sanal_servolar.get("GUIDED_SPEED_TYPE", 1))
                with data_lock:
                    vfr_hud = vfr_hud_msg
                if vfr_hud:
                    aircraft_curr_speed = vfr_hud.groundspeed if _spd_type_temp == 1 else vfr_hud.airspeed
                else:
                    aircraft_curr_speed = 0.0
                if manual or speed_locked:
                    target_speed = None
                else:
                    if has_detection:
                        bbox_speed = lock_target_speed(
                            target_ratio * 100.0, spd_max, spd_min, bbox_far, bbox_near_speed)
                        if enemy_spd > 0:
                            if enemy_spd > aircraft_curr_speed:
                                target_speed = max(bbox_speed, enemy_spd + _chase_margin_speed_up)
                            else:
                                target_speed = min(bbox_speed, enemy_spd - _chase_margin_speed_down)
                        else:
                            target_speed = bbox_speed
                        target_speed = max(spd_min, min(spd_max, target_speed))
                    with data_lock:
                        _att_now = attitude_msg
                    if _att_now is not None:
                        _bank_deg = abs(math.degrees(_att_now.roll))
                        _turn_factor = 1.0 - _turn_red * min(1.0, _bank_deg / max(1.0, _bank_max))
                        target_speed = max(spd_min, min(spd_max, target_speed * _turn_factor))
                    if _last_target_speed is not None:
                        max_delta = slew_rate * dt
                        target_speed = max(_last_target_speed - max_delta,
                                           min(_last_target_speed + max_delta, target_speed))
                    _last_target_speed = target_speed
                with data_lock:
                    gps_msg = global_position_int_msg
                    att_msg = attitude_msg
                if not gps_msg:
                    continue
                current_heading = gps_msg.hdg / 100.0
                current_lat = gps_msg.lat / 1e7
                current_lon = gps_msg.lon / 1e7
                current_alt = gps_msg.relative_alt / 1000
                los_elev = 0.0
                have_elev = False
                if has_detection:
                    if att_msg:
                        los_bearing, los_elev = pixel_to_ned_los(
                            target_x, target_y,
                            att_msg.roll, att_msg.pitch, att_msg.yaw)
                        have_elev = True
                    else:
                        error_x = (target_x - COMMON_WIDTH / 2) / (COMMON_WIDTH / 2)
                        with udp_lock:
                            _fov_h = float(udp_sanal_servolar.get("FOV_HORIZONTAL", 22.2))
                        los_bearing = (current_heading + error_x * (_fov_h / 2)) % 360
                    last_los_bearing = los_bearing
                    last_los_time = current_time
                    los_state = "COAST" if is_coasted else "DET"
                elif last_los_bearing is not None and \
                        (current_time - last_los_time) < LOST_BEARING_HOLD_S:
                    los_bearing = last_los_bearing
                    los_state = "HOLD"
                else:
                    los_bearing = current_heading
                    los_state = "NONE"
                with udp_lock:
                    _pd_dynamic = float(udp_sanal_servolar.get("YOLO_PROJECT_DIST_DYNAMIC", YOLO_PROJECT_DIST_DYNAMIC))
                    _pd_min     = float(udp_sanal_servolar.get("YOLO_PROJECT_DIST_MIN",     YOLO_PROJECT_DIST_MIN))
                    _pd_max     = float(udp_sanal_servolar.get("YOLO_PROJECT_DIST_MAX",     YOLO_PROJECT_DIST_MAX))
                    _pd_gain    = float(udp_sanal_servolar.get("YOLO_PROJECT_DIST_GAIN",    YOLO_PROJECT_DIST_GAIN))
                    _pd_fixed   = float(udp_sanal_servolar.get("YOLO_PROJECT_DISTANCE",     YOLO_PROJECT_DISTANCE))
                    _min_alt = float(udp_sanal_servolar.get("MIN_FLIGHT_ALT", MIN_FLIGHT_ALT))
                    _max_alt = float(udp_sanal_servolar.get("MAX_FLIGHT_ALT", MAX_FLIGHT_ALT))
                    _lock_cmd_interval = float(udp_sanal_servolar.get("YOLO_LOCK_COMMAND_INTERVAL", YOLO_LOCK_COMMAND_INTERVAL))
                if _pd_dynamic == 1.0 and distance > 0.0:
                    proj_dist = max(_pd_min, min(_pd_max, _pd_gain * distance))
                else:
                    proj_dist = _pd_fixed
                with udp_lock:
                    _yaw_p_far  = float(udp_sanal_servolar.get("YOLO_YAW_RATE_P_FAR", YOLO_YAW_RATE_P_FAR))
                    _yaw_p_near = float(udp_sanal_servolar.get("YOLO_YAW_RATE_P_NEAR", YOLO_YAW_RATE_P_NEAR))
                    _yaw_max = float(udp_sanal_servolar.get("YAW_RATE_MAX", 50.0))
                    _yaw_min = float(udp_sanal_servolar.get("YAW_RATE_MIN", 8.0))
                    _yaw_db  = float(udp_sanal_servolar.get("YAW_DEADBAND", 2.0))
                    _spd_cmd_interval = float(udp_sanal_servolar.get("SPEED_CMD_INTERVAL", 1.0))
                    _spd_type = int(udp_sanal_servolar.get("GUIDED_SPEED_TYPE", 1))
                    bbox_near_yaw = float(udp_sanal_servolar.get("YOLO_BBOX_NEAR_YAW", YOLO_BBOX_NEAR_YAW))
                _yaw_p = lock_target_speed(target_ratio * 100.0,
                                            _yaw_p_far, _yaw_p_near,
                                            bbox_far, bbox_near_yaw) if has_detection else _yaw_p_far
                brg_err = (los_bearing - current_heading + 540.0) % 360.0 - 180.0
                if abs(brg_err) <= _yaw_db:
                    steer_offset = 0.0
                else:
                    steer_offset = brg_err * _yaw_p
                    steer_offset = max(-_yaw_max, min(_yaw_max, steer_offset))
                    if abs(steer_offset) < _yaw_min:
                        steer_offset = _yaw_min if brg_err > 0 else -_yaw_min
                steer_bearing = (current_heading + steer_offset) % 360.0
                desired_lat, desired_lon = project_gps(
                    current_lat, current_lon, steer_bearing, proj_dist
                )
                with udp_lock:
                    _z_off  = float(udp_sanal_servolar.get("REPOSITION_ALT_OFFSET", REPOSITION_ALT_OFFSET_DEFAULT))
                    _z_intv = float(udp_sanal_servolar.get("REPOSITION_ALT_INTERVAL", REPOSITION_ALT_INTERVAL_DEFAULT))
                    _z_pct  = float(udp_sanal_servolar.get("REPOSITION_ALT_OFFSET_PERCENT", REPOSITION_ALT_OFFSET_PERCENT))
                    _bbox_near_z = float(udp_sanal_servolar.get(
                        "YOLO_BBOX_NEAR_REPOSITION_ALT_OFFSET",
                        YOLO_BBOX_NEAR_REPOSITION_ALT_OFFSET))
                _z_off_eff = 0.0
                if has_detection and (target_ratio * 100.0) > _bbox_near_z:
                    _strip_px = (_z_pct / 100.0) * COMMON_HEIGHT
                    if target_y <= _strip_px:
                        _z_off_eff = _z_off
                    elif target_y >= COMMON_HEIGHT - _strip_px:
                        _z_off_eff = -_z_off
                if _alt_z is None or (current_time - _last_alt_z_time) >= _z_intv:
                    _alt_z = max(_min_alt, min(_max_alt, current_alt + _z_off_eff))
                    _last_alt_z_time = current_time
                desired_alt = _alt_z
                if current_time - last_periodic_print_time >= 1.0:
                    _s = f"{target_speed:.1f}" if target_speed is not None else "MANUAL"
                    _prof = "YOLO" if has_detection else "INTIKAL"
                    _elev_s = f"{los_elev:+.1f}°" if have_elev else "—"
                    print(f"[LOCK:{_prof}] d={distance:.0f}m | SPD: {_s} [{spd_min:.0f}-{spd_max:.0f}] "
                          f"near={bbox_near_speed:.1f}% | bbox: {target_ratio*100.0:.1f}% | "
                          f"LOS: {los_bearing:.1f}° ({los_state}) | HDG: {current_heading:.1f}° | "
                          f"look={proj_dist:.0f}m | Elev: {_elev_s} | Alt: {current_alt:.1f}→{desired_alt:.1f} "
                          f"(zoff={_z_off_eff:+.1f}) | "
                          f"yaw_p={_yaw_p:.1f} [{_yaw_p_near:.1f}-{_yaw_p_far:.1f}] near={bbox_near_yaw:.1f}%")
                    last_periodic_print_time = current_time
                if current_time - last_command_time >= _lock_cmd_interval:
                    if abs(brg_err) > LOCK_MAX_BEARING_DEV:
                        print(f"[LOCK-ON CMD] ATLANDI — bearing sapması {brg_err:+.1f}° "
                              f"> {LOCK_MAX_BEARING_DEV:.0f}°")
                    else:
                        loiter_dir = get_turn_direction(current_lat, current_lon, current_heading, desired_lat, desired_lon)
                        _send_reposition(vehicle, desired_lat, desired_lon, desired_alt, loiter_dir=loiter_dir)
                    last_command_time = current_time
                if target_speed is not None and has_detection and current_time - _last_speed_cmd_time >= _spd_cmd_interval:
                    print(f"[LOCK-ON CMD] Hız Set (DO_CHANGE_SPEED): {target_speed:.1f} m/s (type={_spd_type})")
                    vehicle.mav.command_long_send(
                        vehicle.target_system, vehicle.target_component,
                        mavutil.mavlink.MAV_CMD_DO_CHANGE_SPEED,
                        0, _spd_type, target_speed, -1, 0, 0, 0, 0)
                    _last_speed_cmd_time = current_time
        else:
            time.sleep(0.01)


# --- MAIN (güncellendi) ---
def _sigint_handler(signum, frame):
    global _user_exit, _glib_loop
    _user_exit = True
    print("\n[SYSTEM] Ctrl+C alındı, kapatılıyor...")
    if _glib_loop is not None and _glib_loop.is_running():
        _glib_loop.quit()

def main():
    global log_mgr, g_data, _user_exit, _glib_loop
    # Log yöneticisini başlat
    log_mgr = LogManager()
    print(f"[SYSTEM] Log dosyası: {log_mgr.log_file_path}")

    cleanup_old_processes()

    vehicle = connect_vehicle()
    g_data.vehicle = vehicle
    g_tecs_controller.vehicle = vehicle

    _recover_qr_backup_file(vehicle)

    threading.Thread(target=receive_telemetry_from_uav, args=(vehicle,), daemon=True, name="TelemetryThread").start()
    threading.Thread(target=main_mission_loop, args=(vehicle,), daemon=True, name="MissionLoopThread").start()
    threading.Thread(target=listen_udp_port, daemon=True, name="UDPRXThread").start()
    threading.Thread(target=udp_send_data, args=(20,), daemon=True, name="UDPTXThread").start()

    signal.signal(signal.SIGINT, _sigint_handler)

    sys.modules['jetson_nx_v1'] = sys.modules[__name__]
    sys.modules['jetson_super_v1'] = sys.modules[__name__]

    if IS_JETSON_NX:
        _pipeline_dir = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "pipeline", "jetson_nx", "solo",
        )
    else:
        _pipeline_dir = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "pipeline", "jetson_super",
        )
    if _pipeline_dir not in sys.path:
        sys.path.insert(0, _pipeline_dir)
    print(f"[SYSTEM] Pipeline dizini: {_pipeline_dir}")

    if IS_JETSON_NX:
        if CAMERA_INPUT:
            if ENABLE_MULTISTREAM:
                from pipeline_ucus_multistream_YOLO_qr import build_and_run_pipeline
            else:
                from pipeline_ucus_YOLO_qr import build_and_run_pipeline
        else:
            if ENABLE_MULTISTREAM:
                from pipeline_sim_multistream_YOLO_qr import build_and_run_pipeline
            else:
                from pipeline_sim_YOLO_qr import build_and_run_pipeline
    else:
        if CAMERA_INPUT:
            if ENABLE_MULTISTREAM:
                from pipeline_super_ucus_multistream import build_and_run_pipeline
            else:
                from pipeline_super_ucus import build_and_run_pipeline
        else:
            if ENABLE_MULTISTREAM:
                from pipeline_super_sim_multistream import build_and_run_pipeline
            else:
                from pipeline_super_sim import build_and_run_pipeline

    attempt = 0
    while not _user_exit and attempt < MAX_RESTARTS:
        attempt += 1
        print(f"[PIPELINE] Attempt #{attempt}/{MAX_RESTARTS}...")
        try:
            build_and_run_pipeline()
        except BaseException as e:   # SystemExit ve KeyboardInterrupt dahil
            print(f"[PIPELINE] Kritik hata yakalandı: {e}", file=sys.stderr)
            import traceback
            traceback.print_exc(file=sys.stderr)
            if isinstance(e, (SystemExit, KeyboardInterrupt)):
                _user_exit = True
                break
        finally:
            gc.collect()
            try:
                Gst.deinit()
            except:
                pass
        if _user_exit:
            break
        print(f"[PIPELINE] Yeniden başlatma {PIPELINE_RETRY_DELAY}s sonra...")
        time.sleep(PIPELINE_RETRY_DELAY)

    if attempt >= MAX_RESTARTS and not _user_exit:
        print(f"[PIPELINE] Maksimum restart denemesine ({MAX_RESTARTS}) ulaşıldı, çıkılıyor.", file=sys.stderr)

    log_mgr.close()
    print("[SYSTEM] Temiz çıkış.")
    os._exit(0)

if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as e:
        print(f"FATAL: {e}", file=sys.stderr)
        if log_mgr:
            log_mgr.close()
        os._exit(1)
