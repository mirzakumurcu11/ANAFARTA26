"""
pixhawk.py — uçak bağlantısı (MAVLink) + UcakBilgileri sınıfı.

    avci.enlem()   avci.hava_surati()  avci.bas()      avci.mod()
    avci.boylam()  avci.yer_surati()   avci.yatis()    avci.otonom()
    avci.irtifa()  avci.gps_surati()   avci.dikilme()  avci.batarya()
    avci.ozet()    avci.hata_mesaj     avci.sapma()

Sunucuya giden telemetri paketi burada değil — sunucu_haberlesme.giden'de.

TEK MAVLINK OKUYUCU: recv_match() sadece receive_telemetry_from_uav içinde
çağrılır. Parametreler gorev_haberlesme.param_value_cache üzerinden okunur.

DİKKAT: telemetri mesajları (global_position_int_msg, attitude_msg,
heartbeat_msg, current_wp_seq, link_ok ...) her mesajda YENİDEN ATANIR.
`from pixhawk import attitude_msg` yazmayın — `pixhawk.attitude_msg` okuyun.

anafarta.py'dan gelen parametreler: MAVLINK_CONNECTION, AUTONOMOUS_MODES,
HEARTBEAT_TIMEOUT_S
"""

import math
import sys
import time

from pymavlink import mavutil

import gorev_haberlesme


# ── TELEMETRİ MESAJLARI — receive_telemetry_from_uav thread'i doldurur ────────
global_position_int_msg = None
gps_raw_int_msg         = None
attitude_msg            = None
servo_output_raw_msg    = None
system_time_msg         = None
system_status_msg       = None
heartbeat_msg           = None
current_mode_msg        = None

current_wp_seq      = -1     # AUTO'da uçulan mevcut waypoint (MISSION_CURRENT)
last_heartbeat_time = 0.0    # her FIXED_WING HEARTBEAT'te time.monotonic() damgası
link_ok             = True   # kopma kenarında BİR kez uyarmak için latch

_vehicle_ref = None          # avci.batarya() / avci.mod() metodlarının araç referansı


def arac_bagla(vehicle):
    """avci.batarya / avci.mod property'lerinin araca erişmesi için.
    connect_vehicle() sonrası anafarta.py çağırır."""
    global _vehicle_ref
    _vehicle_ref = vehicle


# ── UCAKBILGILERI — AVCI uçağının tüm bilgileri TEK sınıfta ───────────────────
#  İç içe sınıf YOKTUR. Her bilgi bir METOTTUR.
#
#      avci.enlem()        avci.hava_surati()    avci.bas()
#      avci.boylam()       avci.yer_surati()     avci.yatis()
#      avci.irtifa()       avci.gps_surati()     avci.dikilme()
#                                                avci.sapma()
#      avci.mod()          avci.armed()          avci.batarya()
#      avci.otonom()       avci.link_var()       avci.waypoint()
#      avci.hata_mesaj     avci.hata_bildir(...)
#      avci.ozet()         → hepsini tek dict'te döner
#
#  Bu sınıf YENİ DURUM TUTMAZ (hız alanları hariç): yukarıdaki telemetri
#  mesajlarını okur. Böylece iki ayrı gerçeklik oluşmaz —
#  avci.enlem() ile get_scaled_gps(...) aynı sayıyı verir.
#
#  Sunucuya GİDEN telemetri paketi burada DEĞİL — sunucu_haberlesme.py
#  içindeki SunucuyaGiden sınıfındadır.
# ==============================================================================

class UcakBilgileri:
    """AVCI uçağının anlık durumu — pixhawk'tan okunan her şey.

    Eski AvciState sınıfının (kaynak satır 388–400) TÜM alanlarını taşır, bu
    yüzden `avci_state.groundspeed = ...` gibi taşınan satırlar aynen çalışır.
    """

    def __init__(self):
        # ── Eski AvciState alanları (kaynak satır 390–398, AYNEN) ────────────
        self.hss_enabled          = True
        self.hss_disabled_reason  = ""
        self.server_connected     = False
        self.guided_count         = 0
        self.total_avoidance_time = 0.0
        self.guided_start_time    = 0.0
        self.airspeed             = 0.0    # VFR_HUD doldurur
        self.groundspeed          = 0.0    # VFR_HUD doldurur

        self.hata_mesaj = ""               # son hata metni

    # ── KONUM ────────────────────────────────────────────────────────────────
    def enlem(self):
        """Ondalık enlem."""
        return global_position_int_msg.lat / 1e7 if global_position_int_msg else 0.0

    def boylam(self):
        """Ondalık boylam."""
        return global_position_int_msg.lon / 1e7 if global_position_int_msg else 0.0

    def irtifa(self):
        """Yere göre metre (relative_alt)."""
        return global_position_int_msg.relative_alt / 1000.0 if global_position_int_msg else 0.0

    def konum(self):
        """(enlem, boylam, irtifa) üçlüsü."""
        return self.enlem(), self.boylam(), self.irtifa()

    # ── SÜRAT ────────────────────────────────────────────────────────────────
    def hava_surati(self):
        """Airspeed (m/s) — VFR_HUD'dan."""
        return self.airspeed

    def yer_surati(self):
        """Groundspeed (m/s) — VFR_HUD'dan."""
        return self.groundspeed

    def gps_surati(self):
        """GPS_RAW_INT.vel (m/s) — sunucuya giden iha_hiz ile aynı kaynak."""
        if gps_raw_int_msg and getattr(gps_raw_int_msg, "vel", None) is not None:
            if math.isfinite(gps_raw_int_msg.vel):
                return gps_raw_int_msg.vel / 100.0
        return 0.0

    # ── UÇUŞ AÇILARI ─────────────────────────────────────────────────────────
    def bas(self):
        """Kuzeye göre yönelme (heading), 0..360°."""
        return global_position_int_msg.hdg / 100.0 if global_position_int_msg else 0.0

    def yatis(self):
        """Roll, derece."""
        return math.degrees(attitude_msg.roll) if attitude_msg else 0.0

    def dikilme(self):
        """Pitch, derece."""
        return math.degrees(attitude_msg.pitch) if attitude_msg else 0.0

    def sapma(self):
        """Yaw, 0..360° normalize."""
        if not attitude_msg:
            return 0.0
        return (math.degrees(attitude_msg.yaw) % 360.0 + 360.0) % 360.0

    # ── UÇUŞ DURUMU ──────────────────────────────────────────────────────────
    def mod(self):
        """Uçuş modu adı (AUTO / GUIDED / ...)."""
        if not heartbeat_msg:
            return "UNKNOWN"
        return get_mode_name(heartbeat_msg.custom_mode, _vehicle_ref)

    def otonom(self):
        """Mod AUTONOMOUS_MODES içindeyse 1, değilse 0 (sunucu formatı)."""
        return 1 if self.mod() in AUTONOMOUS_MODES else 0

    def armed(self):
        """İHA armed mi?"""
        return is_armed()

    def link_var(self):
        """İHA telemetri bağlantısı ayakta mı?"""
        return link_ok

    def batarya(self):
        """Batarya yüzde doluluk."""
        return read_battery_percentage(_vehicle_ref)

    def waypoint(self):
        """AUTO'da uçulan mevcut waypoint seq."""
        return current_wp_seq

    # ── HATA ─────────────────────────────────────────────────────────────────
    def hata_bildir(self, mesaj):
        """avci.hata_mesaj'ı doldurur ve ekrana basar."""
        self.hata_mesaj = str(mesaj)
        print(f"[AVCI HATA] {mesaj}")

    # ── ÖZET ─────────────────────────────────────────────────────────────────
    def ozet(self):
        """Tüm uçak bilgilerini tek dict'te döner (panel/log için)."""
        return {
            "enlem":       self.enlem(),
            "boylam":      self.boylam(),
            "irtifa":      self.irtifa(),
            "hava_surati": self.hava_surati(),
            "yer_surati":  self.yer_surati(),
            "gps_surati":  self.gps_surati(),
            "bas":         self.bas(),
            "yatis":       self.yatis(),
            "dikilme":     self.dikilme(),
            "sapma":       self.sapma(),
            "mod":         self.mod(),
            "otonom":      self.otonom(),
            "armed":       self.armed(),
            "link_var":    self.link_var(),
            "waypoint":    self.waypoint(),
            "hata_mesaj":  self.hata_mesaj,
        }

    def __repr__(self):
        return (f"UcakBilgileri(enlem={self.enlem():.7f}, boylam={self.boylam():.7f}, "
                f"irtifa={self.irtifa():.1f} m, bas={self.bas():.0f}°, "
                f"hava={self.hava_surati():.1f} m/s, mod={self.mod()})")


avci = UcakBilgileri()
avci_state = avci   # ESKİ İSİM — taşınan gövdeler ("avci_state.groundspeed = ...")
                    # hiç değişmesin diye aynı nesneye ikinci bir isim.


# ── BAĞLANTI VE MESAJ ÇÖZÜMLEME   (kaynak satır 412–446) ──────────────────────
def connect_vehicle():
    print(f"Connecting to vehicle.")
    vehicle = mavutil.mavlink_connection(MAVLINK_CONNECTION)
    vehicle.wait_heartbeat()
    print("Connected to vehicle.")
    return vehicle


def get_scaled_gps(gps_msg):
    """GPS mesajından ölçeklenmiş lat, lon, alt ve hdg (derece) döner."""
    lat = gps_msg.lat / 1e7 if gps_msg else 0.0
    lon = gps_msg.lon / 1e7 if gps_msg else 0.0
    alt = gps_msg.relative_alt / 1000.0 if gps_msg else 0.0
    hdg = gps_msg.hdg / 100.0 if gps_msg else 0.0
    return lat, lon, alt, hdg


def get_scaled_att(att_msg):
    """Attitude mesajından derece cinsinden pitch, roll, yaw döner."""
    pitch = math.degrees(att_msg.pitch) if att_msg else 0.0
    roll  = math.degrees(att_msg.roll) if att_msg else 0.0
    yaw   = math.degrees(att_msg.yaw) if att_msg else 0.0
    return pitch, roll, yaw


def get_mode_name(custom_mode, vehicle):
    """Custom mode ID'sinden uçuş modu stringini (örn: GUIDED) döner."""
    if not vehicle:
        return "UNKNOWN"
    for name, num in vehicle.mode_mapping().items():
        if num == custom_mode:
            return name
    return "UNKNOWN"



# ── GÜVENLİK TABANI: GUIDED modlarda hız ASLA bunun altına inemez ────────────
# Bu sabit kasıtlı olarak burada, MAVLink'e gitmeden hemen önceki son katmanda
# tanımlıdır — panelden/TCP'den gelen hiçbir parametre (MIN_FLIGHT_SPEED dahil),
# hiçbir hesaplama ve özellikle speed=-1 ("mevcut hızı koru") bypass'ı bu
# tabanı DELEMEZ. _send_change_speed ve _send_reposition GUIDED'a giden TÜM
# hız komutlarının tek çıkış noktası olduğu için buraya konması, intikal/HSS/
# ileride eklenecek her yeni GUIDED kodunun otomatik olarak bu tabana uymasını
# sağlar — çağıran taraflarda ayrı ayrı kontrol eklemeye gerek kalmaz.
GUIDED_HARD_MIN_SPEED = 14.0  # m/s — bypass YOK, panelden değiştirilemez

# ── GERÇEK AIRSPEED KORUMASI (kapalı çevrim, histerezisli) ───────────────────
# Yukarıdaki GUIDED_HARD_MIN_SPEED, sadece "kod ne KOMUT ETMEK istiyor"a bakan
# açık çevrim bir tabandı — uçağın gerçek airspeed'ini hiç görmüyordu (örn.
# rüzgar yüzünden groundspeed=14 komutuna rağmen gerçek airspeed 10 kalabilir).
# Buradaki mekanizma GERÇEK VFR_HUD airspeed telemetrisini okur:
#   • Gerçek airspeed < AIRSPEED_RECOVERY_TRIGGER'a inerse → kurtarma AKTİF olur,
#     GUIDED_SPEED_TYPE / INTIKAL_SPEED_SEND_MODE NE OLURSA OLSUN, hedef speed
#     zorla AIRSPEED_RECOVERY_TARGET'e ve tip zorla AIRSPEED'e (0) çevrilir.
#   • Gerçek airspeed AIRSPEED_RECOVERY_TRIGGER'ı GEÇENE kadar kurtarma sürer.
#   • Geçtiği an normal kontrole (çağıranın istediği groundspeed/airspeed,
#     SEND_MODE'a göre) sessizce geri dönülür.
# _send_reposition VE _send_change_speed'in İKİSİ de bu state'i kontrol eder;
# _send_reposition kurtarma sırasında kendi speed alanını -1'e çeker (DO_REPOSITION
# groundspeed'i airspeed olarak ifade edemez) ve GERÇEK düzeltmeyi kendi içinden
# _send_change_speed(speed_type=0) çağırarak yapar — böylece INTIKAL_SPEED_SEND_MODE=0
# gibi _send_change_speed'in normalde hiç çağrılmadığı durumlarda bile düzeltme gider.
AIRSPEED_RECOVERY_TRIGGER = GUIDED_HARD_MIN_SPEED  # m/s — bunun ALTINA inince tetiklenir
AIRSPEED_RECOVERY_TARGET  = 15.0                    # m/s — kurtarma sırasında hedeflenen airspeed
_airspeed_recovery_active = False                   # modül state'i — histerezis için


# ── GCS SABİT-HIZ OVERRIDE (GCS_SPEED_MODE / GCS_SPEED_VALUE) ────────────────
# Panelden udp_sanal_servolar ile gelir:
#   GCS_SPEED_MODE  = 0 → mevcut davranış birebir (görev kendi hızını üretir)
#                     1 → intikal + HSS'de sabit airspeed override; görevlerin kendi
#                         hız kontrolcüleri devre dışı, GCS_SPEED_VALUE uygulanır
#   GCS_SPEED_VALUE = m/s — MODE 1 iken hedef airspeed (GUIDED_HARD_MIN_SPEED'e clamp'li)
# Airspeed-recovery ve GUIDED_HARD_MIN_SPEED nihai güvenlik olarak override'ı da EZER.
#
# YAPIŞMA KORUMASI: ArduPlane açık DO_CHANGE_SPEED hedefini latch'ler. Varsayılan
# INTIKAL_SPEED_SEND_MODE=0 iken normal akış _send_change_speed'i hiç çağırmadığından,
# MODE 1→0 dönüşünde bu latch asla ezilmez ve uçak son GCS_SPEED_VALUE'ya yapışır.
# Çözüm: 1→0 kenarında dedupe latch'i temizle + _GCS_RESUME_FLUSH_S sn boyunca
# SEND_MODE ne olursa olsun explicit DO_CHANGE_SPEED bas (canlı görev hızıyla).
_GCS_RESUME_FLUSH_S = 5.0    # sn — 1→0 sonrası zorunlu DO_CHANGE_SPEED penceresi
_gcs_prev_mode      = 0      # önceki GCS_SPEED_MODE — 1→0 kenar tespiti için
_gcs_flush_until    = 0.0    # epoch s — bu ana kadar resume-flush aktif
_gcs_last_fmode     = None   # önceki otopilot uçuş modu (custom_mode) — değişince latch reset
_gcs_last_modmsg    = None   # önceki MOD_MESAJI (görev modu) — değişince latch reset

# ── HANDOVER SLEW ───────────────────────────────────────────────────────────
# GCS override devreye girdiğinde (kamera-kilidi düşüşü → intikal, elle MOD →
# intikal/HSS, GCS yeni ON) komutlanan hedef GCS_SPEED_VALUE'ye BASAMAK olarak
# gitmesin; mevcut gerçek hızdan _GCS_SLEW_RATE ile rampalansın. Böylece
# devirde ani hız komutu olmaz. Steady-state'te (hedefe ulaşınca) etkisiz.
_GCS_SLEW_RATE       = 2.0    # m/s / s — rampa hızı
_GCS_SLEW_RESEED_GAP = 2.5    # sn — bu kadar süre çağrılmadıysa (kamera kilidi vb.)
                              #      rampayı mevcut gerçek hızdan yeniden başlat
_gcs_slew_val        = None   # o an komutlanan (rampalanmış) GCS hız hedefi
_gcs_slew_ts         = 0.0    # son slew ilerletme zamanı (epoch s)


def _gcs_speed_state():
    """(active: bool, airspeed_value: float) döner. value >= GUIDED_HARD_MIN_SPEED.

    GCS_SPEED_MODE 1→0 kenarını yakalayınca _send_change_speed dedupe latch'ini
    temizler ve resume-flush penceresini açar. _send_change_speed ve _send_reposition'ın
    İKİSİ de çağırır; _gcs_prev_mode ilk çağrıda güncellendiği için kenar bir kez tetiklenir.

    AYRICA: otopilot uçuş modu (custom_mode) veya görev modu (MOD_MESAJI) her
    değiştiğinde dedupe latch'i temizlenir. Mod geçişlerinde ArduPlane GUIDED hız
    hedefini kaybedebiliyor; latch bayat kalınca yeni hedef (GCS_SPEED_VALUE ya da
    görev hızı) dedupe'a takılıp bir daha gönderilmiyordu (SPD'yi OFF/ON yapınca
    düzelmesinin sebebi buydu). Latch reset → sonraki komut mutlaka gider.
    """
    global _gcs_prev_mode, _gcs_flush_until, _gcs_last_fmode, _gcs_last_modmsg
    global _gcs_slew_val, _gcs_slew_ts
    d = gorev_haberlesme.udp_sanal_servolar

    # ── Mod geçişi → dedupe latch reset (GCS açık/kapalı fark etmez) ──────
    try:
        _fmode = heartbeat_msg.custom_mode if heartbeat_msg is not None else None
    except Exception:
        _fmode = None
    _modmsg = d.get("MOD_MESAJI", None)
    _mode_changed = ((_gcs_last_fmode is not None and _fmode != _gcs_last_fmode) or
                     (_gcs_last_modmsg is not None and _modmsg != _gcs_last_modmsg))
    if _mode_changed:
        _send_change_speed.last_sent_state = None
    _gcs_last_fmode = _fmode
    _gcs_last_modmsg = _modmsg

    try:
        mode = 1 if int(d.get("GCS_SPEED_MODE", 0) or 0) == 1 else 0
    except (TypeError, ValueError):
        mode = 0
    try:
        val = max(GUIDED_HARD_MIN_SPEED, float(d.get("GCS_SPEED_VALUE", 0.0) or 0.0))
    except (TypeError, ValueError):
        val = GUIDED_HARD_MIN_SPEED

    # ── Handover slew: hedefe mevcut gerçek hızdan kademeli geç ──────────
    _now = time.time()
    _gap = _now - _gcs_slew_ts
    _reseed = (_gcs_slew_val is None
               or _gap > _GCS_SLEW_RESEED_GAP            # kamera kilidi / uzun ara sonrası
               or (_gcs_prev_mode == 0 and mode == 1)    # GCS yeni ON
               or _mode_changed)                          # uçuş modu / MOD_MESAJI değişti
    if _reseed:
        try:
            _seed = float(avci_state.groundspeed)
        except Exception:
            _seed = 0.0
        _gcs_slew_val = max(GUIDED_HARD_MIN_SPEED, _seed if _seed > 0 else val)
    elif _gap >= 0.02:   # aynı cycle'daki 2. çağrıda tekrar ilerletme (spam koruması)
        _step = _GCS_SLEW_RATE * min(2.0, max(0.05, _gap))
        if _gcs_slew_val < val:
            _gcs_slew_val = min(val, _gcs_slew_val + _step)
        else:
            _gcs_slew_val = max(val, _gcs_slew_val - _step)
    _gcs_slew_ts = _now

    if _gcs_prev_mode == 1 and mode == 0:
        _send_change_speed.last_sent_state = None          # dedupe latch temizle
        _gcs_flush_until = _now + _GCS_RESUME_FLUSH_S
        print(f"[GCS_HIZ] override KAPANDI → {_GCS_RESUME_FLUSH_S:.0f} sn resume-flush "
              f"(görev hız kontrolcüsüne dönülüyor)")
    elif _gcs_prev_mode == 0 and mode == 1:
        print(f"[GCS_HIZ] override AÇILDI → hedef airspeed {val:.1f} m/s, "
              f"{_gcs_slew_val:.1f} m/s'den {_GCS_SLEW_RATE:.0f} m/s/s ile rampalanıyor")
    _gcs_prev_mode = mode
    return mode == 1, (_gcs_slew_val if mode == 1 else val)


def _update_airspeed_recovery_state():
    """Gerçek VFR_HUD airspeed telemetrisine (avci_state.airspeed) bakıp
    histerezisli kurtarma durumunu günceller ve GÜNCEL durumu (True/False) döner.
    Telemetri henüz gelmediyse (<=0, örn. bağlantı yeni kurulmuşken) YANLIŞ
    POZİTİF tetiklememek için mevcut durum DEĞİŞTİRİLMEDEN korunur."""
    global _airspeed_recovery_active
    current_as = avci_state.airspeed

    if current_as <= 0:
        return _airspeed_recovery_active

    if not _airspeed_recovery_active and current_as < AIRSPEED_RECOVERY_TRIGGER:
        _airspeed_recovery_active = True
        print(f"[AIRSPEED_KORUMA] Gerçek airspeed {current_as:.1f} m/s < "
              f"{AIRSPEED_RECOVERY_TRIGGER:.1f} m/s → AIRSPEED zorla "
              f"{AIRSPEED_RECOVERY_TARGET:.1f} m/s'ye çekiliyor "
              f"(GUIDED_SPEED_TYPE/INTIKAL_SPEED_SEND_MODE bypass)")
    elif _airspeed_recovery_active and current_as > AIRSPEED_RECOVERY_TRIGGER:
        _airspeed_recovery_active = False
        print(f"[AIRSPEED_KORUMA] Airspeed {current_as:.1f} m/s > "
              f"{AIRSPEED_RECOVERY_TRIGGER:.1f} m/s → toparlandı, normal hız "
              f"kontrolüne (groundspeed/airspeed, SEND_MODE) dönülüyor")

    return _airspeed_recovery_active


# ── MAVLINK KOMUT GÖNDERME   (kaynak satır 495–546) ───────────────────────────
def _send_change_speed(vehicle, target_speed, speed_type=1):
    """MAV_CMD_DO_CHANGE_SPEED komutunu COMMAND_LONG olarak gönderir.
    (Önceden MAV_CMD_GUIDED_CHANGE_SPEED/43000 + command_int kullanıyordu;
    intikal'de kullanılacağı için diğer dosyalardaki DO_CHANGE_SPEED kalıbıyla
    tutarlı olsun diye değiştirildi.)"""
    # 0.1 m/s hassasiyetine yuvarla (çok küsuratlı gitmemesi için)
    target_speed = round(float(target_speed), 1)

    # ── GCS SABİT-HIZ OVERRIDE ─────────────────────────────────────────────
    # MODE 1 iken çağıranın (intikal / HSS) istediği hızı sabit airspeed ile ez.
    # Recovery + hard-floor bloğu AŞAĞIDA yine geçerli → nihai güvenlik korunur.
    _gcs_on, _gcs_val = _gcs_speed_state()
    if _gcs_on:
        target_speed = round(float(_gcs_val), 1)
        speed_type = 0   # 0 = airspeed

    if _update_airspeed_recovery_state():
        # ── AIRSPEED KURTARMA AKTİF: çağıranın istediği HER ŞEYİ ez ──────────
        # GUIDED_SPEED_TYPE / INTIKAL_SPEED_SEND_MODE'dan tamamen bağımsız —
        # gerçek airspeed toparlanana kadar burada karar veriyoruz.
        target_speed = AIRSPEED_RECOVERY_TARGET
        speed_type = 0   # 0 = airspeed (ArduPilot MAV_CMD_DO_CHANGE_SPEED)
    elif target_speed < GUIDED_HARD_MIN_SPEED:
        # ── SERT TABAN (açık çevrim): hiçbir koşulda GUIDED_HARD_MIN_SPEED altına inemez ──
        print(f"[HIZ_TABANI] İstenen {target_speed:.1f} m/s < taban "
              f"{GUIDED_HARD_MIN_SPEED:.1f} m/s → {GUIDED_HARD_MIN_SPEED:.1f} m/s'ye zorlandı")
        target_speed = GUIDED_HARD_MIN_SPEED

    last_state = getattr(_send_change_speed, "last_sent_state", None)  # (speed_type, speed)
    if last_state is not None and last_state[0] == speed_type and abs(target_speed - last_state[1]) < 0.1:
        # Aynı SPEED_TYPE için fark 0.1'den küçükse ne set edelim ne de print edelim.
        # DİKKAT: speed_type'a göre ayrı tutuluyor — yoksa örn. "14 groundspeed"
        # ile "14 airspeed" birbirini dedupe ile bastırıp gerçek airspeed
        # düzeltmesini sessizce yutabilirdi.
        return

    _send_change_speed.last_sent_state = (speed_type, target_speed)
    print(f"[HIZ_KOMUTU] Otopilota giden hız komutu: {target_speed:.1f} m/s")

    vehicle.mav.command_long_send(
        vehicle.target_system, vehicle.target_component,
        mavutil.mavlink.MAV_CMD_DO_CHANGE_SPEED,
        0,                     # confirmation
        speed_type,            # param1: SPEED_TYPE (0=airspeed, 1=groundspeed)
        target_speed,          # param2: SPEED (m/s)
        -1,                    # param3: THROTTLE (% or -1 = değiştirme)
        0, 0, 0, 0             # param4-7 (unused)
    )


def _send_reposition(vehicle, lat, lon, alt, loiter_dir=0, speed=-1, enforce_min_speed=True):
    """MAV_CMD_DO_REPOSITION komutunu gönderir.

    GÜVENLİK (2 katman):
    1) Açık çevrim taban: speed=-1 ("mevcut hızı koru") DAHİL, buradan giden
       hız hiçbir koşulda GUIDED_HARD_MIN_SPEED altına inemez.
       İSTİSNA: enforce_min_speed=False (HSS "hıza karışma" modu) — bu durumda
       taban uygulanmaz, speed olduğu gibi (genelde -1 = "mevcut hızı koru")
       gider ve hızı harici GCS (MissionPlanner) belirler. Kapalı çevrim
       airspeed kurtarma (katman 2) yine de geçerlidir → gerçek airspeed
       tehlikeye girerse yine devreye girer.
    2) Kapalı çevrim airspeed kurtarma: gerçek airspeed telemetrisi
       AIRSPEED_RECOVERY_TRIGGER altına inerse, bu fonksiyonun kendi speed
       alanı -1'e çekilir (DO_REPOSITION'ın groundspeed alanı airspeed'i ifade
       edemediği için) ve gerçek düzeltme _send_change_speed(speed_type=0)
       üzerinden AYRICA gönderilir — bu sayede INTIKAL_SPEED_SEND_MODE=0 gibi
       _send_change_speed'in normalde hiç çağrılmadığı durumlarda bile
       düzeltme mutlaka gider.
    """
    _recovering = _update_airspeed_recovery_state()
    _gcs_on, _gcs_val = _gcs_speed_state()

    if _recovering:
        # ── AIRSPEED KURTARMA AKTİF ───────────────────────────────────────
        speed = -1   # bu komuttan hız verme, gerçek düzeltmeyi aşağıda yapıyoruz
        _send_change_speed(vehicle, AIRSPEED_RECOVERY_TARGET, speed_type=0)
    elif _gcs_on:
        # ── GCS SABİT-HIZ OVERRIDE ────────────────────────────────────────
        # Sabit airspeed isteniyor; DO_REPOSITION param1 groundspeed'dir → ifade
        # edemez. Recovery kalıbı: reposition'dan hız verme, ayrı DO_CHANGE_SPEED
        # (airspeed) bas (_send_change_speed içinde de override tekrar uygulanır).
        speed = -1
        _send_change_speed(vehicle, _gcs_val, speed_type=0)
    elif not enforce_min_speed:
        # ── HSS HIZA KARIŞMA MODU: taban uygulanmaz, speed olduğu gibi gider ──
        # (recovery + GCS override yukarıda zaten önceliklidir). Hızı harici GCS belirler.
        pass
    else:
        if speed < GUIDED_HARD_MIN_SPEED:
            print(f"[HIZ_TABANI] DO_REPOSITION speed={speed:.1f} < taban "
                  f"{GUIDED_HARD_MIN_SPEED:.1f} m/s → {GUIDED_HARD_MIN_SPEED:.1f} m/s'ye zorlandı")
            speed = GUIDED_HARD_MIN_SPEED
        # ── RESUME UN-STICK: MODE 1→0 sonrası kısa pencerede, INTIKAL_SPEED_SEND_MODE
        # ne olursa olsun (HSS dahil, speed=-1→14 tabana zorlanmış olsa bile) explicit
        # DO_CHANGE_SPEED bas → ArduPlane'in override'dan latch'lediği airspeed hedefini
        # efektif görev hızıyla ez (yapışma koruması). speed_type=0: override ile aynı
        # slot'a yazıp latch'i gerçekten değiştirmek için.
        if time.time() < _gcs_flush_until:
            _send_change_speed(vehicle, speed, speed_type=0)

    print(f"Set edilmek istenen yukseklik (alt): {alt}")
    vehicle.mav.command_int_send(
        vehicle.target_system,
        vehicle.target_component,
        mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT,
        mavutil.mavlink.MAV_CMD_DO_REPOSITION,
        0,
        0,
        speed,              # param1: speed (artık asla GUIDED_HARD_MIN_SPEED altına inmez)
        0,                  # param2: bitmask of options (0 = default)
        30,                 # param3: loiter radius
        loiter_dir,         # param4: yaw / loiter direction
        int(lat * 1e7),
        int(lon * 1e7),
        int(alt)
    )
    # İrtifaya direkt burun kaldırabilmesi için (glideslope beklemeden) DO_CHANGE_ALTITUDE bas:
    vehicle.mav.command_long_send(
        vehicle.target_system, vehicle.target_component,
        mavutil.mavlink.MAV_CMD_DO_CHANGE_ALTITUDE, 0,
        alt,
        mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT,
        0, 0, 0, 0, 0)

# ── PARAMETRE OKUMA, ARM DURUMU, MOD DEĞİŞTİRME   (kaynak satır 1405–1492) ────
def get_parameter_value(vehicle, param_name, timeout_s=3.0):
    """Parametreyi uçaktan ister ve telemetri thread'inin doldurduğu cache'den okur.

    Burada recv_match ÇAĞIRMAYIZ: paylaşılan mavlink akışının tek okuyucusu
    receive_telemetry_from_uav thread'idir. İkinci bir recv_match açarsak PARAM_VALUE
    cevabı çoğu zaman o thread'e kapılır ve burada 'unsuccessful' yarışı yaşanır.
    """
    gorev_haberlesme.param_value_cache.pop(param_name, None)   # bayat değeri temizle, taze cevap bekle

    deadline = time.time() + timeout_s
    next_request = 0.0
    while time.time() < deadline:
        if time.time() >= next_request:
            # UDP'de istek/cevap paketi düşebilir → periyodik tekrar iste
            vehicle.mav.param_request_read_send(
                vehicle.target_system,
                vehicle.target_component,
                param_name.encode(),
                -1,  # -1 = isimle iste (indeks değil)
            )
            next_request = time.time() + 0.5

        if param_name in gorev_haberlesme.param_value_cache:
            val = gorev_haberlesme.param_value_cache[param_name]
            print(f"Received parameter {param_name}: {val}")
            return val

        time.sleep(0.05)

    print(f"Parameter request unsuccessful (timeout {timeout_s:.0f}s): {param_name}")
    return None


def is_armed():
    """İHA armed mi? heartbeat yoksa False (güvenli varsayılan)."""
    if not heartbeat_msg:
        return False
    return bool(heartbeat_msg.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED)


def set_mission_current(vehicle, wp):
    """Disarmed iken MISSION_SET_CURRENT göndermez."""
    if not is_armed():
        print(f"[MOD GÜVENLİĞİ] İHA ARMED değil, MISSION_SET_CURRENT({wp}) iptal edildi.")
        return False
    for _ in range(3):
        vehicle.mav.mission_set_current_send(
            vehicle.target_system, vehicle.target_component, wp)
        time.sleep(0.05)
    return True


def set_mode(vehicle, mode_name, wait=True):
    """Mod değişikliği gönderir.
    wait=True  -> mod değişimi heartbeat ile onaylanana kadar bloklar.
    wait=False -> komutu gönderir, onay beklemez; HSS avoidance gibi sık
                  çağrılan yerler için (eski set_mode_nb)."""

    if not is_armed():
        print(f"[MOD GÜVENLİĞİ] İHA ARMED değil, {mode_name} moduna geçiş iptal edildi.")
        return

    if mode_name not in vehicle.mode_mapping():
        print(f"Mode {mode_name} not supported.")
        return

    mode_id = vehicle.mode_mapping()[mode_name]
    vehicle.mav.set_mode_send(
        vehicle.target_system,
        mavutil.mavlink.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED,
        mode_id
    )

    if not wait:
        return

    print(f"Mode set to {mode_name} requested.")

    # Wait until the mode is actually changed
    while True:
        if heartbeat_msg:
            current_mode = heartbeat_msg.to_dict()
            mode_id_now = current_mode['custom_mode']
            if mode_id_now == mode_id:
                print(f"Mode change to {mode_name} confirmed.")
                break



# ── TELEMETRİ OKUYUCU THREAD — TEK MAVLINK OKUYUCU   (kaynak satır 1768–1816) ───
def receive_telemetry_from_uav(vehicle):
    global global_position_int_msg, gps_raw_int_msg, attitude_msg, servo_output_raw_msg, system_time_msg, system_status_msg, heartbeat_msg, current_mode_msg, current_wp_seq, last_heartbeat_time, link_ok

    while True:
        msg = vehicle.recv_match(blocking=True)
        if not msg:
            continue
        # Mesaj tipine göre ilgili global değişkene ata
        msg_type = msg.get_type()

        if msg_type == 'GLOBAL_POSITION_INT':
            global_position_int_msg = msg
        elif msg_type == 'GPS_RAW_INT':
            gps_raw_int_msg = msg
        elif msg_type == 'ATTITUDE':
            attitude_msg = msg
        elif msg_type == 'SERVO_OUTPUT_RAW':
            servo_output_raw_msg = msg
        elif msg_type == 'SYSTEM_TIME':
            system_time_msg = msg
        elif msg_type == 'SYS_STATUS':
            system_status_msg = msg
        elif msg_type == 'HEARTBEAT':
            if msg.type == mavutil.mavlink.MAV_TYPE_FIXED_WING:
                heartbeat_msg = msg
                last_heartbeat_time = time.monotonic()   # delta-time damgası
                link_ok = True                       # sessizce yeniden kur (restore logu YOK)
        elif msg_type == 'MISSION_CURRENT':
            if msg.seq != current_wp_seq:
                print(f"MISSION_CURRENT: wp {current_wp_seq} → {msg.seq}")
            current_wp_seq = msg.seq
        elif msg_type == 'PARAM_VALUE':
            # Tek okuyucu burası; param isteklerinin cevabını cache'e yaz
            gorev_haberlesme.param_value_cache[msg.param_id.strip('\x00')] = msg.param_value
        elif msg_type == 'VFR_HUD':
            # avci_state güncelle (TCP server'a hız bilgisi verir)
            avci_state.groundspeed = msg.groundspeed
            avci_state.airspeed    = msg.airspeed

        # ── Her şeyin sonunda: thread'siz delta-time link kontrolü (iki float farkı, ~µs) ──
        # HEARTBEAT geldikçe yukarıda damgalanır; burada sadece yaşı ölçeriz. Kopma
        # kenarında BİR kez uyarır (link_ok latch → spam yok, HEARTBEAT dönünce re-arm).
        if link_ok and last_heartbeat_time:
            age = time.monotonic() - last_heartbeat_time
            if age > HEARTBEAT_TIMEOUT_S:
                link_ok = False
                print(f"⚠️  [LINK] İHA BAĞLANTISI KOPTU — {age:.0f}s'dir HEARTBEAT yok!",
                      file=sys.stderr)


# ── BATARYA VE OTONOM DURUMU   (kaynak satır 2254–2342) ───────────────────────
def read_battery_percentage(vehicle):
    """
    SYS_STATUS içindeki güncel toplam voltajı kullanarak
    6S LiPo tablosuna göre yüzde hesaplar.
    """

    voltage_curve = [
        # (6S toplam voltaj, kalan yüzde)
        (21.0, 0),
        (21.9, 25),
        (22.8, 50),
        (23.7, 75),
        (25.2, 100),
    ]

    # Geçerli mesaj gelmediğinde son değeri korumak için
    if not hasattr(read_battery_percentage, "last_valid"):
        read_battery_percentage.last_valid = 0

    try:
        # Porttan yeni mesaj çekmez; önbellekteki son mesajı kullanır.
        sys_msg = vehicle.messages.get("SYS_STATUS")

        if sys_msg is None:
            return read_battery_percentage.last_valid

        voltage_mv = getattr(sys_msg, "voltage_battery", 65535)

        # MAVLink geçersiz voltaj değerleri
        if voltage_mv in (None, 0, 65535):
            return read_battery_percentage.last_valid

        pack_voltage = voltage_mv / 1000.0

        # Minimum güvenli voltaj ve altı
        if pack_voltage <= voltage_curve[0][0]:
            percentage = 0

        # Tam dolu voltaj ve üstü
        elif pack_voltage >= voltage_curve[-1][0]:
            percentage = 100

        else:
            percentage = 0.0

            # İki voltaj noktası arasında doğrusal hesaplama
            for index in range(len(voltage_curve) - 1):
                voltage_low, percent_low = voltage_curve[index]
                voltage_high, percent_high = voltage_curve[index + 1]

                if voltage_low <= pack_voltage <= voltage_high:
                    ratio = (
                        (pack_voltage - voltage_low)
                        / (voltage_high - voltage_low)
                    )

                    percentage = (
                        percent_low
                        + ratio * (percent_high - percent_low)
                    )
                    break

        percentage = int(round(max(0, min(100, percentage))))

        read_battery_percentage.last_valid = percentage
        return percentage

    except Exception as error:
        print(f"[BATARYA] Yüzde hesaplama hatası: {error}")
        return read_battery_percentage.last_valid


def is_autonomous(vehicle) -> int:

    if not heartbeat_msg:        
        #print("MOD MESAJI YOK")
        return 0
    
    # mode mapping ile ID den mod ismini al
    mode_id = heartbeat_msg.custom_mode
    mode_name = get_mode_name(mode_id, vehicle)

    is_auto_val = 1 if mode_name.upper() in AUTONOMOUS_MODES else 0

    #print(f"DEBUG: Alınan mod: '{mode_name}' | Sistem ID: {heartbeat_msg.get_srcSystem()}")

    return is_auto_val


