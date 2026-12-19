# Сторонние компоненты

DriverUpdater распространяется по лицензии MIT (см. [LICENSE](LICENSE)). Внутри программы и при её работе используются компоненты других авторов — каждый на своих условиях.

## Внутри exe-файлов

| Компонент | Для чего | Лицензия |
|---|---|---|
| [Python](https://www.python.org/) | среда выполнения программы | PSF License |
| [pywebview](https://github.com/r0x0r/pywebview) | окно программы | BSD 3-Clause |
| [pythonnet](https://github.com/pythonnet/pythonnet), clr_loader | связь с компонентами Windows | MIT |
| bottle, proxy_tools, typing_extensions | зависимости pywebview | MIT / BSD / PSF |
| [PyInstaller](https://pyinstaller.org/) (загрузчик exe) | упаковка в один файл | GPL 2.0 с исключением для загрузчика — разрешает распространять собранные программы на любых условиях |
| [pci.ids](https://pci-ids.ucw.cz/) | названия PCI-устройств | двойная: BSD 3-Clause или GPL 2.0+ (используется BSD 3-Clause) |
| [usb.ids](http://www.linux-usb.org/usb.ids) | названия USB-устройств | двойная: BSD 3-Clause или GPL 2.0+ (используется BSD 3-Clause) |

## Компоненты Windows, которыми пользуется программа

Edge WebView2 Runtime, Windows Update Agent, PnPUtil, PowerShell, WMI — части Windows от Microsoft, на условиях лицензии Windows. Если WebView2 нет, программа скачивает его официальный установщик с сайта Microsoft.

## Драйверы

**Драйверы не являются частью DriverUpdater и не подпадают под его лицензию.**

- Драйверы, которые программа скачивает, берутся только из официальных источников: Windows Update, Microsoft Update Catalog, сайт NVIDIA, официальные программы AMD и Intel. Они ставятся без изменений и действуют на условиях лицензий своих производителей.
- **DriverUpdater-Offline.exe** содержит набор драйверов сетевых адаптеров (Intel, Realtek, MediaTek, Qualcomm и др.) — неизменённые подписанные пакеты из Microsoft Update Catalog, на условиях лицензий их производителей. Список пакетов и их источников — в `netpack/manifest.json` внутри программы и в журнале сборки на GitHub.
