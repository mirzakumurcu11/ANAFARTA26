"""
sunucu_haberlesme.py — TEKNOFEST yarışma sunucusu ile haberleşme.
SIHA_Haberlesme_Dokumani_2025 ile birebir eşleşir:

  §5  POST /api/giris              → giris_yap()
  §7  POST /api/telemetri_gonder   → giden.telemetri_gonder()
  §8  POST /api/kilitlenme_bilgisi → giden.kilitlenme_gonder()
  §9  POST /api/kamikaze_bilgisi   → giden.kamikaze_gonder()
  §10 GET  /api/qr_koordinati      → gelen.qr_koordinati_al()
  §11 GET  /api/hss_koordinatlari  → gelen.hss_koordinatlari_al()

Giden = gönderdiğimiz, Gelen = aldığımız. Tekil örnekler: giden, gelen.
İç haberleşme (panel/Jetson/arayüz) gorev_haberlesme.py'dadır.

HAKEM HABERLEŞME TESTİ (pixhawk gerekmez):
    import anafarta, sunucu_haberlesme as s
    s.giris_yap()
    s.telemetri_dongusu(s.giden.sahte_telemetri_paketi)

anafarta.py'dan gelen parametreler: URL, TAKIM_NO, TAKIM_KADI, TAKIM_SIFRE,
SEND_PERIOD
"""

import math
import threading
import time
from datetime import datetime, timezone

import requests

import gorev_haberlesme
import pixhawk


# ── ÇALIŞMA ANI DURUMU (parametre DEĞİL — sunucudan gelir / akış sırasında değişir) ───
SESSION = requests.Session()   # kaynak satır 58 — tüm isteklerde ortak oturum

TOKEN = "fake_token_123"       # kaynak satır 166 — giriş sonrası sunucudan gelir
last_sent_time = 0             # kaynak satır 167 — telemetri gönderim zamanlayıcı

_relogin_lock = threading.Lock()   # kaynak satır 1383
_last_relogin_ts = 0.0             # kaynak satır 1384


# ── YETKİ BAŞLIĞI VE POST YARDIMCISI   (kaynak satır 1762–1765, 402–409) ──────
def headers():
    return {"Authorization": f"Bearer {TOKEN}"} if TOKEN else {}


def spost(path, payload=None, **kw):
    # Tüm POST çağrılarına Authorization ekle
    hdr = kw.pop("headers", {})
    base = headers()  # -> {"Authorization": f"Bearer {TOKEN}"}  (TOKEN az önce sabitledik)
    if base:
        base.update(hdr)
        hdr = base
    return SESSION.post(f"{URL}{path}", json=payload, headers=hdr, timeout=5, **kw)

# ── DOKÜMAN §5 — OTURUM AÇMA   (kaynak satır 1345–1403) ───────────────────────
def login_to_server():
    global TAKIM_NO, TOKEN  # TOKEN'ı global olarak ekledik
    try:
        r = spost("/api/giris", {"kadi": TAKIM_KADI, "sifre": TAKIM_SIFRE})
        print("Giriş yanıtı:", r.status_code, r.text[:200])
        if r.status_code != 200:
            return False

        print("Cookies:", SESSION.cookies.get_dict())

        data = None
        try:
            data = r.json()
        except Exception:
            pass

        if isinstance(data, int):
            TAKIM_NO = data
        elif isinstance(data, dict):
            # Takım numarasını al
            if "takim_numarasi" in data:
                TAKIM_NO = int(data["takim_numarasi"])
            # SUNUCUDAN GELEN GERÇEK TOKEN'I AL VE KAYDET
            if "token" in data:
                TOKEN = data["token"]
                print(f" Token alındı: {TOKEN}")
        else:
            txt = (r.text or "").strip()
            if txt.isdigit():
                TAKIM_NO = int(txt)

        print(f" Login OK | takim_numarasi={TAKIM_NO}")
        return True
    except Exception as e:
        print("Giriş istisnası:", e)
        return False


_relogin_lock = threading.Lock()
_last_relogin_ts = 0.0

def server_relogin_throttled(interval_s=15.0):
    """Sunucu isteği hata verince EN FAZLA interval_s'de bir yeniden giriş dener.
    Birden çok thread (telemetri + fetch_hss) çağırabilir: kilit doluysa başka
    thread zaten deniyordur → sessizce geç. Başarıda TOKEN tazelenir."""
    global _last_relogin_ts
    if not _relogin_lock.acquire(blocking=False):
        return
    try:
        now = time.monotonic()
        if now - _last_relogin_ts < interval_s:
            return
        _last_relogin_ts = now
        print(" [SUNUCU] bağlantı hatası → yeniden giriş deneniyor...")
        if login_to_server():
            print(" [SUNUCU] yeniden giriş BAŞARILI")
    finally:
        _relogin_lock.release()


# ── DOKÜMAN §8 — KİLİTLENME BİLGİSİNİN GÖNDERİLMESİ   (kaynak satır 1504–1530) ───
#
# DÜZELTME NOTU (kritik hata giderildi):
#   Eskiden burada "if not gorev_haberlesme.kilitlenme_gonderildi:" diye bir bekçi
#   vardı. O bayrak İLK başarılı (200) gönderimden sonra bir daha ASLA False
#   olmadığı için, aynı uçuş içinde yapılan 2., 3., ... kilitlenmeler sessizce
#   hiç gönderilmiyordu (hata da vermiyordu — fonksiyon sadece hiçbir şey
#   yapmadan çıkıyordu). Tekillik/tekrar-göndermeme kontrolü artık ÇAĞIRAN
#   fonksiyonda (send_telemetry_to_server → last_lock_packet içerik karşılaştırması)
#   yapılıyor; bu fonksiyon SADECE "gönder" işini yapar, kendi başına bir
#   engelleme mantığı taşımaz.
def send_lock_notification(otonom):
    try:
        # Bitiş anını doğrudan sunucudan al (en doğrusu bu)
        end_obj = gorev_haberlesme.udp_sanal_servolar["KILITLENME_BITIS"]

        payload = {
            "kilitlenmeBitisZamani": end_obj,
            "otonom_kilitlenme": 1 if otonom else 0
        }

        #print(payload)

        r = spost("/api/kilitlenme_bilgisi", payload)
        if r.status_code == 200:
            print(f" Kilitlenme bildirildi | otonom={payload['otonom_kilitlenme']} | "
                  f"{end_obj['saat']}:{end_obj['dakika']}:{end_obj['saniye']}.{end_obj['milisaniye']}")
            return True
        else:
            print(f" Kilitlenme POST {r.status_code}: {r.text}")
            return False

    except Exception as e:
        print("Kilitlenme bildirimi hatası:", e)
        return False



# ── DOKÜMAN §7 — TELEMETRİ   (kaynak satır 1818–1956) ─────────────────────────
def send_telemetry_to_server(vehicle):
    global last_sent_time

    # DÜZELTME (kritik hata giderildi — "restart sonrası boş/bayat kilit paketi"):
    #   Jetson, bir kilitlenme tamamladığında KILITLENME_BITIS'i YAZAR ve o değeri
    #   bir daha SIFIRLAMADAN 20 Hz'de sürekli yayınlamaya devam eder (bu, Jetson
    #   tarafındaki "yeni kilit denemesi başlarken KILITLENME_BITIS sıfırlanır"
    #   düzeltmesiyle artık büyük ölçüde iyileştirildi — bkz. jetson_main.py).
    #   Buna rağmen YKİ süreci yeniden başlatıldığında, Jetson'ın o an yayında
    #   olan (yeni de olsa ESKİ de olsa) değerini "taban" olarak ALGILAYIP
    #   GÖNDERMEDEN benimsiyoruz. Böylece restart sonrası ilk gözlem asla
    #   sunucuya atılmaz — sadece GERÇEKTEN DEĞİŞEN (yeni bir kilitlenme
    #   olayına ait) bir sonraki değer gönderilir.
    #
    # DÜZELTME 2 (kritik hata giderildi — "ilk kilitlenme paketi gitmiyor"):
    #   Taban önceki halde İLK kez döngü içinde kilit_bitis DOLU görüldüğünde
    #   benimseniyordu. Taze bir başlangıçta (restart değil, normal açılış)
    #   KILITLENME_BITIS başlangıçta None'dır → bu satır hiç çalışmaz, taban
    #   hâlâ "benimsenmemiş" kalır. Sonra Jetson GERÇEK ilk kilitlenmeyi
    #   yazınca kod bunu yeni bir olay değil, taban sanıp SESSİZCE YUTUYORDU;
    #   yalnızca 2., 3., ... kilitlenmeler last_lock_packet'ten farklı olduğu
    #   için gönderiliyordu. Düzeltme: taban thread BAŞLARKEN, KILITLENME_BITIS
    #   o an ne ise (None dahil) ANINDA benimsenir — ayrı bir "ready" bayrağı
    #   yok. Restart senaryosunda Jetson'ın hâlâ yayında olan bayat değeri yine
    #   tabana girer (yutulur, doğru), ama taze açılışta taban None olduğundan
    #   Jetson'ın yazdığı GERÇEK ilk kilitlenme None'dan farklı sayılır ve
    #   hemen gönderilir.
    last_lock_packet = gorev_haberlesme.udp_sanal_servolar["KILITLENME_BITIS"]
    is_first_lock_check = True

    while True:
        # zaman kontrolü
        now_mon = time.monotonic()
        if now_mon - last_sent_time < SEND_PERIOD:
            time.sleep(0.01)        # CPU'yu yorma
            continue
        last_sent_time = now_mon

        # ihanın telemetri mesajları
        gps_msg = pixhawk.global_position_int_msg
        gps_raw = pixhawk.gps_raw_int_msg
        gps_time = pixhawk.system_time_msg
        att_msg = pixhawk.attitude_msg

        otonom = 1 if pixhawk.is_autonomous(vehicle) else 0

        batt = pixhawk.read_battery_percentage(vehicle)

        now = datetime.utcnow()

        if gps_time and gps_time.time_unix_usec > 0:
            unix_time = gps_time.time_unix_usec / 1_000_000
            now = datetime.fromtimestamp(unix_time, tz=timezone.utc)
        else:
            now = datetime.utcnow().replace(tzinfo=timezone.utc)
            print("GPS ZAMANI ALINAMADI:", now)

        # servera gönderilecek alanları doldur
        lat, lon, alt, _ = pixhawk.get_scaled_gps(gps_msg)
        alt = max(0.0, float(alt))  # negatifleri 0'a çek

        pitch_deg, roll_deg, yaw_deg = pixhawk.get_scaled_att(att_msg)
        pitch_deg = max(-90.0, min(90.0, float(pitch_deg)))
        roll_deg  = max(-90.0, min(90.0, float(roll_deg)))
        yaw_deg   = (float(yaw_deg) % 360.0 + 360.0) % 360.0  # 0..360 arası normalize

        # Hız: GPS_RAW.vel varsa ondan çek, yoksa 0
        if gps_raw and getattr(gps_raw, "vel", None) is not None and math.isfinite(gps_raw.vel):
            iha_hiz = gps_raw.vel / 100.0
        else:
            iha_hiz = 0.0
        iha_hiz = max(0.0, min(200.0, float(iha_hiz)))

        is_kilitlenme = gorev_haberlesme.udp_sanal_servolar["HEDEF_MERKEZ_X_SERVO"]

        iha_kilitlenme = 0
        hedef_merkez_x = 0
        hedef_merkez_y = 0
        hedef_genislik = 0
        hedef_yukseklik = 0

        if is_kilitlenme and is_kilitlenme != 0:
            iha_kilitlenme = 1
            hedef_merkez_x = gorev_haberlesme.udp_sanal_servolar["HEDEF_MERKEZ_X_SERVO"] - 800
            hedef_merkez_y = gorev_haberlesme.udp_sanal_servolar["HEDEF_MERKEZ_Y_SERVO"] - 800
            hedef_genislik = gorev_haberlesme.udp_sanal_servolar["HEDEF_GENISLIK_SERVO"] - 800
            hedef_yukseklik = gorev_haberlesme.udp_sanal_servolar["HEDEF_YUKSEKLIK_SERVO"] - 800

            #print("Kilitlenme sunucuya gönderildi.")
        kilit_bitis = gorev_haberlesme.udp_sanal_servolar["KILITLENME_BITIS"]
        
        if is_first_lock_check:
            if kilit_bitis is not None:
                last_lock_packet = kilit_bitis
                is_first_lock_check = False
        elif kilit_bitis and kilit_bitis != last_lock_packet:
            # Gerçekten YENİ/FARKLI bir kilitlenme olayı — her defasında gönder,
            # kaç tane olursa olsun (tekrar tekrar aynı değeri göndermeyi
            # last_lock_packet karşılaştırması zaten engelliyor).
            otonom = pixhawk.is_autonomous(vehicle)
            send_lock_notification(otonom)
            last_lock_packet = kilit_bitis
            

        telemetry = {
            "takim_numarasi": TAKIM_NO,
            "iha_enlem": lat,
            "iha_boylam": lon,
            "iha_irtifa": alt,
            "iha_dikilme": pitch_deg,
            "iha_yonelme": yaw_deg,
            "iha_yatis":  roll_deg,
            "iha_hiz":    iha_hiz,
            "iha_batarya": batt,
            "iha_otonom": otonom,
            "iha_kilitlenme": iha_kilitlenme,
            "hedef_merkez_X": hedef_merkez_x,
            "hedef_merkez_Y": hedef_merkez_y,
            "hedef_genislik": hedef_genislik,
            "hedef_yukseklik": hedef_yukseklik,
            "gps_saati": {
                "saat": now.hour,
                "dakika": now.minute,
                "saniye": now.second,
                "milisaniye": int(now.microsecond / 1000)
            }
        }

        # (Opsiyonel) Json Debug'ı (import json eksik olabilir)
        # print(json.dumps(telemetry, ensure_ascii=False, indent=2))

        try:
            r = spost("/api/telemetri_gonder", telemetry)
            
            # telemetri zamanı hız limiti
            if r.status_code == 400 and (r.text or "").strip() == "3":
                print(" Telemetri çok hızlı (2 Hz üstü). Periyodu büyüt.")
                continue

            # Diğer hataları görünür kıl
            if r.status_code >= 400:
                print("[ERROR] status:", r.status_code, "body:", (r.text or "")[:500])

            #if r.status_code == 200:
            #print(json.dumps(telemetry, indent=4, ensure_ascii=False))

            
            r.raise_for_status()
            pixhawk.avci.server_connected = True

            # düşmanları çek
            js = r.json() if r.content else {}
            enemies_server = js.get("konumBilgileri", [])

            # kendi ihamız bu listenin içindeyse filtreleme yap
            enemies_server = [e for e in enemies_server if e.get("takim_numarasi") != TAKIM_NO]

            with gorev_haberlesme.thread_lock:
                gorev_haberlesme.enemies = enemies_server

            # ── SUNUCU SAATİ → JETSON (10 sn'de bir, HAM olarak) ──────────────
            # YKİ kendi sistem saatine GÜVENMEZ; sunucudan gelen struct'ı
            # olduğu gibi udp_sanal_servolar["SERVER_TIME_STRUCT"] anahtarına
            # yazıyoruz. udp_send_data() bu sözlüğü zaten 20 Hz'de Jetson'a
            # yayınlıyor — burada ayrıca UDP göndermeye gerek yok.
            # Zaman kontrolü için time.monotonic() kullanılır (sistem saati DEĞİL).
            sunucu_saati = js.get("sunucusaati")
            # DEĞİŞİKLİK: terminale sunucu saati yazdırma işlemi iptal edildi.
            #print("sunucu saati")
            #print(sunucu_saati)
            if sunucu_saati:
                _now_mon = time.monotonic()
                _last_update = getattr(send_telemetry_to_server, "_last_update", 0.0)
                #if _now_mon - _last_update >= 10.0:
                send_telemetry_to_server._last_update = _now_mon
                with gorev_haberlesme.thread_lock:
                    gorev_haberlesme.udp_sanal_servolar["SERVER_TIME_STRUCT"] = sunucu_saati


        except Exception as e:
            print(" Telemetri/düşman çekme hatası:", e)
            pixhawk.avci.server_connected = False
            # Yeniden giriş SADECE gerçek kopuşta: yanıt yoksa (ağ/timeout) veya oturum
            # düşmüşse (401/403). Hız limiti (400) gibi HTTP hatalarında denenmez.
            _resp = getattr(e, "response", None)
            if _resp is None or _resp.status_code in (401, 403):
                server_relogin_throttled()
            # döngü açık kalsın:
            continue


# ── DOKÜMAN §11 — HSS KOORDİNATLARI   (kaynak satır 1958–1992) ────────────────
def fetch_hss():
    """HSS koordinatlarını sunucudan çeker.

    Fence (saha sınırı): sunucu HİÇBİR ZAMAN /api/fences vermiyor — bu yüzden
    burada fence ile ilgili KOD YOK. Saha sınırı tamamen udp_sanal_servolar
    ["FENCE_LIST"] üzerinden yürüyor: (a) gorev_haberlesme.baslat() açılışta
    koddaki MANUEL_FENCE_LIST'i yükler, (b) arayüz UDP ile "FENCE_LIST"
    gönderirse gorev_haberlesme.listen_udp_localhost() bunun üzerine yazar
    (arayüz her zaman önceliklidir). HSS (gorev_hss.py) ve QR
    (gorev_haberlesme._fetch_fence) doğrudan oradan okur.
    """
    while True:
        # HSS koordinatları her saniye çekilebilir
        try:
            hss = requests.get(f"{URL}/api/hss_koordinatlari", headers=headers(), timeout=2)
            if hss.status_code == 200:
                data = hss.json()
                with gorev_haberlesme.thread_lock:
                    gorev_haberlesme.hssler = data.get("hss_koordinat_bilgileri", [])
                    gorev_haberlesme.hss_aktif_flag = data.get("hss_aktif", len(gorev_haberlesme.hssler) > 0)
        except Exception as e:
            print(f"[ERROR] fetch_hss exception: {e}")

        time.sleep(1)




# ── DOKÜMAN §10 — QR KOORDİNATI   (kaynak satır 2344–2371) ────────────────────
def get_qr_cords_from_server():
    """
    Sunucudan QR kodunun enlem ve boylam koordinatlarını çeker.
    Başarısızlık durumunda yerel varsayılan koordinatları atar.
    """
    default_lat = 38.70129013
    default_lon = 27.45397528

    try:
        print("QR koordinatları sunucudan alınıyor...")
        r = requests.get(f"{URL}/api/qr_koordinati", headers=headers(), timeout=3)
        if r.status_code == 200:
            data = r.json()
            qr_lat = data.get("qrEnlem")
            qr_lon = data.get("qrBoylam")
            if qr_lat is not None and qr_lon is not None:
                with gorev_haberlesme.thread_lock:
                    gorev_haberlesme.udp_sanal_servolar["QR_COORDS"] = {
                        "QR_SOURCE": 2, "QR_LAT": float(qr_lat), "QR_LON": float(qr_lon)}
                print(f" Sunucudan QR Koordinatları çekildi: Enlem={qr_lat}, Boylam={qr_lon}")
                return
    except Exception as e:
        print(f"QR koordinatı sunucudan alınamadı, varsayılanlar kullanılacak: {e}")

    with gorev_haberlesme.thread_lock:
        gorev_haberlesme.udp_sanal_servolar["QR_COORDS"] = {
            "QR_SOURCE": 2, "QR_LAT": default_lat, "QR_LON": default_lon}
    print(f" Sabit varsayılan QR Koordinatları atandı: Enlem={default_lat}, Boylam={default_lon}")

# ── GİDEN — sunucuya GÖNDERDİĞİMİZ her şey   (doküman §7, §8, §9) ─────────────

class Giden:
    """Sunucuya gönderilen paketleri hazırlar ve gönderir.

    Paket biçimleri SIHA_Haberlesme_Dokumani_2025 §7.2, §8.1 ve §9.1 ile birebir.
    Uçak verisi pixhawk.avci'den okunur — bu sınıf pixhawk'a komut göndermez.
    """

    # ── DOKÜMAN §7.2 — TELEMETRİ PAKETİ ──────────────────────────────────────
    def telemetri_paketi(self, kilitlenme=None):
        """Gerçek uçak verisiyle doküman 7.2 formatında telemetri dict'i döner.

        kilitlenme: {"iha_kilitlenme","hedef_merkez_X","hedef_merkez_Y",
                     "hedef_genislik","hedef_yukseklik"} — verilmezse sıfırlanır.
        """
        a = pixhawk.avci
        k = kilitlenme or {}
        return {
            "takim_numarasi": TAKIM_NO,
            "iha_enlem":      a.enlem(),
            "iha_boylam":     a.boylam(),
            "iha_irtifa":     max(0.0, float(a.irtifa())),
            "iha_dikilme":    max(-90.0, min(90.0, float(a.dikilme()))),
            "iha_yonelme":    a.sapma(),
            "iha_yatis":      max(-90.0, min(90.0, float(a.yatis()))),
            "iha_hiz":        max(0.0, min(200.0, float(a.gps_surati()))),
            "iha_batarya":    a.batarya(),
            "iha_otonom":     a.otonom(),
            "iha_kilitlenme": k.get("iha_kilitlenme", 0),
            "hedef_merkez_X":  k.get("hedef_merkez_X", 0),
            "hedef_merkez_Y":  k.get("hedef_merkez_Y", 0),
            "hedef_genislik":  k.get("hedef_genislik", 0),
            "hedef_yukseklik": k.get("hedef_yukseklik", 0),
            "gps_saati":      self.gps_saati(),
        }

    def gps_saati(self):
        """Doküman §7.1 — gps_saati alanı. Uçaktan gelen SYSTEM_TIME (UTC+0)."""
        now = datetime.now(timezone.utc)
        st = pixhawk.system_time_msg
        if st and st.time_unix_usec > 0:
            now = datetime.fromtimestamp(st.time_unix_usec / 1_000_000, tz=timezone.utc)
        return {
            "saat":       now.hour,
            "dakika":     now.minute,
            "saniye":     now.second,
            "milisaniye": int(now.microsecond / 1000),
        }

    def kilitlenme_bilgisi(self):
        """Jetson'dan gelen kilitlenme servo değerlerini telemetri alanlarına çevirir.
        Kaynak satır 1866–1880'deki mantığın aynısı."""
        us = gorev_haberlesme.udp_sanal_servolar
        x = us.get("HEDEF_MERKEZ_X_SERVO", 0)
        if not x:
            return {"iha_kilitlenme": 0, "hedef_merkez_X": 0, "hedef_merkez_Y": 0,
                    "hedef_genislik": 0, "hedef_yukseklik": 0}
        return {
            "iha_kilitlenme":  1,
            "hedef_merkez_X":  us.get("HEDEF_MERKEZ_X_SERVO", 0) - 800,
            "hedef_merkez_Y":  us.get("HEDEF_MERKEZ_Y_SERVO", 0) - 800,
            "hedef_genislik":  us.get("HEDEF_GENISLIK_SERVO", 0) - 800,
            "hedef_yukseklik": us.get("HEDEF_YUKSEKLIK_SERVO", 0) - 800,
        }

    # ── DOKÜMAN §8.1 — KİLİTLENME PAKETİ ─────────────────────────────────────
    def kilitlenme_paketi(self, bitis_zamani, otonom):
        return {
            "kilitlenmeBitisZamani": bitis_zamani,
            "otonom_kilitlenme": 1 if otonom else 0,
        }

    # ── DOKÜMAN §9.1 — KAMİKAZE PAKETİ ───────────────────────────────────────
    def kamikaze_paketi(self, baslangic_zamani, bitis_zamani, qr_metni):
        return {
            "kamikazeBaslangicZamani": baslangic_zamani,
            "kamikazeBitisZamani":     bitis_zamani,
            "qrMetni":                 qr_metni,
        }

    # ── GÖNDERME ─────────────────────────────────────────────────────────────
    def telemetri_gonder(self, paket=None):
        """Doküman §7 — POST /api/telemetri_gonder. requests.Response döner."""
        return spost("/api/telemetri_gonder",
                     paket if paket is not None else self.telemetri_paketi())

    def kilitlenme_gonder(self, bitis_zamani, otonom):
        """Doküman §8 — POST /api/kilitlenme_bilgisi."""
        return spost("/api/kilitlenme_bilgisi", self.kilitlenme_paketi(bitis_zamani, otonom))

    def kamikaze_gonder(self, baslangic_zamani, bitis_zamani, qr_metni):
        """Doküman §9 — POST /api/kamikaze_bilgisi."""
        return spost("/api/kamikaze_bilgisi",
                     self.kamikaze_paketi(baslangic_zamani, bitis_zamani, qr_metni))

    # ── HABERLEŞME TESTİ İÇİN SAHTE VERİ (uçak gerekmez) ─────────────────────
    def sahte_telemetri_paketi(self):
        """Pixhawk olmadan doküman 7.2 formatında geçerli paket üretir.
        Değerler dokümandaki örnek aralıklar içindedir."""
        p = self.telemetri_paketi()
        p.update({
            "iha_enlem": 41.508775, "iha_boylam": 36.118335, "iha_irtifa": 38,
            "iha_dikilme": 7, "iha_yonelme": 210, "iha_yatis": -30,
            "iha_hiz": 28, "iha_batarya": 50, "iha_otonom": 1,
        })
        return p


# ── GELEN — sunucudan ALDIĞIMIZ her şey   (doküman §7.3, §10, §11) ────────────

class Gelen:
    """Sunucudan alınan verileri tutar ve çeker.

    Alınan veriler ayrıca gorev_haberlesme'deki ortak tahtaya da yazılır ki
    görev modülleri (HSS, QR, intikal) sunucuyu hiç tanımadan okuyabilsin.
    """

    def __init__(self):
        self.sunucu_saati   = None   # doküman §7.3 / §11.1 — {"gun","saat",...}
        self.dusmanlar      = []     # doküman §7.3 — konumBilgileri
        self.hss_bolgeleri  = []     # doküman §11.1 — hss_koordinat_bilgileri
        self.hss_aktif      = False
        self.qr_enlem       = None   # doküman §10.1 — qrEnlem
        self.qr_boylam      = None   # doküman §10.1 — qrBoylam

    # ── DOKÜMAN §7.3 — TELEMETRİ CEVABI ──────────────────────────────────────
    def telemetri_cevabi_isle(self, js):
        """Telemetri POST cevabından sunucu saatini ve diğer hava araçlarını alır."""
        self.sunucu_saati = js.get("sunucusaati")
        self.dusmanlar = [e for e in js.get("konumBilgileri", [])
                          if e.get("takim_numarasi") != TAKIM_NO]
        return self.dusmanlar

    # ── DOKÜMAN §10 — QR KOORDİNATI ──────────────────────────────────────────
    def qr_koordinati_al(self):
        """GET /api/qr_koordinati → (enlem, boylam)."""
        r = requests.get(f"{URL}/api/qr_koordinati", headers=headers(), timeout=3)
        r.raise_for_status()
        d = r.json()
        self.qr_enlem  = d.get("qrEnlem")
        self.qr_boylam = d.get("qrBoylam")
        return self.qr_enlem, self.qr_boylam

    # ── DOKÜMAN §11 — HSS KOORDİNATLARI ──────────────────────────────────────
    def hss_koordinatlari_al(self):
        """GET /api/hss_koordinatlari → HSS listesi.
        Hakem duyurusu yoksa BOŞ liste döner (doküman §11'e uygun)."""
        r = requests.get(f"{URL}/api/hss_koordinatlari", headers=headers(), timeout=3)
        r.raise_for_status()
        d = r.json()
        self.sunucu_saati  = d.get("sunucusaati", self.sunucu_saati)
        self.hss_bolgeleri = d.get("hss_koordinat_bilgileri", [])
        self.hss_aktif     = d.get("hss_aktif", len(self.hss_bolgeleri) > 0)
        return self.hss_bolgeleri

    # NOT — SAHA SINIRI: sunucu hiçbir zaman /api/fences vermiyor, bu yüzden buradan
    # KALDIRILDI. Fence artık udp_sanal_servolar["FENCE_LIST"] üzerinden yürüyor —
    # bkz. gorev_haberlesme.baslat() (koddan manuel) ve
    # gorev_haberlesme.listen_udp_localhost() (arayüzden UDP, öncelikli).

    def ozet(self):
        return {
            "sunucu_saati":   self.sunucu_saati,
            "dusman_sayisi":  len(self.dusmanlar),
            "hss_sayisi":     len(self.hss_bolgeleri),
            "hss_aktif":      self.hss_aktif,
            "qr":             (self.qr_enlem, self.qr_boylam),
        }


giden = Giden()      # hazır tanımlı tekil örnek
gelen = Gelen()      # hazır tanımlı tekil örnek


# ── KISAYOLLAR — doküman diliyle modül seviyesi çağrılar ──────────────────────

def giris_yap():
    """Doküman §5 — POST /api/giris. Başarılıysa True."""
    return login_to_server()


def telemetri_dongusu(veri_saglayici=None, periyot=None):
    """Doküman §7 — belirtilen periyotta telemetri gönderir (varsayılan 1 Hz).

    veri_saglayici(): doküman 7.2 formatında dict döndüren fonksiyon.
        • Uçuşta : giden.telemetri_paketi
        • Testte : giden.sahte_telemetri_paketi   (pixhawk GEREKMEZ)

    Uçuşta kullanılan asıl thread send_telemetry_to_server()'dır;
    bu fonksiyon haberleşme testi ve bağımsız kullanım içindir.
    """
    saglayici = veri_saglayici or giden.telemetri_paketi
    p = periyot if periyot is not None else SEND_PERIOD
    while True:
        try:
            r = giden.telemetri_gonder(saglayici())
            if r.status_code == 400 and (r.text or "").strip() == "3":
                print(" Telemetri çok hızlı (2 Hz üstü). Periyodu büyüt.")
            elif r.status_code >= 400:
                print(f"[HATA] telemetri {r.status_code}: {(r.text or '')[:200]}")
            else:
                js = r.json() if r.content else {}
                gelen.telemetri_cevabi_isle(js)
                # DEĞİŞİKLİK: terminale sunucu saati yazdırma işlemi iptal edildi (sunucusaati alanı çıkarıldı).
                print(f" telemetri OK | {len(gelen.dusmanlar)} rakip")
        except Exception as e:
            print(" Telemetri hatası:", e)
        time.sleep(p)
