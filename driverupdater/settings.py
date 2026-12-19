"""Настройки программы: %LOCALAPPDATA%\\DriverUpdater\\settings.json."""

from __future__ import annotations

import json

from . import diag

DEFAULTS = {
    "beta": False,            # получать тестовые версии программы
    "restore_point": True,    # создавать точку восстановления перед установкой
    "first_run_done": False,  # уже показали короткое объяснение при первом запуске
}


def _file():
    return diag.data_dir() / "settings.json"


def load() -> dict:
    data = dict(DEFAULTS)
    try:
        saved = json.loads(_file().read_text("utf-8"))
        data.update({k: saved[k] for k in DEFAULTS if k in saved})
    except (OSError, ValueError, TypeError):
        pass
    return data


def save(changes: dict) -> dict:
    data = load()
    data.update({k: v for k, v in changes.items() if k in DEFAULTS and isinstance(v, type(DEFAULTS[k]))})
    tmp = _file().with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(_file())
    return data
