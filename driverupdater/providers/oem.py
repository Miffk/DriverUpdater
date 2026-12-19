"""Источник: официальные каталоги драйверов производителей ноутбуков — Lenovo, Dell, HP.

Те же каталоги используют их собственные программы (Lenovo System Update, Dell Command
Update, HP Image Assistant). В них есть то, чего нет у Microsoft: драйверы горячих клавиш,
управления питанием и беспроводной связью, датчиков, фирменные версии драйверов звука и т.п.

Как устроено:
  1. По производителю и модели ноутбука находим каталог именно этой модели.
  2. Берём из него только драйверы (без BIOS, прошивок и программ).
  3. Сопоставляем с устройствами по кодам оборудования и предлагаем, только если версия
     драйвера в каталоге НОВЕЕ установленной (или драйвера нет вовсе).
  4. Установщик скачивается только с сайта производителя, проверяется подпись
     производителя (и контрольная сумма из каталога), запускается в тихом режиме.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from .. import names, powershell
from ..models import Device, DriverOffer, SystemInfo
from ..versions import normalize_date, parse_version

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) DriverUpdater"
TIMEOUT = 40

VENDORS = {
    "Lenovo": {"signer": "Lenovo", "hosts": ("download.lenovo.com",)},
    "Dell": {"signer": "Dell", "hosts": ("downloads.dell.com", "dl.dell.com")},
    "HP": {"signer": "HP", "hosts": ("ftp.hp.com", "ftp.ext.hp.com", "hpia.hpcloud.hp.com")},
}
SITE_NAME = {"Lenovo": "Сайт Lenovo", "Dell": "Сайт Dell", "HP": "Сайт HP"}


@dataclass
class OemPackage:
    vendor: str
    id: str
    title: str
    version: str            # версия пакета
    driver_version: str     # версия драйвера внутри (по ней сравниваем), если известна
    date: str
    category: str
    url: str
    hwids: list[str] = field(default_factory=list)
    sha256: str = ""
    md5: str = ""
    size: int = 0
    silent: list[str] = field(default_factory=list)   # аргументы тихой установки
    ok_codes: tuple[int, ...] = (0, 3010)
    reboot_codes: tuple[int, ...] = (3010,)


# Найденные за этот запуск пакеты: установщик берёт отсюда команду и контрольные суммы.
_REGISTRY: dict[str, OemPackage] = {}


def package(update_id: str) -> OemPackage:
    p = _REGISTRY.get(update_id)
    if not p:
        raise RuntimeError("сведения о пакете производителя устарели — нажмите «Проверить снова»")
    return p


# ───────── общее ─────────

def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return resp.read()


def _strip_ns(root: ET.Element) -> ET.Element:
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def _xml(data: bytes) -> ET.Element:
    text = data.decode("utf-8-sig", errors="replace")
    return _strip_ns(ET.fromstring(text.strip()))


def _cab_xml(data: bytes) -> ET.Element:
    """Распаковать .cab с одним XML внутри (Dell, HP). Нужен expand.exe из Windows."""
    tmp = Path(tempfile.mkdtemp(prefix="DriverUpdater_oem_"))
    try:
        cab = tmp / "c.cab"
        cab.write_bytes(data)
        out = tmp / "x"
        out.mkdir()
        subprocess.run(["expand.exe", str(cab), "-F:*", str(out)], capture_output=True, timeout=120,
                       **powershell.NO_WINDOW)
        xmls = sorted(out.rglob("*.xml"), key=lambda p: p.stat().st_size, reverse=True)
        if not xmls:
            raise RuntimeError("в каталоге производителя нет XML")
        return _xml(xmls[0].read_bytes())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _child_text(el: ET.Element | None, *paths: str) -> str:
    if el is None:
        return ""
    for p in paths:
        node = el.find(p)
        if node is not None and (node.text or "").strip():
            return node.text.strip()
    return ""


def normalize_id(hwid: str) -> str:
    """Убираем уточнения, по которым драйверы обычно не различаются: SUBSYS, REV, CC, MI."""
    h = hwid.strip().upper().replace("*", "").replace("%", "")
    return re.split(r"&(?:SUBSYS|REV|CC|MI)_", h)[0]


def device_matches(device: Device, pkg_ids: list[str]) -> bool:
    if not pkg_ids:
        return False
    dev = [h.upper() for h in device.all_ids]
    for pid in pkg_ids:
        p = pid.strip().upper().replace("*", "").replace("%", "")
        if not p:
            continue
        if any(d.startswith(p) for d in dev):
            return True
        np = normalize_id(p)
        if np and any(normalize_id(d) == np for d in dev):
            return True
    return False


DRIVER_SKIP = re.compile(r"bios|uefi|firmware|прошив|diagnost|software|utilit|application|\bapp\b|manageab|"
                         r"security|tool", re.I)


# ───────── Lenovo ─────────

def lenovo_mtm(system: SystemInfo) -> str:
    m = (system.model or "").strip()
    return m[:4].upper() if re.match(r"^[0-9A-Z]{4}", m.upper()) else ""


def lenovo_packages(system: SystemInfo) -> list[OemPackage]:
    mtm = lenovo_mtm(system)
    if not mtm:
        return []
    os_name = "Win11" if system.is_windows11 else "Win10"
    try:
        idx = _xml(_get(f"https://download.lenovo.com/catalog/{mtm}_{os_name}.xml"))
    except OSError:
        if os_name == "Win10":
            raise
        idx = _xml(_get(f"https://download.lenovo.com/catalog/{mtm}_Win10.xml"))
    entries = []
    for p in idx.iter("package"):
        loc = p.get("location", "")
        cat = _child_text(p, "category")
        if loc and not DRIVER_SKIP.search(cat):
            entries.append((loc, cat))

    def load(entry):
        loc, cat = entry
        try:
            return parse_lenovo_package(_get(loc), loc, cat)
        except (OSError, ET.ParseError, ValueError):
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        return [p for p in pool.map(load, entries) if p]


def parse_lenovo_package(data: bytes, location: str, category: str) -> OemPackage | None:
    root = _xml(data)
    title = _child_text(root, "Title/Desc", "Title")
    fname = _child_text(root, "Files/Installer/File/Name")
    if not fname:
        return None
    base = location.rsplit("/", 1)[0]
    crc = _child_text(root, "Files/Installer/File/CRC")
    cmd = _child_text(root, "Install/Cmdline")
    rc = root.find("Install")
    codes = tuple(int(x) for x in re.findall(r"\d+", rc.get("rc", "0,3010"))) if rc is not None else (0, 3010)
    hw: list[str] = []
    for tag in ("_PnPID", "HardwareID"):
        hw += [(n.text or "").strip() for n in root.iter(tag) if (n.text or "").strip()]
    drv_ver = ""
    for drv in root.iter("_Driver"):
        v = _child_text(drv, "Version")
        if v:
            drv_ver = v.rstrip("^").strip()
            break
    args = []
    if cmd:
        # «%PACKAGEPATH%\n1abc.exe /VERYSILENT /NORESTART» → аргументы после имени файла
        tail = re.sub(r'^"?%PACKAGEPATH%\\?[^ "]+"?\s*', "", cmd.strip(), flags=re.I)
        args = tail.split() if tail else []
    return OemPackage(
        vendor="Lenovo", id="lenovo:" + root.get("id", fname).lower(), title=title or fname,
        version=_child_text(root, "Version") or root.get("version", ""), driver_version=drv_ver,
        date=normalize_date(_child_text(root, "ReleaseDate")), category=category,
        url=f"{base}/{fname}", hwids=sorted(set(hw)),
        sha256=crc.lower() if re.fullmatch(r"[0-9a-fA-F]{64}", crc or "") else "",
        size=int(_child_text(root, "Files/Installer/File/Size") or 0),
        silent=args or ["/VERYSILENT", "/NORESTART"], ok_codes=codes or (0, 3010), reboot_codes=(3010, 1641),
    )


# ───────── Dell ─────────

DELL_INDEX = "https://downloads.dell.com/catalog/CatalogIndexPC.cab"


def dell_model_catalog(index: ET.Element, sku: str) -> str:
    """Путь к каталогу модели по коду SKU (systemID)."""
    sku = sku.strip().upper()
    for gm in index.iter("GroupManifest"):
        ids = {m.get("systemID", "").upper() for m in gm.iter("Model")}
        if sku in ids:
            info = gm.find("ManifestInformation")
            if info is not None and info.get("path"):
                return info.get("path")
    return ""


def parse_dell_catalog(root: ET.Element, system: SystemInfo) -> list[OemPackage]:
    out = []
    for sc in root.iter("SoftwareComponent"):
        ctype = sc.find("ComponentType")
        if ctype is None or ctype.get("value", "").upper() != "DRVR":
            continue
        oses = [o.get("osCode", "").upper() for o in sc.iter("OperatingSystem")]
        want = ("W11",) if system.is_windows11 else ("W10", "WT64")
        if oses and not any(o.startswith(want) for o in oses):
            continue  # пакет для другой версии Windows
        hw = []
        for pci in sc.iter("PCIInfo"):
            ven, dev = pci.get("vendorID", ""), pci.get("deviceID", "")
            if ven and dev:
                hw.append(f"PCI\\VEN_{ven.upper()}&DEV_{dev.upper()}")
        for pnp in sc.iter("PnPInfo"):
            if pnp.get("pnpString"):
                hw.append(pnp.get("pnpString"))
        path = sc.get("path", "")
        if not path:
            continue
        name = _child_text(sc, "Name/Display", "Name")
        out.append(OemPackage(
            vendor="Dell", id="dell:" + path.rsplit("/", 1)[-1].lower(), title=name or path,
            version=sc.get("dellVersion", "") or sc.get("vendorVersion", ""),
            driver_version=sc.get("vendorVersion", ""), date=normalize_date(sc.get("releaseDate", "")),
            category=_child_text(sc, "Category/Display", "Category"),
            url="https://downloads.dell.com/" + path.lstrip("/"), hwids=sorted(set(hw)),
            md5=(sc.get("hashMD5", "") or "").lower(), size=int(sc.get("size", "0") or 0),
            silent=["/s"], ok_codes=(0, 2, 3010), reboot_codes=(2, 3010),
        ))
    return out


def dell_packages(system: SystemInfo) -> list[OemPackage]:
    sku = (system.sku or "").strip()
    if not sku:
        return []
    path = dell_model_catalog(_cab_xml(_get(DELL_INDEX)), sku)
    if not path:
        return []
    return parse_dell_catalog(_cab_xml(_get("https://downloads.dell.com/" + path.lstrip("/"))), system)


# ───────── HP ─────────

HP_RELEASES = {26200: "25h2", 26100: "24h2", 22631: "23h2", 22621: "22h2", 22000: "21h2",
               19045: "22h2", 19044: "21h2", 19043: "21h1", 19042: "20h2"}


def hp_platform(system: SystemInfo) -> str:
    p = (system.board_product or "").strip().upper()
    return p if re.fullmatch(r"[0-9A-F]{4}", p) else ""


def parse_hp_reference(root: ET.Element) -> list[OemPackage]:
    out = []
    for ui in root.iter("UpdateInfo"):
        cat = _child_text(ui, "Category")
        if not cat.lower().startswith("driver"):
            continue
        url = _child_text(ui, "Url", "URL")
        if not url:
            continue
        if not url.startswith("http"):
            url = "https://" + url.lstrip("/")
        url = url.replace("http://", "https://", 1)
        hw = [(d.text or "").strip() for d in ui.iter("Device") if (d.text or "").strip()]
        sp = _child_text(ui, "Id", "SoftPaqId") or url.rsplit("/", 1)[-1].split(".")[0]
        out.append(OemPackage(
            vendor="HP", id="hp:" + sp.lower(), title=_child_text(ui, "Name"),
            version=_child_text(ui, "Version"), driver_version=_child_text(ui, "Version"),
            date=normalize_date(_child_text(ui, "ReleaseDate", "DateReleased")), category=cat, url=url,
            hwids=sorted(set(hw)), sha256=_child_text(ui, "SHA256").lower(),
            size=int(_child_text(ui, "Size") or 0), silent=["/s"], ok_codes=(0, 3010, 1641),
            reboot_codes=(3010, 1641),
        ))
    return out


def hp_packages(system: SystemInfo) -> list[OemPackage]:
    plat = hp_platform(system)
    if not plat:
        return []
    osv = "11.0" if system.is_windows11 else "10.0"
    rel = HP_RELEASES.get(system.os_build, "22h2" if not system.is_windows11 else "23h2")
    return parse_hp_reference(_cab_xml(_get(f"https://hpia.hpcloud.hp.com/ref/{plat}/{plat}_64_{osv}.{rel}.cab")))


# ───────── сопоставление с устройствами ─────────

def vendor_of(system: SystemInfo) -> str:
    b = names.brand(system.manufacturer)
    return b if b in VENDORS else ""


def packages_for(system: SystemInfo) -> list[OemPackage]:
    v = vendor_of(system)
    if v == "Lenovo":
        return lenovo_packages(system)
    if v == "Dell":
        return dell_packages(system)
    if v == "HP":
        return hp_packages(system)
    return []


def find_offers(system: SystemInfo, devices: list[Device], log=lambda m: None) -> dict[str, DriverOffer]:
    """Предложения из каталога производителя ноутбука: {instance_id: предложение}."""
    v = vendor_of(system)
    if not v or system.arch != "x64":
        return {}
    try:
        pkgs = packages_for(system)
    except Exception as e:  # noqa: BLE001 — каталог недоступен: просто без этого источника
        log(f"  каталог {v} недоступен: {e}")
        return {}
    log(f"  каталог {v}: драйверов для этой модели — {len(pkgs)}")
    out: dict[str, DriverOffer] = {}
    for d in devices:
        if d.is_virtual:
            continue
        best = None
        for p in pkgs:
            if not device_matches(d, p.hwids):
                continue
            pv, dv = parse_version(p.driver_version), parse_version(d.driver_version)
            broken = not d.has_driver or d.problem_code not in (0, 22, 24, 45)
            newer = bool(pv and dv and pv > dv)
            if not (newer or broken):
                continue
            if best is None or (parse_version(p.driver_version) or ()) > (parse_version(best.driver_version) or ()):
                best = p
        if best:
            _REGISTRY[best.id] = best
            out[d.instance_id] = DriverOffer(
                source="oem", title=best.title, version=best.driver_version or best.version, date=best.date,
                hardware_id=d.hardware_ids[0] if d.hardware_ids else "", provider=v,
                driver_class=d.device_class, update_id=best.id, size_bytes=best.size,
                download_url=best.url, known_newer=True, reboot_required=True,
            )
    return out


def verify_hashes(path: Path, pkg: OemPackage) -> None:
    import hashlib
    if pkg.sha256:
        if hashlib.sha256(path.read_bytes()).hexdigest().lower() != pkg.sha256:
            raise RuntimeError("контрольная сумма не совпала с каталогом производителя")
    elif pkg.md5:
        if hashlib.md5(path.read_bytes()).hexdigest().lower() != pkg.md5:  # noqa: S324 — так в каталоге Dell
            raise RuntimeError("контрольная сумма не совпала с каталогом производителя")


def host_ok(url: str, vendor: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return urllib.parse.urlparse(url).scheme == "https" and host in VENDORS[vendor]["hosts"]
