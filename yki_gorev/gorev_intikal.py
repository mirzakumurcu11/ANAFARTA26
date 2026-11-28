"""
gorev_intikal.py — intikal ve kilitlenme (MOD 0/1).   SAHİBİ: Kilitlenmeci

  • intikal_speed_profile : mesafeye göre komut hızı — SAF, uçak gerekmez
  • get_turn_direction    : dönüş yönü — SAF
  • run_intikal_mission   : MOD 0/1 görev döngüsü — uçak/SITL ister

Kilitlenme fazı bu dosyanın içindedir; kilitlenme paketini sunucuya
gönderme işini sunucu_haberlesme üstlenir.

DİKKAT: TUNING_FACTOR, TUNING_POWER, INTIKAL_DECEL, INTIKAL_ACCEL,
INTIKAL_SPEED_OFFSET panelden TCP SET ile UÇUŞ SIRASINDA değişir.
`gorev_intikal.TUNING_FACTOR` şeklinde okuyun, from-import etmeyin.

anafarta.py'dan gelen parametreler: LOCK_DISTANCE, YOLO_PROJECT_DISTANCE,
MIN/MAX_FLIGHT_ALT, MIN/MAX_FLIGHT_SPEED, YOLO_LOCK_COMMAND_INTERVAL, FOV_ANGLE,
MIN_INTIKAL_DISTANCE, INTIKAL_TIMER, INTIKAL_* / TUNING_*
"""

import math
import time

import gorev_haberlesme
import gorev_hedef_secim
import pixhawk
import sunucu_haberlesme
from pymavlink import mavutil

# Saf fonksiyonlar — yeniden atanmadıkları için doğrudan import güvenli.
from yardimci_araclar import (
    project_gps, is_in_fov, is_heading_suitable, get_distance_meters,
    clamp, bearing_to_target, get_offset_location_xy, get_offset_location_forward,
)


# ── DÖNÜŞ YÖNÜ KARARI   (kaynak satır 1494–1502) — SAF, uçak gerekmez ─────────
def get_turn_direction(own_lat, own_lon, own_heading, enemy_lat, enemy_lon):
    target_bearing = bearing_to_target(own_lat, own_lon, enemy_lat, enemy_lon)
    delta = (target_bearing - own_heading + 360) % 360  # normalize between 0-360

    if delta < 180:
        return 1
    else:
        return 0

# ── DİNAMİK YAVAŞLAMA HESABI ──
def calculate_dynamic_d_lock(eq_distance):
    """
    Kullanıcının girdiği eşitleme mesafesine (eq_distance) göre d_lock hesaplar.
    Uçak tam eq_distance'da düşman hızına eşitlenir (ofset dikkate alınarak).
    Bu sayede intikal_speed_profile fonksiyonu bozulmadan hedeflenen mesafede frenleme yapılır.
    """
    offset = float(gorev_haberlesme.udp_sanal_servolar.get("INTIKAL_SPEED_OFFSET", 1.0))
    k_neg = float(gorev_haberlesme.udp_sanal_servolar.get("INTIKAL_NEG_TUNING_FACTOR", 0.15))
    p_neg = float(gorev_haberlesme.udp_sanal_servolar.get("INTIKAL_NEG_TUNING_POWER", 1.0))
    
    if k_neg == 0 or p_neg == 0 or offset <= 0:
        return eq_distance
        
    d_lock = eq_distance + (offset / k_neg) ** (1.0 / p_neg)
    return d_lock

# ── İNTİKAL HIZ PROFİLİ + GÖREV DÖNGÜSÜ   (kaynak satır 2966–3296) ────────────
def intikal_speed_profile(distance, enemy_speed, d_lock=None):
    if d_lock is None:
        d_lock = float(gorev_haberlesme.udp_sanal_servolar.get("LOCK_DISTANCE", 70.0))
    rem = distance - d_lock                                 # + uzak, - yakın, 0 tam d_lock
    if rem >= 0:
        _k = float(gorev_haberlesme.udp_sanal_servolar.get("INTIKAL_TUNING_FACTOR", 0.0015))
        _p = float(gorev_haberlesme.udp_sanal_servolar.get("INTIKAL_TUNING_POWER", 1.8))
        v_adjust = _k * (rem ** _p)
    else:
        _k_neg = float(gorev_haberlesme.udp_sanal_servolar.get("INTIKAL_NEG_TUNING_FACTOR", 0.15))
        _p_neg = float(gorev_haberlesme.udp_sanal_servolar.get("INTIKAL_NEG_TUNING_POWER", 1.0))
        v_adjust = -_k_neg * (abs(rem) ** _p_neg)
    speed = enemy_speed + v_adjust + float(gorev_haberlesme.udp_sanal_servolar.get("INTIKAL_SPEED_OFFSET", 1.0))
    _spd_max = float(gorev_haberlesme.udp_sanal_servolar.get("MAX_FLIGHT_SPEED", 22.0))
    _spd_min = float(gorev_haberlesme.udp_sanal_servolar.get("MIN_FLIGHT_SPEED", 12.0))
    return min(_spd_max, max(_spd_min, speed))

def control_altitude(target_alt, min_alt, max_alt, _last_cmd_alt, _last_alt_time):
    """
    İrtifa kontrolünden sorumlu TEK fonksiyon.
    Hız ve diğer kontrollerden bağımsızdır. (İzole edilmiştir)
    """
    alt = max(min_alt, min(max_alt, target_alt))
    _t = time.time()
    if _last_cmd_alt is not None:
        _alt_dt = min(2.0, max(0.05, _t - _last_alt_time))
        _max_ch = 8.0 * _alt_dt  # max 8 m/s irtifa değişim hızı
        alt = max(_last_cmd_alt - _max_ch, min(_last_cmd_alt + _max_ch, alt))
    
    gorev_haberlesme.udp_sanal_servolar["HEDEF_IRTIFA"] = alt
    return alt, alt, _t

def control_speed(distance, enemy_speed, eq_distance, _last_spd_cmd, _last_spd_time):
    """
    Hız kontrolünden sorumlu TEK fonksiyon.
    İrtifa veya yönelim komutları çakışmaz. Dinamik d_lock ile yavaşlama noktasını ayarlar.
    """
    d_lock = calculate_dynamic_d_lock(eq_distance)
    desired_speed = intikal_speed_profile(distance, enemy_speed, d_lock)
    
    _now = time.time()
    _dt = min(2.0, max(0.05, _now - _last_spd_time))
    
    if _last_spd_cmd is None:
        speed = desired_speed
    else:
        accel = float(gorev_haberlesme.udp_sanal_servolar.get("INTIKAL_ACCEL", 4.0))
        decel = float(gorev_haberlesme.udp_sanal_servolar.get("INTIKAL_DECEL", 1.2))
        _hi = _last_spd_cmd + accel * _dt
        _lo = _last_spd_cmd - decel * _dt
        speed = min(_hi, max(_lo, desired_speed))
        
    return speed, speed, _now

def run_intikal_mission(vehicle, airspeed_max, lock_dist=None):
    """MOD 0/1: Hedef seç → GPS'ine intikal et → kameraya al → kilitle.

    HEDEF SEÇİMİ ÖNCELİĞİ:
      1) GUI'den manuel TARGET_ID (-1 değilse): o takım takip edilir, MODEL DEVRE DIŞI.
      2) Aksi halde: MODEL tüm düşmanları skorlar, en iyisini seçer (histerezisli).

    İKİ DURUM (MOD 0/1 boyunca):
      • İNTİKAL / TAKİP (kamera tutmuyor, HEDEF_MERKEZ_X_SERVO == 0):
          Seçim SÜREKLİ çalışır. Model modunda histerezisi aşan daha iyi av
          çıkarsa hedef DEĞİŞİR. Seçilen hedefin GPS'ine goto ile gidilir.
      • KAMERA KİLİDİ (HEDEF_MERKEZ_X_SERVO != 0):
          Hedef DONDURULUR — seçim/geçiş YAPILMAZ. Kamera guidance devralır;
          biz yalnızca düşman irtifasını (HEDEF_IRTIFA) Jetson'a besleriz.
      Kamera kaybedince intikale dönülür, seçim KALDIĞI YERDEN devam eder.

    NOT: HEDEF_IRTIFA bu döngüde HİÇBİR YERDE SIFIRLANMAZ — 0 komutu uçağı
    düşürebilir. Eski irtifa korunur; yalnız kamera kilidinde güncellenir.
    MOD 0/1 dışına çıkılınca döngüden çıkılır.
    """

    if lock_dist is None:
        lock_dist = float(gorev_haberlesme.udp_sanal_servolar.get("LOCK_DISTANCE", 70.0))

    if gorev_hedef_secim.selector is None or gorev_hedef_secim.tracker is None:
        print("[İNTİKAL] gorev_hedef_secim.selector/gorev_hedef_secim.tracker yüklenmemiş — model dosyalarını kontrol et.")
        time.sleep(1)
        return

    gorev_hedef_secim.tracker.reset()
    _hold_log_time = 0.0
    _last_spd_cmd  = None          # önceki gönderilen hız komutu (slew için)
    _last_spd_time = time.time()   # önceki komut zamanı (dt için)
    _last_goto_time = 0.0          # MAVLink komutlarını göndermek için zaman sayacı
    _last_cmd_alt = None           # irtifa slew sınırı için son komut irtifası
    _last_alt_time = time.time()   # irtifa slew zamanlayıcı
    _last_alt_cmd_time = 0.0       # (artık kullanılmıyor — irtifa kilit sırasında Jetson'da, aşağıya bakınız)
    _cam_lost_since = None         # HEDEF_KILIT_AKTIF ne zamandır 0 (debounce için)
    # UDP jitter/paket kaybına karşı pay: Jetson'ın kendi coasting'i (TRACKER_COAST_MAX_S≈0.8s)
    # zaten HEDEF_KILIT_AKTIF'e dahil — burada sadece ağ gecikmesine karşı küçük ek tolerans.
    CAMERA_HOLD_S = 0.3

    while True:
        try:
            # ── MOD kapısı ────────────────────────────────────────────────
            if gorev_haberlesme.udp_sanal_servolar.get("MOD_MESAJI", 0) not in (0, 1):
                print(f"\n[MOD] Değişti → {gorev_haberlesme.udp_sanal_servolar.get('MOD_MESAJI', 0)}, "
                      f"intikal döngüsünden çıkılıyor")
                break

            # ── KILITLENME_MOD mod kapısı ──
            kilit_mod = int(gorev_haberlesme.udp_sanal_servolar.get("KILITLENME_MOD", 0))
            manual_target_id = int(gorev_haberlesme.udp_sanal_servolar.get("TARGET_ID", -1))

            if kilit_mod == 1 and manual_target_id == -1:
                # Manuel mod aktif ama hedef seçili değil -> Yönlendirme yapma, bekle
                time.sleep(0.1)
                continue

            if manual_target_id != -1 and gorev_hedef_secim.tracker.current_id != manual_target_id:
                print(f"[İNTİKAL] Hedef manuel olarak değişti: {gorev_hedef_secim.tracker.current_id} -> {manual_target_id}")
                gorev_hedef_secim.tracker.current_id = manual_target_id
                gorev_hedef_secim.tracker.current_score = None

            # İntikal GUIDED ister (DO_REPOSITION yalnız GUIDED'da çalışır)
            if pixhawk.heartbeat_msg and pixhawk.heartbeat_msg.custom_mode != vehicle.mode_mapping().get("GUIDED"):
                pixhawk.set_mode(vehicle, "GUIDED", wait=False)

            gps_msg = pixhawk.global_position_int_msg
            if not gps_msg or pixhawk.attitude_msg is None:
                time.sleep(0.05)
                continue

            own_lat, own_lon, _, current_heading = pixhawk.get_scaled_gps(gps_msg)

            # HEDEF_MERKEZ_X_SERVO YERİNE HEDEF_KILIT_AKTIF: bu bayrak Jetson'ın
            # kendi coasting'ini (TRACKER_COAST_MAX_S) zaten içeriyor, tek kare
            # tespit kaybında sıfırlanmıyor. Üstüne küçük bir UDP-jitter payı
            # (CAMERA_HOLD_S) daha ekliyoruz — ağ paketi bir tur gecikse/kaybolsa
            # bile anlık olarak İNTİKAL'e düşüp irtifa komutu çakıştırmayalım.
            raw_cam = gorev_haberlesme.udp_sanal_servolar.get("HEDEF_KILIT_AKTIF", 0) != 0
            if raw_cam:
                _cam_lost_since = None
                camera_has_target = True
            else:
                if _cam_lost_since is None:
                    _cam_lost_since = time.time()
                camera_has_target = (time.time() - _cam_lost_since) < CAMERA_HOLD_S

            # ══════════════════════════════════════════════════════════════
            # DURUM 1 — KAMERA KİLİDİ: hedefi DONDUR, seçim YOK
            # ══════════════════════════════════════════════════════════════
            if camera_has_target and gorev_hedef_secim.tracker.current_id is not None:
                held_id = gorev_hedef_secim.tracker.current_id
                gorev_haberlesme.last_target_id = held_id
                with gorev_haberlesme.thread_lock:
                    tgt = next((e for e in gorev_haberlesme.enemies
                                if e["takim_numarasi"] == held_id), None)
                    if tgt is not None:
                        _alt = float(tgt.get("iha_irtifa", 0))
                        if _alt > 0:
                            _alt = _alt + float(gorev_haberlesme.udp_sanal_servolar.get("HEDEF_IRT_FARK", 0.0))
                            min_a = float(gorev_haberlesme.udp_sanal_servolar.get("MIN_FLIGHT_ALT", 30.0))
                            max_a = float(gorev_haberlesme.udp_sanal_servolar.get("MAX_FLIGHT_ALT", 200.0))
                            _alt_clamped, _last_cmd_alt, _last_alt_time = control_altitude(_alt, min_a, max_a, _last_cmd_alt, _last_alt_time)
                        _spd = float(tgt.get("iha_hizi", 0))
                        gorev_haberlesme.udp_sanal_servolar["HEDEF_HIZ"] = max(0.0, _spd)
                        _lat = float(tgt.get("iha_enlem", 0))
                        _lon = float(tgt.get("iha_boylam", 0))
                        if _lat != 0 and _lon != 0:
                            dist = get_distance_meters(own_lat, own_lon, _lat, _lon)
                            gorev_haberlesme.udp_sanal_servolar["HEDEF_MESAFE"] = dist
                _now = time.time()

                if _now - _hold_log_time >= 2.0:
                    _hold_log_time = _now
                    print(f"🎯 KAMERADA TUTULUYOR | hedef={held_id} (seçim donduruldu) "
                          f"HEDEF_IRTIFA={gorev_haberlesme.udp_sanal_servolar.get('HEDEF_IRTIFA', 0):.1f}m "
                          f"HEDEF_HIZ={gorev_haberlesme.udp_sanal_servolar.get('HEDEF_HIZ', 0):.1f}m/s "
                          f"Mesafe={gorev_haberlesme.udp_sanal_servolar.get('HEDEF_MESAFE', 0):.0f}m")
                time.sleep(0.1)
                continue

            # ══════════════════════════════════════════════════════════════
            # HEDEF SEÇİMİ
            # ══════════════════════════════════════════════════════════════
            if manual_target_id != -1:
                # ── ÖNCELİK: GUI'den manuel hedef (MODEL DEVRE DIŞI) ──────
                with gorev_haberlesme.thread_lock:
                    target = next(
                        (e for e in gorev_haberlesme.enemies
                         if int(e["takim_numarasi"]) == manual_target_id
                         and (float(e["iha_enlem"]) != 0 or float(e["iha_boylam"]) != 0)),
                        None)
                if target is None:
                    print(f"⚠️ [TARGET_ID] takim={manual_target_id} listede yok, bekleniyor...")
                    time.sleep(0.5)
                    continue
                target_id = manual_target_id
                # Kamera-dondurma bu hedef üzerinde çalışsın; histerezisi sıfırla
                gorev_hedef_secim.tracker.current_id = target_id
                gorev_hedef_secim.tracker.current_score = None
            else:
                # ── MODEL SEÇİMİ (FOV ön-filtresi + histerezis) ──────────
                with gorev_haberlesme.thread_lock:
                    snapshot = list(gorev_haberlesme.enemies)

                # Committed hedef sahadan tamamen kalktıysa (düşürüldü/çıktı) bırak,
                # yeniden seçime izin ver.
                if gorev_hedef_secim.tracker.current_id is not None and not any(
                        e["takim_numarasi"] == gorev_hedef_secim.tracker.current_id for e in snapshot):
                    gorev_hedef_secim.tracker.reset()

                # Committed hedef gorev_hedef_secim.blacklist'e girdiyse gorev_hedef_secim.tracker'ı sıfırla.
                if gorev_hedef_secim.tracker.current_id is not None and gorev_hedef_secim.blacklist.is_blacklisted(gorev_hedef_secim.tracker.current_id):
                    print(f"[TRACKER] committed hedef {gorev_hedef_secim.tracker.current_id} gorev_hedef_secim.blacklist'e girdi "
                          f"→ gorev_hedef_secim.tracker sıfırlanıyor")
                    gorev_hedef_secim.tracker.reset()

                # Committed hedef irtifa kapısına girdiyse gorev_hedef_secim.tracker'ı sıfırla.
                # Aksi hâlde select_best_pro onu continue ile atlar, gorev_hedef_secim.tracker eski
                # skoru korur, histerezis yeni adayı geçirtemez.
                if gorev_hedef_secim.tracker.current_id is not None:
                    with gorev_haberlesme.thread_lock:
                        _comm_e = next(
                            (e for e in snapshot
                             if e["takim_numarasi"] == gorev_hedef_secim.tracker.current_id), None)
                    if _comm_e is not None:
                        _comm_alt = float(_comm_e.get("iha_irtifa", 0.0))
                        target_alt_high = float(gorev_haberlesme.udp_sanal_servolar.get("TARGET_ALT_HIGH", 200.0))
                        target_alt_low = float(gorev_haberlesme.udp_sanal_servolar.get("TARGET_ALT_LOW", 30.0))
                        if _comm_alt >= target_alt_high or _comm_alt <= target_alt_low:
                            print(f"[TRACKER] committed hedef {gorev_hedef_secim.tracker.current_id} "
                                  f"irtifa kapısında ({_comm_alt:.0f}m) → gorev_hedef_secim.tracker sıfırlanıyor")
                            gorev_hedef_secim.tracker.reset()

                # FOV + yönelim ÖN-FİLTRESİ. AŞAMA 1 (irtifa), AŞAMA 2 (gorev_hedef_secim.blacklist),
                # AŞAMA 3 (skor) artık select_best_pro içinde, tek kilit altında.
                candidates = []
                for e in snapshot:
                    try:
                        e_lat = float(e["iha_enlem"]); e_lon = float(e["iha_boylam"])
                        e_hdg = float(e["iha_yonelme"])
                    except (KeyError, ValueError, TypeError):
                        continue
                    if e_lat == 0 and e_lon == 0:
                        continue
                    if is_in_fov(own_lat, own_lon, current_heading, e_lat, e_lon) and \
                       is_heading_suitable(current_heading, e_hdg):
                        candidates.append(e)

                best_id, best_score = gorev_hedef_secim.selector.select_best_pro(
                    pixhawk.global_position_int_msg, pixhawk.attitude_msg, candidates,
                    blacklist=gorev_hedef_secim.blacklist,
                    committed_id=gorev_hedef_secim.tracker.current_id,  # pursuit kriterleri yalnız aktif hedefe
                    own_team_no=sunucu_haberlesme.TAKIM_NO,
                )
                target_id = gorev_hedef_secim.tracker.update(best_id, best_score)
                if target_id is None:
                    # FOV içinde uygun aday + committed hedef yok → HEDEF_IRTIFA'ya
                    # DOKUNMA (eski değer kalsın).
                    time.sleep(0.05)
                    continue
                # Committed hedefe git: FULL snapshot'tan bak ki manevra sırasında
                # FOV konisinden geçici çıkışta hedefi düşürmeyelim.
                target = next(
                    (e for e in snapshot if e["takim_numarasi"] == target_id), None)
                if target is None:
                    continue

            # ══════════════════════════════════════════════════════════════
            # İNTİKAL — seçilen hedefin güncel GPS'ine git
            # ══════════════════════════════════════════════════════════════
            gorev_haberlesme.last_target_id = target_id
            lat = float(target["iha_enlem"])
            lon = float(target["iha_boylam"])
            alt_raw = float(target["iha_irtifa"])
            
            target_alt = alt_raw + float(gorev_haberlesme.udp_sanal_servolar.get("HEDEF_IRT_FARK", 0.0)) if alt_raw > 0 else alt_raw
            min_a = float(gorev_haberlesme.udp_sanal_servolar.get("MIN_FLIGHT_ALT", 30.0))
            max_a = float(gorev_haberlesme.udp_sanal_servolar.get("MAX_FLIGHT_ALT", 200.0))
            
            # 1. İrtifa kontrolü fonksiyonu (izole)
            alt, _last_cmd_alt, _last_alt_time = control_altitude(target_alt, min_a, max_a, _last_cmd_alt, _last_alt_time)

            hdg = float(target["iha_yonelme"])
            enemy_speed = float(target["iha_hizi"])

            # ── DÜZELTİLDİ: waypoint artık rakibin heading'i yönünde
            # INTIKAL_PROJECT_DISTANCE_M kadar ileri lead-project ediliyor.
            # Yavaşlama/Hız eşitlenmesi (d_lock) ise INTIKAL_EQUALIZATION_DISTANCE ile
            # ayrıştırılmış olarak control_speed içindeki calculate_dynamic_d_lock 
            # üzerinden hesaplanır. Böylece navigasyon lead'i ile frenleme payı ayrıldı.
            _intikal_project_distance_m = float(gorev_haberlesme.udp_sanal_servolar.get("INTIKAL_PROJECT_DISTANCE_M", 40.0))
            eq_dist = float(gorev_haberlesme.udp_sanal_servolar.get("INTIKAL_EQUALIZATION_DISTANCE", 100.0))

            distance = get_distance_meters(own_lat, own_lon, lat, lon)
            gorev_haberlesme.udp_sanal_servolar["HEDEF_MESAFE"] = distance
            
            # 2. Hız kontrolü fonksiyonu (izole)
            #    GCS_SPEED_MODE=1 iken görev hız kontrolcüsü ÇALIŞMAZ; sabit hız
            #    pixhawk._send_reposition/_send_change_speed katmanında uygulanır.
            #    Burada yalnız slew hafızasını gerçek hıza sabitliyoruz ki MODE 0'a
            #    dönünce control_speed bayat _last_spd_cmd'den değil gerçek hızdan ramp'lesin.
            if int(gorev_haberlesme.udp_sanal_servolar.get("GCS_SPEED_MODE", 0) or 0) == 1:
                speed = max(0.0, float(gorev_haberlesme.udp_sanal_servolar.get("GCS_SPEED_VALUE", 0.0) or 0.0))
                _last_spd_cmd  = pixhawk.avci_state.groundspeed or speed
                _last_spd_time = time.time()
            else:
                speed, _last_spd_cmd, _last_spd_time = control_speed(distance, enemy_speed, eq_dist, _last_spd_cmd, _last_spd_time)

            # ── MAVLink komut sıklığı kontrolü (1Hz) ───────────────────────
            if time.time() - _last_goto_time >= 1.0:
                _last_goto_time = time.time()
                # ── SPEED_LOCK: 1 → hız komutu gönderme, sadece konumla ────
                if gorev_haberlesme.udp_sanal_servolar.get("SPEED_LOCK", 0) == 1:
                    # DO_REPOSITION'ı speed=-1 ile gönder (mevcut hız korunur).
                    # DÜZELTME: eskiden burada vehicle.mav.command_int_send ile HAM
                    # MAVLink gönderiliyordu — pixhawk._send_reposition'ı (ve dolayısıyla
                    # GUIDED_HARD_MIN_SPEED tabanını) atlıyordu. Artık ortak fonksiyon
                    # üzerinden gidiyor: speed=-1 burada da 14 m/s altına inemez.
                    lat_p, lon_p = project_gps(lat, lon, hdg, _intikal_project_distance_m)
                    _target_alt = max(min_a, min(max_a, int(alt)))
                    _loiter_dir_sl = get_turn_direction(own_lat, own_lon, current_heading, lat_p, lon_p)
                    pixhawk._send_reposition(vehicle, lat_p, lon_p, _target_alt, loiter_dir=_loiter_dir_sl, speed=-1)
                else:
                    # Hız komutu gönderim modu — panelden 0/1/2:
                    #   0 = sadece DO_REPOSITION içindeki speed alanı
                    #   1 = sadece ayrı MAV_CMD_DO_CHANGE_SPEED (_send_change_speed)
                    #   2 = ikisi birden
                    _spd_mode = int(gorev_haberlesme.udp_sanal_servolar.get("INTIKAL_SPEED_SEND_MODE", 0))

                    # DÜZELTME (YKİ 23 Temmuz / goto_target ile BİREBİR aynı ön-işleme):
                    # ESKİ HATA: pixhawk._send_reposition'a loiter_dir=hdg (rakibin 0-360°
                    # pusula yönelmesi) doğrudan geçiriliyordu. DO_REPOSITION'ın param4'ü bu
                    # otopilotta dönüş YÖNÜ bayrağı (get_turn_direction()'ın döndürdüğü 0/1)
                    # olarak yorumlanıyor — dereceyi değil. Her saniye bu alana rastgele
                    # 0-360 arası bir değer gidince otopilot sürekli çelişen manevra kararı
                    # veriyor, bu da TECS üzerinden irtifaya yansıyıp "kontrol dışı sürekli
                    # yükselip düşme" olarak görünüyordu. 23 Temmuz'un goto_target()'ı da
                    # hedefi ham konumuna değil, heading'i yönünde INTIKAL_PROJECT_DISTANCE_M
                    # kadar ileri lead-project ediyordu — bu da geri getirildi.
                    _goto_lat, _goto_lon = project_gps(lat, lon, hdg, _intikal_project_distance_m)
                    _loiter_dir = get_turn_direction(own_lat, own_lon, current_heading, _goto_lat, _goto_lon)
                    _goto_alt = max(min_a, min(max_a, int(alt)))

                    if _spd_mode == 1:
                        pixhawk._send_reposition(vehicle, _goto_lat, _goto_lon, _goto_alt, loiter_dir=_loiter_dir, speed=-1)
                        pixhawk._send_change_speed(vehicle, speed)
                    elif _spd_mode == 2:
                        pixhawk._send_reposition(vehicle, _goto_lat, _goto_lon, _goto_alt, loiter_dir=_loiter_dir, speed=speed)
                        pixhawk._send_change_speed(vehicle, speed)
                    else:
                        pixhawk._send_reposition(vehicle, _goto_lat, _goto_lon, _goto_alt, loiter_dir=_loiter_dir, speed=speed)
            time.sleep(0.1)
        except Exception as e:
            print("run_intikal_mission iç hata:", e)
            time.sleep(1)

