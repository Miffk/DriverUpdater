"""Самопроверка размеров окна на экранах с масштабом больше 100% (125%, 150%…).

Встречается ошибка: окно программы имеет правильный размер, а область, где рисует
встроенный браузер Windows (WebView2), — меньше ровно в «масштаб» раз; остальное
чёрное. Например, при 125% область занимает 1 / 1,25 = 80% окна.

После загрузки окна сравниваем три размера:
  1) клиентская часть окна WinForms;
  2) элемент WebView2 внутри неё;
  3) границы самой области браузера (CoreWebView2Controller.Bounds).
Если 2) или 3) меньше — растягиваем на всё окно и повторяем при каждом изменении
размера (в том числе при разворачивании на весь экран). Все цифры пишем в журнал.
"""

from __future__ import annotations

from typing import Callable

Log = Callable[[str], None]
TOLERANCE = 4  # пикселей: мелкие расхождения из-за округления не трогаем


def _controller(ctrl):
    """CoreWebView2Controller внутри элемента WinForms (у элемента он не публичный)."""
    from System.Reflection import BindingFlags
    flags = BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public
    t = ctrl.GetType()
    for name in ("_coreWebView2Controller", "coreWebView2Controller", "_controller"):
        f = t.GetField(name, flags)
        if f is not None:
            return f.GetValue(ctrl)
    p = t.GetProperty("CoreWebView2Controller", flags)
    return p.GetValue(ctrl, None) if p is not None else None


def _measure_and_fix(form) -> dict:
    """Выполняется в потоке окна. Возвращает цифры для журнала и что пришлось исправить."""
    import ctypes
    from System.Drawing import Rectangle

    res: dict = {}
    try:
        res["dpi"] = int(ctypes.windll.user32.GetDpiForWindow(int(form.Handle.ToInt64())))
    except Exception:  # noqa: BLE001
        res["dpi"] = 0
    fc = form.ClientSize
    res["window"] = (fc.Width, fc.Height)
    ctrl = getattr(form, "webview", None)
    if ctrl is None:
        return res
    cc = ctrl.ClientSize
    res["control"] = (cc.Width, cc.Height)
    if cc.Width < fc.Width - TOLERANCE or cc.Height < fc.Height - TOLERANCE:
        ctrl.Location = form.ClientRectangle.Location
        ctrl.Size = fc
        cc = ctrl.ClientSize
        res["fixed_control"] = True
    try:
        c = _controller(ctrl)
    except Exception:  # noqa: BLE001
        c = None
    if c is not None:
        b = c.Bounds
        res["bounds"] = (b.Width, b.Height)
        try:
            res["raster_scale"] = round(float(c.RasterizationScale), 3)
            res["bounds_mode"] = str(c.BoundsMode)
        except Exception:  # noqa: BLE001
            pass
        if b.Width < cc.Width - TOLERANCE or b.Height < cc.Height - TOLERANCE:
            c.Bounds = Rectangle(0, 0, cc.Width, cc.Height)
            res["fixed_bounds"] = True
    return res


def describe(res: dict, page: dict | None = None) -> str:
    dpi = res.get("dpi") or 96
    parts = [f"масштаб экрана {round(dpi / 96 * 100)}%"]
    if "window" in res:
        parts.append("окно %d×%d" % res["window"])
    if "control" in res:
        parts.append("элемент браузера %d×%d" % res["control"])
    if "bounds" in res:
        parts.append("область браузера %d×%d" % res["bounds"])
    if "raster_scale" in res:
        parts.append(f"масштаб отрисовки {res['raster_scale']}")
    if page:
        parts.append(f"страница {page.get('w')}×{page.get('h')} при devicePixelRatio {page.get('dpr')}")
    fixed = [x for x, k in (("элемент браузера", "fixed_control"), ("область браузера", "fixed_bounds"))
             if res.get(k)]
    tail = (f" — было меньше окна, исправлено: {' и '.join(fixed)} растянуты на всё окно" if len(fixed) > 1
            else f" — было меньше окна, исправлено: {fixed[0]} растянута на всё окно" if fixed
            else " — размеры в порядке")
    return "Экран: " + ", ".join(parts) + tail


def install(window, log: Log) -> dict:
    """Проверить и исправить размеры; при каждом изменении размера окна — проверять снова."""
    form = getattr(window, "native", None)
    if form is None:
        return {}
    from System import Action, Func, Type

    box: dict = {}

    def run() -> None:
        box.update(_measure_and_fix(form))

    form.Invoke(Func[Type](run))

    def on_resize(sender, args) -> None:
        # После собственной обработки размера элементом WebView2 — поэтому через BeginInvoke.
        def later() -> None:
            try:
                r = _measure_and_fix(form)
                if r.get("fixed_control") or r.get("fixed_bounds"):
                    log(describe(r))
            except Exception:  # noqa: BLE001
                pass
        form.BeginInvoke(Action(later))

    form.Resize += on_resize
    return box
