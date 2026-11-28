"""
gorev_hedef_secim.py — düşman bilgileri + hedef seçimi.   SAHİBİ: Kilitlenmeci

  • BlacklistManager : kalıcı kara liste (CSV ile restart'a dayanıklı)
  • EnemySelector    : XGBoost ile en iyi hedefi seçer
  • TargetTracker    : histerezisli hedef kilidi

3 AŞAMA: 1) anlık irtifa kapısı (kalıcı değil)  2) blacklist (kalıcı)
         3) model skoru → en iyi aday

BL_*, MIN_FLIGHT_SPEED, MAX_FLIGHT_SPEED, MODEL_PATH, BLACKLIST_CSV
"""

import csv
import math
import os
import threading
import time
from collections import deque

import numpy as np
import xgboost as xgb

import gorev_haberlesme

# Saf fonksiyonlar — yeniden atanmadıkları için doğrudan import güvenli.
from yardimci_araclar import (
    latlon_to_enu, bearing_enu, relative_bearing, dist_3d,
    ned_yaw_to_enu, ned_vel_to_enu, set_enu_reference, get_distance_meters
)
from pixhawk import get_scaled_gps, get_scaled_att


# ── ML FEATURE ÇIKARIMI   (kaynak satır 2429–2494) ────────────────────────────
def extract_features(h_state, e_state, data_age_sec=0.0):
    """h_state/e_state: {enu, vel_enu, yaw_enu, pitch_deg, roll_deg} → feature dict | None."""
    h_enu = h_state["enu"]
    e_enu = e_state["enu"]
    h_vel = h_state["vel_enu"]
    e_vel = e_state["vel_enu"]

    d3 = dist_3d(h_enu, e_enu)
    if d3 < 1e-6:
        return None

    rel_pos = e_enu - h_enu
    rel_vel = e_vel - h_vel

    rel_alt = float(rel_pos[2])

    abs_bear = bearing_enu(h_enu, e_enu)
    rel_bear = relative_bearing(h_state["yaw_enu"], abs_bear)

    h_speed = float(np.linalg.norm(h_vel))
    e_speed = float(np.linalg.norm(e_vel))

    closing = float(-np.dot(rel_vel, rel_pos / (d3 + 1e-6)))

    yaw_diff_rad = math.radians(h_state["yaw_enu"] - e_state["yaw_enu"])
    yaw_diff_cos = float(math.cos(yaw_diff_rad))
    yaw_diff_sin = float(math.sin(yaw_diff_rad))

    rel_bear_rad = math.radians(rel_bear)
    rel_bearing_cos = float(math.cos(rel_bear_rad))
    rel_bearing_sin = float(math.sin(rel_bear_rad))

    rel_speed_3d = float(np.linalg.norm(rel_vel))
    horiz_dist = float(np.linalg.norm(rel_pos[:2]))

    return {
        "dist_3d":         d3,
        "rel_alt":         rel_alt,
        "rel_bearing_cos": rel_bearing_cos,
        "rel_bearing_sin": rel_bearing_sin,
        "enemy_pitch":     e_state["pitch_deg"],
        "enemy_roll":      e_state["roll_deg"],
        "hunter_roll":     h_state["roll_deg"],
        "yaw_diff_cos":    yaw_diff_cos,
        "yaw_diff_sin":    yaw_diff_sin,
        "hunter_speed":    h_speed,
        "enemy_speed":     e_speed,
        "closing_rate":    closing,
        "data_age_sec":    data_age_sec,
        "rel_bearing":     rel_bear,
        "hunter_yaw_enu":  h_state["yaw_enu"],
        "enemy_yaw_enu":   e_state["yaw_enu"],
        "rel_speed_3d":    rel_speed_3d,
        "horizontal_dist": horiz_dist,
    }


# ──────────────────────────────────────────────────────────────────────────────
#  GÖMÜLÜ feature_spec.json — modelin feature sözleşmesi (12, SIRALI) + clip
# ──────────────────────────────────────────────────────────────────────────────
_FEATURE_ORDER = [
    "dist_3d", "rel_alt", "rel_bearing_cos", "rel_bearing_sin",
    "enemy_pitch", "enemy_roll", "hunter_roll", "yaw_diff_cos",
    "yaw_diff_sin", "hunter_speed", "enemy_speed", "closing_rate",
]
_CLIP_RANGE = (-1.0, 1.0)

# ── BLACKLIST / SEÇİCİ / TAKİPÇİ   (kaynak satır 2499–2956) ───────────────────
class BlacklistManager:
    """
    AŞAMA 2 — KALICI filtre (training verisiyle TAMAMEN AYRI).

    Blacklist'e giren düşman yarış boyu BİR DAHA skora GİRMEZ. Bu yüzden her karar
    GÜRÜLTÜYE DAYANIKLI olmalı: hiçbir kriter tek karede kalıcı karar vermez,
    BL_CONFIRM_STEPS adım ÜST ÜSTE onaylanmadan blacklist'e alınmaz (histerezis:
    toparlanırsa streak geri düşer). Yükseklik BURADA DEĞERLENDİRİLMEZ — o AŞAMA 1'in
    işidir (anlık, kalıcı değil). Bu modülü çağıran döngü, irtifa kapısına takılan
    düşman için update() ÇAĞIRMAZ; böylece yükseklik yüzünden streak BİRİKMEZ.

    Tetikleyiciler:
      (A) INTRINSIC — KESİN ÇOK HIZLI : e_spd > MAX_FLIGHT_SPEED * BL_HARD_FAST_RATIO
          → en geniş dönüş avantajıyla bile kapatılamaz.
      (B) INTRINSIC — ÇOK YAVAŞ       : e_spd < MIN_FLIGHT_SPEED * BL_SLOW_RATIO
          → stall altı; üstünde kalamayız, sürekli overshoot.
      (C) PURSUIT  — SÜREKLİ KAÇIŞ    : closing<0 & ort.göreli hız yüksek & bearing kötü
          → YALNIZ kovaladığımız hedef için (kovalamadığımız hedefte "kaçış" anlamsız).
      (D) PURSUIT  — KISTIRILAMIYOR    : biraz hızlı bandında (OUR_MAX..OUR_MAX*1.25) ve
          düşmanın dönüş yarıçapı bizimkinden KÜÇÜK → dar dönüp kıstıramayız.

    (A)/(B) düşmanın kendi özelliği → her zaman bakılır.
    (C)/(D) "denedik, kapatamadık" → yalnız aktif hedefte bakılır. Roll/dönüş
    avantajını ayrı sert kural yerine, sahada closing_rate ölçen (C) kendiliğinden
    doğrular; (D) yalnız hızlı predictor'dır.
    """

    def __init__(self, event_log_path: str = "blacklist_events.csv"):
        self._lock       = threading.RLock()
        self.blacklisted : set  = set()         # KALICI: blacklist'lenmiş enemy_id'ler (str)
        self._bad_streak : dict = {}            # id → int
        self._speed_hist : dict = {}            # id → deque(maxlen=10) (rel_speed_3d)
        self._espeed_hist: dict = {}            # id → deque(maxlen=10) düşman SKALER hızı (SLOW/FAST medyanı)
        self._first_bad_ts: dict = {}           # id → kötü streak'in BAŞLADIĞI zaman (zaman-temelli onay)
        self._obs_count  : dict = {}            # id → geçerli gözlem sayısı (ısınma)
        self._reasons    : dict = {}            # id → sebep (GUI rozetleri için) — yalnız ek
        self._log_path   = event_log_path
        self._log_ok     = False

        # ── RESTART KURTARMA ────────────────────────────────────────────────
        #  Script çökerse/yeniden başlarsa, önceden blacklist'lenmiş hedefleri
        #  CSV'den geri yükle (yarış boyu hafıza). Log TRUNCATE EDİLMEZ; append'lenir.
        log_exists = os.path.exists(self._log_path)
        if log_exists:
            try:
                with open(self._log_path, "r") as f:
                    next(f, None)               # başlık satırını atla
                    for line in f:
                        parts = line.split(",")
                        if len(parts) >= 2 and parts[1].strip():
                            self.blacklisted.add(self._norm(parts[1]))
                if self.blacklisted:
                    print(f"[BLACKLIST] restart kurtarma: önceki kayıttan "
                          f"{len(self.blacklisted)} hedef geri yüklendi → {sorted(self.blacklisted)}")
            except Exception as e:
                print(f"[BLACKLIST] kayıt geri yüklenemedi ({e}); boş başlıyor.")
        try:
            with open(self._log_path, "a") as f:   # append (yoksa oluştur)
                if not log_exists:
                    f.write("timestamp,enemy_id,reason,enemy_speed,closing_rate,"
                            "mean_rel_speed,rel_bearing,streak\n")
            self._log_ok = True
        except Exception as e:
            print(f"[BLACKLIST] log dosyası açılamadı ({e}); loglama kapalı, filtre çalışır.")

    # ── ID normalizasyonu (int/str karışıklığına karşı tek tip: str) ─────────
    @staticmethod
    def _norm(enemy_id) -> str:
        return str(enemy_id).strip()

    # ── Sorgu ────────────────────────────────────────────────────────────────
    def is_blacklisted(self, enemy_id) -> bool:
        return self._norm(enemy_id) in self.blacklisted

    def filter_candidates(self, enemy_ids: list) -> list:
        return [eid for eid in enemy_ids if self._norm(eid) not in self.blacklisted]

    # ── Dönüş yarıçapı  r = v² / (g·tan(bank)) ───────────────────────────────
    @staticmethod
    def _turn_radius(speed: float, roll_deg: float) -> float:
        # DİKKAT: roll'u ROLL_MAX'a KIRPMA — düşman bizden DİK yatabilir; kırparsak
        # yarıçapını yapay büyütüp kıstırılamaz hedefi kıstırılır sanırız. Yalnız
        # 90°'ye yaklaşan sayısal patlamayı önlemek için 80°'de güvenlik kapağı.
        r = min(abs(roll_deg), 80.0)
        if r < BL_ROLL_EPS_DEG:           # düz uçuyor → yarıçap sonsuz
            return float("inf")
        t = math.tan(math.radians(r))
        if t <= 1e-6:
            return float("inf")
        return (speed * speed) / (GRAVITY * t)

    # ── Güncelle (her geçerli düşman için, kare başına) ──────────────────────
    def update(self, enemy_id, feats: dict, is_committed: bool) -> bool:
        """feats: extract_features() çıktısı. is_committed: bu, şu an KOVALADIĞIMIZ
        hedef mi? True → (bu adımda veya daha önce) blacklist'te.

        KALICI karar için ÜÇ koşul birden gerekir (yanlış/erken atmayı önler):
          1) en az BL_MIN_OBSERVATIONS geçerli gözlem (ısınma),
          2) en az BL_CONFIRM_STEPS ardışık kötü kare,
          3) bu kötü durum en az BL_CONFIRM_SECONDS saniye boyunca sürmüş olmalı.
        SLOW/FAST kararı anlık hız yerine son gözlemlerin MEDYANINA bakar."""
        key = self._norm(enemy_id)
        now = time.time()
        with self._lock:
            if key in self.blacklisted:
                return True
            if key not in self._bad_streak:
                self._bad_streak[key]   = 0
                self._speed_hist[key]   = deque(maxlen=10)
                self._espeed_hist[key]  = deque(maxlen=10)
                self._first_bad_ts[key] = None
                self._obs_count[key]    = 0

            e_spd = float(feats["enemy_speed"])
            # _speed_hist'e düşmanın kendi skaler hızını yaz (rel_speed_3d DEĞİL).
            # rel_speed_3d bizim manevralarımıza göre değişir — bu bizim agresif
            # dönüşlerimizi düşmanın "kaçışı" gibi gösterir. Blacklist kararları
            # tamamen rakibe ait verilere dayanmalı.
            self._speed_hist[key].append(e_spd)

            # ── Geçerli gözlem mi? (hız ≈0 / NaN → "veri yok", sayma) ────────
            speed_valid = math.isfinite(e_spd) and e_spd > BL_MIN_VALID_SPEED
            if speed_valid:
                self._espeed_hist[key].append(e_spd)
                self._obs_count[key] += 1

            hist     = list(self._speed_hist[key])
            espeed   = list(self._espeed_hist[key])
            # SLOW/FAST için medyan (tek bir sıçrayan örneğe dayanıklı)
            e_spd_med = float(np.median(espeed)) if espeed else e_spd

            reason = None

            # ── Yeterli güvenilir veri yoksa: ASLA kalıcı karar verme ────────
            if self._obs_count[key] < BL_MIN_OBSERVATIONS:
                # streak'i de büyütme — ısınma bitmeden histerezis birikmesin
                return False

            # (A) INTRINSIC — kesin çok hızlı (medyan üstünden)
            if e_spd_med > float(gorev_haberlesme.udp_sanal_servolar.get("MAX_FLIGHT_SPEED", MAX_FLIGHT_SPEED)) * BL_HARD_FAST_RATIO:
                reason = "TOO_FAST"
            # (B) INTRINSIC — çok yavaş / stall altı (medyan üstünden, yalnız geçerli veriyle)
            elif espeed and e_spd_med < float(gorev_haberlesme.udp_sanal_servolar.get("MIN_FLIGHT_SPEED", MIN_FLIGHT_SPEED)) * BL_SLOW_RATIO:
                reason = "SLOW"
            # C/D kriterleri (ESCAPE/NO_CORNER) kaldırıldı.
            # Bu kriterler closing_rate ve rel_speed_3d'ye bakıyordu — bunlar
            # bizim manevralarımıza göre değiştiğinden yanlış tetikleniyordu.
            # Blacklist yalnızca düşmanın kendi hızına (FAST/SLOW) bakıyor.

            # ── Histerezis + zaman onayı ─────────────────────────────────────
            if reason is not None:
                if self._bad_streak[key] == 0:
                    self._first_bad_ts[key] = now          # kötü streak başladı
                self._bad_streak[key] += 1
            else:
                self._bad_streak[key] = max(0, self._bad_streak[key] - 1)
                if self._bad_streak[key] == 0:
                    self._first_bad_ts[key] = None         # toparladı → zamanlayıcı sıfırla

            streak  = self._bad_streak[key]
            started = self._first_bad_ts[key]
            elapsed = (now - started) if started is not None else 0.0

            # KALICI: kare sayısı VE süre, ikisi birden sağlanmalı
            if streak >= BL_CONFIRM_STEPS and elapsed >= BL_CONFIRM_SECONDS:
                self.blacklisted.add(key)
                self._reasons[key] = reason        # GUI için sebep kaydı (yalnız ek)
                mean_spd = (sum(hist) / len(hist)) if hist else 0.0
                print(f"[BLACKLIST] '{key}' KALICI → sebep={reason} "
                      f"e_spd_med={e_spd_med:.1f} closing={feats['closing_rate']:.2f} "
                      f"bearing={feats['rel_bearing']:.1f}° streak={streak} "
                      f"süre={elapsed:.1f}s | toplam={len(self.blacklisted)}")
                if self._log_ok:
                    try:
                        with open(self._log_path, "a") as f:
                            f.write(f"{now:.3f},{key},{reason},"
                                    f"{e_spd_med:.3f},{feats['closing_rate']:.4f},"
                                    f"{mean_spd:.4f},{feats['rel_bearing']:.2f},{streak}\n")
                    except Exception:
                        pass
                return True
            return False

    def remove(self, enemy_id) -> bool:
        """Belirtilen hedefi blacklist'ten çıkarır."""
        key = self._norm(enemy_id)
        with self._lock:
            if key in self.blacklisted:
                self.blacklisted.remove(key)
                if key in self._reasons:
                    del self._reasons[key]
                if key in self._bad_streak:
                    self._bad_streak[key] = 0
                print(f"[BLACKLIST] '{key}' KULLANICI TARAFINDAN KALDIRILDI")
                return True
            return False

    def add_manual(self, enemy_id) -> bool:
        """Kullanıcı tarafından arayüzden manuel olarak blacklist'e ekler."""
        key = self._norm(enemy_id)
        with self._lock:
            if key not in self.blacklisted:
                self.blacklisted.add(key)
                self._reasons[key] = "MANUAL_GUI"
                print(f"[BLACKLIST] '{key}' KULLANICI TARAFINDAN EKLENDİ")
                # Log the manual addition if possible
                if self._log_ok:
                    try:
                        with open(self._log_path, "a") as f:
                            f.write(f"{time.time():.3f},{key},MANUAL_GUI,"
                                    f"0.0,0.0,0.0,0.0,1\n")
                    except Exception:
                        pass
                return True
            return False

    # ── TEMİZLE — blacklist'i sıfırla (restart kurtarmayı da siler) ──────────
    def clear(self, wipe_log: bool = True) -> int:
        """Blacklist'i komple temizle. Bellekteki kalıcı set + streak + sebepler
        sıfırlanır. wipe_log=True ise CSV de boşaltılır (sadece başlık kalır), böylece
        script yeniden başlatılınca restart kurtarma ESKİ hedefleri GERİ YÜKLEMEZ.
        Dönüş: temizlenen hedef sayısı."""
        with self._lock:
            n = len(self.blacklisted)
            self.blacklisted.clear()
            self._bad_streak.clear()
            self._speed_hist.clear()
            self._espeed_hist.clear()
            self._first_bad_ts.clear()
            self._obs_count.clear()
            self._reasons.clear()
            if wipe_log and self._log_path:
                try:
                    with open(self._log_path, "w") as f:
                        f.write("timestamp,enemy_id,reason,enemy_speed,closing_rate,"
                                "mean_rel_speed,rel_bearing,streak\n")
                except Exception as e:
                    print(f"[BLACKLIST] log dosyası sıfırlanamadı ({e})")
            print(f"[BLACKLIST] TEMİZLENDİ → {n} hedef kaldırıldı"
                  f"{' + CSV sıfırlandı' if wipe_log else ''} | toplam=0")
            return n

    def status(self) -> dict:
        with self._lock:
            return {
                "total_blacklisted": len(self.blacklisted),
                "blacklisted_ids":   list(self.blacklisted),
                "active_streaks":    {k: v for k, v in self._bad_streak.items() if v > 0},
            }


class EnemySelector:
    """Modeli bir kez yükler, düşmanları gömülü feature pipeline'ıyla skorlar."""

    def __init__(self, model_path=None):
        # NOT: Varsayılan eskiden doğrudan MODEL_PATH'ti. MODEL_PATH artık
        # anafarta.py'dan enjekte edildiği ve varsayılan argümanlar import
        # anında hesaplandığı için, çözüm çağrı anına ertelendi. Davranış aynı.
        model_path = model_path if model_path is not None else MODEL_PATH
        self.feature_order = list(_FEATURE_ORDER)          # 12 feature, tam sıra
        self.clip_lo, self.clip_hi = _CLIP_RANGE
        self.booster = xgb.Booster()
        self.booster.load_model(model_path)
        self._ref_lock = threading.Lock()  # set_enu_reference süreç-global

    @staticmethod
    def hunter_state_from_msgs(gpi_msg, att_msg):
        """global_position_int_msg + attitude_msg → ENU state dict."""
        if gpi_msg is None or att_msg is None:
            return None
        lat, lon, alt, hdg = get_scaled_gps(gpi_msg)
        pitch_deg, roll_deg, yaw_deg = get_scaled_att(att_msg)
        vel_enu = ned_vel_to_enu(
            gpi_msg.vx / 100.0, gpi_msg.vy / 100.0, gpi_msg.vz / 100.0
        )
        return {
            "lat": lat, "lon": lon, "alt": alt,
            "enu":       latlon_to_enu(lat, lon, alt),
            "vel_enu":   vel_enu,
            "yaw_enu":   ned_yaw_to_enu(att_msg.yaw),
            "pitch_deg": pitch_deg,
            "roll_deg":  roll_deg,
        }

    @staticmethod
    def enemy_state_from_server(e):
        """Düşman JSON'undan ENU state — hız VEKTÖRÜNÜ yaw+pitch+skaler hızdan kurar."""
        lat = float(e["iha_enlem"])
        lon = float(e["iha_boylam"])
        alt = float(e["iha_irtifa"])
        pitch = float(e.get("iha_dikilme", 0.0))   # düşman pitch
        roll = float(e.get("iha_yatis", 0.0))       # düşman roll
        speed = float(e["iha_hizi"])                # skaler 3D hız (m/s)
        yaw_enu = ned_yaw_to_enu(math.radians(float(e["iha_yonelme"])))

        pr = math.radians(pitch)
        yr = math.radians(yaw_enu)
        horiz = speed * math.cos(pr)
        vel_enu = np.array([
            horiz * math.cos(yr),
            horiz * math.sin(yr),
            speed * math.sin(pr),
        ], dtype=np.float64)

        return {
            "enu":       latlon_to_enu(lat, lon, alt),
            "vel_enu":   vel_enu,
            "yaw_enu":   yaw_enu,
            "pitch_deg": pitch,
            "roll_deg":  roll,
        }
# ──────────────────────────────────────────────────────────────────────────
    #  3-AŞAMALI HEDEF SEÇİMİ — tek kilit altında (ENU referansı bir kez kurulur)
    #    AŞAMA 1: anlık irtifa kapısı  (kalıcı değil, blacklist'e DOKUNMAZ)
    #    AŞAMA 2: blacklist             (kalıcı; intrinsic her zaman, pursuit yalnız hedef)
    #    AŞAMA 3: skor                  (kalanları model skorlar, en iyi döner)
    # ──────────────────────────────────────────────────────────────────────────
    def select_best_pro(self, gpi_msg, att_msg, enemies_snapshot,
                        blacklist, committed_id=None, own_team_no=None):
        """(best_takim_no, best_score) veya (None, None). blacklist: BlacklistManager."""
        with self._ref_lock:
            if gpi_msg is None or att_msg is None:
                return None, None
            lat, lon, alt, _ = get_scaled_gps(gpi_msg)
            set_enu_reference(lat, lon, alt)
            h = self.hunter_state_from_msgs(gpi_msg, att_msg)
            if h is None:
                return None, None

            rows, ids = [], []
            for e in enemies_snapshot:
                try:
                    tno = e["takim_numarasi"]
                    if own_team_no is not None and tno == own_team_no:
                        continue
                    lat = float(e.get("iha_enlem", 0.0))
                    lon = float(e.get("iha_boylam", 0.0))
                    if lat == 0.0 and lon == 0.0:
                        continue
                    alt = float(e.get("iha_irtifa", 0.0))
                except (KeyError, ValueError, TypeError):
                    continue

                # ── AŞAMA 1: anlık irtifa kapısı — blacklist'e DOKUNMA, sadece atla
                if alt >= TARGET_ALT_HIGH or alt <= TARGET_ALT_LOW:
                     continue

                # ── AŞAMA 2: blacklist ──────────────────────────────────────
                if blacklist.is_blacklisted(tno):
                    continue
                try:
                    es = self.enemy_state_from_server(e)
                except (KeyError, ValueError, TypeError):
                    continue
                feats = extract_features(h, es)
                if feats is None:
                    continue
                # yaşanabilirlik takibi (yalnız irtifa kapısından geçenler için)
                # blacklist.update(tno, feats, is_committed=(tno == committed_id))
                # if blacklist.is_blacklisted(tno):
                #     continue   # bu adımda kalıcı atıldı

                # ── AŞAMA 3: skora aday ─────────────────────────────────────
                try:
                    row = [feats[k] for k in self.feature_order]
                except KeyError:
                    continue
                if not all(math.isfinite(v) for v in row):
                    continue
                rows.append(row)
                ids.append(tno)

            if not rows:
                return None, None

            dmat = xgb.DMatrix(np.asarray(rows, dtype=np.float32),
                               feature_names=self.feature_order)
            scores = np.clip(self.booster.predict(dmat), self.clip_lo, self.clip_hi)
            best_i = int(np.argmax(scores))
            best_id, best_score = ids[best_i], float(scores[best_i])
            #print(f"[DEBUG] (pro) En iyi düşman: {best_id} skoru: {best_score:.3f} "
            #      f"| blacklist={len(blacklist.blacklisted)}")
            return best_id, best_score

    # ──────────────────────────────────────────────────────────────────────────
    #  GUI SKORLAMA (SALT-OKUNUR) — komuta paneli için EKLENTİ.
    #  blacklist'i GÜNCELLEMEZ, yalnız okur. Her düşmanın anlık skoru + durumu.
    # ──────────────────────────────────────────────────────────────────────────
    def score_targets_for_gui(self, gpi_msg, att_msg, enemies_snapshot,
                              blacklist, own_team_no=None):
        out = []
        with self._ref_lock:
            if gpi_msg is None or att_msg is None:
                return out
            own_lat, own_lon, own_alt, _ = get_scaled_gps(gpi_msg)
            set_enu_reference(own_lat, own_lon, own_alt)
            h = self.hunter_state_from_msgs(gpi_msg, att_msg)
            if h is None:
                return out

            rows, metas = [], []
            for e in enemies_snapshot:
                try:
                    tno = e["takim_numarasi"]
                    if own_team_no is not None and tno == own_team_no:
                        continue
                    lat = float(e.get("iha_enlem", 0.0))
                    lon = float(e.get("iha_boylam", 0.0))
                    if lat == 0.0 and lon == 0.0:
                        continue
                    alt = float(e.get("iha_irtifa", 0.0))
                    spd = float(e.get("iha_hizi", 0.0))
                except (KeyError, ValueError, TypeError):
                    continue

                dist = get_distance_meters(own_lat, own_lon, lat, lon)
                info = {"id": tno, "alt": round(alt, 1), "speed": round(spd, 1),
                        "distance": round(dist, 1), "bearing": None,
                        "score": None, "status": "scored"}

                if blacklist.is_blacklisted(tno):
                    info["status"] = "blacklisted"
                    out.append(info)
                    continue
                if alt >= TARGET_ALT_HIGH or alt <= TARGET_ALT_LOW:
                    info["status"] = "alt_gated"
                    out.append(info); continue
                try:
                    es = self.enemy_state_from_server(e)
                    feats = extract_features(h, es)
                except Exception:
                    feats = None
                if feats is None:
                    info["status"] = "no_feat"
                    out.append(info); continue
                try:
                    row = [feats[k] for k in self.feature_order]
                except KeyError:
                    info["status"] = "no_feat"
                    out.append(info); continue
                if not all(math.isfinite(v) for v in row):
                    info["status"] = "no_feat"
                    out.append(info); continue
                info["bearing"] = round(float(feats.get("rel_bearing", 0.0)), 1)
                rows.append(row); metas.append(info)

            if rows:
                dmat = xgb.DMatrix(np.asarray(rows, dtype=np.float32),
                                   feature_names=self.feature_order)
                scores = np.clip(self.booster.predict(dmat), self.clip_lo, self.clip_hi)
                for info, s in zip(metas, scores):
                    info["score"] = round(float(s), 4)
                out.extend(metas)
        return out


class TargetTracker:
    """Histerezisli hedef kilidi: hedef titremesini (chattering) önler.

    Yeni düşman ancak mevcut hedeften `switch_margin` kadar DAHA İYİYSE seçilir.
    Ayrıca hedef değişiminden sonra `hold_duration` saniye boyunca yeni hedefe geçilmez.
    """

    def __init__(self, switch_margin=0.08, hold_duration=30.0):
        self.switch_margin = float(switch_margin)
        self.hold_duration = float(hold_duration)
        self.current_id = None
        self.current_score = None
        self.last_switch_time = 0.0

    def update(self, best_id, best_score):
        now = time.time()
        
        if best_id is None:
            return self.current_id  # aday yok; mevcut hedefi koru
            
        if self.current_id is None:
            self.current_id, self.current_score = best_id, best_score
            self.last_switch_time = now
        elif best_id == self.current_id:
            self.current_score = best_score  # aynı hedef, skoru tazele
        else:
            # Yeni bir hedef var, ancak hold_duration doldu mu?
            if (now - self.last_switch_time) >= self.hold_duration:
                if best_score > (self.current_score or -1e9) + self.switch_margin:
                    self.current_id, self.current_score = best_id, best_score
                    self.last_switch_time = now
            # hold_duration dolmadıysa hedef değiştirmeyiz, current_id kalır.
            
        return self.current_id

    def reset(self):
        self.current_id = None
        self.current_score = None
        self.last_switch_time = 0.0


# Startup'ta __main__ içinde bir kez doldurulur (model 23MB — döngüde DEĞİL).
selector = None
tracker = None
# Blacklist KALICI ve süreç-global: tüm mission boyu yaşar (model gibi ağır değil,
# hemen kurulur). __main__ içinde tekrar kurulmaz.
blacklist = BlacklistManager()


def model_yukle(switch_margin=0.08):
    """XGBoost modelini ve hedef takipçisini bir kez kurar.
    anafarta.py başlangıçta çağırır; tek başına kullanımda da çağrılabilir."""
    global selector, tracker
    try:
        selector = EnemySelector()
        tracker = TargetTracker(switch_margin=switch_margin)
        print(f" Rakip seçim modeli yüklendi ({len(selector.feature_order)} feature, "
              f"clip={selector.clip_lo}..{selector.clip_hi})")
        return True
    except Exception as e:
        selector = None
        tracker = None
        print(f"[KRİTİK] Rakip seçim modeli yüklenemedi: {e}")
        print("         model_engagement_xgb.json bu dosyayla aynı klasörde mi?")
        print("         İntikal modelsiz çalışmaz.")
        return False
