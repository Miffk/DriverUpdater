"""Источник: драйверы сети, встроенные в программу (версия DriverUpdater-Offline.exe).

Зачем: после установки Windows часто нет драйвера Wi-Fi или сетевой карты — а значит,
нет и интернета, чтобы его скачать. В этой версии программы драйверы самых
распространённых сетевых адаптеров уже лежат внутри.

Откуда они: при сборке программы на GitHub (packaging/build_netpack.py) драйверы
скачиваются из официального каталога Microsoft, проверяется цифровая подпись, из INF
выписываются коды поддерживаемых устройств. Всё это — в netpack/manifest.json.
На компьютере пользователя файл сверяется по SHA-256 перед установкой.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from functools import lru_cache
from pathlib import Path

from ..models import Device, DriverOffer, SystemInfo

ID_RE = re.compile(r"(PCI\\VEN_[0-9A-F]{4}&DEV_[0-9A-F]{4}|USB\\VID_[0-9A-F]{4}&PID_[0-9A-F]{4}"
                   r"|SDIO\\VID_[0-9A-F]{4}&PID_[0-9A-F]{4})", re.I)


def pack_dir() -> Path:
    base = getattr(sys, "_MEIPASS", None)
    return (Path(base) / "driverupdater" / "netpack") if base else Path(__file__).resolve().parent.parent / "netpack"


@lru_cache(maxsize=1)
def manifest() -> dict:
    try:
        return json.loads((pack_dir() / "manifest.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def available() -> bool:
    return bool(manifest().get("packages"))


def short_id(hwid: str) -> str:
    """PCI\\VEN_8086&DEV_2723&SUBSYS_00848086&REV_1A → PCI\\VEN_8086&DEV_2723."""
    m = ID_RE.search(hwid or "")
    return m.group(1).upper() if m else ""


def _win11_min(products: str) -> int:
    """«Windows 11 Client, version 22H2 and later» → 22. Для «Windows 10…» — 0 (подходит всем)."""
    if "windows 10" in products.lower():
        return 0
    m = re.search(r"version (\d{2})h\d", products, re.I)
    return int(m.group(1)) if m else 21


def find_for_device(device: Device, system: SystemInfo) -> DriverOffer | None:
    m = manifest()
    if not m.get("packages"):
        return None
    ids = {short_id(h) for h in device.all_ids} - {""}
    if not ids:
        return None
    candidates = []
    for p in m["packages"]:
        if not ids & {x.upper() for x in p.get("hwids", [])}:
            continue
        products = p.get("products", "")
        if not system.is_windows11 and "windows 10" not in products.lower():
            continue  # пакет только для Windows 11
        if system.arch and system.arch != "x64":
            continue  # в наборе только 64-битные драйверы
        candidates.append(p)
    if not candidates:
        return None
    best = max(candidates, key=lambda p: (p.get("date", ""), p.get("version", "")))
    return DriverOffer(
        source="offline", title=best.get("title", "Встроенный драйвер"), version=best.get("version", ""),
        date=best.get("date", ""), hardware_id=next(iter(ids)), provider=best.get("provider", ""),
        driver_class="Net", update_id=best["id"], size_bytes=int(best.get("size", 0)),
    )


def package_file(update_id: str) -> tuple[Path, str]:
    """Путь к файлу пакета и его ожидаемая SHA-256."""
    for p in manifest().get("packages", []):
        if p["id"] == update_id:
            return pack_dir() / p["file"], p.get("sha256", "")
    raise RuntimeError("встроенный драйвер не найден в программе")


def verify(path: Path, sha256: str) -> None:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    if not sha256 or h.hexdigest().lower() != sha256.lower():
        raise RuntimeError("встроенный драйвер повреждён (контрольная сумма не совпала)")


def inf_hardware_ids(text: str) -> set[str]:
    """Коды устройств, которые поддерживает INF-файл (для сборки набора)."""
    return {m.upper() for m in ID_RE.findall(text)}
