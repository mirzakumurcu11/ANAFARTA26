#!/usr/bin/env python3
"""Operasyon öncesi tile ön-çekme (prefetch) script'i.

Mission Planner'ın sağ tık → Prefetch özelliği gibi çalışır:
belirtilen bölgeyi ve zoom aralığını tarayıp tile'ları
anafarta_pyqt/tiles/ altına indirir.

Kullanım:
  python prefetch.py                          # Anafarta varsayılan bölgesi
  python prefetch.py --lat1 40.1 --lat2 40.3 --lon1 26.1 --lon2 26.4
  python prefetch.py --zmin 10 --zmax 17 --source esri
  python prefetch.py --source osm             # OSM (yavaş, kısıtlı)

Uyarı:
  - ESRI ToS: bulk downloada izin vermez, ama kişisel kullanım/prefetch
    genelde tolere edilir. Üretimde MapTiler API key kullan.
  - OSM: bulk download yasak. Sadece test için.
"""

import argparse
import math
import os
import sys
import time
from pathlib import Path
from typing import Optional
from urllib.request import Request, urlopen

# anafarta_pyqt dizinine göre yollar
_SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(_SCRIPT_DIR))

from paths import TILES_DIR

# ── Tile kaynakları ─────────────────────────────────────────────────────
SOURCES: dict = {
    "esri": (
        "https://server.arcgisonline.com/ArcGIS/rest/services/"
        "World_Imagery/MapServer/tile/{z}/{y}/{x}"
    ),
    "osm": "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
}

# Cache dizini (caching_tile_server.py ile aynı)
CACHE_DIR = TILES_DIR

USER_AGENT = "anafarta-prefetch/1.0"


def deg2tile(lat: float, lon: float, zoom: int) -> tuple[int, int]:
    """Enlem/boylam → tile x,y (Web Mercator)."""
    n = 2 ** zoom
    x = int((lon + 180.0) / 360.0 * n)
    lat_rad = math.radians(lat)
    y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return x, y


def prefetch(
    lat_min: float, lat_max: float,
    lon_min: float, lon_max: float,
    z_min: int = 10, z_max: int = 17,
    source: str = "esri",
    delay: float = 0.1,
    skip_existing: bool = True,
) -> int:
    """Belirtilen bölgeyi tara, tile'ları cache'e indir.

    Returns: toplam indirilen tile sayısı.
    """
    tile_url = SOURCES.get(source)
    if tile_url is None:
        raise ValueError(f"Bilinmeyen kaynak: {source}. Seçenekler: {list(SOURCES)}")

    total_downloaded = 0

    for z in range(z_min, z_max + 1):
        x0, y0 = deg2tile(lat_max, lon_min, z)
        x1, y1 = deg2tile(lat_min, lon_max, z)

        # x0 ≤ x1, y0 ≤ y1 garantisi
        if x0 > x1:
            x0, x1 = x1, x0
        if y0 > y1:
            y0, y1 = y1, y0

        total_tiles = (x1 - x0 + 1) * (y1 - y0 + 1)
        print(f"  zoom {z:2d}:  {total_tiles:6d} tile  "
              f"(x:[{x0}..{x1}], y:[{y0}..{y1}])")

        count = 0
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                cache_path = CACHE_DIR / str(z) / str(x) / f"{y}.png"

                if skip_existing and cache_path.is_file():
                    continue

                cache_path.parent.mkdir(parents=True, exist_ok=True)

                # ESRI formatı {z}/{y}/{x}, OSM formatı {z}/{x}/{y}
                if source == "esri":
                    url = tile_url.format(z=z, y=y, x=x)
                else:
                    url = tile_url.format(z=z, x=x, y=y)

                try:
                    req = Request(url, headers={"User-Agent": USER_AGENT})
                    with urlopen(req, timeout=8) as resp:
                        data = resp.read()
                    cache_path.write_bytes(data)
                    count += 1
                    total_downloaded += 1
                except Exception as e:
                    print(f"    HATA  z{z}/{x}/{y}: {e}", file=sys.stderr)

                # Nazik ol — rate limiting
                time.sleep(delay)

        if count:
            print(f"  ✓ zoom {z}: {count} yeni tile indirildi")
        else:
            print(f"  ✓ zoom {z}: hepsi cache'deydi")

    return total_downloaded


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Anafarta tile prefetch — operasyon bölgesini önceden indir",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--lat1", type=float, default=40.10,
                        help="Güney enlem sınırı (default: 40.10)")
    parser.add_argument("--lat2", type=float, default=40.30,
                        help="Kuzey enlem sınırı (default: 40.30)")
    parser.add_argument("--lon1", type=float, default=26.10,
                        help="Batı boylam sınırı (default: 26.10)")
    parser.add_argument("--lon2", type=float, default=26.40,
                        help="Doğu boylam sınırı (default: 26.40)")
    parser.add_argument("--zmin", type=int, default=10,
                        help="Minimum zoom seviyesi (default: 10)")
    parser.add_argument("--zmax", type=int, default=17,
                        help="Maksimum zoom seviyesi (default: 17)")
    parser.add_argument("--source", choices=list(SOURCES), default="esri",
                        help="Tile kaynağı (default: esri)")
    parser.add_argument("--delay", type=float, default=0.1,
                        help="Tile'lar arası bekleme saniye (default: 0.1)")
    parser.add_argument("--force", action="store_true",
                        help="Cache'dekileri bile yeniden indir")

    args = parser.parse_args()

    # Koordinat doğrulama
    lat_min, lat_max = min(args.lat1, args.lat2), max(args.lat1, args.lat2)
    lon_min, lon_max = min(args.lon1, args.lon2), max(args.lon1, args.lon2)

    print("=" * 60)
    print("ANAFARTA TILE PREFETCH")
    print("=" * 60)
    print(f"  Bölge:      ({lat_min:.3f}, {lon_min:.3f}) - "
          f"({lat_max:.3f}, {lon_max:.3f})")
    print(f"  Zoom:       {args.zmin} - {args.zmax}")
    print(f"  Kaynak:     {args.source}")
    print(f"  Cache:      {CACHE_DIR}")
    print(f"  Delay:      {args.delay}s")
    print(f"  Zorla:      {'Evet' if args.force else 'Hayır (varsa atla)'}")
    print()

    start = time.time()
    count = prefetch(
        lat_min, lat_max, lon_min, lon_max,
        z_min=args.zmin, z_max=args.zmax,
        source=args.source,
        delay=args.delay,
        skip_existing=not args.force,
    )
    elapsed = time.time() - start

    print()
    print("=" * 60)
    print(f"  Toplam: {count} yeni tile indirildi, "
          f"{elapsed:.0f} saniye")
    print(f"  Cache dizini: {CACHE_DIR}")
    print("=" * 60)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
