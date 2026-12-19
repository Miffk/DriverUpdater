"""Проверки при запуске и перед установкой — простыми словами.

level: "block" — ставить нельзя (например, не хватает места),
       "warn"  — можно, но лучше сначала исправить,
       "info"  — просто к сведению.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import socket
import urllib.request
from dataclasses import asdict, dataclass

from . import powershell

CHECK_HOSTS = ("www.catalog.update.microsoft.com", "download.windowsupdate.com", "www.microsoft.com")


@dataclass
class Notice:
    level: str
    key: str
    text: str

    def to_dict(self) -> dict:
        return asdict(self)


# ───────── интернет ─────────

def internet_ok(timeout: float = 6.0) -> bool:
    """Есть ли интернет: имя сервера находится и он отвечает."""
    for host in CHECK_HOSTS:
        try:
            socket.getaddrinfo(host, 443)
        except OSError:
            continue
        try:
            req = urllib.request.Request(f"https://{host}/", method="HEAD",
                                         headers={"User-Agent": "DriverUpdater"})
            urllib.request.urlopen(req, timeout=timeout).close()
            return True
        except urllib.error.HTTPError:
            return True  # сервер ответил (пусть и ошибкой) — связь есть
        except OSError:
            continue
    return False


def metered_connection() -> bool:
    """Лимитное подключение (мобильный интернет, раздача с телефона)."""
    if not powershell.is_windows():
        return False
    try:
        out = powershell.run_json(
            "$p = [Windows.Networking.Connectivity.NetworkInformation, Windows.Networking.Connectivity, "
            "ContentType=WindowsRuntime]::GetInternetConnectionProfile()\n"
            "$c = if ($p) { [string]$p.GetConnectionCost().NetworkCostType } else { '' }\n"
            "ConvertTo-Json -Compress -InputObject ([ordered]@{cost=$c})", timeout=30) or {}
    except powershell.PowerShellError:
        return False
    return out.get("cost", "") in ("Fixed", "Variable")


# ───────── Windows ─────────

def _reg_exists(path: str, value: str | None = None) -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as k:
            if value is not None:
                winreg.QueryValueEx(k, value)
            return True
    except (ImportError, OSError):
        return False


def reboot_pending() -> bool:
    """Windows ждёт перезагрузки после прошлых обновлений."""
    return (_reg_exists(r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending")
            or _reg_exists(r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired"))


def wu_service_disabled() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services\wuauserv") as k:
            return int(winreg.QueryValueEx(k, "Start")[0]) == 4  # 4 — отключена
    except (ImportError, OSError, ValueError):
        return False


class _PowerStatus(ctypes.Structure):
    _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]


def battery() -> tuple[bool, int] | None:
    """(работает от батареи, процент заряда) или None, если батареи нет / не узнать."""
    try:
        st = _PowerStatus()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st)):  # type: ignore[attr-defined]
            return None
    except (AttributeError, OSError):
        return None
    if st.BatteryFlag == 128 or st.BatteryFlag == 255:  # нет батареи / неизвестно
        return None
    pct = st.BatteryLifePercent if st.BatteryLifePercent <= 100 else -1
    return st.ACLineStatus == 0, pct


def free_space(path: str | None = None) -> int:
    path = path or (os.environ.get("SystemDrive", "C:") + "\\" if powershell.is_windows() else "/")
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return -1


def mb(n: int) -> str:
    return f"{n / (1 << 30):.1f} ГБ" if n >= (1 << 30) else f"{n / (1 << 20):.0f} МБ"


# ───────── наборы проверок ─────────

def startup_checks(online: bool, has_pack: bool = False) -> list[Notice]:
    out: list[Notice] = []
    if not online and has_pack:
        out.append(Notice("warn", "offline",
                          "Нет подключения к интернету. Сначала поставьте драйвер сети — он есть в самой "
                          "программе (отмечен «Встроен в программу»). Когда интернет появится, нажмите "
                          "«Проверить снова», чтобы найти остальные драйверы."))
    elif not online:
        out.append(Notice("warn", "offline",
                          "Нет подключения к интернету, поэтому драйверы не найти. Если не работает Wi-Fi или "
                          "сетевая карта, скачайте на другом компьютере версию DriverUpdater-Offline.exe — "
                          "в ней есть драйверы для большинства Wi-Fi и сетевых карт — и запустите её здесь."))
    if powershell.is_windows():
        if wu_service_disabled():
            out.append(Notice("warn", "wu_disabled",
                              "Служба «Центр обновления Windows» отключена — драйверы из Windows Update "
                              "недоступны. Остальные источники работают."))
        if online and metered_connection():
            out.append(Notice("info", "metered",
                              "Подключение лимитное (мобильный интернет) — драйверы видеокарт весят до 1 ГБ, "
                              "смотрите на размер перед установкой."))
    return out


def install_checks(total_bytes: int, has_firmware: bool = False) -> list[Notice]:
    """Перед установкой: место, питание, ожидающая перезагрузка."""
    out: list[Notice] = []
    # Нужно: скачанные файлы + распаковка + копии текущих драйверов, с запасом.
    need = int(total_bytes * 2.5) + (300 << 20)
    free = free_space()
    if free >= 0 and free < need:
        level = "block" if free < total_bytes + (200 << 20) else "warn"
        out.append(Notice(level, "disk",
                          f"На системном диске свободно {mb(free)}, а для установки нужно около {mb(need)}. "
                          "Освободите место (например, очистите «Загрузки» и Корзину)."))
    bat = battery()
    if bat:
        on_battery, pct = bat
        if on_battery and has_firmware:
            out.append(Notice("block", "battery_fw",
                              "Ноутбук работает от батареи. Прошивку можно ставить только с подключённой "
                              "зарядкой — если ноутбук выключится посреди прошивки, он может перестать включаться."))
        elif on_battery:
            low = 0 <= pct < 30
            out.append(Notice("warn", "battery",
                              f"Ноутбук работает от батареи{f' (заряд {pct}%)' if pct >= 0 else ''}. "
                              "Лучше подключить зарядку на время установки."
                              + (" Заряд низкий — установка видеодрайвера может занять до 10 минут." if low else "")))
    if powershell.is_windows() and reboot_pending():
        out.append(Notice("warn", "reboot",
                          "Windows ждёт перезагрузки после прошлых обновлений. Надёжнее сначала перезагрузить "
                          "компьютер, а потом ставить драйверы."))
    return out
