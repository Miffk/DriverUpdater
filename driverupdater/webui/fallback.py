"""Запасное окно — для компьютера, где нет WebView2 и нет интернета.

Обычное окно программы рисует Microsoft Edge WebView2. На только что установленной
Windows 10 со старого образа его может не быть, а скачать его нельзя: нет драйвера
Wi-Fi или сетевой карты. Тогда версия DriverUpdater-Offline.exe открывает это простое
окно (оно рисуется встроенным в Python модулем tkinter и ничего не требует):

    1. показывает сетевые устройства и драйверы, которые уже лежат внутри программы;
    2. ставит их;
    3. когда появляется интернет — скачивает WebView2 с сайта Microsoft и открывает
       обычное окно программы.

Работает через тот же Bridge, что и обычное окно: события моста приходят из фонового
потока, а в окно попадают через очередь (tkinter можно трогать только из своего потока).
"""

from __future__ import annotations

import importlib.util
import queue
import sys
import threading
from typing import Callable

# Что делать при запуске, если WebView2 нет.
WEBVIEW = "webview"                  # WebView2 есть — обычное окно
INSTALL_RUNTIME = "install_runtime"  # есть интернет — предложить скачать WebView2
SIMPLE = "simple"                    # нет интернета, но драйверы сети встроены — запасное окно
NO_WAY = "no_way"                    # нет ни интернета, ни встроенных драйверов


def has_tk() -> bool:
    """Есть ли tkinter. В обычный DriverUpdater.exe он не входит (так файл меньше)."""
    try:
        return importlib.util.find_spec("tkinter") is not None
    except (ImportError, ValueError):
        return False


def choose(*, has_runtime: bool, online: bool, has_pack: bool, tk: bool) -> str:
    if has_runtime:
        return WEBVIEW
    if online:
        return INSTALL_RUNTIME
    if has_pack and tk:
        return SIMPLE
    return NO_WAY


def network_items(items: list[dict]) -> list[dict]:
    """Что показать в запасном окне: устройства сети, для которых есть что поставить."""
    return [i for i in items
            if i.get("cls") == "Net" and i.get("installable") and i.get("offer") and not i.get("hidden")]


def missing_count(items: list[dict]) -> int:
    """Сколько ещё устройств ждут драйвер — их программа найдёт, когда будет интернет."""
    return sum(1 for i in items
               if i.get("action") == "install" and i.get("cls") != "Net" and not i.get("hidden"))


def item_label(i: dict) -> str:
    o = i.get("offer") or {}
    ver = f", версия {o['version']}" if o.get("version") else ""
    what = "обновить драйвер" if i.get("action") == "update" else "установить драйвер"
    return f"{i['name']} — {what}{ver}"


NO_INTERNET_TEXT = (
    "Для окна программы нужен компонент Microsoft Edge WebView2, а интернета сейчас нет.\n\n"
    "Если на этом компьютере нет драйвера Wi-Fi или сетевой карты — скачайте на другом "
    "компьютере DriverUpdater-Offline.exe (страница программы на GitHub, раздел Releases). "
    "В нём уже есть драйверы сети, и он работает без WebView2.\n\n"
    "Или подключите интернет и нажмите «Повтор».")


class SimpleWindow:
    """Запасное окно. Всё, что меняет окно, выполняется в потоке tkinter."""

    POLL_MS = 100
    NET_CHECK_S = 5

    def __init__(self, bridge, *, internet_ok: Callable[[], bool], install_runtime: Callable[[], bool],
                 relaunch: Callable[[], bool], selftest: bool = False):
        import tkinter as tk
        from tkinter import ttk

        self.tk, self.ttk = tk, ttk
        self.bridge = bridge
        self.internet_ok = internet_ok
        self.install_runtime = install_runtime
        self.relaunch = relaunch
        self.selftest = selftest
        self.result = {"ok": False}
        self.events: queue.Queue = queue.Queue()
        self.items: list[dict] = []
        self.checks: dict[str, tk.BooleanVar] = {}
        self.online = False
        self.closing = False
        self.stop = threading.Event()

        _dpi_aware()
        self.root = root = tk.Tk()
        root.title("DriverUpdater")
        self.s = max(1.0, root.winfo_fpixels("1i") / 96)  # масштаб экрана (125% → 1.25)
        root.minsize(int(560 * self.s), int(400 * self.s))
        try:
            root.iconbitmap(default=_icon_path())
        except Exception:  # noqa: BLE001 — без значка тоже работаем
            pass
        style = ttk.Style(root)
        for theme in ("vista", "winnative", "clam"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break
        style.configure("Title.TLabel", font=("Segoe UI", 15, "bold"))
        style.configure("Hint.TLabel", font=("Segoe UI", 10), foreground="#555")
        style.configure("TCheckbutton", font=("Segoe UI", 10))
        style.configure("Accent.TButton", font=("Segoe UI", 10, "bold"))

        pad = int(16 * self.s)
        wrap = int(520 * self.s)
        main = ttk.Frame(root, padding=pad)
        main.pack(fill="both", expand=True)
        ttk.Label(main, text="Драйверы сети", style="Title.TLabel").pack(anchor="w")
        ttk.Label(main, style="Hint.TLabel", wraplength=wrap, justify="left", text=(
            "Это упрощённое окно: на компьютере нет интернета и компонента Windows, которым "
            "рисуется обычное окно программы. Сначала поставим драйвер Wi-Fi или сетевой карты, "
            "а когда появится интернет — откроем полную версию и найдём остальные драйверы.")
        ).pack(anchor="w", pady=(4, 12))

        self.list_frame = ttk.Frame(main)
        self.list_frame.pack(fill="both", expand=True)
        self.status = ttk.Label(main, text="Определяю оборудование…", wraplength=wrap, justify="left")
        self.status.pack(anchor="w", pady=(12, 6))
        self.bar = ttk.Progressbar(main, mode="indeterminate")
        self.bar.pack(fill="x")
        self.bar.start(15)

        buttons = ttk.Frame(main)
        buttons.pack(fill="x", pady=(14, 0))
        self.btn_install = ttk.Button(buttons, text="Установить драйвер сети", style="Accent.TButton",
                                      command=self.on_install, state="disabled")
        self.btn_install.pack(side="left")
        self.btn_full = ttk.Button(buttons, text="Открыть полную версию", command=self.on_full,
                                   state="disabled")
        self.btn_full.pack(side="left", padx=(8, 0))
        ttk.Button(buttons, text="Закрыть", command=self.on_close).pack(side="right")
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        bridge._bind(lambda event, data: self.events.put((event, data)))

    # ---------- запуск ----------

    def run(self) -> int:
        self.root.after(self.POLL_MS, self.poll)
        self.bridge.start()
        if not self.selftest:
            threading.Thread(target=self.watch_internet, daemon=True).start()
        self.root.mainloop()
        self.stop.set()
        if self.selftest:
            return 0 if self.result["ok"] else 1
        return 0

    def poll(self) -> None:
        while True:
            try:
                event, data = self.events.get_nowait()
            except queue.Empty:
                break
            try:
                self.handle(event, data)
            except Exception as e:  # noqa: BLE001 — окно не должно падать из-за одного события
                self.bridge._log(f"Запасное окно: ошибка в событии {event}: {e}")
        if not self.closing:
            self.root.after(self.POLL_MS, self.poll)

    # ---------- события моста ----------

    def handle(self, event: str, data: dict) -> None:
        if event == "phase":
            self.set_status(data.get("text", ""), busy=True)
        elif event == "system" and self.selftest:
            # Самопроверка при сборке: окно открылось, мост определил оборудование — этого достаточно.
            self.result.update(ok=True)
            self.bridge._log(f"Запасное окно: самопроверка пройдена, устройств: {data.get('count')}")
            self.root.after(300, self.quit)
        elif event == "items":
            self.show_items(data.get("items", []))
        elif event == "progress":
            self.on_progress(data)
        elif event == "install_done":
            self.on_installed(data)
        elif event == "restore_failed":
            self.on_restore_failed(data)
        elif event == "error":
            self.set_status(f"Ошибка: {data.get('message', '')}")
        elif event == "idle":
            self.bar.stop()
            self.bar.configure(mode="determinate", value=0)
            self.update_buttons()
        elif event == "online":
            self.on_online()
        elif event == "runtime_done":
            self.on_runtime(data.get("ok", False))

    def set_status(self, text: str, busy: bool = False) -> None:
        self.status.configure(text=text)
        if busy:
            self.bar.configure(mode="indeterminate")
            self.bar.start(15)

    def show_items(self, items: list[dict]) -> None:
        tk, ttk = self.tk, self.ttk
        for w in self.list_frame.winfo_children():
            w.destroy()
        self.items = network_items(items)
        self.checks = {}
        for i in self.items:
            var = tk.BooleanVar(value=bool(i.get("selected")) or i.get("action") == "install")
            self.checks[i["id"]] = var
            ttk.Checkbutton(self.list_frame, text=item_label(i), variable=var,
                            command=self.update_buttons).pack(anchor="w", pady=2)
        others = missing_count(items)
        if self.items:
            text = "Отметьте драйверы и нажмите «Установить драйвер сети»."
        else:
            text = ("Подходящего драйвера сети внутри программы нет. Подключите интернет другим способом "
                    "(кабель, USB-модем или раздача с телефона по USB) — программа это заметит.")
        if others:
            text += f"\nЕщё устройств без драйвера: {others}. Их драйверы найдём, когда будет интернет."
        self.set_status(text)

    def chosen(self) -> list[str]:
        return [k for k, v in self.checks.items() if v.get()]

    def update_buttons(self) -> None:
        busy = self.bridge._busy
        self.btn_install.configure(state="normal" if (self.chosen() and not busy) else "disabled")
        self.btn_full.configure(state="normal" if (self.online and not busy) else "disabled")

    def on_install(self, restore_point: bool = True) -> None:
        ids = self.chosen()
        if not ids:
            return
        if self.bridge._busy:  # прошлая задача ещё завершается — повторим чуть позже
            self.root.after(300, lambda: self.on_install(restore_point))
            return
        res = self.bridge.install(ids, restore_point=restore_point)
        if not res.get("ok"):
            err = res.get("error", "")
            self.set_status("Нужны права администратора: закройте программу и запустите её снова, "
                            "согласившись на запрос Windows." if err == "admin" else (err or "Не получилось начать."))
            return
        self.btn_install.configure(state="disabled")
        self.set_status("Устанавливаю драйверы…", busy=True)

    def on_progress(self, d: dict) -> None:
        msg = d.get("message", "")
        name = next((i["name"] for i in self.items if (i.get("offer") or {}).get("key") == d.get("key")), "")
        pct = d.get("percent")
        if isinstance(pct, (int, float)):
            self.bar.stop()
            self.bar.configure(mode="determinate", value=max(0, min(100, pct)))
            msg = f"{msg} — {int(pct)}%"
        self.status.configure(text=f"{name}: {msg}" if name else msg)

    def on_installed(self, d: dict) -> None:
        ok, total = d.get("okCount", 0), d.get("total", 0)
        lines = [f"Готово: установлено {ok} из {total}."]
        for r in d.get("results", []):
            if not r.get("ok"):
                lines.append(f"Не получилось — {r.get('name')}: {r.get('message')}")
        if d.get("reboot"):
            lines.append("Чтобы драйвер заработал, может понадобиться перезагрузка.")
        if ok:
            lines.append("Подключитесь к Wi-Fi (значок сети справа внизу) — программа сама заметит интернет.")
        self.set_status("\n".join(lines))

    def on_restore_failed(self, d: dict) -> None:
        from tkinter import messagebox
        if messagebox.askyesno("DriverUpdater", d.get("message", "") + "\n\nПродолжить без точки восстановления?",
                               parent=self.root):
            self.root.after(50, lambda: self.on_install(restore_point=False))
        else:
            self.set_status("Установка отменена.")

    # ---------- интернет и полная версия ----------

    def watch_internet(self) -> None:
        while not self.stop.wait(self.NET_CHECK_S):
            if self.bridge._installing:
                continue
            try:
                if self.internet_ok():
                    self.events.put(("online", {}))
                    return
            except Exception:  # noqa: BLE001
                continue

    def on_online(self) -> None:
        self.online = True
        self.set_status("Интернет есть! Нажмите «Открыть полную версию»: программа скачает с сайта "
                        "Microsoft компонент для обычного окна и найдёт остальные драйверы.")
        self.update_buttons()

    def on_full(self) -> None:
        self.btn_full.configure(state="disabled")
        self.btn_install.configure(state="disabled")
        self.set_status("Скачиваю и устанавливаю компонент Microsoft Edge WebView2 (несколько минут)…", busy=True)

        def job():
            try:
                ok = self.install_runtime()
            except Exception:  # noqa: BLE001
                ok = False
            self.events.put(("runtime_done", {"ok": ok}))

        threading.Thread(target=job, daemon=True).start()

    def on_runtime(self, ok: bool) -> None:
        self.bar.stop()
        if ok and self.relaunch():
            self.quit()
            return
        self.set_status("Не удалось установить компонент окна. Проверьте интернет и попробуйте ещё раз "
                        "или установите его вручную: developer.microsoft.com/microsoft-edge/webview2"
                        if not ok else "Компонент установлен. Запустите программу снова.")
        self.update_buttons()

    def on_close(self) -> None:
        if not self.bridge.can_close():
            self.set_status("Идёт установка драйвера — дождитесь окончания, пожалуйста.")
            return
        self.quit()

    def quit(self) -> None:
        self.closing = True
        self.stop.set()
        self.root.destroy()


def _dpi_aware() -> None:
    """Чёткий текст на экранах с масштабом 125–150% (иначе Windows растягивает окно и оно мылится)."""
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        pass


def _icon_path() -> str:
    from pathlib import Path
    base = getattr(sys, "_MEIPASS", None)
    root = Path(base) if base else Path(__file__).resolve().parents[2]
    return str(root / "assets" / "icon.ico")


def run(bridge, *, selftest: bool = False) -> int:
    from .. import preflight, updater
    from . import webview2

    def relaunch() -> bool:
        exe = updater.current_exe()
        if not exe:
            return False
        updater.relaunch(exe)
        return True

    win = SimpleWindow(bridge, internet_ok=lambda: preflight.internet_ok(timeout=4),
                       install_runtime=webview2.install_runtime, relaunch=relaunch, selftest=selftest)
    return win.run()
