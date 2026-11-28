# ANAFARTA İHA – Teknofest Savaşan İHA Görev Yazılımı

Bu depo, geçen yıl yarışmada kullanılan yazılımın tamamını içerir. Yeni gelenlerin "ne, nerede, neden" sorusuna cevap bulması için yazıldı. Bilinen hatalar `BILINEN_HATALAR.md` dosyasında, kodu değiştirmeden önce okuyun.

## Klasör yapısı

| Klasör | İçerik |
|---|---|
| `yki_gorev/` | YKİ görev kodu (`anafarta.py` ve `gorev_*.py`), hedef seçim modeli `model_engagement_xgb.json` |
| `jetson/` | Jetson ana programı `kod.py` |
| `umutaat/` | Jetson pipeline'ları, DeepStream-Yolo config ve kaynak dosyaları, `route_pc_relay.py` |
| `AYKI/` | PyQt6 yer kontrol arayüzü ve `Dış Kodlar/` (sahte sunucu, yayın araçları) |
| `docs/` | Mermaid şemaları |

## 1. Genel mimari

```mermaid
flowchart TD
    UCAK["Uçak<br/>(ArduPlane / Pixhawk)"]
    YKI["YKİ görev bilgisayarı<br/>(anafarta.py ve gorev_*.py)"]
    AYKI["AYKI yer kontrol arayüzü<br/>(PyQt6)"]
    JETSON["Jetson<br/>(kod.py)"]
    RELAY["route_pc_relay.py<br/>(Rota PC)"]
    SUNUCU["Yarışma sunucusu<br/>(10.0.0.10)"]

    UCAK -- MAVLink --> YKI
    UCAK -- MAVLink --> AYKI
    YKI <-- "UDP / TCP" --> JETSON
    AYKI <-- "UDP / TCP" --> YKI
    JETSON -- "MPEG-TS / UDP" --> RELAY
    RELAY -- unicast --> SUNUCU
```

- **Jetson** kamerayı okur, YOLO ile rakipleri bulur, QR okur, kilitlenme sayacını tutar.
- **YKİ görev bilgisayarı** hedef seçer, uçağa MAVLink komutu verir, yarışma sunucusuyla konuşur.
- **AYKI** pilotun/operatörün kullandığı yer istasyonu arayüzüdür.

### Görev modları (`MOD_MESAJI`)

| Mod | Anlamı |
|---|---|
| 0 | İntikal (hedefe yaklaşma) |
| 1 | YOLO kilitlenme |
| 2 | QR / kamikaze |
| 3 | HSS (hava savunma) kaçınma |
| 4 | Bekleme (standby) |

### Portlar

| Port | Kullanım |
|---|---|
| UDP 5009 | Jetson ↔ YKİ |
| UDP 37003 / 37004 | Localhost, C# arayüzü |
| TCP 5555 | Panel komutları (`TCPCommandHandler`) |

---

## 2. YKİ görev kodu

Çalıştırılan dosya: `anafarta.py`. Modüller birbirine şu sırayla bağlıdır:

```mermaid
flowchart LR
    YA["yardimci_araclar"] --> GH["gorev_haberlesme"]
    GH --> PX["pixhawk"]
    PX --> SH["sunucu_haberlesme"]
    SH --> HS["gorev_hedef_secim"]
    HS --> INT["gorev_intikal"]
    HS --> QR["gorev_qr"]
    HS --> HSS["gorev_hss"]
    INT --> ANA["anafarta.py<br/>(giriş noktası)"]
    QR --> ANA
    HSS --> ANA
```

`anafarta.py` büyük harfli ayar sabitlerini `ayarlari_dagit` ile tüm modüllere dağıtır. Bir parametreyi değiştirmek istiyorsanız önce buraya bakın.

| Dosya | Ne yapar |
|---|---|
| `anafarta.py` | Giriş noktası. Tüm yapılandırma sabitleri, thread başlatma ve `main_mission_loop` (MOD'a göre görev seçimi) burada. |
| `pixhawk.py` | MAVLink bağlantısı (`pymavlink`). `avci` nesnesi (`UcakBilgileri`) uçak durumunu tutar. `_send_reposition` (DO_REPOSITION) ve `_send_change_speed` (DO_CHANGE_SPEED) komutları, GUIDED modda minimum hız tabanı (14 m/s), airspeed düşünce toparlama ve `GCS_SPEED_MODE` ile sabit hız override (yumuşak geçişli). |
| `gorev_haberlesme.py` | Ortak durum sözlüğü `udp_sanal_servolar`. Jetson/arayüz UDP sunucuları, panel için TCP sunucusu, `FENCE_LIST` işleme. |
| `sunucu_haberlesme.py` | Yarışma sunucusu iletişimi: giriş, telemetri gönderme, kilitlenme bildirimi, kamikaze paketi, HSS koordinatı ve QR koordinatı alma. `Giden`/`Gelen` veri sınıfları. |
| `gorev_hedef_secim.py` | `EnemySelector.select_best_pro`: XGBoost ile rakip skorlama. `BlacklistManager` (elenen hedefler), `TargetTracker` (histerezisli hedef değiştirme; `switch_margin` 0.08, bekleme 30 sn), `model_yukle`. |
| `gorev_intikal.py` | MOD 0/1. `intikal_speed_profile`, `control_speed`, `control_altitude`, `run_intikal_mission`: seçilen hedefe hız ve irtifa profiliyle gider, yeterince yaklaşınca kilit fazını devralır. |
| `gorev_qr.py` | MOD 2. `QRParams`, `plan_qr_waypoints` (4 waypoint'lik dalış rotası), `qr_plan_watcher`, `QRDetectionState`, `run_qr_mission`. QR okununca kamikaze paketi gönderilir. |
| `gorev_hss.py` | MOD 3. `HSSParams`, `hss_avoidance_step`: potansiyel alan yöntemiyle hava savunma bölgelerinden ve saha sınırından kaçınma. |
| `yardimci_araclar.py` | Coğrafi hesaplar: mesafe, bearing, poligon içinde mi, ENU dönüşümü, `normalize_fence_list`. |
| `model_engagement_xgb.json` | Hedef seçim modeli. 12 feature, 1999 ağaç, `reg:squarederror`, çıktı −1..1 arasına kırpılır. |

---

## 3. Jetson kodu

### `kod.py` (güncel Jetson ana programı)

- DeepStream/GStreamer pipeline'ı ve `pyds` probe'ları: `ai_sink_pad_buffer_probe` (YOLO), `qr_sink_pad_buffer_probe` (WeChat QR), `osd_sink_pad_buffer_probe` (ekrana çizim).
- `TargetTracker`, `FrameLabelStore`, `TECSParamController`, `QRMissionController`.
- `main_mission_loop`: kilit fazı güdümü.
- `listen_udp_port` / `udp_send_data`: YKİ ile haberleşme.
- `LogManager` ve otomatik yeniden başlatma (`MAX_RESTARTS=10`).

### `umutaat/`

| Yol | Ne yapar |
|---|---|
| `pipeline/jetson_nx/solo/pipeline_ucus*.py` | Gerçek kamera ile uçuş pipeline'ı. |
| `pipeline/jetson_nx/solo/pipeline_sim*.py` | Simülasyon girişli pipeline. |
| `*_multistream`, `*_YOLO_qr`, `*_partial_disable`, `ensemble/` | Aynı pipeline'ın çoklu akış, YOLO+QR dallı, kısmi devre dışı ve ensemble varyantları. |
| `DeepStream-Yolo/` | DeepStream-Yolo kütüphanesi: özel parser (C++), config dosyaları, `.onnx`/`.engine` modeller. QR modelleri `qrdet-n_*`. |
| `route_pc_relay.py` | Rota PC'sinde çalışır. Jetson'ın MPEG-TS videosunu alıp yarışma sunucusuna (10.0.0.10) unicast iletir. Yarışma ağında broadcast/multicast kullanılmaz. |

---

## 4. AYKI – yer kontrol arayüzü (PyQt6)

Eskiden Mission Planner üzerinden çalışıyordu, şimdi uçağa doğrudan MAVLink ile bağlanır. Ayrıntılar için `STANDALONE_MIGRATION.md` ve `PROJECT_CONTEXT.md`.

| Grup | Dosyalar | Görev |
|---|---|---|
| Giriş ve durum | `main.py`, `app_state.py`, `event_bus.py`, `data_types.py`, `paths.py`, `shutdown.py` | Uygulama başlatma, ortak durum, bileşenler arası olay yolu (EventBus). |
| Bağlantılar | `vehicle_link.py` | Uçağa MAVLink bağlantısı. |
| | `udp_listener.py` | YKİ'den rakip, HSS ve QR planı dinler. |
| | `unified_broadcaster.py` | YKİ'ye UDP gönderir. |
| | `yki_tcp_client.py` | YKİ'ye TCP (slider parametreleri). |
| Pencere ve modlar | `control_window.py`, `mode_manager.py` | Ana pencere, uçuş modu yönetimi. |
| Harita | `map_plus_window.py` | Waypoint düzenleme, QR önizleme. |
| | `tile_map_widget.py` | QPainter ile harita çizimi. |
| | `caching_tile_server.py`, `prefetch.py` | Çevrimdışı harita önbelleği. |
| HUD / durum | `hud_widget.py`, `link_status_bar.py`, `altitude_side_widget.py`, `heading_widget.py`, `wind_widget.py` | Uçuş göstergeleri ve bağlantı durumu. |
| Görev planı | `mission_params.py` | 17 WP'lik görev planı. |
| | `mission_upload_dialog.py` | Görevi uçağa yükleme. |
| | `qr_geometry.py` | YKİ'deki QR hesabının kopyası. |
| | `qr_param_*.py`, `qr_slider_widget.py` | QR parametre panelleri. |
| | `geo_math.py`, `cone_math.py` | Coğrafi ve koni hesapları. |
| Paneller | `hss_control_widget.py`, `enemy_list_widget.py`, `dynamic_params_widget.py`, `slider.py` | HSS, rakip listesi, canlı parametre ayarı. |
| Video | `video_manager_yenilenen.py` | GStreamer ile görüntüleme, kayıt, yeniden yayın. |
| Diğer | `servo_sender.py`, `tracking_backend.py`, `udp_port_monitor.py`, `script_tabs.py`, `communication_section.py` | Servo, takip, port izleme, betik sekmeleri. |

### Test ve yayın araçları (`Dış Kodlar/`)

| Dosya | Ne yapar |
|---|---|
| `sunucu Kodu/fake_server.py` + `ui.html` | Yarışma sunucusunu taklit eden sahte sunucu (Flask). Sunucuya bağlanmadan test için. |
| `stream Kodu/sunucu_yayin.py` | Video yayınlama, UDP ve RTSP girişi arasında geçiş. |
| `stream Kodu/stream_rtsp.py`, `stream_udp.py` | RTSP ve UDP yayın yardımcıları. |

---

## Model dosyaları

Büyük model dosyaları bu depoda **yoktur**, ekibin Drive klasöründe tutulur:

**Drive linki:** `BURAYA_DRIVE_LINKI_EKLENECEK`

| Dosya türü | Not |
|---|---|
| `*.onnx` | YOLO ve QR modellerinin kaynak hali. |
| `*.engine` | TensorRT çıktısı. Jetson'a ve TensorRT sürümüne özeldir, başka cihazda çalışmaz. Yeni cihazda `.onnx`'ten yeniden üretilir. |
| `qrdet-n_*` | QR algılama modelleri. |

Depoda kalan tek model dosyası `model_engagement_xgb.json` (hedef seçim modeli). Drive'dan indirdiğiniz dosyaları `umutaat/DeepStream-Yolo/` altında ilgili config dosyalarının beklediği yola koyun.
