"""Живая проверка каталогов производителей ноутбуков (Lenovo, Dell, HP, ASUS) (запускается в GitHub Actions).

Печатает, сколько драйверов нашлось для нескольких известных моделей, и пример пакета —
чтобы было видно, что формат каталогов разбирается правильно.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from driverupdater.models import SystemInfo  # noqa: E402
from driverupdater.providers import oem  # noqa: E402

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        pass


def show(label: str, fn) -> bool:
    try:
        pkgs = fn()
    except Exception as e:  # noqa: BLE001
        print(f"{label}: ОШИБКА {type(e).__name__}: {e}")
        return False
    print(f"{label}: драйверов {len(pkgs)}")
    for p in pkgs[:3]:
        print(f"   {p.title} | {p.category} | драйвер {p.driver_version or '?'} | {p.date} | кодов {len(p.hwids)}"
              f" | {p.url} | тихо: {' '.join(p.silent)}")
    return bool(pkgs)


ok = {}
# Lenovo: ThinkPad X1 Carbon Gen 9 (20XW), IdeaPad 5 14ALC05 (82LM)
for mtm in ("20XW", "82LM"):
    ok[f"Lenovo {mtm}"] = show(f"Lenovo {mtm}", lambda m=mtm: oem.lenovo_packages(
        SystemInfo(manufacturer="LENOVO", model=m + "0000XX", os_build=26100, arch="x64")))

# Dell: берём первые модели из общего индекса — так проверка не зависит от того,
# угадали ли мы код конкретной модели.
try:
    index = oem._cab_xml(oem._get(oem.DELL_INDEX))
    skus = [m.get("systemID") for m in index.iter("Model") if m.get("systemID")]
    print(f"Dell: моделей в индексе {len(skus)}, например {skus[:5]}")
    for sku in ["0A6E", "0A1D"] + skus[:1]:
        ok[f"Dell {sku}"] = show(f"Dell {sku}", lambda s=sku: oem.dell_packages(
            SystemInfo(manufacturer="Dell Inc.", sku=s, os_build=26100, arch="x64")))
except Exception as e:  # noqa: BLE001
    print(f"Dell: индекс недоступен: {type(e).__name__}: {e}")

# HP: EliteBook 840 G7 (8723), ProBook 450 G8 (880D), EliteBook 840 G8 (8846)
for plat in ("8723", "880D", "8846"):
    ok[f"HP {plat}"] = show(f"HP {plat}", lambda p=plat: oem.hp_packages(
        SystemInfo(manufacturer="HP", board_product=p, os_build=26100, arch="x64")))

# ASUS: VivoBook 15 (X515EA), ROG Strix G15 (G513QM), TUF Gaming F15 (FX506HC) — так их модель
# записана в Windows.
for model in ("VivoBook_ASUSLaptop X515EA_X515EA", "ROG Strix G513QM_G513QM", "ASUS TUF Gaming F15 FX506HC_FX506HC"):
    ok[f"ASUS {model}"] = show(f"ASUS {model}", lambda m=model: oem.asus_packages(
        SystemInfo(manufacturer="ASUSTeK COMPUTER INC.", model=m, os_build=26100, arch="x64")))

print("\nИтог:", {k: ("есть" if v else "нет") for k, v in ok.items()})
# Каждый производитель должен дать хотя бы одну модель с драйверами.
missing = [v for v in ("Lenovo", "Dell", "HP", "ASUS") if not any(ok[k] for k in ok if k.startswith(v))]
if missing:
    print("Не разобрались каталоги:", ", ".join(missing))
sys.exit(1 if missing else 0)
