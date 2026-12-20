# Сборка: pyinstaller packaging/DriverUpdater.spec
# Результат: dist/DriverUpdater.exe (окно), dist/DriverUpdater-cli.exe (консоль)
# и, если собран набор драйверов сети (packaging/build_netpack.py), dist/DriverUpdater-Offline.exe.
import os

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
ICON = os.path.join(ROOT, "assets", "icon.ico")
VERSION = os.path.join(SPECPATH, "version_info.txt")
WEB = os.path.join(ROOT, "driverupdater", "webui", "web")
# Лишнее не тащим в exe — меньше размер и быстрее запуск.
EXCLUDES = ["tkinter", "PySide6", "PyQt5", "PyQt6", "qtpy", "gi", "cefpython3", "numpy", "test"]

DATA = os.path.join(ROOT, "driverupdater", "data")  # pci.ids / usb.ids — названия устройств
DATAS = [(DATA, "driverupdater/data")] if os.path.isdir(DATA) else []

gui = Analysis([os.path.join(SPECPATH, "gui_entry.py")], pathex=[ROOT],
               datas=[(WEB, "driverupdater/webui/web"), (ICON, "assets")] + DATAS,
               hiddenimports=["clr"], excludes=EXCLUDES)
gui_exe = EXE(PYZ(gui.pure), gui.scripts, gui.binaries, gui.datas,
              name="DriverUpdater", icon=ICON, version=VERSION,
              console=False, uac_admin=True, upx=False)

# Версия со встроенными драйверами сети — для только что установленной Windows без интернета.
NETPACK = os.path.join(ROOT, "driverupdater", "netpack")
if os.path.isfile(os.path.join(NETPACK, "manifest.json")):
    off = Analysis([os.path.join(SPECPATH, "gui_entry.py")], pathex=[ROOT],
                   datas=[(WEB, "driverupdater/webui/web"), (ICON, "assets"),
                          (NETPACK, "driverupdater/netpack")] + DATAS,
                   # tkinter — для запасного окна, когда на компьютере нет WebView2 и интернета
                   # (см. driverupdater/webui/fallback.py). В обычный exe не берём — он меньше.
                   hiddenimports=["clr", "tkinter", "tkinter.ttk", "tkinter.messagebox"],
                   excludes=[e for e in EXCLUDES if e != "tkinter"])
    off_exe = EXE(PYZ(off.pure), off.scripts, off.binaries, off.datas,
                  name="DriverUpdater-Offline", icon=ICON, version=VERSION,
                  console=False, uac_admin=True, upx=False)

cli = Analysis([os.path.join(SPECPATH, "cli_entry.py")], pathex=[ROOT], datas=DATAS,
               excludes=EXCLUDES + ["webview"])
cli_exe = EXE(PYZ(cli.pure), cli.scripts, cli.binaries, cli.datas,
              name="DriverUpdater-cli", icon=ICON, version=VERSION,
              console=True, uac_admin=False, upx=False)
