# Bilinen Hatalar ve Tutarsızlıklar

Kod yarışmada çalıştı ama aşağıdakiler düzeltilmedi. Yeni sezonda önce bunlara bakın.

### Güvenlik
- `anafarta.py` içinde yorum satırlarında gerçek takım kimlik bilgileri duruyor. **Depo paylaşılmadan önce silinmeli**, şifre değiştirilmeli.
- `sunucu_haberlesme.py` varsayılan `TOKEN` değeri `fake_token_123`. Gerçek token ortam değişkeninden okunmalı.
- AYKI `config/settings.json` dosyası henüz gizli bilgi açısından kontrol edilmedi.

### Mantık hataları
| Dosya | Sorun | Etkisi |
|---|---|---|
| `kod.py` | `get_turn_direction` içinde `target_bearing + own_heading` kullanılıyor. `gorev_intikal.py` doğrusu olan `-` kullanıyor. | Dönüş yönü hesabı yanlış olabilir. |
| `gorev_intikal.py` | `"LOCK_DISTANCE"` okunuyor ama sözlükteki anahtar `"YOLO_LOCK_DISTANCE"`. | Kilit mesafesi hep varsayılan 70 m kalıyor. |
| `gorev_intikal.py` / `gorev_hedef_secim.py` | İrtifa kapısı farklı: intikal `TARGET_ALT_HIGH/LOW` okuyor (varsayılan 200/30, hiç set edilmiyor), hedef seçim 190/40 kullanıyor. | İki modül farklı irtifa aralıklarını geçerli sayıyor. |
| `gorev_hedef_secim.py` | `select_best_pro` içinde `blacklist.update` yorum satırı, `committed_id` kullanılmıyor. | Otomatik blacklist çalışmıyor, sadece elle ekleme var. |
| `pixhawk.py` | `receive_telemetry_from_uav` içinde `recv_match(blocking=True)` timeout'suz. | Mesaj hiç gelmezse bağlantı kopma kontrolü hiç çalışmaz. |
| `kod.py` / `gorev_haberlesme.py` | `YOLO_LOCK_CHASE_MARGIN_SPEED_DOWN`: `kod.py`'de −4.0, `gorev_haberlesme.py` varsayılanında +4.0. | İşaret karışıklığı, hız azaltma ters çalışabilir. |
| `gorev_qr.py` | Zamana +3 saat ekleniyor, sonra −3 saat çıkarılıyor. | Net etkisi sıfır ama kafa karıştırıcı. |

### Tutarsızlıklar
- `gorev_haberlesme.py` docstring'inde UDP 5008 yazıyor, kod 5009 kullanıyor.
- `gorev_haberlesme.py` içinde `YOLO_BBOX_MIN_COVERAGE` anahtarı iki kez tanımlı.
- Minimum uçuş irtifası: `anafarta.py`'de 25, sözlükte 30.
- `sunucu_haberlesme.py`: `_relogin_lock` iki kez tanımlı. QR koordinatı sunucudan alınamazsa sabit yedek koordinat (38.70129013, 27.45397528) kullanılıyor, yarışma sahasına uymayabilir.
- AYKI'de üç farklı koordinat hesabı var: düz dünya (`qr_geometry.py`), büyük daire (`geo_math.py`), doğrusal yer tutucu (`mission_params.py`). Aynı noktada küçük farklar çıkabilir.
- AYKI QR önizlemesi ile gerçek QR waypoint'leri farklı olabilir (fence farkı, staged ve commit edilmiş ayarlar). **QR önizlemesi uçağa asla yayınlanmamalı.**
- `map_plus_window.py` içinde QR waypoint eşlemesi seq 6–10 aralığına sabitlenmiş.

### Depo temizliği
Depoya girmemesi gerekenler: `.pyc`, derlenmiş `.o` dosyaları, büyük model dosyaları (23 MB), `tiles/` ve `recordings/` klasörleri. `.gitignore` eklenmeli.

### Not
AYKI widget dosyalarının çoğu (HUD, harita bileşenleri vb.) hata taraması yapılmadan yalnızca işlev olarak belgelendi. Bu dosyalarda burada listelenmeyen hatalar olabilir.
