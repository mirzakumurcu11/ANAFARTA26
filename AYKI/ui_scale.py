"""
Uygulama genelinde tek bir DPI/çözünürlük ölçek faktörü.

`init_scale(app)` QApplication oluşturulduktan hemen sonra (main.py içinde)
bir kez çağrılır; birincil ekranın kullanılabilir alanı 1920x1080 referans
çözünürlüğüne oranlanarak tek bir `UI_SCALE` hesaplanır ve 0.75x-1.5x
aralığında sınırlanır (çok küçük/çok büyük ekranlarda arayüzün okunaksız
ya da aşırı büyük olmasını önlemek için).

Kullanım:
    from ui_scale import scale, scale_pt, scale_f, UI_SCALE
    widget.setFixedWidth(scale(120))
    label.setStyleSheet(f"font-size: {scale_pt(9)}pt;")
    pen = QPen(color, scale_f(2.5))
"""

from __future__ import annotations

# Referans çözünürlük — tüm sabit piksel/punto değerleri bu çözünürlükte
# tasarlandı; UI_SCALE = 1.0 iken davranış tamamen mevcut (değişmeden önceki)
# ile birebir aynıdır.
REF_W = 1920.0
REF_H = 1080.0

MIN_SCALE = 0.75
MAX_SCALE = 1.5

# init_scale() çağrılana kadar nötr varsayılan (1.0 = eski sabit davranış).
UI_SCALE = 1.0


def init_scale(app=None) -> float:
    """Birincil ekranın kullanılabilir alanına göre `UI_SCALE`'i hesaplar,
    modül seviyesinde saklar ve döndürür. `main.py`'de `QApplication`
    oluşturulduktan hemen sonra bir kez çağrılmalıdır."""
    global UI_SCALE
    w = h = 0.0
    try:
        from PyQt6.QtWidgets import QApplication
        inst = app or QApplication.instance()
        screen = inst.primaryScreen() if inst is not None else None
        if screen is not None:
            geo = screen.availableGeometry()
            w, h = float(geo.width()), float(geo.height())
    except Exception:
        w, h = 0.0, 0.0

    if w <= 0 or h <= 0:
        factor = 1.0
    else:
        factor = min(w / REF_W, h / REF_H)

    UI_SCALE = max(MIN_SCALE, min(MAX_SCALE, factor))
    return UI_SCALE


def scale(px: float) -> int:
    """Bir piksel değerini (genişlik/yükseklik/konum) `UI_SCALE` ile
    ölçekler; widget boyutlandırma çağrıları için (int döner)."""
    return max(1, round(px * UI_SCALE))


def scale_pt(pt: float) -> float:
    """Bir punto (font-size) değerini `UI_SCALE` ile ölçekler."""
    return round(pt * UI_SCALE, 1)


def scale_f(px: float) -> float:
    """`scale()`'in kesirli (float) hali — `QPen` genişliği gibi ondalık
    değer kabul eden çağrılar için (örn. `QPen(color, scale_f(2.5))`)."""
    return px * UI_SCALE
