"""Проба (GitHub Actions): можно ли надёжно узнать последнюю версию драйверов AMD и Intel
с их официальных страниц загрузки — чтобы показывать «на сайте есть новее» без запуска
их программ. Только печатает найденное; программа этим пока не пользуется.
"""

from __future__ import annotations

import re
import sys
import urllib.request

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        pass

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"

PAGES = {
    # Intel Arc & Iris Xe Graphics — Windows (страница загрузки 785597)
    "Intel Graphics": ("https://www.intel.com/content/www/us/en/download/785597/intel-arc-iris-xe-graphics-windows.html",
                       r"https://downloadmirror\.intel\.com/\d+/gfx_win_[\d.]+\.exe", r"gfx_win_([\d.]+)\.exe"),
    # Intel Wi-Fi (страница 19351)
    "Intel Wi-Fi": ("https://www.intel.com/content/www/us/en/download/19351/windows-10-and-windows-11-wi-fi-drivers-for-intel-wireless-adapters.html",
                    r"https://downloadmirror\.intel\.com/\d+/WiFi-[\d.]+-Driver64-Win10-Win11\.exe", r"WiFi-([\d.]+)-Driver"),
    # AMD Software: Adrenalin Edition (общая страница драйверов)
    "AMD Adrenalin": ("https://www.amd.com/en/support/download/drivers.html",
                      r"https://drivers\.amd\.com/drivers/[^\"'\s<>]+?\.exe", r"adrenalin-edition-([\d.]+)"),
}

found = 0
for name, (url, link_re, ver_re) in PAGES.items():
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.8",
                                                   "Referer": "https://www.amd.com/" if "amd" in url else url})
        page = urllib.request.urlopen(req, timeout=40).read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        print(f"{name}: страница недоступна: {type(e).__name__}: {e}")
        continue
    links = sorted(set(re.findall(link_re, page)))
    vers = sorted(set(re.findall(ver_re, " ".join(links) or page)))
    print(f"{name}: страница {len(page)} байт, ссылок {len(links)}, версии {vers[:5]}")
    for link in links[:4]:
        print("   ", link)
    found += bool(links)
print(f"\nИтог: удалось прочитать {found} из {len(PAGES)}")
