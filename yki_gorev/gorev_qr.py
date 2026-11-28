"""
gorev_qr.py — QR / kamikaze görevi (MOD 2).   SAHİBİ: QR'cı

  • QRParams          : dalış geometrisi + ArduPlane paramları (panelden ayarlanır)
  • QRDetectionState  : Jetson'dan gelen QR okuma + kamikaze paketi
  • plan_qr_waypoints : 4 bacaklı dalış rotası — SAF, uçak gerekmez
  • run_qr_mission    : MOD 2 döngüsü — uçak/SITL ister

Dalış rotası (qr_base tabanından türer):
    taban+1 loiter   taban+2 dalış başı   taban+3 dalış sonu   taban+4 düz çıkış

qr_params, parametreler basıldıktan SONRA kur() ile oluşturulur.

anafarta.py'dan gelen parametreler: MIN/MAX_FLIGHT_SPEED, MIN/MAX_FLIGHT_ALT
"""

import math
import threading
import time
from dataclasses import dataclass
from typing import Optional
import json

import gorev_haberlesme
import pixhawk
import sunucu_haberlesme

# Saf fonksiyonlar — yeniden atanmadıkları için doğrudan import güvenli.
from yardimci_araclar import (
    clamp, project_gps, get_distance_meters, haversine_metre,
    _point_in_polygon, _min_dist_to_polygon_m, _inside_with_fence_space,
    get_offset_location_xy, get_offset_location_forward,
)


# ── ÇALIŞMA ANI DURUMU (parametre DEĞİL) ──────────────────────────────────────
#  QR_PLANE_DEFAULTS: AP'den seed beklenen plane paramları {qr_adı: AP_ADI}.
#  Yalnız TCP thread'i dokunur (istek + GET_ALL drain aynı thread) → kilit gerekmez.
_plane_seed_pending = {}      # kaynak satır 253


# ── QR PARAMETRELERİ   (kaynak satır 566–778) ─────────────────────────────────
class QRParams:
    def __init__(self):
        self._lock = threading.RLock()
        # debounce / değişiklik takibi (Aşama 1): set() doldurur, mod-2 watcher tüketir
        self._last_change_ts = 0.0   # son set() (time.monotonic); 0.0 = hiç değişmedi
        self._dirty_kinds = set()    # son uygulamadan beri değişen kategoriler: "waypoint"/"plane"
        self._plane_user_set = False # kullanıcı bu oturumda plane paramı ayarladı mı (mod-2 tekrar açılınca AYAR KORUNUR)
        #Genel görev waypoint parametreleri
        self._wp_tolerance      = 5.0     # "ulaştım" yarıçapı (m)
        self._qr_pay_dikey = 10  # QR payı (m): dalış ekseni BOYUNCA kaydırma (görüntüde dikey eksen, kamera payı)
        self._qr_pay_yatay = 0   # QR payı (m): dalış eksenine DİK kaydırma (+sağ/-sol, görüntüde yatay eksen); tüm hat yana kayar
        self._fence_space = 15.0 # GENEL saha sınırı boşluk payı (m): QR wp'leri (giriş + loiter) saha kenarından bu kadar içeride olmalı

        #Hizalanma waypoint parametreleri
        self._hizalanma_mesafesi = 10.0  # loiter çıkış kapısı ↔ dalış başı (wp2) arası mesafe (m)
        self._hizalanma_loiter_yaricap = 60.0  # wp1 hizalanma loiter yarıçapı (m) — çember dalış eksenine kapıda teğet

        #Loiter çıkış kapısı parametreleri (Jetson anlık tüketir, plan["kapi"] ile gider)
        self._kapi_heading_tolerans = 15.0  # yer rotası ↔ dalış ekseni hizalama toleransı (°)
        self._kapi_mesafe = 40.0            # kapı (teğet) noktasına yaklaşma eşiği (m)
        self._kapi_irtifa_tolerans = 15.0   # loiter irtifasına oturma toleransı (m)

        #Dalış başlangıcı waypoint parametreleri
        self._dalis_baslangic_stabil_mesafe = 0.0

        #Dalış bitiş waypoint parametreleri
        self._dalis_bitis_irtifa_farki = 0.0

        #Düz uçuş waypoint parametreleri
        self._duz_ucus_mesafe = 50.0  # Düz uçuş için waypoint'inin hedefe olan mesafesi (m)
        self._duz_ucus_irtifa_farki = 0.0  # Düz uçuş için waypoint'inin hedef irtifasından farkı (m)

        # ── PLANE (uçuş kontrol) parametreleri ──────────────────────────────────
        #  SABİT DEĞER YOK: aşağıdaki değerler yalnızca PLACEHOLDER (tip=float, pre-seed UI).
        #  QR moduna girişte AP'den GET edilip SEED edilir (seed_plane_params_from_ap) →
        #  slider canlı AP değerini gösterir; kullanıcı dok. limitlerinde +/- oynar.
        self._navl1_period      = 17.0
        self._navl1_damping     = 0.75
        self._tecs_spdweight    = 0.0
        self._glide_slope_min   = 1.0
        self._ptch_lim_min_deg  = -55.0
        self._ptch_lim_max_deg  = 30.0
        self._tecs_sink_max     = 50.0
        self._tecs_sink_min     = 2.0
        self._tecs_clmb_max     = 5.0
        self._tecs_pitch_min    = -55.0
        self._tecs_pitch_max    = 15.0
        self._tecs_options      = 2.0
        self._airspeed_min      = 10.0
        self._airspeed_max      = 30.0

        # kind="waypoint" -> değişince waypoint reload; kind="plane" -> AP PARAM_SET + wp1'e yönel
        # her entry: kind (ana sınıf: waypoint|plane) + group (alt sınıf, GUI alt-bölüm).
        self._metadata = {
            # ══ WAYPOINT ══ genel (belirli bir wp'ye bağlı değil)
            "wp_tolerance":       {"min": 1,  "max": 100, "step": 1, "kind": "waypoint", "group": "genel"},
            "qr_pay_dikey":       {"min": -200, "max": 200, "step": 1, "kind": "waypoint", "group": "genel"},
            "qr_pay_yatay":       {"min": -100, "max": 100, "step": 1, "kind": "waypoint", "group": "genel"},
            "fence_space":        {"min": 0, "max": 100, "step": 5, "kind": "waypoint", "group": "genel"},
            # hizalanma wp (loiter)
            "hizalanma_mesafesi": {"min": 0,  "max": 300, "step": 5, "kind": "waypoint", "group": "hizalanma"},
            "hizalanma_loiter_yaricap": {"min": 30, "max": 200, "step": 5, "kind": "waypoint", "group": "hizalanma"},
            # loiter çıkış kapısı (Jetson anlık tüketir — FC'ye yazılmaz)
            "kapi_heading_tolerans": {"min": 5, "max": 90, "step": 1, "kind": "waypoint", "group": "kapi"},
            "kapi_mesafe": {"min": 10, "max": 200, "step": 1, "kind": "waypoint", "group": "kapi"},
            "kapi_irtifa_tolerans": {"min": 0, "max": 50, "step": 1, "kind": "waypoint", "group": "kapi"},
            # dalış başlangıcı stabilizasyon mesafesi (m) — wp2 eksende kaydırma (ramp-in/geçiş odası)
            "dalis_baslangic_stabil_mesafe": {"min": -50, "max": 100, "step": 5, "kind": "waypoint", "group": "dalis_baslangic"},
            # dalış bitiş wp
            "dalis_bitis_irtifa_farki": {"min": -50, "max": 50, "step": 1, "kind": "waypoint", "group": "dalis_bitis"},
            # düz uçuş wp
            "duz_ucus_mesafe": {"min": 10, "max": 150, "step": 10, "kind": "waypoint", "group": "duz_ucus"},
            "duz_ucus_irtifa_farki": {"min": -50, "max": 50, "step": 5, "kind": "waypoint", "group": "duz_ucus"},
            # ══ PLANE (uçuş kontrol) ══ kind="plane" + ap_param; AP'den seed, +/- dok. limitleri.
            #    min/max = ArduPilot kaynağındaki @Range (sürüme birebir); step = @Increment.
            #    group: navigasyon | servo | pitch | enerji | hiz (kullanım alanına göre)
            # navigasyon (L1 + hız-yükseklik dengesi)
            "navl1_period":     {"min": 1,    "max": 60,   "step": 1,    "kind": "plane", "ap_param": "NAVL1_PERIOD",     "group": "navigasyon"},
            "navl1_damping":    {"min": 0.6,  "max": 1.0,  "step": 0.05, "kind": "plane", "ap_param": "NAVL1_DAMPING",    "group": "navigasyon"},
            "tecs_spdweight":   {"min": 0.0,  "max": 2.0,  "step": 0.1,  "kind": "plane", "ap_param": "TECS_SPDWEIGHT",   "group": "navigasyon"},
            "glide_slope_min":  {"min": 0,    "max": 1000,  "step": 1,    "kind": "plane", "ap_param": "GLIDE_SLOPE_MIN",  "group": "navigasyon"},  # @Range 0-1000 (resmi); pratik 0-100'e daraltıldı (default 15)
            # pitch (limit)
            "ptch_lim_min_deg": {"min": -70,  "max": 0,    "step": 1,    "kind": "plane", "ap_param": "PTCH_LIM_MIN_DEG", "group": "pitch"},
            "ptch_lim_max_deg": {"min": 0,    "max": 45,   "step": 1,    "kind": "plane", "ap_param": "PTCH_LIM_MAX_DEG", "group": "pitch"},
            # enerji (TECS)
            "tecs_sink_max":    {"min": 0.0,  "max": 100.0,"step": 0.1,  "kind": "plane", "ap_param": "TECS_SINK_MAX",    "group": "enerji"},
            "tecs_sink_min":    {"min": 0.1,  "max": 10.0, "step": 0.1,  "kind": "plane", "ap_param": "TECS_SINK_MIN",    "group": "enerji"},
            "tecs_clmb_max":    {"min": 0.1,  "max": 20.0, "step": 0.1,  "kind": "plane", "ap_param": "TECS_CLMB_MAX",    "group": "enerji"},
            "tecs_pitch_min":   {"min": -70,  "max": 0,    "step": 1,    "kind": "plane", "ap_param": "TECS_PITCH_MIN",   "group": "enerji"},
            "tecs_pitch_max":   {"min": 0,    "max": 45,   "step": 1,    "kind": "plane", "ap_param": "TECS_PITCH_MAX",   "group": "enerji"},
            "tecs_options":     {"min": 0,    "max": 3,    "step": 1,    "kind": "plane", "ap_param": "TECS_OPTIONS",     "group": "enerji"},  # bitmask: 1=GliderOnly, 2=AllowDescentSpeedup, 3=ikisi. Hoca=2.
            # hız (airspeed)
            "airspeed_min":     {"min": 5,    "max": 100,  "step": 1,    "kind": "plane", "ap_param": "AIRSPEED_MIN",     "group": "hiz"},
            "airspeed_max":     {"min": 5,    "max": 100,  "step": 1,    "kind": "plane", "ap_param": "AIRSPEED_MAX",     "group": "hiz"},
        }

        # 'apply default' için plane placeholder'larını SAKLA: QR girişinde seed bunları AP
        # değeriyle EZER ama bu kopya kalır → apply_plane_defaults() ile geri yüklenebilir.
        # ('gelecek için' başlangıç değerleri; ileride gerçek tune değerleriyle güncellenir.)
        self._plane_defaults = {n: getattr(self, f"_{n}")
                                for n, m in self._metadata.items() if m.get("kind") == "plane"}

    def __getattr__(self, name):
        if name.startswith('_'):
            return object.__getattribute__(self, name)
        priv = f"_{name}"
        if hasattr(self, priv):
            with self._lock:
                return getattr(self, priv)
        raise AttributeError(name)

    def get(self, name):
        with self._lock:
            return getattr(self, f"_{name}", None)

    def set(self, name, value):
        priv = f"_{name}"
        with self._lock:
            if not hasattr(self, priv):
                return False
            old = getattr(self, priv)
            is_float = isinstance(old, float)
            v = float(value) if is_float else int(value)
            # metadata min/max'a clamp (absürt değer denenmesin)
            meta = self._metadata.get(name) or {}
            lo, hi = meta.get("min"), meta.get("max")
            if lo is not None: v = max(v, lo)
            if hi is not None: v = min(v, hi)
            v = float(v) if is_float else int(v)
            setattr(self, priv, v)
            # debounce + kategori takibi (mod-2 watcher tüketir)
            self._last_change_ts = time.monotonic()
            kind = meta.get("kind", "waypoint")
            self._dirty_kinds.add(kind)
            if kind == "plane":
                self._plane_user_set = True   # kullanıcı plane ayarladı → mod-2 tekrar açılınca KORUNUR
            return True

    def seed(self, name, value):
        """AP'den okunan değeri parametreye yaz (slider canlı AP'yi göstersin).
        set()'ten farkı: dirty İŞARETLEMEZ — bu kullanıcı değişikliği değil, başlangıç tohumu."""
        priv = f"_{name}"
        with self._lock:
            if not hasattr(self, priv):
                return False
            old = getattr(self, priv)
            is_float = isinstance(old, float)
            v = float(value) if is_float else int(value)
            meta = self._metadata.get(name) or {}
            lo, hi = meta.get("min"), meta.get("max")
            if lo is not None: v = max(v, lo)
            if hi is not None: v = min(v, hi)
            setattr(self, priv, float(v) if is_float else int(v))
            return True

    def stable_dirty_kinds(self, min_seconds):
        """min_seconds boyunca DEĞİŞMEDEN kalan kirli kategorileri döndürür (TEMİZLEMEZ).
        Boş set = ya kirli yok ya da henüz stabilleşmedi (son değişimden <min_seconds)."""
        with self._lock:
            if (self._dirty_kinds and self._last_change_ts
                    and (time.monotonic() - self._last_change_ts) >= min_seconds):
                return set(self._dirty_kinds)
            return set()

    def clear_dirty(self, kind):
        """Bir kategoriyi uygulandı say (waypoint reload ertelenebildiği için ayrı temizlenir)."""
        with self._lock:
            self._dirty_kinds.discard(kind)

    def get_all(self):
        with self._lock:
            return {n[1:]: getattr(self, n)
                    for n in dir(self)
                    if n.startswith('_') and not n.startswith('__')
                    and n not in ('_lock', '_metadata', '_last_change_ts', '_dirty_kinds', '_plane_defaults', '_plane_user_set')
                    and not callable(getattr(self, n))}

    def get_tunable(self):
        with self._lock:
            return {n: {"value": getattr(self, f"_{n}"), **self._metadata[n]}
                    for n in self._metadata}

    def apply_preset(self, name):
        presets = {}   # QR presetleri (ör. "shallow"/"steep"/"safe") ileride eklenecek
        if name in presets:
            for k, v in presets[name].items():
                self.set(k, v)
            print(f"🎯 QR PRESET: {name}")
            return True
        return False

    def apply_plane_defaults(self):
        """'APPLY DEFAULT': plane paramlarını başlangıç (placeholder) değerlerine getirir.
        set() ile yazılır → dirty('plane') işaretlenir → loiter'da debounce sonrası AP'ye yazılır
        + wp1'e yönelir (normal plane akışı). Snapshot `_plane_defaults`'tan okunur (seed'den bağımsız)."""
        with self._lock:
            defaults = dict(self._plane_defaults)
        for name, val in defaults.items():
            self.set(name, val)
        print(f"[QR] {len(defaults)} plane param VARSAYILANA (placeholder) getirildi → apply default")
        return True

# QRParams nesnesi anafarta.py'nin ayarlari_dagit() + kur() çağrı sırasına uygun
# olarak modül import edilirken değil, kur() içinde oluşturulur (mimari tutarlılık).
qr_params = None


def kur():
    """QR parametre nesnesini oluşturur. ayarlari_dagit() SONRASI çağrılmalı."""
    global qr_params
    if qr_params is None:
        qr_params = QRParams()
    return qr_params

# ── ARDUPLANE PARAMETRE MAKİNESİ   (kaynak satır 785–837) ─────────────────────
def plane_ap_map(tuning=None):
    """{qr_param_adı: AP_PARAM_ADI} — yalnız kind='plane' ve ap_param tanımlı olanlar."""
    tuning = tuning if tuning is not None else qr_params
    with tuning._lock:
        return {n: m["ap_param"] for n, m in tuning._metadata.items()
                if m.get("kind") == "plane" and m.get("ap_param")}


def backup_plane_params(vehicle, tuning=None):
    """kind='plane' paramların AP karşılıklarının MEVCUT değerlerini okur → {AP_ADI: değer}.
    Okunamayan param atlanır. (Restore/journal işi burada YOK — jetson_main.py'de.)"""
    tuning = tuning if tuning is not None else qr_params
    backup = {}
    for ap in sorted(set(plane_ap_map(tuning).values())):
        v = pixhawk.get_parameter_value(vehicle, ap)
        if v is not None:
            backup[ap] = float(v)
        else:
            print(f"[QR][PLANE] {ap} okunamadı, atlandı")
    print(f"[QR][PLANE] {len(backup)} AP param okundu: {backup}")
    return backup


def seed_plane_params_from_ap(tuning, backup):
    """AP'den okunan değerleri (backup = {AP_ADI: değer}) QRParams plane paramlarına SEED eder
    → slider uçaktaki ANLIK değeri gösterir; kullanıcı bunun üzerine dok. limitlerinde +/- oynar.
    dirty İŞARETLENMEZ (seed, kullanıcı değişikliği değil). Yalnız TCP QR_PLANE_DEFAULTS ile,
    operatör isteğiyle çağrılır — otomatik/arka planda ÇALIŞMAZ."""
    n = 0
    for name, ap in plane_ap_map(tuning).items():
        if ap in backup and tuning.seed(name, backup[ap]):
            n += 1
    print(f"[QR][PLANE] {n} plane param AP'den seed edildi (slider uçaktaki anlık değeri gösterir)")


def drain_plane_seed(vehicle):
    """QR_PLANE_DEFAULTS sonrası AP'den gelen değerleri qr_params'a seed eder.
    GET_ALL poll'unda (TCP thread) çağrılır: cache'te olanı BİR kez seed eder,
    gelmeyeni (UDP kaybı) yeniden ister. Thread/blok yok; pending boşalınca durur.
    Her param yalnız bir kez seed'lenir → operatörün slider değişikliğini ezmez."""
    global _plane_seed_pending
    if not _plane_seed_pending:
        return
    still = {}
    for qr_name, ap in _plane_seed_pending.items():
        if ap in gorev_haberlesme.param_value_cache:
            qr_params.seed(qr_name, gorev_haberlesme.param_value_cache[ap])
        else:
            still[qr_name] = ap
            if vehicle is not None:
                vehicle.mav.param_request_read_send(
                    vehicle.target_system, vehicle.target_component, ap.encode(), -1)
    _plane_seed_pending = still



# ── QR GÖREV GİRDİLERİ + OKUMA DURUMU   (kaynak satır 838–940) ────────────────
@dataclass(frozen=True)
class QRMissionInputs:
    target_lat: float
    target_lon: float
    dive_angle: float
    max_alt: float
    min_alt: float
    wind_dir: float
    wind_speed: float
    speed: float


def _read_server_time_struct() -> Optional[dict]:
    """sunucu_haberlesme.send_telemetry_to_server'ın her telemetri yanıtında yazdığı
    gorev_haberlesme.udp_sanal_servolar["SERVER_TIME_STRUCT"] (= sunucudan gelen
    "sunucusaati", yerel sunucu_saati değişkeni) değerini okur.
    YKİ kendi sistem saatine GÜVENMEZ (bkz. sunucu_haberlesme.py yorumları) — kamikaze
    zaman damgaları da bu yüzden yerel datetime.now() yerine buradan üretilir.
    Sunucudan henüz hiç saat gelmemişse None döner, çağıran karar verir."""
    with gorev_haberlesme.thread_lock:
        st = gorev_haberlesme.udp_sanal_servolar.get("SERVER_TIME_STRUCT")
    if isinstance(st, dict):
        return dict(st)   # kopya — paylaşılan sözlüğe dışarıdan referans sızdırma
    return None


def _shift_time_struct(ts: dict, delta_ms: int) -> dict:
    """{"saat","dakika","saniye","milisaniye"} yapısını delta_ms kadar kaydırır
    (negatif=geri) ve alanları normalize eder. Gün sınırında 24 saate göre sarar."""
    total_ms = ((ts.get("saat", 0) * 3600 + ts.get("dakika", 0) * 60 + ts.get("saniye", 0)) * 1000
                + ts.get("milisaniye", 0))
    total_ms = (total_ms + delta_ms) % (24 * 3600 * 1000)
    saat, rem = divmod(total_ms, 3600 * 1000)
    dakika, rem = divmod(rem, 60 * 1000)
    saniye, milisaniye = divmod(rem, 1000)
    return {"saat": saat, "dakika": dakika, "saniye": saniye, "milisaniye": milisaniye}


# kamikazeBaslangicZamani ve kamikazeBitisZamani, sunucudan okunan zamana bu kadar
# İLERİ (+3 saat) kaydırılarak gönderilir.
_KAMIKAZE_ZAMAN_EKLE_MS = 3 * 3600 * 1000   # 3 saat = 10.800.000 ms

# DEĞİŞİKLİK: mevcut sisteme (yukarıdaki +3 saatlik kaydırmaya) DOKUNULMADAN, buna
# İLAVE olarak hem kamikazeBaslangicZamani hem kamikazeBitisZamani'ne -3 saat daha
# eklenir (her iki alan da aynı _t() fonksiyonundan geçtiği için otomatik olarak
# ikisine de uygulanır).
_KAMIKAZE_ZAMAN_ILAVE_EKLE_MS = -3 * 3600 * 1000   # -3 saat = -10.800.000 ms


@dataclass
class QRDetectionState:
    qr_text: Optional[str] = None
    qr_start: Optional[dict] = None   # B+3 (dalış sonu) geçişinde okunan SUNUCU saati (SERVER_TIME_STRUCT kopyası)
    qr_end: Optional[dict] = None     # QR kodun BAŞARIYLA okunduğu andaki SUNUCU saati (waypoint geçişi değil)
    sent: bool = False

    @property
    def qr_received(self) -> bool:
        return self.qr_text is not None

    def reset(self):
        """Yeni MOD-2 girişinde (mission BAŞINDA) çağrılır → her şeyi (text/start/end/sent)
        temizler. Bu, tüm oturum için 'sent' kilidinin SIFIRLANDIĞI TEK yerdir."""
        self.qr_text = None
        self.qr_start = None
        self.qr_end = None
        self.sent = False
        with gorev_haberlesme.thread_lock:
            if "QR_DETECT_DATA" in gorev_haberlesme.udp_sanal_servolar:
                gorev_haberlesme.udp_sanal_servolar["QR_DETECT_DATA"] = 0

    def soft_reset(self):
        """DEĞİŞİKLİK: uçak MOD-2 OTURUMU İÇİNDE 'base' (standby) noktasına TEKRAR
        dönerse (tur atma, seq sıçraması vb.) çağrılır. reset()'ten FARKI: self.sent
        BİLEREK DOKUNULMAZ. Böylece paket bir kez başarıyla gönderildiyse, aynı MOD-2
        oturumu içinde base'e kaç kez dönülürse dönülsün İKİNCİ BİR PAKET ASLA
        gönderilmez — yalnızca henüz gönderim yapılmamışsa (sent=False) yeni bir dalış
        denemesi için algılama verileri temizlenir."""
        if self.sent:
            return   # zaten gönderildi → hiçbir şeyi değiştirme, kilidi KORU
        self.qr_text = None
        self.qr_start = None
        self.qr_end = None
        with gorev_haberlesme.thread_lock:
            if "QR_DETECT_DATA" in gorev_haberlesme.udp_sanal_servolar:
                gorev_haberlesme.udp_sanal_servolar["QR_DETECT_DATA"] = 0

    @staticmethod
    def _read_detect():
        """gorev_haberlesme.udp_sanal_servolar['QR_DETECT_DATA'] (Jetson UDP) → (algılandı?, metin). (eski get_qr_detect_data)"""
        with gorev_haberlesme.thread_lock:
            d = gorev_haberlesme.udp_sanal_servolar.get("QR_DETECT_DATA", 0)
            if isinstance(d, dict):
                t = d.get("qrMetni")
                if isinstance(t, str) and t.strip():
                    return True, t.strip()
                return False, None
            if isinstance(d, str) and d.strip():
                return True, d.strip()
        return False, None

    def recieve_qr(self, label: Optional[str] = None) -> bool:
        """QR örneği oku. QR metni İLK KEZ başarıyla okunduğunda qr_text set edilir; her
        başarılı okumada (ilk olsun ya da olmasın) qr_end GÜNCELLENİR ve GÖNDERİM TEKRAR
        DENENİR — TA Kİ sunucu 200 dönüp self.sent=True olana kadar.
        DÜZELTME: eskiden gönderim SADECE ilk okumada deneniyordu; ilk deneme başarısız
        olursa (ağ hatası, sunucu 204/timeout, ya da qr_start henüz base+3'e
        ulaşılmadığı için None olması) bir daha ASLA yeniden denenmiyordu — QR defalarca
        okunsa bile paket sonsuza dek gönderilmiyordu. Artık üstteki 'if self.sent' kilidi
        DIŞINDA her başarılı okumada gönderim denenir; başarısız denemeler bir sonraki
        okumada otomatik olarak tekrarlanır."""
        if self.sent:
            return False   # zaten başarıyla gönderildi — artık hiçbir okuma işlenmez
        detected, text = self._read_detect()
        if detected and text:
            is_first_read = not self.qr_received
            if is_first_read:
                print(f"[QR] QR metni algılandı: {text}" + (f" ({label})" if label else ""))
            self.qr_text = text
            self.qr_end = _read_server_time_struct()   # QR başarıyla okunduğu andaki sunucu saati
            # DEĞİŞİKLİK: terminale sunucu saati yazdırma işlemi iptal edildi.
            #print(f"[QR] qr_end = QR okuma anı | sunucu saati: {self.qr_end}")
            print("[QR] Kamikaze paketi gönderim denemesi yapılıyor...")
            self.send()   # HER başarılı okumada dene; self.sent True olana kadar tekrar tekrar denenir
        return detected

    def ready_to_send(self) -> bool:
        """Gönderim artık yalnızca base+3 (dalış sonu) geçişinde tetiklenir (bkz.
        run_qr_mission). Bu fonksiyon o tetik anında QR metninin gelip gelmediğini ve
        daha önce gönderilip gönderilmediğini kontrol eder.
        QR datası gelmemişse (qr_text None) False → BOŞ VERİ ASLA GÖNDERİLMEZ."""
        return not self.sent and bool(self.qr_text)

    def _payload(self):
        """qr_start/qr_end (sunucu_haberlesme'den okunan SERVER_TIME_STRUCT kopyası, dict)
        + qr_text → sunucu formatı. Alan adları 'kamikaze...' (API sözleşmesi, V6 ile
        birebir aynı). (eski format_kamikaze/format_qr_info)
        kamikazeBaslangicZamani = qr_start (uçağın base+3 konumuna ulaştığı andaki sunucu
        saati) + 3 saat. kamikazeBitisZamani = qr_end (QR'ın başarıyla okunduğu andaki
        sunucu saati) + 3 saat."""

        def _t(ts):
            if isinstance(ts, dict):
                base = ts
            else:
                # Geçiş anında sunucudan henüz hiç saat gelmemişti (SERVER_TIME_STRUCT boştu) →
                # gönderim anında sunucu saatini bir kez daha okumayı dene (yerel saat KULLANILMAZ).
                base = _read_server_time_struct()
                if base is None:
                    # DEĞİŞİKLİK: terminale sunucu saati uyarısı yazdırma işlemi iptal edildi.
                    base = {"saat": 0, "dakika": 0, "saniye": 0, "milisaniye": 0}
            return _shift_time_struct(_shift_time_struct(base, _KAMIKAZE_ZAMAN_EKLE_MS),
                                       _KAMIKAZE_ZAMAN_ILAVE_EKLE_MS)   # +3 saat, sonra ilave -3 saat

        return {"kamikazeBaslangicZamani": _t(self.qr_start),
                "kamikazeBitisZamani": _t(self.qr_end),
                "qrMetni": self.qr_text}

    def send(self, max_retries=3) -> bool:
        """HAZIRSA QR bilgisini /api/kamikaze_bilgisi'ye gönder; başarılıysa tek-sefer kilidi (sent=True).
        Hazır değilse (özellikle QR datası yoksa) HİÇBİR ŞEY göndermez. (eski send_kamikaze_notification)"""
        if not self.ready_to_send():
            return False
        payload = self._payload()
        print(f"[QR] Gönderilen paket → kamikazeBaslangicZamani: {payload['kamikazeBaslangicZamani']} | "
              f"kamikazeBitisZamani: {payload['kamikazeBitisZamani']}")
        for attempt in range(1, max_retries + 1):
            try:
                r = sunucu_haberlesme.spost("/api/kamikaze_bilgisi", payload)
                if r.status_code == 200:
                    print(f" QR bilgisi gönderildi (deneme {attempt}/{max_retries}) | QR: {self.qr_text}")
                    self.sent = True
                    return True
                elif r.status_code == 204:
                    print(f" QR HATALI PAKET (204) deneme {attempt} | Sunucu reddetti: {payload}")
                    return False                # retry faydasız (aynı veri aynı sonuç)
                else:
                    print(f" QR POST {r.status_code} (deneme {attempt}/{max_retries}): {r.text[:100]}")
            except Exception as e:
                print(f" QR POST ağ hatası (deneme {attempt}/{max_retries}): {e}")
            if attempt < max_retries:
                time.sleep(1)
        print(f" QR {max_retries} denemede gönderilemedi! QR: {self.qr_text}")
        return False


qr_detection = QRDetectionState()

_last_qr_param_seen = None   # load_qr_inputs poll spam'i önler: teşhis/info yalnız QR_PARAMETRE değişince

# ── PANEL PARAMETRELERİNİ GÖREV GİRDİSİNE ÇEVİRME   (kaynak satır 943–1022) ───
def load_qr_inputs() -> Optional[QRMissionInputs]:
    global _last_qr_param_seen
    QR_DIVE_MIN_ALT_M = 50.0  # Dalış için minimum irtifa (metre) — QR_PARAMETRE içinde min_alt boş/sıfır ise bu kullanılır

    with gorev_haberlesme.thread_lock:
        udp_state = dict(gorev_haberlesme.udp_sanal_servolar)

    udp_qr_parametre = udp_state.get("QR_PARAMETRE", {})
    if not isinstance(udp_qr_parametre, dict):
        udp_qr_parametre = {}

    # Mod-2 döngüsü bunu ~2Hz poll'lar → teşhis/info'yu YALNIZ QR_PARAMETRE DEĞİŞİNCE bas (spam önle).
    _verbose = (udp_qr_parametre != _last_qr_param_seen)
    _last_qr_param_seen = dict(udp_qr_parametre)

    def _qp_float(key: str, default: float = 0.0) -> float:
        raw = udp_qr_parametre.get(key, None)
        if raw is None or raw == "":
            raw = udp_state.get(key, None)        # nested boşsa üst seviyeye düş
        if raw is None or raw == "":
            return default
        try:
            if isinstance(raw, str):
                raw = raw.strip().replace(",", ".")
            return float(raw)
        except (ValueError, TypeError):
            return default

    # ── Teşhis: tam olarak ne geldiğini görelim (yalnız değişince) ────────────
    if _verbose:
        print(f"[QR][DBG] QR_PARAMETRE({type(udp_qr_parametre).__name__})={udp_qr_parametre}")
        _qr_field_keys = ("dive_angle", "max_alt", "min_alt", "wind_dir",
                          "wind_speed", "speed")
        _top_level_hits = {k: udp_state.get(k) for k in _qr_field_keys if k in udp_state}
        if _top_level_hits:
            print(f"[QR][DBG] Bu alanlar paketin ÜST SEVİYESİNDE geldi (nested değil): {_top_level_hits}")

    qr_c = udp_state.get("QR_COORDS") if isinstance(udp_state, dict) else None
    if not isinstance(qr_c, dict):
        qr_c = {}
    target_lat = float(qr_c.get("QR_LAT", 0.0) or 0.0)
    target_lon = float(qr_c.get("QR_LON", 0.0) or 0.0)
    if abs(target_lat) < 1e-9 and abs(target_lon) < 1e-9:
        if _verbose:   # daimi watcher ~1Hz poll'lar → koordinat-yok mesajı yalnız değişimde
            print("QR mission aborted: QR coordinates are missing.")
        return None

    dive_angle = _qp_float("dive_angle")
    max_alt = _qp_float("max_alt")
    min_alt = _qp_float("min_alt")
    if min_alt < 1.0:
        min_alt = QR_DIVE_MIN_ALT_M
        if _verbose:
            print(f"ℹmin_alt boş/sıfır, varsayılan {QR_DIVE_MIN_ALT_M:.0f}m kullanılıyor")

    wind_dir = _qp_float("wind_dir")
    wind_speed = _qp_float("wind_speed")
    speed = _qp_float("speed")

    return QRMissionInputs(
        target_lat=target_lat,
        target_lon=target_lon,
        dive_angle=dive_angle,
        max_alt=max_alt,
        min_alt=min_alt,
        wind_dir=wind_dir,
        wind_speed=wind_speed,
        speed=speed,
    )


# ── Fence (saha sınırı) geometrisi — entry loiter'ı içeride tutmak için ───────
# Fence verisi HSS ile AYNI kaynak: udp_sanal_servolar["FENCE_LIST"] (manuel/koddan
# veya arayüzden UDP — sunucu fence'i HİÇBİR ZAMAN vermez, bkz. anafarta.py
# MANUEL_FENCE_* ve gorev_haberlesme.listen_udp_localhost).
# _fetch_fence() bunu ring listesine çevirip aşağıya besler; her item aynı şekilde:

# ── DALIŞ ROTASI PLANLAMA + GÖREV DÖNGÜSÜ   (kaynak satır 1077–1343) ──────────
def determine_rotation_direction(qr_lat, qr_lon, center_lat, center_lon, gateway_lat, gateway_lon):
    lat_rad = math.radians(gateway_lat)
    v1_x = (qr_lon - gateway_lon) * math.cos(lat_rad)
    v1_y = qr_lat - gateway_lat
    v2_x = (center_lon - gateway_lon) * math.cos(lat_rad)
    v2_y = center_lat - gateway_lat
    cross_product = (v1_x * v2_y) - (v1_y * v2_x)
    if cross_product < 0:
        return 1, "CLOCKWISE"
    return -1, "COUNTER-CLOCKWISE"


def qr_dive_entry_geometry(qr_lat, qr_lon, approach_bearing, side, entry_dist, radius):
    """Dalış giriş kapısı + loiter merkezini verir (approach_bearing yönünde yaklaşan dalış için).

    - Giriş kapısı: hedefin entry_dist kadar rüzgar üstü gerisinde (uçak buradan hedefe dalar).
    - Loiter merkezi: kapıdan radius kadar dik yönde (side=+1 sağ / -1 sol) → loiter çemberi
      kapıya teğet olur. QR'a mesafe √(entry_dist² + radius²) olduğundan yön değişse de korunur.
    """
    gate_lat, gate_lon = get_offset_location_forward(
        qr_lat, qr_lon, entry_dist, approach_bearing + 180.0)
    center_lat, center_lon = get_offset_location_forward(
        gate_lat, gate_lon, radius, approach_bearing + side * 90.0)
    return gate_lat, gate_lon, center_lat, center_lon


def plan_qr_waypoints(fences, inputs: QRMissionInputs, tuning: QRParams):
    """QR görevinin 4 bacağını TEK yerde hesaplar (global YOK, bearing lokal).

    wp1 = hizalanma LOITER (merkez dalış ekseninden R yana → çember kapıya teğet;
    çıkışı Jetson heading kapısıyla kırar), wp2 = dalış başı, wp3 = dalış sonu (MIN),
    wp4 = düz çıkış. Yön rüzgardan; fence'e sığmazsa ±5°…±180° × loiter tarafı (±1)
    taranır; hiçbiri sığmazsa None (hesap iptal).
    Dönüş: {wp1, wp2, wp3, wp4} dict (wp1 exit_lat/exit_lon = loiter çıkış kapısı).
    """

    dive_angle = max(15.0, min(45.0, inputs.dive_angle))   # frozen input -> yerel; tan(0) yok
    angle_rad = math.radians(dive_angle)
    wind_bearing = float(inputs.wind_dir) % 360.0          # rüzgar = ilk yaklaşma yönü
    entry_alt = max(inputs.max_alt, 105.0)                 # yaklaşma irtifası (qr_wp.py: max_alt>=105)

    dalis_basi_offset = tuning.dalis_baslangic_stabil_mesafe
    delta_h_start = inputs.max_alt
    # + kamera hedefleme payı (dist_min ile AYNI): dalış başı da qr_pay_dikey kadar geriye
    #   kayar → tüm "QR gerisi" hattı kamera offset'iyle hizalı.
    entry_end_dist = delta_h_start / math.tan(angle_rad) + dalis_basi_offset + tuning.qr_pay_dikey  # wp2 dalış başı
    gate_dist = entry_end_dist + tuning.hizalanma_mesafesi   # loiter çıkış kapısı (dalış ekseni üstü)
    radius = float(tuning.hizalanma_loiter_yaricap)

    space = tuning.fence_space   # GENEL saha boşluk payı (m)
    ring = next((r for r in fences if _point_in_polygon(inputs.target_lat, inputs.target_lon, r)),
                None) if fences else None

    def _geometry(bearing, side):
        """Verilen yön+loiter tarafı için kapı/merkez/dalış başı; fence'e sığmazsa None."""
        # qr_pay_yatay: hedef referansı eksene dik kaydırılır (+sağ/-sol) → tüm hat yana kayar
        if tuning.qr_pay_yatay:
            ref_lat, ref_lon = get_offset_location_forward(
                inputs.target_lat, inputs.target_lon, tuning.qr_pay_yatay, bearing + 90.0)
        else:
            ref_lat, ref_lon = inputs.target_lat, inputs.target_lon
        gate_lat, gate_lon, center_lat, center_lon = qr_dive_entry_geometry(
            ref_lat, ref_lon, bearing, side, gate_dist, radius)
        entry_end_lat, entry_end_lon = get_offset_location_forward(
            ref_lat, ref_lon, entry_end_dist, bearing + 180.0)
        if ring is not None:
            if not _inside_with_fence_space(entry_end_lat, entry_end_lon, ring, space):
                return None
            # loiter çemberi tamamen içeride: merkezin kenara payı >= yarıçap + fence_space
            if not _inside_with_fence_space(center_lat, center_lon, ring, radius + space):
                return None
        return (ref_lat, ref_lon, gate_lat, gate_lon,
                center_lat, center_lon, entry_end_lat, entry_end_lon)

    # İlk tercih: rüzgar yönü + sağ taraf; sığmazsa yön ±5°…±180° × taraf ±1 taranır.
    exit_bearing, side = wind_bearing, +1
    geom = _geometry(exit_bearing, side)
    if geom is None:
        print(f"[ENTRY][FENCE] Rüzgar yönlü giriş+loiter saha sınırına ({space:.0f}m pay) sığmıyor → alternatif aranıyor...")
        for delta, s in [(0, -1)] + [(off * sgn, s)
                                     for off in range(5, 181, 5) for sgn in (+1, -1) for s in (+1, -1)]:
            b = (wind_bearing + delta) % 360.0
            geom = _geometry(b, s)
            if geom is not None:
                exit_bearing, side = b, s
                print(f"[ENTRY][FENCE] Uygun yön {b:.1f}° (rüzgardan {delta:+d}°, loiter tarafı {s:+d})")
                break
        else:
            # hiçbir yön/taraf fence_space payıyla sığmadı → HESABI İPTAL ET (mantıksız düz fallback YOK).
            print(f"[ENTRY][FENCE] ❌ HESAPLAMA İPTAL: hiçbir yön/taraf saha sınırına {space:.0f}m payla sığmadı.")
            print("[ENTRY][FENCE]    Parametreleri düzeltip tekrar deneyin "
                  "(örn. hizalanma/dalış mesafesini, dalış açısını, max_alt'ı, loiter yarıçapını veya fence_space'i küçült).")
            return None

    (ref_lat, ref_lon, gate_lat, gate_lon,
     center_lat, center_lon, entry_end_lat, entry_end_lon) = geom
    entry_bearing = exit_bearing + 180.0
    direction, rot_name = determine_rotation_direction(
        ref_lat, ref_lon, center_lat, center_lon, gate_lat, gate_lon)

    print(f"[QR] yön {exit_bearing:.1f}° | kapı={gate_dist:.0f}m, dalış başı={entry_end_dist:.0f}m geride | "
          f"loiter R={radius:.0f}m {rot_name} | alt {entry_alt:.0f}m")

    # DALIŞ: wp3=MIN (dalış sonu, QR gerisi) + wp4=düz uçuş (QR ilerisi)
    min_alt = inputs.min_alt   # hedef MIN irtifa (home-relatif; QR yer seviyesi payı kaldırıldı = 0)
    irtifa_telafi = tuning.dalis_bitis_irtifa_farki
    virtual_min = min_alt + irtifa_telafi   # komutlanan SANAL min irtifa
    dist_min = virtual_min / math.tan(angle_rad) + tuning.qr_pay_dikey  # + kamera hedefleme payı
    flat_alt = virtual_min + tuning.duz_ucus_irtifa_farki   # düz uçuş, komutlanan sanal MIN'e göre
    # wp4 de eksen payıyla geriye kayar → TÜM hat (wp2-wp3-wp4) kamera offset'iyle birlikte ötelenir
    flat_dist = tuning.duz_ucus_mesafe - tuning.qr_pay_dikey
    min_lat,  min_lon  = get_offset_location_forward(ref_lat, ref_lon, dist_min,  entry_bearing)
    flat_lat, flat_lon = get_offset_location_forward(ref_lat, ref_lon, flat_dist, exit_bearing)

    return {
        # wp1: yarıçap+yön AYRI taşınır (Jetson gönderimde p3 = direction*radius birleştirir);
        #      exit_lat/lon = kapı (çemberin eksene teğet noktası) — Jetson çıkış kapısı burayı izler.
        "wp1": {"command": "NAV_LOITER_UNLIM", "lat": center_lat, "lon": center_lon, "alt": entry_alt,
                "radius": radius, "direction": int(direction),
                "exit_lat": gate_lat, "exit_lon": gate_lon},
        "wp2": {"command": "NAV_WAYPOINT", "lat": entry_end_lat, "lon": entry_end_lon, "alt": entry_alt,   "accept_radius": tuning.wp_tolerance},
        "wp3": {"command": "NAV_WAYPOINT", "lat": min_lat, "lon": min_lon, "alt": virtual_min, "accept_radius": tuning.wp_tolerance},
        "wp4": {"command": "NAV_WAYPOINT", "lat": flat_lat, "lon": flat_lon, "alt": flat_alt,    "accept_radius": tuning.wp_tolerance},
    }

def _qr_mode_active():
    """Şu an mod-2 (QR/Kamikaze) aktif mi? gorev_haberlesme.udp_sanal_servolar panel/server'dan güncellenir."""
    return gorev_haberlesme.udp_sanal_servolar.get("MOD_MESAJI", 0) == 2


def _qr_plan_params(inputs, tuning=None):
    tuning = tuning if tuning is not None else qr_params
    params = {"AIRSPEED_CRUISE": clamp(float(inputs.speed), tuning.airspeed_min, tuning.airspeed_max)}
    for name, ap in plane_ap_map(tuning).items():
        params[ap] = float(tuning.get(name))
    return params


def _publish_qr_plan(fences, inputs, tuning):
    """plan_qr_waypoints'i hesaplayıp QR_MISSION_PLAN'e yazar (Jetson UDP ile okur).
    Hesap İPTAL olursa (sahaya sığmadı → None) YAYINLAMAZ, mevcut planı korur, None döner.
    plan['params'] = uçak paramları (cruise + plane seti) PLAN İLE BİRLİKTE gider → jetson havada basar."""
    plan = plan_qr_waypoints(fences, inputs, tuning)
    if plan is None:
        print("[QR] plan YAYINLANMADI (hesap iptal) — parametre düzeltilince tekrar denenir.")
        return None
    plan["params"] = _qr_plan_params(inputs, tuning)   # uçak paramları plan ile birlikte havaya
    plan["kapi"] = {   # loiter çıkış kapısı eşikleri — Jetson her değerlendirmede anlık okur (FC'ye yazılmaz)
        "heading_tol": float(tuning.kapi_heading_tolerans),
        "mesafe":      float(tuning.kapi_mesafe),
        "irtifa_tol":  float(tuning.kapi_irtifa_tolerans),
    }
    with gorev_haberlesme.thread_lock:
        gorev_haberlesme.udp_sanal_servolar["QR_MISSION_PLAN"] = plan
    return plan



def qr_plan_watcher():
    """QR PLAN DİNLEYİCİSİ — daimi thread, MOD'DAN BAĞIMSIZ (Jetson anında-yazma modelinin
    YKI karşılığı). Geçerli ilk girdi (arayüz tuşu) oluşunca planı yayınlar; sonraki tüm
    değişiklikler (inputs / plane / waypoint tune) anında yayınlanır. Yayın saf hesap +
    sözlük yazımı (MAVLink I/O YOK); dalış sırasında yazım koruması Jetson'da
    (partial-write erteler, param standby'da). Plan hiç TEMİZLENMEZ; yeni girdi üzerine yazar."""
    tuning = qr_params   
    tuning.clear_dirty("plane")

    inputs = None
    applied_inputs = None
    _wait_notice = False
    _failed_inputs = None    # ilk publish'i İPTAL eden girdi — aynı girdiyle yeniden denenmez (spam yok),
                             # buton değişince kapısız ilk publish YENİDEN denenir (kilitlenme yok)

    while True:
        try:
            # ── İlk geçerli girdiyi bekle (koordinat/parametre yoksa sessiz bekleme) ──
            if inputs is None:
                if not _wait_notice:
                    _wait_notice = True
                    print("[QR-PLAN] girdi bekleniyor (QR koordinatı + parametresi)...")
                try:
                    cand = load_qr_inputs()
                except Exception as e:
                    print(f"[QR-PLAN] girdi okunamadı: {e}")
                    cand = None
                if cand is None or cand == _failed_inputs:
                    time.sleep(1.0)
                    continue
                # İlk kurulum: ilk planı KAPISIZ publish (eski MOD-2 girişindeki publish'in karşılığı).
                # İptal olursa (fence'e sığmadı) GİRDİ BEKLEME durumunda kal → düzeltilmiş buton
                # girdisi geldiğinde burası yeniden dener (kapı arkasına düşüp kilitlenmez).
                if _publish_qr_plan(gorev_haberlesme._fetch_fence(), cand, tuning) is None:
                    _failed_inputs = cand
                    time.sleep(1.0)
                    continue
                inputs = cand
                applied_inputs = cand
                tuning.clear_dirty("waypoint")
                continue

            kinds = tuning.stable_dirty_kinds(0.0)   # debounce YOK — dirty olur olmaz uygula

            # PLANE: slider değerleri plan['params'] ile Jetson'a gider (YKI PARAM_SET yapmaz);
            # Jetson param değişimini standby kapısında uçağa uygular.
            if "plane" in kinds:
                print(f"[QR-PLAN] plane param değişti (wp={pixhawk.current_wp_seq}) → plan re-publish")
                _publish_qr_plan(gorev_haberlesme._fetch_fence(), inputs, tuning)
                tuning.clear_dirty("plane")

            # inputs sürekli AKMAZ; arayüz tuşuyla gelir → değişimi ANINDA işle (debounce YOK)
            try:
                new_inputs = load_qr_inputs()
            except Exception:
                new_inputs = None

            if new_inputs is not None and new_inputs != applied_inputs:
                inputs = new_inputs
                published = _publish_qr_plan(gorev_haberlesme._fetch_fence(), inputs, tuning)
                applied_inputs = inputs
                tuning.clear_dirty("waypoint")
                print(f"[QR-PLAN] yeni inputs (wp={pixhawk.current_wp_seq}) → waypoint publish edildi" if published is not None
                      else f"[QR-PLAN] yeni inputs (wp={pixhawk.current_wp_seq}) işlendi ama plan iptal (yayınlanmadı)")
            elif "waypoint" in kinds:
                # sadece tune waypoint değişti (inputs aynı) → recompute + publish
                print(f"[QR-PLAN] waypoint tune değişti (wp={pixhawk.current_wp_seq}) → recompute + publish")
                _publish_qr_plan(gorev_haberlesme._fetch_fence(), inputs, tuning)
                tuning.clear_dirty("waypoint")

            time.sleep(0.5)
        except Exception as e:
            # Thread daimi: bozuk fence/girdi watcher'ı ÖLDÜRMESİN, sonraki turda denenir.
            print(f"[QR-PLAN] watcher hatası: {e}")
            time.sleep(1.0)


def run_qr_mission(vehicle):
    """MOD-2 (QR/Kamikaze) — SADECE QR algılama + sunucu gönderimi. Plan hesaplama/yayını
    qr_plan_watcher'a taşındı (MOD'dan bağımsız daimi dinleyici); konumlandırma (set_current/
    AUTO) ve dalış tetiği OPERATÖRDE. mod≠2 olana dek bloklar."""
    with gorev_haberlesme.thread_lock:                       # Jetson'ın önceki QR verisini bastır
        gorev_haberlesme.udp_sanal_servolar["QR_DETECT_DATA"] = 0
    qr_detection.reset()                    # mod-2 girişi → eski QR verisini (text/start/end/sent) temizle

    qr_prev_seq = pixhawk.current_wp_seq     # QR wp-geçişi takibi: standby=B, qr_start=B+3, gönderim=ilk başarılı QR okuması
    while _qr_mode_active():
        if pixhawk.current_wp_seq != qr_prev_seq:
            base = gorev_haberlesme.qr_base()
            if base is None:
                pass   # STANDBY_WAYPOINT yok → seq tabanı bilinmiyor, geçiş takibi yapılmaz
            elif pixhawk.current_wp_seq == base:
                # DEĞİŞİKLİK: tam reset() yerine soft_reset() — bu MOD-2 oturumunda paket
                # zaten gönderildiyse (sent=True), base'e tekrar dönülse bile kilit BOZULMAZ
                # ve ikinci bir gönderim asla tetiklenmez.
                qr_detection.soft_reset()
                print(f"[QR] mission bekleme noktası (wp{base}) → QR algılama verisi sıfırlandı"
                      + (" (gönderim kilidi KORUNDU — zaten gönderilmişti)" if qr_detection.sent else ""))
            elif pixhawk.current_wp_seq == base + 2:
                # DÜZELTME: eskiden base+3 kontrol ediliyordu — Jetson'ın kendi
                # kaynak tanımıyla (B+2=dalış başı, B+3=dalış sonu/MIN, B+4=düz
                # çıkış — bkz. jetson_main.py qr_base() üstü yorum bloğu) BİR
                # WAYPOINT GERİYDİ. Artık gerçek dalış başı (wp2) ile eşleşiyor.
                # NOT: qr_start burada ARTIK SET EDİLMİYOR — bkz. base+3 bloğu.
                print(f"[QR] seq{base + 2} geçişi (dalış başı) — bilgi amaçlı, qr_start burada set edilmiyor")
            elif pixhawk.current_wp_seq == base + 3:
                # DEĞİŞİKLİK: kamikazeBaslangicZamani (qr_start) artık B+2'de değil, uçağın
                # BASE+3 konumuna ulaştığı bu anda, sunucu saatinden okunuyor. Gönderim
                # hâlâ burada TETİKLENMİYOR — sadece bilgi amaçlı loglanır (gönderim,
                # recieve_qr() içinde QR'ın İLK KEZ başarıyla okunduğu anda tetiklenir).
                qr_detection.qr_start = _read_server_time_struct()   # sunucu saati — yerel saat DEĞİL
                # DEĞİŞİKLİK: terminale sunucu saati yazdırma işlemi iptal edildi.
                #print(f"[QR] qr_start = seq{base + 3} geçişi (dalış sonu) | sunucu saati: {qr_detection.qr_start}")
            elif pixhawk.current_wp_seq == base + 4:
                # base+4 = QR görevinin fiziksel sınırı. Bu noktadan sonra artık yeni bir
                # QR okuması kabul edilmez (recieve_qr zaten self.sent=True ise okumayı
                # yok sayıyor). Yalnızca bilgilendirme amaçlı loglanır.
                if qr_detection.sent:
                    print(f"[QR] seq{base + 4} geçişi (düz çıkış) — kamikaze paketi zaten gönderilmişti")
                else:
                    print(f"[QR] seq{base + 4} geçişi (düz çıkış) — bu turda başarılı QR okuması/gönderimi OLMADI")
            qr_prev_seq = pixhawk.current_wp_seq
        if not qr_detection.sent:
            qr_detection.recieve_qr()    # QR datası gel/sakla; İLK başarılı okumada gönderim BU FONKSİYON İÇİNDE tetiklenir
        time.sleep(0.5)
