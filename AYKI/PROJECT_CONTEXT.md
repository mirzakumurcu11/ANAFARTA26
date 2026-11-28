# Anafarta PyQt GCS — Proje Context Dosyası

> **Amaç**: Farklı AI'ların ve geliştiricilerin projeyi hızlı anlaması için.
> **Son güncelleme**: 2026-07-03
> **Konum**: `0-customizations/anafarta_pyqt_conn/`

---

## 1. Proje Nedir?

Mission Planner benzeri bir GCS (Ground Control Station) arayüzü. PyQt6 ile yazılmış.
Uçağa doğrudan MAVLink (pymavlink) ile bağlanır, ayrıca YKI (Jetson) ile UDP/TCP
üzerinden haberleşir.

## 2. Ana Bileşenler

| Dosya | Görevi |
|-------|--------|
| `main.py` | Giriş noktası, QApplication, scale init |
| `control_window.py` | Ana pencere, tüm panelleri birleştirir, QR durum makinesi |
| `map_plus_window.py` | Harita penceresi (Leaflet WebView), waypoint edit, QR preview |
| `hud_widget.py` | Mission Planner tarzı HUD (yapay ufuk, sürat/irtifa şeritleri, vb.) |
| `vehicle_link.py` | MAVLink bağlantısı (RX thread, telemetri, mission upload/download) |
| `udp_listener.py` | YKI'dan gelen UDP paketlerini dinler (düşman, HSS, QR_MISSION_PLAN) |
| `unified_broadcaster.py` | YKI'ya UDP broadcast (QR paramları, QR_COORDS, INTIKAL, vb.) |
| `yki_tcp_client.py` | YKI'ya TCP bağlantısı (slider/tuning paramları) |
| `app_state.py` | Tüm uygulama durumu (singleton, JSON dosyaya kaydedilir) |
| `data_types.py` | `OwnAircraft`, `Enemy`, `Hss`, `QrParams`, `Waypoint` dataclass'ları |
| `event_bus.py` | PyQt signal tabanlı event bus (gevşek bağlantı) |
| `qr_geometry.py` | QR dalış waypoint hesaplama (YKI kodunun birebir kopyası) |
| `mission_params.py` | `prepare_mission()` — 17 WP'lik tam görev listesi oluşturur |
| `geo_math.py` | Küresel dünya koordinat hesapları (bearing, destination_point) |
| `servo_sender.py` | Servo PWM komutları gönderir |
| `qr_param_section.py` | QR parametre editörleri (max_alt, min_alt, speed, wind, vb.) |
| `qr_slider_widget.py` | QR tuning slider'ları (TCP üzerinden YKI'ya commit edilir) |
| `qr_param_window.py` | QR koordinat kaynağı penceresi (Arayüz/Sunucu/Bekleme) |

## 3. Veri Akışı (Data Flow)

```
┌──────────┐  MAVLink/UDP   ┌──────────────┐  EventBus   ┌──────────────┐
│  UÇAK    │ ──────────────▶│ vehicle_link  │───────────▶│  HUD / Map   │
│ (ArduPilot)│◀──────────────│ (RX/TX)      │            │  / Footer    │
└──────────┘  mission/cmd   └──────────────┘            └──────────────┘

┌──────────┐  UDP (20 Hz)   ┌──────────────┐  EventBus   ┌──────────────┐
│  YKI     │ ──────────────▶│ udp_listener  │───────────▶│  Map (enemy, │
│ (Jetson) │◀───────────────│              │            │  HSS, QR)    │
└──────────┘  UDP broadcast │unified_broadcaster│       └──────────────┘
```

### QR Waypoint Akışı (önemli!):

```
1. Kullanıcı haritada QR hedefi seçer → _on_qr_map_set() → state.qr_lat/lon
2. Kullanıcı control_window'da KAYDET'e basar → _on_qr_preview()
   → qr_geometry.plan_qr_waypoints([], mi, tuning) → event_bus.qr_preview_ready
   → Map+ _on_qr_preview_ready() → haritada sarı önizleme noktaları
   ⚠️ Bu önizleme SADECE edit modunda görselleştirme içindir, YKI'ye GİTMEZ!
3. Kullanıcı GÖNDER'e basar → _on_qr_send()
   → qr_param_section._save() (UDP QR_PARAMETRE)
   → qr_slider_widget.commit_staged() (TCP tuning)
   → YKI yeni paramları alır, plan_qr_waypoints() çalıştırır
4. YKI → UDP QR_MISSION_PLAN → udp_listener → state.qr_mission_plan
   → event_bus.waypoints_updated → Map+ _merge_qr_mission_plan()
   → QR WP'ler (seq 6-10) gerçek değerlerle değiştirilir
5. Kullanıcı Map+'ta WRITE'a basar → prepare_mission() + merge → MAVLink upload
```

## 4. Önemli Kurallar / "Bozmayın" Listesi

### ⚠️ QR Preview Yayınlanmamalı
`_on_qr_preview()` ile oluşturulan waypoint'ler **KESİNLİKLE** hiçbir yere
gönderilmemeli. Sadece haritada sarı noktalar olarak gösterilir. YKI'ye veya
uçağa upload edilmez.

### ⚠️ İki Farklı Koordinat Matematiği Var
- `qr_geometry.py`: **Düz dünya** (flat-earth) — `get_offset_location_xy()`
- `geo_math.py`: **Küresel dünya** (great-circle) — `destination_point()`
- `mission_params.py` placeholder QR WP'ler: **Lineer interpolasyon** (dümdüz lat/lon)

Bu üç yöntem aynı mesafe/bearing için **farklı** lat/lon üretir!

### ⚠️ QR Mission Plan Merge (seq 6-10)
`map_plus_window.py` → `_QR_SEQ_MAP = {6: "entry_start", 7: "entry_end", 8: "dive_mid", 9: "entry_dive", 10: "exit_dive"}`
Bu eşleme `qr_geometry.plan_qr_waypoints()` çıktısıyla uyumlu olmalı.

### ⚠️ MAVLink Frame Değerleri
- **seq 0 (HOME)**: `frame=0` (MAV_FRAME_GLOBAL — mutlak)
- **Diğer tüm WP'ler**: `frame=6` (MAV_FRAME_GLOBAL_RELATIVE_ALT — home'a göre)
- İrtifalar `frame=6` için **home'a relatif** olmalı, MSL değil!

### ⚠️ Fence (Saha Sınırı) Farkı
- **Preview** (control_window `_on_qr_preview`): `plan_qr_waypoints([], ...)` — boş fence
- **YKI**: `plan_qr_waypoints(fences, ...)` — gerçek fence'lerle
- Eğer fence'ler rüzgar yönlü yaklaşmayı engelliyorsa, YKI farklı bearing seçer
  → **önizleme ile gerçek WP'ler farklı konumda olur!**

### ⚠️ Tuning Paramları İki Yerde
- `DEFAULT_QR_TUNING` (qr_geometry.py) — YKI ile aynı default'lar
- `qr_slider_widget.current_tuning()` — staged (commit edilmemiş) değerler
- Preview staged değerleri kullanır, YKI committed değerleri → fark olabilir!

### ⚠️ QR_COORDS Broadcast Kuralı
- `unified_broadcaster._build_yki_payload()`: QR_COORDS sadece `qr_source != 0`
  iken pakete eklenir (Bekleme modunda YKI'ya boş/0 koordinat gitmez).
- `qr_saved` event'i her durumda YKI'ya anında broadcast yapar.

### ⚠️ takeoff_direction Kullanıcı Ayarı
- `mission_params.py`: `takeoff_direction` (0=sol, 1=sağ) **kullanıcı ayarıdır**,
  `prepare_mission()` bu değeri doğrudan kullanır. Otomatik loiter tarafı tespiti
  kaldırılmıştır — kullanıcı ne seçtiyse o geçerlidir.

### ⚠️ accept_radius İki Kaynaktan Gelir
- `mission_params.wp_accept_radius` → `prepare_mission()` → tüm NAV_WAYPOINT'lerin `param2`'si
- YKI `QR_MISSION_PLAN` → `accept_radius` → merge sırasında `param2`'ye yazılır
- QR WP'ler için YKI'nın `accept_radius` değeri önceliklidir (tuning.wp_tolerance)

## 5. UI Ölçeklendirme (DPI)

- `ui_scale.py`: `UI_SCALE` faktörü, `scale()`, `scale_f()`, `scale_pt()`
- Referans çözünürlük: 1920×1080
- Tüm sabit piksel değerleri `scale()` ile sarılmalı
- HUD widget'ları kendi içinde `_s()` metoduyla widget yüksekliğine göre ölçeklenir (`REF_H = 375`)

## 6. HUD Mimarisi

`hud_widget.py` — tek bir `QWidget`, tüm HUD'u `paintEvent` içinde `QPainter` ile çizer:

```
┌──────────────────────────────────────────────────┐
│  [Heading Tape]                    [Signal+Clock]│ ← head_h
├──────────────────────────────────────────────────┤
│[XTrack]                           [Alt Tape+VSI]│
│[Speed Tape]  [Sky/Ground/Pitch]   [Alt Info]    │ ← fly_h
│[Speed Info]  [Roll/Aircraft]                    │
├──────────────────────────────────────────────────┤
│  [PreArm Status]                                 │
│  [VIB | EKF | GPS | THR CLB WND]                │ ← bottom_row
└──────────────────────────────────────────────────┘
```

Çizim sırası (z-order): Sky/Ground → Pitch Ladder → Roll → Aircraft → FPV →
Heading → XTrack → Speed Tape → Alt Tape → VSI → Signal → Speed Info →
Alt Info → Banners → AOA → PreArm → Bottom Status → Center Message → No Link

## 7. Sık Karşılaşılan Sorunlar

| Sorun | Çözüm |
|-------|-------|
| `scale()` import hatası | `from ui_scale import scale` |
| HUD'da siyah ekran | `WA_OpaquePaintEvent` attribute'unu kontrol et |
| `drawPixmap` ikon gözükmüyor | İkon dosyasının `images/` altında olduğunu doğrula |
| QR preview ile gerçek WP farklı | Fence farkı veya state.qr_lat/lon güncel değil |
| MAVLink "No Data" uyarısı | `HEARTBEAT_TIMEOUT` (5 sn) dolmuş olabilir |
| EventBus signal bağlantı kopması | `try/except` ile sar, `disconnect()` öncesi kontrol et |
