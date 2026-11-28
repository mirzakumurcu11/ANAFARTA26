"""
anafarta.py — GÖREV DOSYASI: konfigürasyon + başlatma + MOD dağıtıcı.
Çalıştırılan dosya budur:  python3 anafarta.py

Projedeki TÜM parametreler bu dosyadadır; ayarlari_dagit() bunları
kütüphanelere basar. Kütüphanelerde parametre yoktur.

Bağımlılık (tek yönlü):
    yardimci_araclar → gorev_haberlesme → pixhawk → sunucu_haberlesme
    → gorev_hedef_secim → gorev_intikal / gorev_qr / gorev_hss → anafarta

MOD 0/1 → intikal   MOD 2 → QR   MOD 3 → HSS   MOD 4 → standby
"""

import sys
import threading
import time

import gorev_haberlesme
import gorev_hedef_secim
import gorev_hss
import gorev_intikal
import gorev_qr
import pixhawk
import sunucu_haberlesme
import yardimci_araclar


# ══════════════════════════════════════════════════════════════════════════════
#  KONFİGÜRASYON — TÜM PARAMETRELER
#
#  PC değişti      → UDP_DATA_IP_YKI
#  Jetson değişti  → UDP_DATA_IP_JETSON
#  Sunucu değişti  → URL
#  İkinci avcı     → TAKIM_NO, TAKIM_KADI, TAKIM_SIFRE
# ══════════════════════════════════════════════════════════════════════════════

# Sunucu her zaman 192.168.1.50 (SIM_MODE değişmez)
URL = "http://10.0.0.10:10001"
#URL = "http://10.0.0.1:10001"

#TAKIM_NO = 25
#TAKIM_KADI = "anafartaiha"
#TAKIM_SIFRE = "e6TZq1WnRB"

TAKIM_NO = 1
TAKIM_KADI = "1"
TAKIM_SIFRE = "1"

# MAVLink: AVCI SITL (I2) — her iki modda da aynı PC'de Gazebo çalışıyor
MAVLINK_CONNECTION = "udpin:127.0.0.1:15045"
YOLO_PROJECT_DISTANCE = 200  # kilitlenme aşamasında hedef wp project mesafesi
INTIKAL_PROJECT_DISTANCE_M = 40   # (eski sabit lead — geri-uyumluluk; adaptif lead bunu MAX olarak kullanır)
LOCK_DISTANCE = 70  # metre kala kilitlenme aşamasına geçer

MAX_FLIGHT_ALT = 200
MIN_FLIGHT_ALT = 25
MIN_FLIGHT_SPEED = 12   # m/s kilitlenme ve intikal alt limiti
MAX_FLIGHT_SPEED = 22  # m/s kilitlenme ve intikal üst limiti
YOLO_LOCK_COMMAND_INTERVAL = 0.1  # lock-on loop do_reposition command interval, in seconds
SUITABLE_HEADING_DIFFERENCE = 360 # degrees for a suitable target to go to
FOV_ANGLE = 360 # düşman görüş alanında mı kontrolü yaparken kullanılacak görüş alanı açısı


TCP_PORT = 5555  # flight_control_v18.py bu porta bağlanır

# ══════════════════════════════════════════════════════════════════════════════
#  SAHA SINIRI (FENCE) — sunucu /api/fences HİÇBİR ZAMAN VERMEZ (yarışmada yok)
#
#  HSS kaçınması (gorev_hss.py) ve QR dalış rotası (gorev_qr.py) saha sınırına
#  göre hesap yaptığı için fence MUTLAKA bir kaynaktan gelmeli. Fence verisi
#  SADECE udp_sanal_servolar["FENCE_LIST"] üzerinden akar (sunucudan asla
#  çekilmez). İki besleme yolu, BİRLİKTE de kullanılabilirler (arayüz önceliklidir):
#
#   1) KODDAN ELLE (bu dosya) — MANUEL_FENCE_AKTIF=True + aşağıya sahanın
#      köşe koordinatlarını yaz. Program açılışında (gorev_haberlesme.baslat)
#      udp_sanal_servolar["FENCE_LIST"]'e otomatik yüklenir; arayüz veri
#      gönderene kadar bunu kullanır.
#   2) ARAYÜZDEN CANLI — YKİ paneli sahayı çizip UDP (localhost:UDP_RECEIVE_
#      DATA_PORT_LOCALHOST) ile udp_sanal_servolar formatında "FENCE_LIST"
#      anahtarını gönderir. Geldiği an koddaki değerin ÜZERİNE YAZAR
#      (bkz. gorev_haberlesme.listen_udp_localhost).
#
#  Biçim: her poligon için "points" = [[enlem, boylam], [enlem, boylam], ...]
#  (halka otomatik kapatılır, saat yönü önemsiz). Birden çok poligon (örn. ayrı
#  bir yasak bölge) desteklenir — listeye ikinci bir {"points": [...]} eklemen yeterli.
# ══════════════════════════════════════════════════════════════════════════════
MANUEL_FENCE_AKTIF = True   # False yaparsan koddaki liste YOK sayılır, sadece arayüz beslenir
MANUEL_FENCE_LIST = [
    {"points": [
        [37.98334, 41.82996],   # ← YARIŞMA ALANI köşe koordinatlarıyla DEĞİŞTİR
        [37.97689, 41.83277],
        [37.98194, 41.84914],
        [37.98813, 41.84535],
    ]},
]

HEDEF_MERKEZ_X_SERVO = 14
HEDEF_MERKEZ_Y_SERVO = 13
HEDEF_YUKSEKLIK_SERVO = 12
HEDEF_GENISLIK_SERVO = 11

UDP_DATA_IP_YKI    = "192.168.1.60"  # YKI - Local Yapma!
UDP_DATA_IP_JETSON = "192.168.1.12"  # Jetson

UDP_DATA_PORT = 5009
UDP_SEND_DATA_PORT_LOCALHOST = 37004
UDP_RECEIVE_DATA_PORT_LOCALHOST = 37003

AUTONOMOUS_MODES = {
    # servera otonom bilgisi gönderilirken otonom olarak değerlendirilecek tüm modlar:
    "AUTO", "GUIDED", "RTL", "LOITER", "CIRCLE", "LAND", "TAKEOFF"
}

SEND_PERIOD = 1.0  # 1 Hz hedef
HEARTBEAT_TIMEOUT_S = 3.0  # bu süre HEARTBEAT gelmezse bağlantı KOPMUŞ sayılır (~3 kayıp hb)

GRAVITY = 9.81

# ── Mini Talon V-Tail fiziksel limitleri (hunter_profile değerleri) ───────────
ROLL_MAX = 35.0    # derece — kıstırma (cornering) dönüş yarıçapı hesabı için

# ── AŞAMA 1: anlık irtifa kapısı ──────────────────────────────────────────────
#  Yarışma DQ sınırları 30..200 m. Uçuş zarfımız MIN_FLIGHT_ALT..MAX_FLIGHT_ALT.
#  Kenarlara güvenlik payı bırakıp seçim bandını daraltıyoruz. Bu kapıya takılan
#  düşman O KARE skora girmez ama KALICI değildir; 100 m'ye inerse geri döner.
TARGET_ALT_LOW_MARGIN  = 15.0   # m — MIN_FLIGHT_ALT üstüne pay
TARGET_ALT_HIGH_MARGIN = 10.0   # m — MAX_FLIGHT_ALT altına pay
TARGET_ALT_LOW  = MIN_FLIGHT_ALT + TARGET_ALT_LOW_MARGIN    # 25 + 15 = 40
TARGET_ALT_HIGH = MAX_FLIGHT_ALT - TARGET_ALT_HIGH_MARGIN   # 200 - 10 = 190

# ── AŞAMA 2: blacklist yaşanabilirlik eşikleri ────────────────────────────────
BL_HARD_FAST_RATIO = 1.25          # MAX_FLIGHT_SPEED*1.25 üstü → kıstırmayla bile yakalanamaz
BL_SLOW_RATIO      = 1.0           # MIN_FLIGHT_SPEED*1.0  altı → çok yavaş, overshoot
BL_CLOSING_NEG_THRESH = -1.5       # m/s — kapanma hızı bunun altıysa "uzaklaşıyor"
BL_REL_SPEED_THRESH   = 8.0        # m/s — ortalama göreli hız bunun üstüyse "sprint kaçış"
BL_BEARING_THRESH     = 50.0       # derece — |rel_bearing| bunun üstüyse "FOV kötü"
BL_CONFIRM_STEPS      = 5          # ardışık kötü adım sayısı → KALICI blacklist
BL_ROLL_EPS_DEG       = 5.0        # |roll| bunun altıysa düşman "düz uçuyor" sayılır

# ── KALICI karar emniyetleri (yanlış/erken blacklist'i önler) ─────────────────
#  Blacklist KALICI olduğu için, hatalı tek bir kare bir hedefi yarış boyu
#  kaybettirir. Bu yüzden kalıcı karar için ÜÇ koşul birden gerekir:
#    1) yeterli GEÇERLİ gözlem (ısınma)  2) yeterli ardışık kötü kare
#    3) bu kötü durumun gerçek bir SÜRE boyunca da sürmesi
#  Ayrıca SLOW/FAST kararı anlık hız yerine son gözlemlerin MEDYANINA bakar.
BL_MIN_OBSERVATIONS   = 8          # KALICI karar öncesi gereken min. geçerli gözlem (ısınma)
BL_CONFIRM_SECONDS    = 2.0        # kötü streak bu kadar saniye de SÜRMELİ (kare sayısı tek başına yetmez)
BL_MIN_VALID_SPEED    = 0.1        # m/s — bunun altı/NaN "veri yok" sayılır, SLOW tetiklemez

# ── İntikal KİNEMATİK (frenleme) hız yasası ───────────────────────────────────
#  d_lock'a v_e+1 ile FRENLENEBİLİR varış için karekök profili:
#     v_cmd = enemy_speed + sqrt(1 + 2·INTIKAL_DECEL·(d - d_lock))
#  INTIKAL_DECEL eğriyi şekillendiren yavaşlama (m/s²). Uçağın GERÇEK frenleme
#  kapasitesinin ALTINDA seçilir → uçakta her zaman artta fren payı kalır,
#  d_lock'a hızlı (frenlenemez) varıp düşmanı geçme riski OLMAZ.
#  INTIKAL_ACCEL komutun saniyede en fazla ne kadar ARTABİLECEĞİ (yumuşatma).
INTIKAL_DECEL = 1.2     # m/s² — eğri yavaşlaması (gerçek decel'in ALTINDA tut!)
TUNING_FACTOR = 0.0015  # Eğri şekillendirme katsayısı (İçe doğru curve için)
TUNING_POWER = 1.8      # Eğrinin dikliğini/şeklini belirleyen kuvvet (dinamik)
INTIKAL_NEG_TUNING_FACTOR = 0.15   # m/s per m — YAKIN tarafta geri çekilme katsayısı (uzak taraftan 100x dik)
INTIKAL_NEG_TUNING_POWER = 1.0     # YAKIN tarafta doğrusal — küçük |rem|'de bile anlamlı fark üretir
INTIKAL_ACCEL = 4.0     # m/s² — komut artış slew sınırı
INTIKAL_SPEED_OFFSET = 1.0 # m/s — kilitlenme mesafesindeki ek hız fazlası (yakalama payı)

# Model ve kayıt dosyaları
import os
_KOD_DIZINI  = os.path.dirname(os.path.abspath(__file__))          # ykiYazılım/
_VERI_DIZINI = os.path.dirname(_KOD_DIZINI)                        # bir üst klasör

# Model ve CSV bir üst klasörde (eski kodla ortak kullanılıyor, 24 MB kopyalanmasın).
# Aynı klasöre taşınırlarsa buradaki _VERI_DIZINI → _KOD_DIZINI yapılır.
MODEL_PATH    = os.path.join(_VERI_DIZINI, "model_engagement_xgb.json")   # kaynak satır 2497
BLACKLIST_CSV = os.path.join(_VERI_DIZINI, "blacklist_events.csv")        # kaynak satır 2526


# ══════════════════════════════════════════════════════════════════════════════
#  AYARLARI KÜTÜPHANELERE DAĞIT
#  Kütüphaneler bu dosyayı import edemez (döngü olurdu) → biz onlara basarız.
# ══════════════════════════════════════════════════════════════════════════════
# ==============================================================================

_KUTUPHANELER = (
    yardimci_araclar,
    gorev_haberlesme,
    pixhawk,
    sunucu_haberlesme,
    gorev_hedef_secim,
    gorev_intikal,
    gorev_qr,
    gorev_hss,
)


def ayarlari_dagit(sessiz=False):
    """Büyük harfli tüm parametreleri kütüphanelere basar (thread'lerden ÖNCE)."""
    sabitler = {ad: deger for ad, deger in globals().items()
                if ad.isupper() and not ad.startswith("_")}
    for modul in _KUTUPHANELER:
        for ad, deger in sabitler.items():
            setattr(modul, ad, deger)
    if not sessiz:
        print(f"       Sunucu : {URL}   (takım {TAKIM_NO})")
        print(f"       MAVLink: {MAVLINK_CONNECTION}")
        print(f"       Jetson : {UDP_DATA_IP_JETSON}:{UDP_DATA_PORT}   TCP panel: :{TCP_PORT}")
        print(f"       İrtifa : {MIN_FLIGHT_ALT}..{MAX_FLIGHT_ALT} m   "
              f"Hız: {MIN_FLIGHT_SPEED}..{MAX_FLIGHT_SPEED} m/s")
    return sabitler


# Import anında dağıt: "import anafarta" diyen her test scripti hazır bulur.
ayarlari_dagit(sessiz=True)
gorev_qr.kur()          # QRParams parametreler basıldıktan SONRA kurulur


# ── MOD dağıtıcı (kaynak 3298–3413) ───────────────────────────────────
def main_mission_loop(vehicle):

    print("main_mission_loop thread başladı")
    

    def _pf(name, default):                 # parametreyi uçaktan oku, okunamazsa varsayılan
        v = pixhawk.get_parameter_value(vehicle, name)
        return float(v) if v and float(v) > 0 else default
    airspeed_min = _pf("AIRSPEED_MIN", MIN_FLIGHT_SPEED)
    airspeed_max = _pf("AIRSPEED_MAX", MAX_FLIGHT_SPEED)
    print(f"[QR] Airspeed {airspeed_min:.1f}..{airspeed_max:.1f} m/s")

    # YOLO devir mesafesi mission planner'dan (param). Yoksa LOCK_DISTANCE=70 default.
    # NOT: "LOCK_DIST" yerine Mission Planner'da kullanacağın param adını yaz.
    lock_dist = _pf("LOCK_DIST", LOCK_DISTANCE)
    print(f"[INTIKAL] YOLO devir mesafesi (d_lock) = {lock_dist:.1f} m")

    _last_logged_mod = -1   # MOD değişikliklerini izle
    _last_mod_log_time = 0  # Periyodik MOD logu
    _panel_wait_notice = False


    while True:
        try:
            if not gorev_haberlesme.panel_mod_synced.is_set():
                # Restart penceresi: panelden GERÇEK MOD gelmeden varsayılan MOD 4'e göre
                # eylem yapma (restart'ın kendi kendine AUTO/set_current basması önlenir).
                if not _panel_wait_notice:
                    _panel_wait_notice = True
                    print("[MOD] panelden MOD bekleniyor → mod eylemleri askıda (restart güvenliği)")
                time.sleep(0.5)
                continue

            mod = gorev_haberlesme.udp_sanal_servolar.get("MOD_MESAJI", 0)
            # _last_logged_mod GÜNCELLENMEDEN önce edge flag'lerini al
            qr_entry_edge    = (mod == 2 and _last_logged_mod != 2)   # MOD 2'ye yeni girildi
            standby_entry    = (mod == 4 and _last_logged_mod != 4)   # MOD 4'e (STANDBY) yeni girildi

            # ── MOD değişikliği logu ─────────────────────────────────────────
            if mod != _last_logged_mod:
                _mod_names = {0: "İNTİKAL", 1: "YOLO", 2: "QR/Kamikaze", 3: "HSS", 4: "STANDBY"}
                print(f"\n{'='*50}")
                print(f"MOD DEĞİŞTİ: {_last_logged_mod} → {mod} ({_mod_names.get(mod, '?')})")
                print(f"{'='*50}")
                _last_logged_mod = mod

            # ── Periyodik MOD durumu (her 30 saniyede bir) ───────────────────
            now = time.time()
            if now - _last_mod_log_time > 30.0:
                _last_mod_log_time = now
                print(f" MOD={mod}")


            # ──────────────────────────────────────────────────────────────────
            # MOD 0: STANDBY — sadece 2→0 geçişinde QR hazırlık bayraklarını temizle
            # ──────────────────────────────────────────────────────────────────
            if mod == 0 or mod == 1:
                gorev_intikal.run_intikal_mission(vehicle, airspeed_max, lock_dist)

            # ── MOD 2 = QR KAMİKAZE GÖREVİ ────────────────────────────────────
            elif mod == 2:
                if qr_entry_edge:
                    # current_wp_seq açılışta henüz gelmemiş olabilir (-1) → kısa bekle ki
                    # süren dalış yanlışlıkla koparılmasın (YKI restart senaryosu).
                    _t0 = time.time()
                    while pixhawk.current_wp_seq < 0 and time.time() - _t0 < 3.0:
                        time.sleep(0.2)
                    base = gorev_haberlesme.qr_base()
                    if base is None:
                        print("[QR] MOD-2 girişi: STANDBY_WAYPOINT gelmedi → set_current/AUTO atlandı")
                    elif base < pixhawk.current_wp_seq <= base + 5:   # B+1..B+5: dalış/düz çıkış uçuluyor
                        # YKI yeniden başlamış → süren dalışı set_current(B) ile KOPARMA;
                        # uçak görev sonunda DO_JUMP ile kendisi standby'a döner.
                        print(f"[QR] MOD-2 girişi: dalış sürüyor (wp{pixhawk.current_wp_seq}) → set_current/AUTO atlandı")
                    else:
                        for _ in range(3):   # standby loiter'a konumlan (taban), sonra AUTO
                            vehicle.mav.mission_set_current_send(
                                vehicle.target_system, vehicle.target_component, base)
                            time.sleep(0.05)
                        pixhawk.set_mode(vehicle, "AUTO", wait=False)
                        print(f"[QR] MOD-2 girişi → MISSION_SET_CURRENT({base}) + AUTO")
                # run_qr_mission edge'e BAĞLI DEĞİL: mod≠2 olana dek zaten bloklar; içeride
                # çökerse dış except yakalar, mod hâlâ 2 ise burada YENİDEN girilir (zombi MOD-2 yok).
                gorev_qr.run_qr_mission(vehicle)
                time.sleep(0.5)
                continue

            # ──────────────────────────────────────────────────────────────────
            # MOD 3: HSS KAÇINMA — AVCI uçağı HSS'den kaçınır
            # ──────────────────────────────────────────────────────────────────
            if mod == 3:
                gorev_hss.hss_avoidance_step(vehicle)
                time.sleep(0.1)
                continue  # diğer modların işlenmesini engelle
            
            if mod == 4:
                # ── STANDBY: yalnızca YENİ GİRİŞTE AUTO + waypoint set ──
                if standby_entry:
                    if not pixhawk.is_armed():
                        print("[MOD GÜVENLİĞİ] İHA ARMED değil → STANDBY AUTO/waypoint atlandı")
                    else:
                        pixhawk.set_mode(vehicle, "AUTO", wait=False)
                        wp = int(gorev_haberlesme.udp_sanal_servolar.get("STANDBY_WAYPOINT", -1))
                        if wp >= 0:
                            pixhawk.set_mission_current(vehicle, wp)
                            print(f"🛑 [STANDBY] AUTO moda geçildi + MISSION_SET_CURRENT({wp})")
                        else:
                            print(f"🛑 [STANDBY] AUTO moda geçildi (waypoint set edilmedi)")
                time.sleep(1)
                continue
            time.sleep(0.2)
                        
        except Exception as e:
            print(f"main_mission_loop dış döngü hatası: {e}")
            time.sleep(1)


# ── Giriş noktası (kaynak 3823–3894) ──────────────────────────────────

if __name__ == "__main__":
    print("\n" + "="*60)
    print(" ANAFARTA GÖREV SİSTEMİ")
    print("="*60)

    ayarlari_dagit()          # import anında sessizce yapıldı; burada görünür olsun diye
    print("="*60 + "\n")

    # Uçağa bağlan
    vehicle = pixhawk.connect_vehicle()
    pixhawk.arac_bagla(vehicle)          # avci.batarya() / avci.mod() için
    gorev_haberlesme.baslat(vehicle)     # TCP panel handler'ı için

    # Görev modüllerini panele tanıt
    gorev_haberlesme.modulleri_bagla(
        pixhawk=pixhawk,
        gorev_hss=gorev_hss,
        gorev_qr=gorev_qr,
        gorev_hedef_secim=gorev_hedef_secim,
        gorev_intikal=gorev_intikal,
        sunucu_haberlesme=sunucu_haberlesme,
    )
    gorev_haberlesme.parametre_kaydet("hss",   gorev_hss.hss_params)
    gorev_haberlesme.parametre_kaydet("qr",    gorev_qr.qr_params)
    gorev_haberlesme.parametre_kaydet("hedef", gorev_hedef_secim.blacklist)

    # Önceki mission'dan kalan hedeflerin blacklist'te kalmaması için her zaman başlangıçta temizle
    n = gorev_hedef_secim.blacklist.clear(wipe_log=True)
    print(f" Başlangıçta blacklist temizlendi → {n} hedef silindi, CSV sıfırlandı.\n")

    # Sunucuya giriş
    ok = False
    while not ok:
        ok = sunucu_haberlesme.giris_yap()
        if not ok:
            print("sunucuya giriş başarısız")
            time.sleep(1)
    print("sunucuya giriş yapıldı")

    # Rakip seçim modelini BİR KEZ yükle
    gorev_hedef_secim.model_yukle(switch_margin=0.08)

    # Thread'leri başlat
    threads = [
        threading.Thread(target=pixhawk.receive_telemetry_from_uav,     args=(vehicle,), daemon=True),
        threading.Thread(target=main_mission_loop,                      args=(vehicle,), daemon=True),
        threading.Thread(target=gorev_qr.qr_plan_watcher,               daemon=True),  # QR plan yayını (MOD'dan bağımsız)
        threading.Thread(target=sunucu_haberlesme.send_telemetry_to_server, args=(vehicle,), daemon=True),
        threading.Thread(target=sunucu_haberlesme.fetch_hss,            daemon=True),  # HSS + Fence
        threading.Thread(target=gorev_haberlesme.listen_udp_port,       daemon=True),  # UDP ← Jetson (MOD primer)
        threading.Thread(target=gorev_haberlesme.listen_udp_localhost,  daemon=True),
        threading.Thread(target=gorev_haberlesme.udp_send_data,         args=(20,), daemon=True),
        threading.Thread(target=gorev_haberlesme.udp_send_data_localhost, args=(20,), daemon=True),
        threading.Thread(target=gorev_haberlesme.tcp_server_worker,     daemon=True),  # TCP ← flight_control GUI
    ]
    for t in threads:
        t.start()

    print(" Tüm thread'ler aktif")

    print(f"TCP Port: {TCP_PORT}")
    print(f"UDP localhost:{UDP_RECEIVE_DATA_PORT_LOCALHOST} ")
    print(f"MOD 0=İNTİKAL | MOD 1=YOLO | MOD 2=QR/Kamikaze | MOD 3=HSS KAÇINMA | MOD 4=STANDBY")
    print(f"")
    
    

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nKullanıcı tarafından program sonlandırıldı.")
