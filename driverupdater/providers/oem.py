"""Источник: официальные каталоги драйверов производителей ноутбуков — Lenovo, Dell, HP, ASUS.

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
import urllib.error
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
    # ASUS выкладывает и свои установщики, и установщики производителей микросхем без
    # переупаковки, поэтому кроме ASUS допускаем подпись этих компаний. Контрольная сумма
    # файла в любом случае сверяется с данными сайта ASUS.
    "ASUS": {"signer": ("ASUSTeK", "Realtek", "Intel", "Advanced Micro Devices", "NVIDIA", "MediaTek",
                        "Qualcomm", "Synaptics", "ELAN", "Goodix", "Dolby", "Cirrus", "Conexant"),
             "hosts": ("dlcdnets.asus.com", "dlcdn.asus.com")},
}
SITE_NAME = {"Lenovo": "Сайт Lenovo", "Dell": "Сайт Dell", "HP": "Сайт HP", "ASUS": "Сайт ASUS"}


def signers(vendor: str) -> tuple[str, ...]:
    s = VENDORS[vendor]["signer"]
    return (s,) if isinstance(s, str) else tuple(s)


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
    # Версия драйвера для отдельных устройств пакета (в одном пакете Dell/HP бывают
    # драйверы разных устройств со своими версиями): {нормализованный код: версия}.
    id_versions: dict[str, str] = field(default_factory=dict)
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
    # Каталоги Dell — в UTF-16, Lenovo и HP — в UTF-8 с BOM.
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = data.decode("utf-16", errors="replace")
    else:
        text = data.decode("utf-8-sig", errors="replace")
    text = re.sub(r"^\s*<\?xml[^>]*\?>", "", text.lstrip("\ufeff"))
    return _strip_ns(ET.fromstring(text.strip()))


def _cab_xml(data: bytes) -> ET.Element:
    """Распаковать .cab с одним XML внутри (Dell, HP).

    Сначала пробуем expand.exe, затем встроенный в Windows 10/11 tar.exe (он тоже умеет .cab,
    в том числе со сжатием LZX, как у HP)."""
    if not data.startswith(b"MSCF"):
        head = data[:120].decode("utf-8", errors="replace").replace("\n", " ")
        raise RuntimeError(f"сайт производителя вернул не архив ({len(data)} байт: {head!r})")
    tmp = Path(tempfile.mkdtemp(prefix="DriverUpdater_oem_"))
    try:
        cab = tmp / "c.cab"
        cab.write_bytes(data)
        notes = []
        for n, cmd in enumerate((
                lambda out: [powershell.system_tool("expand.exe"), str(cab), "-F:*", str(out)],
                lambda out: [powershell.system_tool("tar.exe"), "-xf", str(cab), "-C", str(out)])):
            out = tmp / f"x{n}"
            out.mkdir()
            try:
                proc = subprocess.run(cmd(out), capture_output=True, timeout=180, **powershell.NO_WINDOW)
            except (OSError, subprocess.SubprocessError) as e:
                notes.append(f"{e}")
                continue
            xmls = sorted(out.rglob("*.xml"), key=lambda p: p.stat().st_size, reverse=True)
            if xmls:
                return _xml(xmls[0].read_bytes())
            text = (proc.stdout + proc.stderr).decode("cp866", errors="replace").strip()
            notes.append(f"код {proc.returncode}: {text[-300:]}")
        raise RuntimeError("не удалось распаковать каталог производителя: " + " | ".join(notes))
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


def version_for(device: Device, pkg: "OemPackage") -> str:
    """Версия драйвера из пакета именно для этого устройства."""
    if pkg.id_versions:
        dev = [normalize_id(h) for h in device.all_ids]
        for i in dev:
            if i in pkg.id_versions:
                return pkg.id_versions[i]
    return pkg.driver_version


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
    def driver_entries(os_tag: str) -> list[tuple[str, str]]:
        idx = _xml(_get(f"https://download.lenovo.com/catalog/{mtm}_{os_tag}.xml"))
        out = []
        for p in idx.iter("package"):
            loc = _child_text(p, "location") or p.get("location", "")
            cat = _child_text(p, "category")
            if loc and not DRIVER_SKIP.search(cat):
                out.append((loc, cat))
        return out

    entries: list[tuple[str, str]] = []
    if os_name == "Win11":
        try:
            entries = driver_entries("Win11")
        except OSError:
            entries = []
    if not entries:
        # У многих моделей (особенно IdeaPad) в каталоге Windows 11 только BIOS, а драйверы
        # лежат в каталоге Windows 10 и подходят для обеих систем.
        entries = driver_entries("Win10")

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
    id_versions: dict[str, str] = {}
    # Версию драйвера в пакете берём из <DetectInstall>: в других местах (SeverityOverride)
    # бывают условия вида «0.1^» — это не версия драйвера.
    detect = root.find("DetectInstall")
    for drv in (detect if detect is not None else root).iter("_Driver"):
        v = _child_text(drv, "Version").rstrip("^").strip()
        if not v or v.split(".")[0] in ("0", ""):
            continue
        drv_ver = drv_ver or v
        for n in drv.iter("HardwareID"):
            if (n.text or "").strip():
                id_versions[normalize_id(n.text)] = v
    args = []
    if cmd:
        # «%PACKAGEPATH%\n1abc.exe /verysilent /DIR=%PACKAGEPATH%\TMP» → аргументы после имени
        # файла (%PACKAGEPATH% подставит установщик). Если команда запускает не скачанный файл,
        # а что-то из распакованного, — такой пакет пропускаем: его ставит только Lenovo System Update.
        m = re.match(r'^"?(?:%PACKAGEPATH%\\)?([^ "\\]+)"?\s*(.*)$', cmd.strip(), flags=re.I)
        if not m or m.group(1).lower() != fname.lower():
            return None
        args = m.group(2).split()
    return OemPackage(
        vendor="Lenovo", id="lenovo:" + root.get("id", fname).lower(), title=title or fname,
        version=_child_text(root, "Version") or root.get("version", ""), driver_version=drv_ver,
        date=normalize_date(_child_text(root, "ReleaseDate")), category=category,
        url=f"{base}/{fname}", hwids=sorted(set(hw)),
        sha256=crc.lower() if re.fullmatch(r"[0-9a-fA-F]{64}", crc or "") else "",
        size=int(_child_text(root, "Files/Installer/File/Size") or 0),
        silent=args or ["/VERYSILENT", "/NORESTART"], ok_codes=codes or (0, 3010), reboot_codes=(3010, 1641),
        id_versions=id_versions,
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


def _dell_os_ok(sc: ET.Element, system: SystemInfo) -> bool:
    """Пакет для нашей Windows? Коды ОС у Dell разные (W10P4, W21H4, Windows10.0…),
    поэтому смотрим на название и разрядность."""
    want = "windows 11" if system.is_windows11 else "windows 10"
    oses = list(sc.iter("OperatingSystem"))
    if not oses:
        return True
    for o in oses:
        name = _child_text(o, "Display").lower()
        arch = o.get("osArch", "").lower()
        if want in name and "arm" not in name and "x86" not in name and arch in ("", "x64"):
            return True
    return False


def parse_dell_catalog(root: ET.Element, system: SystemInfo) -> list[OemPackage]:
    out = []
    for sc in root.iter("SoftwareComponent"):
        ctype = sc.find("ComponentType")
        if ctype is None or ctype.get("value", "").upper() != "DRVR":
            continue
        if not _dell_os_ok(sc, system):
            continue  # пакет для другой версии Windows
        hw: list[str] = []
        id_versions: dict[str, str] = {}
        for dev in sc.iter("Device"):
            ids = []
            for pci in dev.iter("PCIInfo"):
                ven, did = pci.get("vendorID", ""), pci.get("deviceID", "")
                if ven and did:
                    ids.append(f"PCI\\VEN_{ven.upper()}&DEV_{did.upper()}")
            for tag in ("Generic", "PnPInfo"):
                for g in dev.iter(tag):
                    val = (g.text or "").strip() or g.get("pnpString", "")
                    if val:
                        ids.append(val)
            hw += ids
            ver = dev.get("version", "")
            if ver:
                for i in ids:
                    id_versions[normalize_id(i)] = ver
        path = sc.get("path", "")
        if not path or not hw:
            continue
        name = _child_text(sc, "Name/Display", "Name")
        sha = ""
        for h in sc.iter("Hash"):
            if h.get("algorithm", "").upper() == "SHA256" and re.fullmatch(r"[0-9a-fA-F]{64}", (h.text or "").strip()):
                sha = h.text.strip().lower()
        out.append(OemPackage(
            vendor="Dell", id="dell:" + path.rsplit("/", 1)[-1].lower(), title=name or path,
            version=sc.get("vendorVersion", "") or sc.get("dellVersion", ""),
            driver_version=sc.get("vendorVersion", ""), date=normalize_date(sc.get("releaseDate", "")),
            category=_child_text(sc, "Category/Display", "Category"),
            url="https://downloads.dell.com/" + path.lstrip("/"), hwids=sorted(set(hw)),
            sha256=sha, md5=(sc.get("hashMD5", "") or "").lower(), size=int(sc.get("size", "0") or 0),
            silent=["/s"], ok_codes=(0, 2, 3010), reboot_codes=(2, 3010), id_versions=id_versions,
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

# Выпуски Windows по номеру сборки и запасные варианты: если для новой Windows у HP ещё
# нет каталога модели, берём каталог предыдущего выпуска.
HP_WIN11 = ["25h2", "24h2", "23h2", "22h2", "21h2"]
HP_WIN10 = ["22h2", "21h2", "21h1", "20h2", "2009", "2004", "1909"]
HP_BUILD = {26200: "25h2", 26100: "24h2", 22631: "23h2", 22621: "22h2", 22000: "21h2",
            19045: "22h2", 19044: "21h2", 19043: "21h1", 19042: "20h2", 19041: "2004", 18363: "1909"}


def hp_platform(system: SystemInfo) -> str:
    """Код платформы HP (4 шестнадцатеричных знака, например 8846) — в адресах только строчными."""
    p = (system.board_product or "").strip().lower()
    return p if re.fullmatch(r"[0-9a-f]{4}", p) else ""


def hp_releases(system: SystemInfo) -> list[str]:
    order = HP_WIN11 if system.is_windows11 else HP_WIN10
    cur = HP_BUILD.get(system.os_build)
    if cur in order:
        return order[order.index(cur):]
    return order


def parse_hp_reference(root: ET.Element) -> list[OemPackage]:
    """Каталог модели HP (тот же, что у HP Image Assistant).

    Пакеты (SoftPaq) лежат в <Solutions>, а коды оборудования — отдельно, в <Devices>:
    у каждого устройства ссылка на пакет и версия драйвера из этого пакета.
    """
    sols = root.find("Solutions")
    if sols is None:
        sols = root
    pkgs: dict[str, OemPackage] = {}
    for ui in sols.iter("UpdateInfo"):
        cat = _child_text(ui, "Category")
        if not cat.lower().startswith("driver"):
            continue
        url = _child_text(ui, "Url", "URL")
        if not url:
            continue
        if not url.startswith("http"):
            url = "https://" + url.lstrip("/")
        url = url.replace("http://", "https://", 1)
        sp = _child_text(ui, "Id", "SoftPaqId") or url.rsplit("/", 1)[-1].split(".")[0]
        sha = _child_text(ui, "SHA256")
        pkgs[sp.lower()] = OemPackage(
            vendor="HP", id="hp:" + sp.lower(), title=_child_text(ui, "Name"),
            version=_child_text(ui, "Version"), driver_version="",
            date=normalize_date(_child_text(ui, "DateReleased", "ReleaseDate")), category=cat, url=url,
            sha256=sha.lower() if re.fullmatch(r"[0-9a-fA-F]{64}", sha) else "",
            md5=_child_text(ui, "MD5").lower(),
            size=int(_child_text(ui, "Size") or 0), silent=["/s"], ok_codes=(0, 3010, 1641),
            reboot_codes=(3010, 1641),
        )
    devices = root.find("Devices")
    for dev in (devices if devices is not None else []):
        ids = [x for x in (_child_text(dev, "DeviceId"), _child_text(dev, "HardwareId")) if x]
        ver = _child_text(dev, "DriverVersion")
        for ref in dev.iter("UpdateInfo"):
            p = pkgs.get((ref.get("IdRef") or "").lower())
            if not p:
                continue  # ссылка на устаревший пакет или не на драйвер
            for i in ids:
                p.hwids.append(i)
                if ver:
                    p.id_versions[normalize_id(i)] = ver
    out = []
    for p in pkgs.values():
        if not p.hwids:
            continue
        p.hwids = sorted(set(p.hwids))
        p.driver_version = max(p.id_versions.values(), key=lambda v: parse_version(v) or (), default="") or p.version
        out.append(p)
    return out


def hp_packages(system: SystemInfo) -> list[OemPackage]:
    plat = hp_platform(system)
    if not plat:
        return []
    osv = "11.0" if system.is_windows11 else "10.0"
    for rel in hp_releases(system):
        try:
            data = _get(f"https://hpia.hpcloud.hp.com/ref/{plat}/{plat}_64_{osv}.{rel}.cab")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue  # для этого выпуска Windows каталога нет — пробуем предыдущий
            raise
        return parse_hp_reference(_cab_xml(data))
    return []  # HP не выпускает каталог для этой модели и Windows


# ───────── ASUS ─────────

ASUS_API = "https://rog.asus.com/support/webapi/product/GetPDDrivers"
ASUS_OS = {True: ("52", "45"), False: ("45",)}   # 52 — Windows 11, 45 — Windows 10 (64 бит)


def asus_models(system: SystemInfo) -> list[str]:
    """Возможные коды модели ASUS. В Windows модель записана, например, так:
    «VivoBook_ASUSLaptop X515EA_X515EA» или «ROG Strix G513QM_G513QM» — нужен «X515EA».
    Тот же код обычно записан и в модели материнской платы."""
    out: list[str] = []
    model = (system.model or "").strip()
    for cand in (model.rsplit("_", 1)[-1] if "_" in model else "", system.board_product or "",
                 model.split()[-1] if model else ""):
        c = cand.strip().upper()
        if re.fullmatch(r"[A-Z0-9][A-Z0-9-]{3,19}", c) and any(ch.isdigit() for ch in c) and c not in out:
            out.append(c)
    return out


def _asus_version(v: str) -> str:
    v = (v or "").strip()
    return v[1:] if v[:1] in ("V", "v") else v


def parse_asus(data: dict, model: str) -> list[OemPackage]:
    out = []
    for group in ((data or {}).get("Result") or {}).get("Obj") or []:
        cat = group.get("Name", "")
        if DRIVER_SKIP.search(cat):
            continue
        for f in group.get("Files") or []:
            url = ((f.get("DownloadUrl") or {}).get("Global") or "").strip()
            fname = urllib.parse.urlparse(url).path.rsplit("/", 1)[-1]
            if not url or not fname.lower().endswith(".exe") or str(f.get("IsRelease", "1")) != "1":
                continue  # приложения из Microsoft Store, архивы с .bat — не берём
            module, _, args = (f.get("ExeModule") or "").partition("%%")
            if not args.strip() or module.strip().lower() != fname.lower():
                continue  # нет команды тихой установки
            hw = [h.get("hardwareid", "").strip() for h in f.get("HardwareInfoList") or [] if h.get("hardwareid")]
            if not hw:
                continue
            ver = _asus_version(f.get("Version", ""))
            sha = (f.get("sha256") or "").strip()
            url = url.replace("http://", "https://", 1)
            out.append(OemPackage(
                vendor="ASUS", id="asus:" + fname.lower(), title=f.get("Title", "") or fname, version=ver,
                driver_version=ver, date=normalize_date((f.get("ReleaseDate") or "").replace("/", "-")),
                category=cat, url=url, hwids=sorted(set(hw)),
                sha256=sha.lower() if re.fullmatch(r"[0-9a-fA-F]{64}", sha) else "",
                silent=args.split(), ok_codes=(0, 3010, 1641), reboot_codes=(3010, 1641),
            ))
    return out


def asus_packages(system: SystemInfo) -> list[OemPackage]:
    import json
    for model in asus_models(system):
        for osid in ASUS_OS[bool(system.is_windows11)]:
            q = urllib.parse.urlencode({"website": "global", "model": model, "cpu": model, "osid": osid})
            data = json.loads(_get(f"{ASUS_API}?{q}").decode("utf-8-sig"))
            if (data or {}).get("Status") == "SUCCESS" and (data.get("Result") or {}).get("Obj"):
                return parse_asus(data, model)
    return []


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
    if v == "ASUS":
        return asus_packages(system)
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
        best, best_ver = None, ""
        for p in pkgs:
            if not device_matches(d, p.hwids):
                continue
            ver = version_for(d, p)
            pv, dv = parse_version(ver), parse_version(d.driver_version)
            broken = not d.has_driver or d.problem_code not in (0, 22, 24, 45)
            # Если версия известна только для пакета целиком (ASUS, часть пакетов Dell), она
            # может быть пронумерована иначе, чем драйвер. Сравниваем только версии одной
            # «линейки» (с тем же первым числом), чтобы не предложить старый драйвер как новый.
            comparable = bool(p.id_versions) or bool(pv and dv and pv[0] == dv[0])
            newer = bool(pv and dv and comparable and pv > dv)
            if not (newer or broken):
                continue
            if best is None or (pv or ()) > (parse_version(best_ver) or ()):
                best, best_ver = p, ver
        if best:
            _REGISTRY[best.id] = best
            out[d.instance_id] = DriverOffer(
                source="oem", title=best.title, version=best_ver or best.version, date=best.date,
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
