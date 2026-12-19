"""Журнал в файл, перехват падений и отчёт для разработчика.

Где лежит:  %LOCALAPPDATA%\\DriverUpdater\\logs\\driverupdater.log  (до 5 файлов по 1 МБ).
Отчёт:      на Рабочем столе — DriverUpdater-отчёт-ГГГГММДД-ЧЧММ.txt.

В отчёт НЕ попадают имя пользователя, имя компьютера и пути к личным папкам — они
заменяются на <пользователь>, <компьютер>, %USERPROFILE%. Серийные номера программа
вообще не собирает.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import platform
import re
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path

from . import __version__

LOG = logging.getLogger("driverupdater")
_configured = False


def data_dir() -> Path:
    """Папка программы для журналов, настроек, истории и резервных копий драйверов."""
    base = os.environ.get("LOCALAPPDATA")
    path = Path(base) / "DriverUpdater" if base else Path.home() / ".driverupdater"
    path.mkdir(parents=True, exist_ok=True)
    return path


def logs_dir() -> Path:
    path = data_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def log_file() -> Path:
    return logs_dir() / "driverupdater.log"


def setup() -> None:
    """Включить запись журнала в файл и перехват падений (вызывать один раз при старте)."""
    global _configured
    if _configured:
        return
    _configured = True
    LOG.setLevel(logging.INFO)
    try:
        handler = logging.handlers.RotatingFileHandler(log_file(), maxBytes=1 << 20, backupCount=4,
                                                       encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        LOG.addHandler(handler)
    except OSError:
        pass  # нет доступа к папке — работаем без файла
    LOG.info("=== DriverUpdater %s запущен (%s, Python %s) ===", __version__, platform.platform(),
             platform.python_version())

    def excepthook(exc_type, exc, tb):
        LOG.critical("Необработанная ошибка:\n%s", "".join(traceback.format_exception(exc_type, exc, tb)))
        sys.__excepthook__(exc_type, exc, tb)

    def thread_hook(args):
        if args.exc_type is SystemExit:
            return
        LOG.critical("Ошибка в фоновом потоке %s:\n%s", getattr(args.thread, "name", "?"),
                     "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))

    sys.excepthook = excepthook
    threading.excepthook = thread_hook


def log(msg: str, level: int = logging.INFO) -> None:
    for line in str(msg).strip("\n").splitlines() or [""]:
        LOG.log(level, line)


# ───────── отчёт ─────────

def _private_values() -> list[tuple[str, str]]:
    """Что вырезать из отчёта: имя пользователя, компьютера и пути к личным папкам."""
    pairs = []
    for env, label in (("USERPROFILE", "%USERPROFILE%"), ("LOCALAPPDATA", "%LOCALAPPDATA%"),
                       ("APPDATA", "%APPDATA%"), ("HOME", "~")):
        v = os.environ.get(env)
        if v and len(v) > 3:
            pairs.append((v, label))
    for env, label in (("COMPUTERNAME", "<компьютер>"), ("USERNAME", "<пользователь>"),
                       ("USER", "<пользователь>"), ("USERDOMAIN", "<домен>")):
        v = os.environ.get(env)
        if v and len(v) > 2:
            pairs.append((v, label))
    try:
        node = platform.node()
        if node and len(node) > 2:
            pairs.append((node, "<компьютер>"))
    except Exception:  # noqa: BLE001
        pass
    # длинные значения — раньше коротких, чтобы путь заменялся целиком
    return sorted(set(pairs), key=lambda p: -len(p[0]))


def sanitize(text: str) -> str:
    for value, label in _private_values():
        text = re.sub(re.escape(value), label, text, flags=re.I)
    # на всякий случай: пути вида C:\Users\Имя\...
    text = re.sub(r"(?i)([a-z]:\\users\\)[^\\\s\"']+", r"\1<пользователь>", text)
    return text


def _tail(path: Path, max_lines: int) -> list[str]:
    try:
        lines = path.read_text("utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return lines[-max_lines:]


def build_report(system: dict | None = None, devices: list[dict] | None = None,
                 extra: dict | None = None, max_log_lines: int = 3000) -> str:
    """Текст отчёта: версия, Windows, оборудование (без серийных номеров), журнал."""
    out = [
        f"Отчёт DriverUpdater — {datetime.now():%Y-%m-%d %H:%M}",
        f"Версия программы: {__version__}",
        f"Система: {platform.platform()}",
        "",
    ]
    if system:
        out.append("== Компьютер ==")
        for k, v in system.items():
            out.append(f"{k}: {v}")
        out.append("")
    if extra:
        out.append("== Дополнительно ==")
        for k, v in extra.items():
            out.append(f"{k}: {v}")
        out.append("")
    if devices:
        out.append(f"== Устройства ({len(devices)}) ==")
        for d in devices:
            out.append(" | ".join(str(d.get(k, "")) for k in
                                  ("name", "cls", "necessity", "action", "problem", "version", "hwid", "offer")))
        out.append("")
    out.append("== Журнал (последние строки) ==")
    for f in sorted(logs_dir().glob("driverupdater.log*"), key=lambda p: p.name, reverse=True):
        out.extend(_tail(f, max_log_lines))
    return sanitize("\n".join(out))


def save_report(text: str) -> Path:
    """Сохранить отчёт на Рабочий стол (или в папку журналов, если Рабочего стола нет)."""
    desktop = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop"
    folder = desktop if desktop.is_dir() else logs_dir()
    path = folder / f"DriverUpdater-отчёт-{datetime.now():%Y%m%d-%H%M}.txt"
    path.write_text(text, encoding="utf-8-sig")
    return path
