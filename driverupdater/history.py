"""История установок, резервные копии драйверов и откат.

Перед установкой драйвера:  копия текущего (pnputil /export-driver oemNN.inf) в
                            %LOCALAPPDATA%\\DriverUpdater\\backups\\…  и запись «было».
После установки:            запись «стало» (какой пакет oemMM.inf теперь у устройства).
Откат:                      копию — обратно в хранилище драйверов Windows, новый пакет —
                            удалить с устройств (pnputil /delete-driver oemMM.inf /uninstall),
                            Windows сама поставит лучший оставшийся, то есть прежний.

Стандартные драйверы Windows (не oemNN.inf) копировать не нужно: они всегда есть в системе.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from . import diag, powershell
from .models import Device

MAX_BACKUPS_BYTES = 3 << 30  # 3 ГБ на все копии; старые удаляются
MAX_ENTRIES = 200


@dataclass
class DriverState:
    inf: str = ""
    version: str = ""
    date: str = ""
    provider: str = ""


@dataclass
class Entry:
    id: str
    date: str
    instance_id: str
    device_name: str
    source: str
    old: DriverState = field(default_factory=DriverState)
    new: DriverState = field(default_factory=DriverState)
    backup_dir: str = ""
    rolled_back: bool = False

    @staticmethod
    def from_dict(d: dict) -> "Entry":
        d = dict(d)
        d["old"] = DriverState(**d.get("old", {}))
        d["new"] = DriverState(**d.get("new", {}))
        return Entry(**{k: v for k, v in d.items() if k in Entry.__dataclass_fields__})


def backups_root() -> Path:
    path = diag.data_dir() / "backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def history_file() -> Path:
    return diag.data_dir() / "history.json"


def load() -> list[Entry]:
    try:
        data = json.loads(history_file().read_text("utf-8"))
        return [Entry.from_dict(e) for e in data]
    except (OSError, ValueError, TypeError):
        return []


def save(entries: list[Entry]) -> None:
    entries = entries[-MAX_ENTRIES:]
    tmp = history_file().with_suffix(".tmp")
    tmp.write_text(json.dumps([asdict(e) for e in entries], ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(history_file())


# ───────── Windows ─────────

def _run(args: list[str], timeout: int = 600) -> tuple[int, str]:
    proc = subprocess.run(args, capture_output=True, timeout=timeout, **powershell.NO_WINDOW)
    from .installer import _console
    return proc.returncode, _console(proc.stdout)


def current_drivers(instance_ids: list[str]) -> dict[str, DriverState]:
    """Какие драйверы сейчас у устройств — одним запросом к Windows."""
    if not instance_ids:
        return {}
    ids = ", ".join(powershell.ps_quote(i.upper()) for i in instance_ids)
    out = powershell.run_json(
        f"$want = @({ids})\n"
        "$res = @(Get-CimInstance Win32_PnPSignedDriver | Where-Object { $_.DeviceID -and ($want -contains $_.DeviceID.ToUpper()) } | ForEach-Object {\n"
        "  [ordered]@{id=[string]$_.DeviceID; inf=[string]$_.InfName; v=[string]$_.DriverVersion;\n"
        "    d=$(if ($_.DriverDate) { $_.DriverDate.ToString('yyyy-MM-dd') } else { '' }); p=[string]$_.DriverProviderName} })\n"
        "ConvertTo-Json -Compress -InputObject $res", timeout=300) or []
    return {r["id"].upper(): DriverState(r.get("inf", ""), r.get("v", ""), r.get("d", ""), r.get("p", ""))
            for r in out if r.get("id")}


def current_driver(instance_id: str) -> DriverState:
    return current_drivers([instance_id]).get(instance_id.upper(), DriverState())


def export_driver(inf: str, dest: Path) -> bool:
    """Копия пакета драйвера из хранилища Windows. Только для сторонних (oemNN.inf)."""
    if not inf.lower().startswith("oem"):
        return False
    dest.mkdir(parents=True, exist_ok=True)
    code, out = _run([powershell.system_tool("pnputil.exe"), "/export-driver", inf, str(dest)])
    ok = code in (0, 3010) and any(dest.rglob("*.inf"))
    if not ok:
        diag.log(f"Не удалось сохранить копию {inf}: код {code} {out.strip()[-200:]}")
    return ok


def prune_backups(keep_ids: set[str] | None = None) -> None:
    """Держим копии в пределах MAX_BACKUPS_BYTES — удаляем самые старые."""
    root = backups_root()
    dirs = sorted((p for p in root.iterdir() if p.is_dir()), key=lambda p: p.name)
    sizes = {p: sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) for p in dirs}
    total = sum(sizes.values())
    for p in dirs:
        if total <= MAX_BACKUPS_BYTES:
            break
        if keep_ids and p.name in keep_ids:
            continue
        shutil.rmtree(p, ignore_errors=True)
        total -= sizes[p]


# ───────── до и после установки ─────────

def before_install(devices: list[Device]) -> dict[str, tuple[DriverState, str]]:
    """Запомнить текущие драйверы и сохранить копии сторонних. {instance_id: (было, папка копии)}."""
    try:
        states = current_drivers([d.instance_id for d in devices])
    except Exception as e:  # noqa: BLE001
        diag.log(f"Не удалось узнать текущие драйверы: {e}")
        states = {}
    result: dict[str, tuple[DriverState, str]] = {}
    exported: dict[str, str] = {}  # один пакет может стоять на нескольких устройствах
    for d in devices:
        old = states.get(d.instance_id.upper()) or DriverState(d.inf_name, d.driver_version, d.driver_date,
                                                              d.driver_provider)
        backup = ""
        inf = old.inf.lower()
        if inf.startswith("oem"):
            if inf not in exported:
                dest = backups_root() / f"{datetime.now():%Y%m%d-%H%M%S}_{inf.replace('.inf', '')}"
                exported[inf] = str(dest) if export_driver(old.inf, dest) else ""
            backup = exported[inf]
        result[d.instance_id] = (old, backup)
    return result


def after_install(devices_sources: list[tuple[Device, str]],
                  before: dict[str, tuple[DriverState, str]]) -> list[Entry]:
    """Записать в историю устройства, у которых действительно сменился драйвер."""
    if not devices_sources:
        return []
    try:
        states = current_drivers([d.instance_id for d, _ in devices_sources])
    except Exception as e:  # noqa: BLE001
        diag.log(f"Не удалось узнать новые драйверы: {e}")
        return []
    entries = load()
    added: list[Entry] = []
    for d, source in devices_sources:
        old, backup = before.get(d.instance_id, (DriverState(), ""))
        new = states.get(d.instance_id.upper())
        if not new or not new.inf or (new.inf.lower() == old.inf.lower() and new.version == old.version):
            continue
        e = Entry(id=uuid.uuid4().hex[:12], date=datetime.now().strftime("%Y-%m-%d %H:%M"),
                  instance_id=d.instance_id, device_name=d.name, source=source, old=old, new=new,
                  backup_dir=backup)
        entries.append(e)
        added.append(e)
    if added:
        save(entries)
    used = {e.backup_dir for e in entries if e.backup_dir and not e.rolled_back}
    for dirs in {b for _, b in before.values() if b} - used:
        shutil.rmtree(dirs, ignore_errors=True)  # драйвер не сменился — копия не нужна
    prune_backups({Path(b).name for b in used})
    return added


# ───────── откат ─────────

def can_roll_back(e: Entry) -> tuple[bool, str]:
    if e.rolled_back:
        return False, "уже возвращён"
    if not e.new.inf.lower().startswith("oem"):
        return False, "новый драйвер — стандартный драйвер Windows, удалить его нельзя"
    if e.old.inf.lower().startswith("oem") and not (e.backup_dir and Path(e.backup_dir).is_dir()):
        return False, "копия прежнего драйвера не сохранилась"
    return True, ""


def roll_back(entry_id: str, log=diag.log) -> tuple[bool, str]:
    entries = load()
    e = next((x for x in entries if x.id == entry_id), None)
    if e is None:
        return False, "Запись не найдена в истории."
    ok, why = can_roll_back(e)
    if not ok:
        return False, f"Вернуть прежний драйвер нельзя: {why}."
    # 1. Прежний драйвер — обратно в хранилище Windows (если это был сторонний драйвер).
    if e.backup_dir:
        code, out = _run([powershell.system_tool("pnputil.exe"), "/add-driver", str(Path(e.backup_dir) / "*.inf"), "/subdirs"])
        log(f"Копия прежнего драйвера добавлена в Windows (код {code})")
    # 2. Новый пакет — убрать с устройств и из хранилища. Windows поставит лучший оставшийся.
    code, out = _run([powershell.system_tool("pnputil.exe"), "/delete-driver", e.new.inf, "/uninstall", "/force"])
    log(f"Удаление {e.new.inf}: код {code}")
    if code not in (0, 3010):
        return False, f"Windows не дала удалить новый драйвер (код {code}): {out.strip()[-200:]}"
    _run([powershell.system_tool("pnputil.exe"), "/scan-devices"], timeout=180)
    try:
        now = current_driver(e.instance_id)
    except Exception:  # noqa: BLE001
        now = DriverState()
    e.rolled_back = True
    save(entries)
    if now.version and now.version == e.old.version:
        return True, f"Вернул прежний драйвер {e.old.version}."
    reboot = code == 3010
    return True, ("Новый драйвер удалён. " + (
        "Чтобы прежний заработал, перезагрузите компьютер." if reboot or not now.version
        else f"Сейчас у устройства драйвер {now.version}."))
