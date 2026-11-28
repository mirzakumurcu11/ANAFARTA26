"""Uygulama geneli TEK font — Space Grotesk.

`fonts/` klasöründeki tüm .ttf/.otf dosyaları açılışta QFontDatabase'e
yüklenir; böylece font işletim sisteminde KURULU OLMASA bile uygulama her
PC'de birebir aynı görünür (Linux/eski Windows dahil).

Kullanım:
  - main.py, QApplication oluşturulduktan HEMEN sonra `load_app_fonts()`
    çağırır ve `app.setFont(QFont(UI_FONT_FAMILY))` ile varsayılanı kurar.
  - Elle çizen widget'lar (HUD, wind, altitude, throttle, harita overlay…)
    `QFont(UI_FONT_FAMILY, size)` kullanır.
  - Stylesheet'ler `FONT_STACK` kullanır (kurulu değilse güvenli iniş).

Font dosyalarını koymak için: proje kökünde `fonts/` klasörü aç, içine
`SpaceGrotesk-Regular.ttf`, `SpaceGrotesk-Bold.ttf` vb. bırak.
"""
import os

from PyQt6.QtGui import QFont, QFontDatabase

# Uygulamanın her yerinde kullanılacak tek aile adı.
UI_FONT_FAMILY = "Space Grotesk"

# Stylesheet'ler için güvenli fallback zinciri: Space Grotesk yoksa (henüz
# .ttf konmadıysa) çirkin serif yerine düzgün bir sans-serif'e düşer.
FONT_STACK = "'Space Grotesk','Bahnschrift','Segoe UI',sans-serif"

_FONTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
_loaded = False


def load_app_fonts() -> None:
    """`fonts/` içindeki tüm font dosyalarını uygulamaya yükle (bir kez)."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    if not os.path.isdir(_FONTS_DIR):
        return
    for name in sorted(os.listdir(_FONTS_DIR)):
        if name.lower().endswith((".ttf", ".otf")):
            QFontDatabase.addApplicationFont(os.path.join(_FONTS_DIR, name))


def ui_font(size: int = 10, weight: int | None = None) -> QFont:
    """Uygulama fontundan QFont üret (elle çizen widget'lar için kısayol)."""
    f = QFont(UI_FONT_FAMILY, size)
    if weight is not None:
        f.setWeight(weight)
    return f
