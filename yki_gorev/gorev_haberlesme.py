"""
gorev_haberlesme.py — iç haberleşme + paylaşılan görev durumu.

  • Paylaşılan durum : udp_sanal_servolar (FENCE_LIST dahil), kilitler, enemies/hssler
  • TCP  5555        : YKİ paneli (flight_control_v18.py)
  • UDP  5008        : Jetson
  • UDP  37003/37004 : C# arayüz

Dış haberleşme (yarışma sunucusu) sunucu_haberlesme.py'dadır.

anafarta.py'dan gelen parametreler: UDP_DATA_IP_YKI, UDP_DATA_IP_JETSON,
UDP_DATA_PORT, UDP_SEND_DATA_PORT_LOCALHOST, UDP_RECEIVE_DATA_PORT_LOCALHOST,
TCP_PORT
"""

import json
import socket
import struct
import threading
import time

# Saf fonksiyonlar — yeniden atanmadıkları için doğrudan import güvenli.
from yardimci_araclar import _polygon_rings, normalize_fence_list


# ── BÖLÜM A — PAYLAŞILAN GÖREV DURUMU ─────────────────────────────────────────

udp_sanal_servolar = {
    "HEDEF_MERKEZ_X_SERVO": 0,
    "HEDEF_MERKEZ_Y_SERVO": 0,
    "HEDEF_YUKSEKLIK_SERVO": 0,
    "HEDEF_GENISLIK_SERVO": 0,
    "HEDEF_KILIT_AKTIF": 0,
    "MOD_MESAJI":4,
    "QR_COORDS": {"QR_SOURCE": 0, "QR_LAT": 0.0, "QR_LON": 0.0},     # QR_SOURCE: 0=Bekleme, 1=Arayüz, 2=Sunucu. Varsayılan 0 (bekleme).
    "QR_DETECT_DATA":0,
    "QR_PARAMETRE":0,
    "QR_MISSION_PLAN":0,
    "FENCE_LIST": [],   # saha sınırı poligonları — sunucu VERMEZ, sadece (a) koddan MANUEL_FENCE_LIST
                         # (bkz. baslat()) ya da (b) arayüzden UDP ile beslenir (bkz. listen_udp_localhost).
                         # Standart şekil: [{"kind":"polygon","geojson":{"geometry":{"coordinates":[[[lon,lat],...]]}}}, ...]
                         # HSS (gorev_hss.py) ve QR (gorev_qr.py→_fetch_fence) DOĞRUDAN buradan okur.
    "QR_CAMERA_CONFIG": {"DINAMIK_ROI_GOSTER": True, "SELECTED_CAM": "HQ_6MM_WIDE", "SEARCH_MARGIN": 1.8},   # Jetson QR kamera ayarları (nested); arayüz günceller, YKI Jetson'a forward eder
    "YOLO_BBOX_MIN_COVERAGE": 1.0,   # % — minimum bounding box kapsama oranı (kare yüzdesi)
    "KILITLENME_BITIS": None,
    "HEDEF_IRTIFA": 0,
    "HEDEF_HIZ": 0,
    "HEDEF_MESAFE": 0,
    "TARGET_ID": -1,
    "STANDBY_WAYPOINT": -1,   # -1 → sadece AUTO'ya geç; >=0 → o waypoint'e zıpla
    "KILITLENME_MOD": 0,      # 0=oto kilitlenme, 1=manuel (TARGET_ID seciliyse kilitlenir, degilse komut vermez)
    "MAX_FLIGHT_SPEED": 22.0,     # m/s — uçuş fazı max hız
    "MIN_FLIGHT_SPEED": 12.0,     # m/s — uçuş fazı min hız
    "GCS_SPEED_MODE": 0,          # 0 = görev kendi hızını üretir (mevcut davranış birebir),
                                  # 1 = GCS sabit airspeed override (intikal + HSS'de kendi hız
                                  # kontrolcüleri devre dışı, GCS_SPEED_VALUE uygulanır)
    "GCS_SPEED_VALUE": 18.0,      # m/s — MODE 1 iken uygulanan sabit airspeed (>= GUIDED_HARD_MIN_SPEED'e clamp'lenir)
    "YOLO_BBOX_FAR": 1.0,      # % — bu bbox küçüklüğünde (uzak) sabit spd_max
    "YOLO_BBOX_NEAR_SPEED": 7.0,     # % — bu bbox büyüklüğünde (çok yakın) sabit spd_min
    "YOLO_BBOX_NEAR_YAW": 3.0,     # % — bu bbox büyüklüğünde (çok yakın) sabit spd_min
    "YOLO_BBOX_MIN_COVERAGE": 1.0,   # % — minimum bounding box kapsama oranı (kare yüzdesi)
    "SPEED_SLEW": 2.0,        # m/s² — max hız değişim hızı
    "LOCK_CHASE_MARGIN": 1.5, # m/s — kovalamada düşman hızı + pay (dengeye takılmayı önler)
    "SPEED_LOCK": 0,          # 0=kod hız ayarlayabilir, 1=sadece MP'den hız
    "FOV_HORIZONTAL": 22.2,   # ° — Jetson yatay görüş alanı (panelden ayarlanabilir)
    "FOV_VERTICAL": 16.8,     # ° — Jetson dikey görüş alanı (panelden ayarlanabilir)
    "HEDEF_IRT_FARK": 0.0,    # m — hedefle olan yükseklik farkı
    "YOLO_IRTIFA_MOD": 0,     # 0 = ekran şerit irtifa telafisi (Jetson), 1 = düşman irtifası + HEDEF_IRT_FARK (gorev_intikal control_altitude ile AYNI)
    "HEDEF_IRTIFA_HAKIKI": 0.0,  # m — yönelinen hedefin HAM irtifası; udp_send_data her tur yalnız AKTİF hedeften doldurur
    "YOLO_PROJECT_DISTANCE": 120.0,        # m — kilit fazı sabit lookahead mesafesi (fallback)
    "YOLO_PROJECT_DIST_DYNAMIC": 1.0,     # True → mesafeye göre dinamik lookahead, False → sabit PROJECT_DISTANCE
    "YOLO_PROJECT_DIST_MIN": 120.0,        # m — dinamik lookahead alt sınırı (yakın hedef)
    "YOLO_PROJECT_DIST_MAX": 250.0,        # m — dinamik lookahead üst sınırı (uzak hedef)
    "YOLO_PROJECT_DIST_GAIN": 1.2,         # lookahead = GAIN × mesafe, [MIN, MAX] arası clamp
    "YOLO_LOCK_DISTANCE": 70.0,    # m — kilitlenme fazına bu mesafede geçilir
    "YOLO_LOCK_COMMAND_INTERVAL": 0.1,  # lock-on loop do_reposition command interval, in seconds
    "INTIKAL_PROJECT_DISTANCE_M": 40.0,  # m — intikal standoff / kilit giriş payı (jetson kilit fazı girişi; YKI okur + jetson'a iletir)
    "INTIKAL_EQUALIZATION_DISTANCE": 100.0,  # m — arayüzden girilen, düşmanın hızına tam olarak eşitleneceğimiz mesafe
    "INTIKAL_SPEED_OFFSET": 1.0,   # m/s — hız ofseti
    "INTIKAL_ACCEL": 4.0,          # m/s² — hızlanma slew sınırı
    "INTIKAL_DECEL": 1.2,          # m/s² — yavaşlama slew sınırı (gerçek uçağın yapabileceğinin ALTINDA tut)
    "INTIKAL_TUNING_FACTOR": 0.0015,   # eğri şekillendirme katsayısı (UZAK taraf)
    "INTIKAL_TUNING_POWER": 1.8,       # eğri dikliği/kuvveti (UZAK taraf)
    "INTIKAL_NEG_TUNING_FACTOR": 0.15, # m/s per m — YAKIN taraf (fazla yaklaşınca geri çekilme), çok daha dik
    "INTIKAL_NEG_TUNING_POWER": 1.0,   # YAKIN taraf doğrusal
    "INTIKAL_SPEED_SEND_MODE": 0,

    # ── Jetson KİLİT fazı parametrik güdümü (jetson beyaz listesine eklendi; panel → YKI → jetson) ──
    "YOLO_YAW_RATE_P_FAR": 14.0,          # °/° — bearing hatası × P = hedef sapma açısı (over-aim; >1 daha sert dönüş)
    "YOLO_YAW_RATE_P_NEAR": 2.0,          # °/° — bearing hatası × P = hedef sapma açısı (over-aim; >1 daha sert dönüş)
    "YAW_RATE_MAX": 50.0,       # ° — hedef sapma açısı tavanı
    "YAW_RATE_MIN": 8.0,        # ° — hatada minimum sapma açısı
    "YAW_DEADBAND": 2.0,        # ° — bu altındaki bearing hatası yok sayılır
    "SPEED_CMD_INTERVAL": 1.0,  # s — jetson DO_CHANGE_SPEED aralığı (bbox-boyutuyla arkasında kalma)
    "GUIDED_SPEED_TYPE": 1,     # jetson DO_CHANGE_SPEED param1: 0=airspeed, 1=groundspeed
    "MIN_FLIGHT_ALT": 30.0,     # m — jetson mutlak taban irtifa (z clamp)
    "MAX_FLIGHT_ALT": 200.0,    # m — jetson mutlak tavan irtifa (z clamp)
    "REPOSITION_ALT_OFFSET": 0.0,     # m — jetson DO_REPOSITION waypoint z'sine eklenen/çıkarılan irtifa
    "REPOSITION_ALT_INTERVAL": 0.5,   # s — jetson z hedefini tazeleme aralığı
    "REPOSITION_ALT_OFFSET_PERCENT": 5,
    "YOLO_BBOX_NEAR_REPOSITION_ALT_OFFSET": 5,
    "TURN_SPEED_BANK_MAX": 45.0,# ° — jetson dönüş hız azaltma: tam yatış açısı
    "TURN_SPEED_REDUCE": 0.30,  # — jetson dönüşte hızdan kesilen oran (irtifa koruma)
    "YOLO_LOCK_CHASE_MARGIN_SPEED_UP": 3.0,
    "YOLO_LOCK_CHASE_MARGIN_SPEED_DOWN": 4.0,

    # ── TECS / PITCH LIMIT — MOD 0/1'de KİLİT değerleri, diğer modlarda _DEFAULT
    #    (Jetson'a forward edilir; Jetson FC'ye PARAM_SET ile yazar — QR dalış param
    #    deseniyle aynı). Panel dynamic params'tan UDP ile canlı güncellenir. ──
    "TECS_CLMB_MAX": 15.0, "TECS_CLMB_MAX_DEFAULT": 5.0,        # m/s
    "TECS_PITCH_MAX": 25.0, "TECS_PITCH_MAX_DEFAULT": 20.0,     # °
    "TECS_PITCH_MIN": -30.0, "TECS_PITCH_MIN_DEFAULT": -25.0,   # °
    "TECS_SINK_MAX": 15.0, "TECS_SINK_MAX_DEFAULT": 10.0,       # m/s
    "TECS_SINK_MIN": 4.0, "TECS_SINK_MIN_DEFAULT": 2.0,         # m/s
    "TECS_SPDWEIGHT": 2.0, "TECS_SPDWEIGHT_DEFAULT": 1.0,
    "TECS_VERT_ACC": 10.0, "TECS_VERT_ACC_DEFAULT": 7.0,        # m/s²
    "PTCH_LIM_MIN_DEG": -35.0, "PTCH_LIM_MIN_DEG_DEFAULT": -25.0,   # °
    "PTCH_LIM_MAX_DEG": 35.0, "PTCH_LIM_MAX_DEG_DEFAULT": 20.0,     # °
}


def _qr_coords() -> dict:
    """udp_sanal_servolar['QR_COORDS'] dict'ini güvenli döndürür."""
    c = udp_sanal_servolar.get("QR_COORDS")
    if not isinstance(c, dict):
        c = {"QR_SOURCE": 0, "QR_LAT": 0.0, "QR_LON": 0.0}
        udp_sanal_servolar["QR_COORDS"] = c
    return c



# ── Kilitler ve senkronizasyon ────────────────────────────────────────────────
thread_lock = threading.Lock()          # kaynak satır 149

panel_mod_synced = threading.Event()    # kaynak satır 182
# panelden en az bir MOD_MESAJI alındı — restart'ta gerçek mod öğrenilmeden
# varsayılan MOD 4 yayınlanmasın / eylem yapılmasın

# ── Sunucudan gelen veriler (YENİDEN ATANIR — modül üzerinden okuyun) ─────────
# NOT — fence YOK: saha sınırı artık udp_sanal_servolar["FENCE_LIST"] içinde tutulur
# (sunucu HİÇBİR ZAMAN fence vermiyor). Kaynak sırası: 1) MANUEL_FENCE_LIST (koddan,
# baslat()'ta yüklenir) 2) arayüz UDP "FENCE_LIST" (listen_udp_localhost, ÖNCELİKLİ —
# gelirse üzerine yazar). HSS (gorev_hss.py) ve QR (_fetch_fence) DOĞRUDAN
# udp_sanal_servolar["FENCE_LIST"]'i okur.
fence_source = "yok"     # "yok" | "manuel" | "arayuz" | "arayuz-bos" — TCP GET_FENCE/GET_ALL ve loglar için bilgi amaçlı
enemies = []             # kaynak satır 168 — düşman konum listesi
hssler = []              # kaynak satır 169 — HSS koordinatları
hss_aktif_flag = False   # kaynak satır 170 — sunucudan gelen hss_aktif bayrağı

# ── Görev durumu (YENİDEN ATANIR — modül üzerinden okuyun) ────────────────────
last_target_id = 99             # kaynak satır 164
lock_start_time = None          # kaynak satır 165
current_wp_seq = -1             # kaynak satır 181 — AUTO'da uçulan mevcut waypoint

# DÜZELTME (bkz. sunucu_haberlesme.py):
#   Eski 'kilitlenme_gonderildi' (tek, süreç-ömrü boyunca kalıcı bayrak) KALDIRILDI.
#   İlk başarılı kilitlenme paketinden sonra bayrak bir daha hiç False olmadığı
#   için TÜM sonraki kilitlenmeler kalıcı olarak engelleniyordu — kritik hataydı.
#   Tekillik artık send_telemetry_to_server() içinde KILITLENME_BITIS'in İÇERİK
#   karşılaştırmasıyla (last_lock_packet) sağlanıyor; bu doğal olarak her YENİ/
#   FARKLI kilitlenme olayını sınırsız sayıda gönderebiliyor.

# ── PARAM_VALUE cache (kaynak satır 249) ──────────────────────────────────────
#  Tek okuyucu (pixhawk.receive_telemetry_from_uav) doldurur, böylece
#  get_parameter_value paylaşılan mavlink akışında telemetri thread'iyle yarışmaz.
#  Dict yeniden atanmaz, sadece içeriği değişir → doğrudan import GÜVENLİ.
param_value_cache = {}

def qr_base():
    """QR seq tabanı = panel-set STANDBY_WAYPOINT (bekleme loiter seq'i).
    Tüm QR seq'leri bundan türer: wp1 loiter=+1, wp2 dalış başı=+2,
    wp3 dalış sonu=+3, wp4 düz çıkış=+4 (DO_JUMP tabana döner).
    STANDBY_WAYPOINT gelmemiş/geçersizse None → QR seq işlemleri yapılmaz.
    Jetson QR görevini FC'ye yazınca tabanı kilitleyip QR_WRITTEN_BASE ile
    geri yayınlar — varsa OTORİTE odur (görev gittikten sonra panel işlemez)."""
    try:
        wb = int(udp_sanal_servolar.get("QR_WRITTEN_BASE", -1))
    except (TypeError, ValueError):
        wb = -1
    if wb >= 0:
        return wb
    try:
        sw = int(udp_sanal_servolar.get("STANDBY_WAYPOINT", -1))
    except (TypeError, ValueError):
        sw = -1
    return sw if sw >= 0 else None
# ==============================================================================

# ── MODÜL BAĞLAMA — döngüsel import'u önleyen mekanizma ───────────────────────
#  TCPCommandHandler, panele veri verirken üst katmandaki modüllere ihtiyaç
#  duyar (hss_params, qr_params, blacklist, telemetri mesajları...). Ama o
#  modüller de bu dosyayı import ediyor → doğrudan import DÖNGÜ oluşturur.
#
#  Çözüm: bu dosya modülleri ARAMAZ, anafarta.py başlangıçta onları BURAYA BAĞLAR.
#  Modüller birer nesne olduğu için, bağlandıktan sonra öznitelik erişimi her
#  zaman GÜNCEL değeri okur — yeniden atanan globaller doğru görünür.
#
#  Bağlanmadan TCP paneli çalışmaz; UDP ve paylaşılan durum bağımsız çalışır.
# ==============================================================================
pixhawk = None
gorev_hss = None
gorev_qr = None
gorev_hedef_secim = None
gorev_intikal = None
sunucu_haberlesme = None

_tcp_vehicle_ref = None      # kaynak satır 3769 — TCP handler'ın araç referansı
_kayitli_parametreler = {}   # panel için görev modüllerinin tanıttığı nesneler


def modulleri_bagla(**modüller):
    """anafarta.py çağırır: modulleri_bagla(pixhawk=pixhawk, gorev_hss=gorev_hss, ...)"""
    g = globals()
    for ad, modul in modüller.items():
        if ad not in g:
            raise KeyError(f"Bilinmeyen modül adı: {ad}")
        g[ad] = modul
    print(f"[BAĞLA] gorev_haberlesme ← {', '.join(sorted(modüller))}")


def parametre_kaydet(ad, nesne):
    """Görev modülleri kendi parametre nesnelerini TCP paneline tanıtır.
    HSS'ci yeni parametre eklerken bu dosyaya dokunmaz."""
    _kayitli_parametreler[ad] = nesne


def parametre_al(ad):
    """Kayıtlı parametre nesnesini döner (yoksa None)."""
    return _kayitli_parametreler.get(ad)


def baslat(vehicle):
    """TCP handler'a uçak referansını verir + (varsa) koddaki manuel fence'i yükler.
    anafarta.py, ayarlari_dagit()'ten SONRA çağırır — MANUEL_FENCE_* burada hazırdır."""
    global _tcp_vehicle_ref, fence_source
    _tcp_vehicle_ref = vehicle

    # ── Manuel (koddan elle girilen) saha sınırı — başlangıç değeri ──────────
    # Sunucu fence hiç vermiyor; varsayılan olarak bunu udp_sanal_servolar["FENCE_LIST"]'e
    # yükleriz. Arayüz UDP ile FENCE_LIST gönderdiği an bunun ÜZERİNE YAZILIR
    # (bkz. listen_udp_localhost) — yani arayüz her zaman önceliklidir.
    if globals().get("MANUEL_FENCE_AKTIF", False):
        manuel_ham = globals().get("MANUEL_FENCE_LIST", []) or []
        manuel = normalize_fence_list(manuel_ham)
        if manuel:
            with thread_lock:
                udp_sanal_servolar["FENCE_LIST"] = manuel
                fence_source = "manuel"
            print(f"[FENCE] Koddan {len(manuel)} manuel poligon yüklendi "
                  f"(varsayılan olarak; arayüz gönderirse üzerine yazılır).")
        else:
            print("[FENCE] MANUEL_FENCE_AKTIF=True ama MANUEL_FENCE_LIST boş/geçersiz — "
                  "saha sınırı arayüzden gelene kadar YOK.")
    else:
        print("[FENCE] Manuel fence kapalı (MANUEL_FENCE_AKTIF=False) — "
              "saha sınırı arayüzden (FENCE_LIST) gelene kadar YOK.")


# ── SAHA SINIRI ERİŞİMİ   (kaynak satır 1039–1045) ────────────────────────────
def _fetch_fence() -> list:
    """Saha sınırını udp_sanal_servolar['FENCE_LIST']'ten okuyup ring listesine çevirir
    ([lon,lat] dizileri). Kaynak: manuel (koddan) veya arayüz (UDP, öncelikli) —
    sunucu fence VERMEZ. Ek HTTP çağrısı yok, doğrudan bellekten okunur."""
    with thread_lock:
        items = list(udp_sanal_servolar.get("FENCE_LIST", []) or [])
    return _polygon_rings(items)


# ── BÖLÜM C — UDP: Jetson (5008) ve C# arayüz (37003 / 37004) ─────────────────
def listen_udp_port():
    """
    Jetson'dan gelen verileri dinler.
    SADECE Jetson'un üretme yetkisi olan verilerin güncellenmesine izin verilir.
    """
    global udp_sanal_servolar
    soc = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    soc.bind((UDP_DATA_IP_YKI, UDP_DATA_PORT))
    soc.setblocking(True)

    print(f"Listener {UDP_DATA_IP_YKI}:{UDP_DATA_PORT} üzerinde başladı")

    # Jetson'ın değiştirebileceği yetkili anahtarlar
    jetson_keys = {
        "HEDEF_MERKEZ_X_SERVO",
        "HEDEF_MERKEZ_Y_SERVO",
        "HEDEF_YUKSEKLIK_SERVO",
        "HEDEF_GENISLIK_SERVO",
        "HEDEF_KILIT_AKTIF",
        "QR_DETECT_DATA",
        "KILITLENME_BITIS",
        "QR_WRITTEN_BASE"
    }

    while True:
        try:
            data, addr = soc.recvfrom(65535)
            yeni_veri = json.loads(data.decode('utf-8'))
            #print(yeni_veri)

            with thread_lock:
                # Körü körüne update yerine filtreli update
                for key in jetson_keys:
                    if key in yeni_veri:
                        udp_sanal_servolar[key] = yeni_veri[key]

        except Exception as e:
            print(f"UDP Alma Hatası (Jetson): {e}")


def listen_udp_localhost():
    """
    Arayüzden (Localhost C#) gelen verileri dinler.
    Arayüzün Jetson verilerini (Hedef, QR tespiti) ezmesi engellenir.
    """
    global udp_sanal_servolar, fence_source
    soc = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    soc.bind(("127.0.0.1", UDP_RECEIVE_DATA_PORT_LOCALHOST))
    soc.setblocking(True)

    print(f"Listener 127.0.0.1:{UDP_RECEIVE_DATA_PORT_LOCALHOST} üzerinde başladı")

    # Arayüzün DOKUNMAMASI gereken Jetson anahtarları
    jetson_keys = {
        "HEDEF_MERKEZ_X_SERVO",
        "HEDEF_MERKEZ_Y_SERVO",
        "HEDEF_YUKSEKLIK_SERVO",
        "HEDEF_GENISLIK_SERVO",
        "HEDEF_KILIT_AKTIF",
        "QR_DETECT_DATA",
        "KILITLENME_BITIS",
        "QR_WRITTEN_BASE"
    }

    while True:
        try:
            data, addr = soc.recvfrom(65535)
            yeni_veri = json.loads(data.decode('utf-8'))

            # QR_PARAMETRE bazen string JSON olarak gelebilir (özellikle C# tarafı).
            # Burada normalize edip daima dict olarak tutuyoruz.
            if "QR_PARAMETRE" in yeni_veri:
                raw_qr_param = yeni_veri.get("QR_PARAMETRE")
                if isinstance(raw_qr_param, str):
                    try:
                        parsed = json.loads(raw_qr_param)
                        yeni_veri["QR_PARAMETRE"] = parsed if isinstance(parsed, dict) else {}
                    except Exception:
                        print("⚠️ [UDP][LOCALHOST] QR_PARAMETRE string parse edilemedi")
                        yeni_veri["QR_PARAMETRE"] = {}
                elif not isinstance(raw_qr_param, dict):
                    print(f"⚠️ [UDP][LOCALHOST] QR_PARAMETRE formatı geçersiz: {type(raw_qr_param).__name__}")
                    yeni_veri["QR_PARAMETRE"] = {}

            # MOD değişikliğini özel olarak logla
            if "MOD_MESAJI" in yeni_veri:
                panel_mod_synced.set()   # panel gerçek modu bildirdi → mod yayını/eylemi serbest
                old_mod = udp_sanal_servolar.get("MOD_MESAJI", 0)
                new_mod = int(yeni_veri["MOD_MESAJI"])
                if old_mod != new_mod:
                    _mod_names = {0: "İNTİKAL", 1: "YOLO", 2: "QR/Kamikaze", 3: "HSS", 4: "STANDBY"}
                    print(f"\n🎮 [PANEL→MOD] {old_mod}({_mod_names.get(old_mod,'?')}) → {new_mod}({_mod_names.get(new_mod,'?')})")

            # TARGET_ID değişikliğini logla
            if "TARGET_ID" in yeni_veri:
                old_ef = udp_sanal_servolar.get("TARGET_ID", -1)
                new_ef = int(yeni_veri["TARGET_ID"])
                if old_ef != new_ef:
                    if new_ef == -1:
                        print(f"👁️  [PANEL→TARGET_ID] Takip iptal edildi (oto hedeflemeye dönüldü)")
                    else:
                        print(f"👁️  [PANEL→TARGET_ID] Takip edilecek takım: takim_numarasi={new_ef}")

            # STANDBY_WAYPOINT değişikliğini logla
            if "STANDBY_WAYPOINT" in yeni_veri:
                old_sw = udp_sanal_servolar.get("STANDBY_WAYPOINT", -1)
                new_sw = int(yeni_veri["STANDBY_WAYPOINT"])
                if old_sw != new_sw:
                    if new_sw == -1:
                        print(f"🛑 [PANEL→STANDBY_WP] Waypoint iptal (sadece AUTO'ya geçilecek)")
                    else:
                        print(f"🛑 [PANEL→STANDBY_WP] Hedef waypoint: {new_sw}")

            # KILITLENME_MOD değişikliğini logla
            if "KILITLENME_MOD" in yeni_veri:
                old_kl = udp_sanal_servolar.get("KILITLENME_MOD", 0)
                new_kl = int(yeni_veri["KILITLENME_MOD"])
                if old_kl != new_kl:
                    if new_kl == 1:
                        print(f"🔒 [PANEL→KILIT_MOD] Manuel kilitlenme")
                    else:
                        print(f"🔓 [PANEL→KILIT_MOD] Oto kilitlenme → normal")

            # HEDEF_IRT_FARK değişikliğini logla
            if "HEDEF_IRT_FARK" in yeni_veri:
                old_h = udp_sanal_servolar.get("HEDEF_IRT_FARK", 0.0)
                try:
                    new_h = float(yeni_veri["HEDEF_IRT_FARK"])
                    if old_h != new_h:
                        print(f"📐 [PANEL→HEDEF_IRT_FARK] Değişti: {old_h} -> {new_h}")
                except Exception:
                    pass

            # Jetson kilit geometrisi paramlarını logla
            for _geo_key in ("YOLO_PROJECT_DISTANCE", "YOLO_PROJECT_DIST_MIN", "YOLO_PROJECT_DIST_MAX",
                             "YOLO_PROJECT_DIST_GAIN", "LOCK_DISTANCE",
                             "YAW_RATE_P", "YAW_RATE_MAX", "YAW_RATE_MIN", "YAW_DEADBAND",
                             "SPEED_CMD_INTERVAL", "GUIDED_SPEED_TYPE",
                             "LOCK_CHASE_MARGIN",
                             "MIN_FLIGHT_ALT", "MAX_FLIGHT_ALT",
                             "REPOSITION_ALT_OFFSET", "REPOSITION_ALT_INTERVAL",
                             "TURN_SPEED_BANK_MAX", "TURN_SPEED_REDUCE",
                             "GCS_SPEED_MODE", "GCS_SPEED_VALUE",
                             "FOV_HORIZONTAL", "FOV_VERTICAL"):
                if _geo_key in yeni_veri:
                    try:
                        _old_v = udp_sanal_servolar.get(_geo_key)
                        _new_v = float(yeni_veri[_geo_key])
                        if _old_v != _new_v:
                            print(f"🎯 [PANEL→{_geo_key}] Değişti: {_old_v} -> {_new_v}")
                    except Exception:
                        pass
            if "PROJECT_DIST_DYNAMIC" in yeni_veri:
                _old_dyn = udp_sanal_servolar.get("PROJECT_DIST_DYNAMIC")
                _new_dyn = float(yeni_veri["PROJECT_DIST_DYNAMIC"])
                if _old_dyn != _new_dyn:
                    print(f"🎯 [PANEL→PROJECT_DIST_DYNAMIC] Değişti: {_old_dyn} -> {_new_dyn}")

            # ── QR_COORDS: kaynağa göre tek-seferlik / canlı latch ────────────
            # Arayüz bu veriyi tetikler (QR_SOURCE: 0=Bekleme,1=Arayüz,2=Sunucu).
            # Özel ele alınır; generic merge'den pop'lanır ki mode 2'de sunucudan
            # çekilen koordinatı arayüzün 0'ları EZMESİN.
            if isinstance(yeni_veri.get("QR_COORDS"), dict):
                incoming = yeni_veri.pop("QR_COORDS")
                new_src = int(incoming.get("QR_SOURCE", 0) or 0)
                old_src = int(_qr_coords().get("QR_SOURCE", 0) or 0)
                if new_src == 0:
                    with thread_lock:
                        udp_sanal_servolar["QR_COORDS"] = {"QR_SOURCE": 0, "QR_LAT": 0.0, "QR_LON": 0.0}
                    if old_src != 0:
                        print("🎯 [QR_COORDS] Bekleme → QR koordinatı sıfırlandı")
                elif new_src == 1:
                    # Arayüz: koordinat arayüzden (tıkla/sürükle, canlı güncellenir)
                    lat = float(incoming.get("QR_LAT", 0.0) or 0.0)
                    lon = float(incoming.get("QR_LON", 0.0) or 0.0)
                    with thread_lock:
                        udp_sanal_servolar["QR_COORDS"] = {"QR_SOURCE": 1, "QR_LAT": lat, "QR_LON": lon}
                    if old_src != 1:
                        print(f"🎯 [QR_COORDS] Arayüz modu → lat={lat:.7f}, lon={lon:.7f}")
                elif new_src == 2:
                    # Sunucu: moda İLK girişte BİR KEZ çek (latch). Tekrar tetiklenmez.
                    if old_src != 2:
                        print("🎯 [QR_COORDS] Sunucu modu → koordinat sunucudan bir kez çekiliyor...")
                        sunucu_haberlesme.get_qr_cords_from_server()
                        

            # ── FENCE_LIST: arayüzden gelen saha sınırı — udp_sanal_servolar'a yazılır ──
            # Sunucu fence hiç vermiyor → panel sahayı çizip UDP ile "FENCE_LIST" anahtarını
            # basar. Doğrudan udp_sanal_servolar["FENCE_LIST"]'e yazılır; HSS (gorev_hss.py)
            # ve QR (gorev_haberlesme._fetch_fence → gorev_qr.py) zaten oradan okuduğu için
            # AŞAĞI YÖNDE (HSS/QR tarafında) BAŞKA HİÇBİR DEĞİŞİKLİK GEREKMEZ.
            # Kabul edilen biçim: [{"points": [[enlem,boylam], ...]}, ...]  (bkz. yardimci_araclar.normalize_fence_list)
            if "FENCE_LIST" in yeni_veri:
                raw_fence = yeni_veri.pop("FENCE_LIST")
                try:
                    parsed_fence = normalize_fence_list(raw_fence)
                except Exception as fe:
                    parsed_fence = []
                    print(f"⚠️ [UDP][LOCALHOST] FENCE_LIST parse hatası: {fe}")

                onceki = udp_sanal_servolar.get("FENCE_LIST", [])
                if parsed_fence:
                    degisti = (parsed_fence != onceki) or (fence_source != "arayuz")
                    with thread_lock:
                        udp_sanal_servolar["FENCE_LIST"] = parsed_fence
                        fence_source = "arayuz"
                    if degisti:
                        print(f"🧭 [PANEL→FENCE_LIST] {len(parsed_fence)} poligon alındı ve uygulandı (kaynak: arayüz)")
                elif fence_source != "arayuz-bos":
                    # Panel boş/geçersiz gönderdi → HSS/QR fence'siz KALMASIN, manuel
                    # varsayılana dön (varsa). Boş uçuş = HSS kaçınması YOK demektir,
                    # bu yüzden bu durumu açıkça logluyoruz.
                    manuel = (normalize_fence_list(globals().get("MANUEL_FENCE_LIST", []) or [])
                              if globals().get("MANUEL_FENCE_AKTIF", False) else [])
                    with thread_lock:
                        udp_sanal_servolar["FENCE_LIST"] = manuel
                        fence_source = "arayuz-bos"
                    if manuel:
                        print(f"⚠️ [PANEL→FENCE_LIST] Boş/geçersiz veri — koddaki {len(manuel)} manuel poligona dönüldü.")
                    else:
                        print("⚠️ [PANEL→FENCE_LIST] Boş/geçersiz veri — AKTİF SAHA SINIRI YOK, HSS/QR kısıtlanmıyor!")

            # Jetson'ın alanı olmayan her şeyi arayüz güncelleyebilir
            with thread_lock:
                for key, val in yeni_veri.items():
                    if key not in jetson_keys:
                        udp_sanal_servolar[key] = val

        except Exception as e:
            print(f"UDP Alma Hatası (Localhost): {e}")


def udp_send_data(frekans_hz=20):
    """
    Belirlenen frekansta (Hz) tüm sözlüğü sürekli karşıya basar.
    """
    soc = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    block_time = 1.0 / frekans_hz

    while True:
        try:
            with thread_lock:
                # Tüm sözlüğü paketle
                payload = dict(udp_sanal_servolar)
                payload["HSS_AKTIF"] = hss_aktif_flag   # Sunucunun aktif bayrağı
                # ── YOLO_IRTIFA_MOD=1: sunucudan gelen düşman verilerinin HEPSİ
                #    DEĞİL — yalnız şu an YÖNELDİĞİMİZ hedefin (last_target_id)
                #    HAM irtifası Jetson'a gider. Jetson DO_REPOSITION z'sini
                #    gorev_intikal control_altitude ile aynı yasayla kurar.
                _tid = int(last_target_id) if last_target_id is not None else -1
                _tgt = next(
                    (e for e in enemies
                     if int(e.get("takim_numarasi", -1)) == _tid), None
                ) if _tid >= 0 else None
                payload["HEDEF_IRTIFA_HAKIKI"] = (
                    float(_tgt.get("iha_irtifa", 0.0) or 0.0)
                    if _tgt is not None else 0.0
                )
            payload.pop("FENCE_LIST", None)   # Jetson fence kullanmıyor — 20Hz'de gereksiz payload/bant genişliği olmasın
            if not panel_mod_synced.is_set():
                # Restart penceresi: panelden gerçek MOD gelmeden varsayılan MOD 4'ü Jetson'a
                # YAYINLAMA — Jetson anahtar yoksa mevcut modunu korur (dalış paramları bozulmaz).
                payload.pop("MOD_MESAJI", None)
            mesaj = json.dumps(payload).encode('utf-8')
            
            soc.sendto(mesaj, (UDP_DATA_IP_JETSON, UDP_DATA_PORT))
            time.sleep(block_time)
        except Exception as e:
            print(f"UDP Veri Gönderimi Akış Hatası: {e}")
            time.sleep(1)


def udp_send_data_localhost(frekans_hz=20):
    """
    Serverdan gelen enemies, hssler verilerini ve QR verilerini
    birleştirerek localhost portuna JSON formatında gönderir (saha sınırları gönderilmez).
    """
    global enemies, hssler, hss_aktif_flag, udp_sanal_servolar
    soc = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    dest_address = ("127.0.0.1", UDP_SEND_DATA_PORT_LOCALHOST)
    delay = 1.0 / frekans_hz

    print(f"Localhost veri gönderimi {UDP_SEND_DATA_PORT_LOCALHOST} portunda başladı.")

    while True:
        try:
            with thread_lock:
                payload = {
                    "konumBilgileri": list(enemies) if isinstance(enemies, list) else enemies,
                    "hss_koordinat_bilgileri": list(hssler) if isinstance(hssler, list) else hssler,
                    "QR_COORDS": dict(_qr_coords()),
                    "QR_DETECT_DATA": udp_sanal_servolar.get("QR_DETECT_DATA", 0),
                    "QR_MISSION_PLAN": udp_sanal_servolar.get("QR_MISSION_PLAN", 0),
                    "MOD_MESAJI": udp_sanal_servolar.get("MOD_MESAJI", 4),
                    "HSS_AKTIF": hss_aktif_flag
                }
            
            # JSON'a çevirip encode ediyoruz
            mesaj = json.dumps(payload).encode('utf-8')
            
            # Veriyi gönder
            soc.sendto(mesaj, dest_address)
            
            time.sleep(delay)
        except Exception as e:
            print(f"UDP Localhost Gönderim Hatası: {e}")
            time.sleep(1)

def _tcp_send(sock, data: dict):
    """4-byte length-prefixed JSON gönder (hss_brain ile aynı protokol)."""
    msg = json.dumps(data).encode('utf-8')
    sock.sendall(struct.pack('>I', len(msg)) + msg)

def _tcp_recv(sock) -> dict:
    """4-byte length-prefixed JSON al."""
    raw = b''
    while len(raw) < 4:
        chunk = sock.recv(4 - len(raw))
        if not chunk:
            raise ConnectionError("Bağlantı kapandı")
        raw += chunk
    length = struct.unpack('>I', raw)[0]
    data = b''
    while len(data) < length:
        chunk = sock.recv(min(8192, length - len(data)))
        if not chunk:
            raise ConnectionError("Bağlantı kapandı")
        data += chunk
    return json.loads(data.decode('utf-8'))

class TCPCommandHandler:
    def __init__(self):
        self._handlers = {
            "GET_ALL":           self._handle_get_all,
            "SET":               self._handle_set,
            "SET_MULTIPLE":      self._handle_set_multiple,
            "PRESET":            self._handle_preset,
            "QR_PLANE_DEFAULTS": self._handle_qr_plane_defaults,
            "ENABLE_HSS":        self._handle_enable_hss,
            "DISABLE_HSS":       self._handle_disable_hss,
            "SET_MOD":           self._handle_set_mod,
            "ADD_BLACKLIST":     self._handle_add_blacklist,
            "REMOVE_BLACKLIST":  self._handle_remove_blacklist,
            "CLEAR_BLACKLIST":   self._handle_clear_blacklist,
            "GET_TARGETS":       self._handle_get_targets,
            "GET_QR_COORDS":     self._handle_get_qr_coords,
            "GET_FENCE":         self._handle_get_fence,
            "PING":              self._handle_ping,
        }

    # ── yardımcılar ──────────────────────────────────────────────────────────
    @staticmethod
    def _ok(**data) -> dict:
        return {"status": "ok", **data}

    @staticmethod
    def _err(message: str) -> dict:
        return {"status": "error", "message": message}

    @property
    def _vehicle(self):
        return _tcp_vehicle_ref

    # ── dispatcher ───────────────────────────────────────────────────────────
    def handle(self, msg: dict) -> dict:
        cmd = msg.get("cmd", "")
        handler = self._handlers.get(cmd, self._handle_unknown)
        return handler(msg)

    # ══════════════════════════════════════════════════════════════════════════
    # Handler'lar (alfabetik sıra)
    # ══════════════════════════════════════════════════════════════════════════

    def _handle_clear_blacklist(self, msg: dict) -> dict:
        wipe = bool(msg.get("wipe_log", True))
        n = gorev_hedef_secim.blacklist.clear(wipe_log=wipe)
        print(f"🧹 [TCP] Blacklist temizlendi ({n} hedef){' + CSV' if wipe else ''}")
        return self._ok(cleared=n, wiped_log=wipe)

    def _handle_disable_hss(self, msg: dict) -> dict:
        pixhawk.avci.hss_enabled = False
        pixhawk.avci.hss_disabled_reason = "Manuel (GUI)"
        print("⏸  [TCP] HSS devre dışı bırakıldı")
        return self._ok(hss_enabled=False)

    def _handle_enable_hss(self, msg: dict) -> dict:
        pixhawk.avci.hss_enabled = True
        pixhawk.avci.hss_disabled_reason = ""
        print(" [TCP] HSS aktifleştirildi")
        return self._ok(hss_enabled=True)

    def _handle_get_all(self, msg: dict) -> dict:
        gorev_qr.drain_plane_seed(self._vehicle)   # QR_PLANE_DEFAULTS seed'ini poll'da ilerlet
        gps = pixhawk.global_position_int_msg
        att = pixhawk.attitude_msg
        lat, lon, alt, hdg = pixhawk.get_scaled_gps(gps)
        pitch, roll, yaw = pixhawk.get_scaled_att(att)
        mode_name = pixhawk.get_mode_name(pixhawk.heartbeat_msg.custom_mode, self._vehicle) if pixhawk.heartbeat_msg else "UNKNOWN"

        return self._ok(
            aircraft={
                "mass_kg":           1.8,
                "wing_span_m":       1.14,
                "stall_speed_ms":    12.0,
                "max_speed_ms":      30.0,
                "cruise_speed_ms":   18.0,
                "max_bank_angle_deg":45.0,
                "min_safe_altitude_m":50.0,
                "max_altitude_m":    200.0,
            },
            params=gorev_hss.hss_params.get_all(),
            tunable=gorev_hss.hss_params.get_tunable(),
            qr_params=gorev_qr.qr_params.get_all(),
            qr_tunable=gorev_qr.qr_params.get_tunable(),
            state={
                "lat":                lat,
                "lon":                lon,
                "alt":                alt,
                "hdg":                hdg,
                "groundspeed":        pixhawk.avci.groundspeed,
                "airspeed":           pixhawk.avci.airspeed,
                "pitch":              pitch,
                "roll":               roll,
                "mode":               mode_name,
                "mod_mesaji":         udp_sanal_servolar.get("MOD_MESAJI", 0),
                "hss_active":         hss_aktif_flag,
                "fence_active":       bool(udp_sanal_servolar.get("FENCE_LIST")),
                "fence_source":       fence_source,
                "fence_count":        len(udp_sanal_servolar.get("FENCE_LIST", []) or []),
                "hss_enabled":        pixhawk.avci.hss_enabled,
                "hss_disabled_reason": pixhawk.avci.hss_disabled_reason,
                "server_connected":   pixhawk.avci.server_connected,
                "guided_count":       pixhawk.avci.guided_count,
                "total_avoidance_time": pixhawk.avci.total_avoidance_time,
            },
        )

    def _handle_get_targets(self, msg: dict) -> dict:
        with thread_lock:
            snap = list(enemies)
        gps = pixhawk.global_position_int_msg
        att = pixhawk.attitude_msg
        targets = []
        if gorev_hedef_secim.selector is not None:
            try:
                targets = gorev_hedef_secim.selector.score_targets_for_gui(gps, att, snap, gorev_hedef_secim.blacklist, sunucu_haberlesme.TAKIM_NO)
            except Exception as ex:
                print(f"[TCP/GET_TARGETS] skorlama hatası: {ex}")
        scored = [t for t in targets if t.get("score") is not None]
        best = max(scored, key=lambda t: t["score"], default=None)
        bl = gorev_hedef_secim.blacklist.status()
        bl["reasons"] = dict(getattr(gorev_hedef_secim.blacklist, "_reasons", {}))
        own_lat, own_lon, own_alt, own_hdg = pixhawk.get_scaled_gps(gps)
        own = {
            "lat": own_lat,
            "lon": own_lon,
            "alt": own_alt,
            "hdg": own_hdg,
            "airspeed":   pixhawk.avci.airspeed,
            "mod_mesaji": udp_sanal_servolar.get("MOD_MESAJI", 0),
        }
        return self._ok(
            ts=time.time(),
            own=own,
            targets=targets,
            best_id=best["id"] if best else None,
            best_score=best["score"] if best else None,
            blacklist=bl,
            alt_gate=[gorev_hedef_secim.TARGET_ALT_LOW, gorev_hedef_secim.TARGET_ALT_HIGH],
            speed_band=[float(udp_sanal_servolar.get("MIN_FLIGHT_SPEED", gorev_intikal.MIN_FLIGHT_SPEED)),
                        float(udp_sanal_servolar.get("MAX_FLIGHT_SPEED", gorev_intikal.MAX_FLIGHT_SPEED)),
                        round(float(udp_sanal_servolar.get("MAX_FLIGHT_SPEED", gorev_intikal.MAX_FLIGHT_SPEED)) * gorev_hedef_secim.BL_HARD_FAST_RATIO, 1)],
        )

    def _handle_get_fence(self, msg: dict) -> dict:
        # Fence artık udp_sanal_servolar["FENCE_LIST"] içinde (manuel/arayüz kaynaklı,
        # sunucu vermiyor) — doğrudan oradan okunur, ek HTTP çağrısı yok.
        with thread_lock:
            current_fences = list(udp_sanal_servolar.get("FENCE_LIST", []) or [])
            current_source = fence_source
        return self._ok(fences=current_fences, fence_source=current_source, fence_count=len(current_fences))

    def _handle_get_qr_coords(self, msg: dict) -> dict:
        # QR koordinatları zaten get_qr_cords_from_server() içinde çekilip udp_sanal_servolar'a yazıldığı için
        # veya ileride oradan çekileceği için, tekrar HTTP isteği atmadan doğrudan o değişkenleri yolluyoruz.
        qr_c = _qr_coords()
        return self._ok(qrEnlem=qr_c.get("QR_LAT", 0.0), qrBoylam=qr_c.get("QR_LON", 0.0))

    def _handle_ping(self, msg: dict) -> dict:
        return self._ok(ts=time.time())

    def _handle_preset(self, msg: dict) -> dict:
        ok = gorev_hss.hss_params.apply_preset(msg.get("preset", "balanced"))
        return self._ok() if ok else self._err("Preset uygulanamadı")

    def _handle_qr_plane_defaults(self, msg: dict) -> dict:
        v = self._vehicle
        if v is None:
            return self._err("Araç bağlı değil — AP'den çekilemedi")
        ap_map = gorev_qr.plane_ap_map(gorev_qr.qr_params)            # {qr_adı: AP_ADI}
        gorev_qr._plane_seed_pending = dict(ap_map)  # seed'i GET_ALL poll'u tamamlar
        for ap in sorted(set(ap_map.values())):
            param_value_cache.pop(ap, None)         # bayat değeri at, taze cevap bekle
            v.mav.param_request_read_send(
                v.target_system, v.target_component, ap.encode(), -1)
        return self._ok()                           # ANINDA ack — TCP thread'i bloklanmaz

    def _handle_remove_blacklist(self, msg: dict) -> dict:
        eid = msg.get("id")
        if eid is not None:
            removed = gorev_hedef_secim.blacklist.remove(eid)
            return self._ok(removed=removed, id=eid)
        return self._err("id eksik")

    def _handle_add_blacklist(self, msg: dict) -> dict:
        eid = msg.get("id")
        if eid is not None:
            added = gorev_hedef_secim.blacklist.add_manual(eid)
            return self._ok(added=added, id=eid)
        return self._err("id eksik")

    def _handle_set(self, msg: dict) -> dict:
        name   = msg.get("name")
        value  = msg.get("value")
        target = msg.get("target", "hss")
        if name is None or value is None:
            return self._err("name/value eksik")

        # ── QR params ────────────────────────────────────────────────────
        if target == "qr":
            ok = gorev_qr.qr_params.set(name, value)
            return self._ok(name=name, value=gorev_qr.qr_params.get(name)) if ok else self._err(f"QR param '{name}' bulunamadı")

        # ── HSS params (varsayılan) ──────────────────────────────────────
        PARAM_ALIAS = {
            "REPULSION_THRESHOLD":   "HSS_REPULSION_THRESHOLD",
            "GUIDED_ESCAPE_DISTANCE": "HSS_ESCAPE_DISTANCE",
        }
        resolved = PARAM_ALIAS.get(name, name)
        ok = gorev_hss.hss_params.set(resolved, value)
        return self._ok(name=name, value=gorev_hss.hss_params.get(resolved)) if ok else self._err(f"HSS param '{name}' bulunamadı")

    def _handle_set_mod(self, msg: dict) -> dict:
        new_mod = msg.get("mod")
        if new_mod is None or int(new_mod) not in (0, 1, 2, 3, 4):
            return self._err("mod must be 0, 1, 2, 3, or 4")
        new_mod = int(new_mod)
        with thread_lock:
            old_mod = udp_sanal_servolar.get("MOD_MESAJI", 0)
            udp_sanal_servolar["MOD_MESAJI"] = new_mod
        print(f"🎮 [TCP→MOD] MOD {old_mod} → {new_mod}")
        return self._ok(old_mod=old_mod, new_mod=new_mod)

    def _handle_set_multiple(self, msg: dict) -> dict:
        results = {k: gorev_hss.hss_params.set(k, v) for k, v in msg.get("params", {}).items()}
        return self._ok(results=results)

    def _handle_unknown(self, msg: dict) -> dict:
        cmd = msg.get("cmd", "")
        return self._err(f"Bilinmeyen komut: {cmd}")

def _tcp_handle_client(client_sock, addr):
    """Tek GUI client'ı yönet."""
    print(f"🖥️  [TCP] GUI bağlandı: {addr}")
    handler = TCPCommandHandler()
    client_sock.settimeout(120.0)
    try:
        while True:
            try:
                msg = _tcp_recv(client_sock)
                response = handler.handle(msg)
                _tcp_send(client_sock, response)
            except socket.timeout:
                continue
            except (ConnectionError, json.JSONDecodeError):
                break
    except Exception:
        pass
    finally:
        try:
            client_sock.close()
        except Exception:
            pass
    print(f"🖥️  [TCP] GUI kapandı: {addr}")


def tcp_server_worker():
    """TCP server — flight_control_v18.py'yi dinler."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind(('0.0.0.0', TCP_PORT))
        srv.listen(5)
        srv.settimeout(1.0)
        print(f"[TCP] GUI server başladı → Port {TCP_PORT}")
    except Exception as e:
        print(f"[TCP] Server başlatılamadı: {e}")
        return

    while True:
        try:
            client, addr = srv.accept()
            threading.Thread(target=_tcp_handle_client,
                             args=(client, addr), daemon=True).start()
        except socket.timeout:
            continue
        except Exception:
            pass



