"""Запуск графической версии DriverUpdater (pywebview + HTML/CSS)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from pathlib import Path

from .. import diag, powershell, updater
from . import webview2
from .bridge import Bridge

WEB_DIR = Path(__file__).resolve().parent / "web"


def system_dark_mode() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except (ImportError, OSError):
        return False


def _simple_window(args) -> int:
    from . import fallback
    return fallback.run(Bridge(from_file=args.from_file, offers_file=args.offers_file),
                         selftest=args.selftest)


def _without_webview2(args) -> int | None:
    """WebView2 нет. None — его поставили, открываем обычное окно; число — код выхода."""
    from .. import preflight
    from ..providers import offline
    from . import fallback

    has_pack, tk = offline.available(), fallback.has_tk()
    while True:
        mode = fallback.choose(has_runtime=bool(webview2.runtime_version()),
                               online=preflight.internet_ok(timeout=4), has_pack=has_pack, tk=tk)
        diag.log(f"WebView2 нет: режим {mode} (встроенные драйверы: {has_pack}, tkinter: {tk})")
        if mode == fallback.WEBVIEW:
            return None
        if mode == fallback.INSTALL_RUNTIME:
            can_simple = has_pack and tk
            if webview2.ensure(simple_available=can_simple):
                return None
            return _simple_window(args) if can_simple else 4
        if mode == fallback.SIMPLE:
            return _simple_window(args)
        if webview2.message_box(fallback.NO_INTERNET_TEXT,
                                webview2.MB_RETRYCANCEL | webview2.MB_ICONWARNING) != webview2.IDRETRY:
            return 4


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="DriverUpdater")
    p.add_argument("--from-file", help=argparse.SUPPRESS)
    p.add_argument("--offers-file", help=argparse.SUPPRESS)
    p.add_argument("--selftest", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--debug", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--simple", action="store_true", help=argparse.SUPPRESS)  # запасное окно (проверка)
    args, _ = p.parse_known_args(argv)

    diag.setup()           # журнал в файл и перехват падений
    updater.cleanup_old()  # файл прошлой версии после самообновления
    if args.simple:
        return _simple_window(args)
    if powershell.is_windows() and not webview2.runtime_version():
        code = _without_webview2(args)
        if code is not None:
            return code

    import webview  # импорт здесь: на машине без WebView2 мы до него не дойдём

    bridge = Bridge(from_file=args.from_file, offers_file=args.offers_file)
    dark = system_dark_mode()
    window = webview.create_window(
        "DriverUpdater",
        url=(WEB_DIR / "index.html").as_uri(),
        js_api=bridge,
        width=1240, height=820, min_size=(940, 640),
        background_color="#0d1117" if dark else "#f4f6fb",
        text_select=False,
    )

    def emit(event: str, data: dict) -> None:
        payload = json.dumps({"type": event, "data": data}, ensure_ascii=True)
        window.evaluate_js(f"window.__du && window.__du.onEvent({payload})")
        if event == "quit":
            window.destroy()

    bridge._bind(emit)

    def on_closing() -> bool:
        if bridge.can_close():
            return True
        # Обработчик идёт в потоке окна — JS вызываем из другого потока, иначе зависнем.
        threading.Thread(target=emit, args=("close_blocked", {}), daemon=True).start()
        return False  # во время установки окно не закрываем

    window.events.closing += on_closing

    result = {"ok": False}

    def check_screen() -> dict:
        """Самопроверка размеров на экранах с масштабом 125%/150% (см. dpi_fix.py)."""
        if not powershell.is_windows():
            return {}
        try:
            from . import dpi_fix
            res = dpi_fix.install(window, bridge._log)
            try:
                page = json.loads(window.evaluate_js(
                    "JSON.stringify({w: innerWidth, h: innerHeight, dpr: devicePixelRatio})") or "{}")
            except Exception:  # noqa: BLE001
                page = {}
            bridge._log(dpi_fix.describe(res, page))
            res["page"] = page
            return res
        except Exception as e:  # noqa: BLE001 — проверка не должна мешать работе
            bridge._log(f"Проверка размеров окна не удалась: {e}")
            return {"error": str(e)}

    def on_start() -> None:
        if window.events.loaded.wait(60):
            check_screen()

    def selftest() -> None:
        if window.events.loaded.wait(60):
            result["ok"] = window.evaluate_js("document.title") == "DriverUpdater"
            diag = check_screen()
            out = os.environ.get("DRIVERUPDATER_SELFTEST_OUT")
            if out:
                Path(out).write_text(json.dumps(diag, ensure_ascii=False, default=str), encoding="utf-8")
            if "error" in diag:
                result["ok"] = False
        window.destroy()

    if args.selftest:
        webview.start(selftest, debug=False, private_mode=True)
        return 0 if result["ok"] else 1

    webview.start(on_start, debug=args.debug, private_mode=True)
    return 0

if __name__ == "__main__":
    sys.exit(main())
