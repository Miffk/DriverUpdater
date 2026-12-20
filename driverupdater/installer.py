"""Скачивание, проверка подписи, установка драйверов и удаление установочных файлов."""

from __future__ import annotations

import ctypes
import re
import shutil
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import history, powershell
from .models import Assessment
from .providers import catalog, windows_update

# Скачиваем только с официальных серверов Microsoft.
ALLOWED_HOSTS = (
    "download.windowsupdate.com",
    ".download.windowsupdate.com",
    "download.microsoft.com",
    ".delivery.mp.microsoft.com",
)
TRUSTED_SIGNERS = ("Microsoft Corporation", "Microsoft Windows")

# Коды возврата pnputil.
PNP_OK, PNP_REBOOT, PNP_NOT_NEWER = 0, 3010, 259

Log = Callable[[str], None]


@dataclass
class InstallResult:
    name: str
    ok: bool
    message: str
    reboot: bool = False
    key: str = ""  # источник:идентификатор пакета — по нему интерфейс находит строку


def offer_key(a: Assessment) -> str:
    return f"{a.offer.source}:{a.offer.update_id}" if a.offer else ""


# progress(key, state, message, stage=..., percent=..., done=..., total=...):
#   state — "waiting" | "running" | "ok" | "error" | "cleanup";
#   stage — "download" | "verify" | "extract" | "install" | "check" (что именно сейчас происходит);
#   percent — 0..100, если известен (скачивание); done/total — байты.
Progress = Callable[..., None]
# step(stage, message, percent=None, done=None, total=None) — то же для одного драйвера.
Step = Callable[..., None]


def _no_progress(key: str, state: str, message: str, **kw) -> None:
    pass


def _no_step(stage: str, message: str, **kw) -> None:
    pass


def mb(n: int) -> str:
    return f"{n / (1 << 20):.0f} МБ" if n >= (1 << 20) else f"{max(n, 0) / 1024:.0f} КБ"


def download_step(step: Step, what: str = "Скачивание"):
    """Колбэк для download(): превращает байты в «Скачивание · 45% · 390 из 870 МБ»."""
    def on_bytes(done: int, total: int) -> None:
        if total:
            pct = 100 * done / total
            step("download", f"{what} · {pct:.0f}% · {mb(done)} из {mb(total)}", percent=pct, done=done, total=total)
        else:
            step("download", f"{what} · {mb(done)}", done=done)
    return on_bytes


@dataclass
class Report:
    results: list[InstallResult] = field(default_factory=list)
    cleaned_bytes: int = 0
    cleaned_paths: list[str] = field(default_factory=list)

    @property
    def reboot_required(self) -> bool:
        return any(r.reboot for r in self.results)


def _console(b: bytes) -> str:
    """Вывод консольных утилит Windows идёт в OEM-кодировке (cp866 для русской Windows)."""
    try:
        enc = f"cp{ctypes.windll.kernel32.GetOEMCP()}"  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        enc = "utf-8"
    return b.decode(enc, errors="replace")


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        return False


def host_allowed(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return any(host == h or (h.startswith(".") and host.endswith(h)) for h in ALLOWED_HOSTS)


def create_restore_point() -> None:
    powershell.run(
        "Enable-ComputerRestore -Drive \"$env:SystemDrive\\\" -ErrorAction SilentlyContinue\n"
        "Checkpoint-Computer -Description 'DriverUpdater: перед установкой драйверов' "
        "-RestorePointType MODIFY_SETTINGS", timeout=600)


def backup_drivers(target: str) -> None:
    Path(target).mkdir(parents=True, exist_ok=True)
    proc = subprocess.run([powershell.system_tool("pnputil.exe"), "/export-driver", "*", target], capture_output=True, **powershell.NO_WINDOW)
    if proc.returncode not in (0, PNP_REBOOT):
        raise RuntimeError(_console(proc.stdout)[-1000:])


def verify_signature(path: Path, signers: tuple[str, ...] = TRUSTED_SIGNERS) -> str:
    """Проверяет цифровую подпись Authenticode. Возвращает имя подписавшего или бросает ошибку."""
    info = powershell.run_json(
        f"$s = Get-AuthenticodeSignature -LiteralPath {powershell.ps_quote(str(path))}\n"
        "ConvertTo-Json -Compress -InputObject ([ordered]@{status=[string]$s.Status; "
        "signer=[string]$s.SignerCertificate.Subject})")
    if info.get("status") != "Valid":
        raise RuntimeError(f"подпись файла недействительна ({info.get('status')})")
    signer = info.get("signer", "")
    if not any(t in signer for t in signers):
        raise RuntimeError(f"файл подписан не тем, кем должен: {signer}")
    return signer


NETWORK_ERRNO = {11001, 11002, 11004, -2, -3, 10051, 10054, 10060, 10061, 10065}


def is_network_error(e: BaseException) -> bool:
    """Пропал интернет / не нашёлся сервер / оборвалось соединение."""
    import socket
    import urllib.error
    if isinstance(e, urllib.error.URLError) and not isinstance(e, urllib.error.HTTPError):
        return True
    if isinstance(e, (socket.gaierror, socket.timeout, TimeoutError, ConnectionError)):
        return True
    return getattr(e, "errno", None) in NETWORK_ERRNO or "getaddrinfo" in str(e)


def friendly_error(e: BaseException) -> str:
    """Ошибка простыми словами — вместо «<urlopen error [Errno 11001] getaddrinfo failed>»."""
    import urllib.error
    if isinstance(e, urllib.error.HTTPError):
        return f"сервер ответил ошибкой {e.code} — попробуйте позже"
    if is_network_error(e):
        return ("нет подключения к интернету — драйвер не удалось скачать. "
                "Проверьте интернет и нажмите «Проверить снова»")
    return str(e)[:300] or type(e).__name__


def wait_for_network(host: str, step: Step = _no_step, timeout: float = 120) -> bool:
    """Ждём, пока снова заработает интернет (например, после установки драйвера чипсета
    или сетевой карты связь пропадает на 10–30 секунд)."""
    import socket
    deadline = time.monotonic() + timeout
    while True:
        try:
            socket.getaddrinfo(host, 443)
            return True
        except OSError:
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            step("download", f"Нет интернета — жду подключения… ещё до {int(left)} с")
            time.sleep(3)


RETRY_PAUSE = 3.0  # секунд; растёт с каждой попыткой


def with_network_retry(fn, url: str, step: Step = _no_step, attempts: int = 3):
    """Выполнить сетевое действие; если связь пропала — дождаться её и повторить."""
    host = urllib.parse.urlparse(url).hostname or "www.microsoft.com"
    for i in range(attempts):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            if not is_network_error(e) or i == attempts - 1:
                raise
            if not wait_for_network(host, step):
                raise
            # Сервер сбросил соединение (10054) или ответил не сразу — повторяем не мгновенно.
            step("download", f"Связь прервалась — повторяю (попытка {i + 2} из {attempts})…")
            time.sleep(RETRY_PAUSE * (i + 1))


def download(url: str, dest_dir: Path, hosts: tuple[str, ...] | None = None,
             on_bytes: Callable[[int, int], None] | None = None) -> Path:
    allowed = host_allowed(url) if hosts is None else (urllib.parse.urlparse(url).hostname or "") in hosts
    if not allowed:
        raise RuntimeError(f"адрес не из официального источника: {url}")
    https = url.replace("http://", "https://", 1)
    name = Path(urllib.parse.urlparse(url).path).name or "driver.cab"
    dest = dest_dir / name
    last_err: Exception | None = None
    # HTTPS в приоритете; HTTP — запасной вариант (так работает и сам Windows Update),
    # целостность всё равно гарантирует проверка подписи после скачивания.
    for candidate in dict.fromkeys([https, url]):
        try:
            req = urllib.request.Request(candidate, headers={"User-Agent": catalog.UA})
            if on_bytes:
                on_bytes(0, 0)
            with urllib.request.urlopen(req, timeout=300) as resp, open(dest, "wb") as fh:
                total = int(resp.headers.get("Content-Length") or 0)
                done, last = 0, 0.0
                while chunk := resp.read(1 << 18):
                    fh.write(chunk)
                    done += len(chunk)
                    now = time.monotonic()
                    if on_bytes and (now - last > 0.25 or done == total):
                        on_bytes(done, total)
                        last = now
            return dest
        except OSError as e:
            last_err = e
    raise RuntimeError(f"не удалось скачать {name}: {last_err}")


def expand_cab(cab: Path, dest: Path, depth: int = 0) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run([powershell.system_tool("expand.exe"), str(cab), "-F:*", str(dest)], capture_output=True, **powershell.NO_WINDOW)
    if proc.returncode != 0:
        raise RuntimeError(f"не удалось распаковать {cab.name}")
    if depth < 2:  # в каталоге встречаются вложенные .cab
        for inner in list(dest.rglob("*.cab")):
            expand_cab(inner, inner.with_suffix(""), depth + 1)
            inner.unlink(missing_ok=True)


def pnputil_install(folder: Path) -> tuple[int, str]:
    proc = subprocess.run(
        [powershell.system_tool("pnputil.exe"), "/add-driver", str(folder / "*.inf"), "/subdirs", "/install"],
        capture_output=True, **powershell.NO_WINDOW)
    return proc.returncode, _console(proc.stdout)


def prepare_catalog(a: Assessment, workspace: Path, log: Log, step: Step = _no_step) -> Path:
    """Скачать пакет из каталога Microsoft, проверить подпись и распаковать. Возвращает папку с .inf."""
    off = a.offer
    assert off is not None
    step("download", "Получаю ссылку из каталога Microsoft…", percent=0)
    urls = with_network_retry(lambda: catalog.download_urls(off.update_id), catalog.BASE, step)
    if not urls:
        raise RuntimeError("каталог Microsoft не выдал ссылку на скачивание")
    pkg_dir = workspace / off.update_id
    pkg_dir.mkdir(parents=True, exist_ok=True)
    files = pkg_dir / "files"
    for url in urls:
        log(f"    скачивание: {url}")
        f = with_network_retry(lambda u=url: download(u, pkg_dir, on_bytes=download_step(step)), url, step)
        step("verify", "Проверка цифровой подписи")
        try:
            signer = verify_signature(f)
            log(f"    подпись архива в порядке: {signer.split(',')[0]}")
        except RuntimeError as e:
            if "NotSigned" not in str(e):
                raise
            signer = ""  # старые архивы не подписаны — проверим .cat внутри
        if f.suffix.lower() == ".cab":
            step("extract", "Распаковка")
            expand_cab(f, files)
        f.unlink(missing_ok=True)
        if not signer:
            cats = list(files.rglob("*.cat"))
            if not cats:
                raise RuntimeError("архив не подписан и не содержит подписанного каталога .cat")
            for c in cats:
                verify_signature(c)
            log(f"    подпись драйвера (WHQL) в порядке: {len(cats)} файл(ов) .cat")
    if not list(files.rglob("*.inf")):
        raise RuntimeError("в пакете нет .inf — это не драйвер, пропущено")
    return files


SOURCE_LOG = {"catalog": "Update Catalog", "nvidia": "NVIDIA", "offline": "Встроенный драйвер",
              "windows_update": "Windows Update", "oem": "Производитель ноутбука"}


def prepare_oem(a: Assessment, workspace: Path, log: Log, step: Step = _no_step) -> Path:
    """Драйвер из каталога Lenovo/Dell/HP/ASUS: скачать с сайта производителя, сверить контрольную
    сумму из каталога и подпись производителя."""
    from .providers import oem
    off = a.offer
    assert off is not None
    pkg = oem.package(off.update_id)
    if not oem.host_ok(pkg.url, pkg.vendor):
        raise RuntimeError(f"адрес не с сайта {pkg.vendor}: {pkg.url}")
    folder = workspace / ("oem_" + re.sub(r"[^\w.-]", "_", off.update_id))
    folder.mkdir(parents=True, exist_ok=True)
    log(f"    скачивание с сайта {pkg.vendor}: {pkg.url}")
    exe = with_network_retry(
        lambda: download(pkg.url, folder, hosts=oem.VENDORS[pkg.vendor]["hosts"],
                         on_bytes=download_step(step, f"Скачивание с сайта {pkg.vendor}")),
        pkg.url, step)
    step("verify", f"Проверка подписи {pkg.vendor}")
    oem.verify_hashes(exe, pkg)
    signer = verify_signature(exe, oem.signers(pkg.vendor))
    log(f"    подпись в порядке: {signer.split(',')[0]}")
    return exe


def install_oem(a: Assessment, exe: Path, log: Log, step: Step = _no_step) -> InstallResult:
    from .providers import oem
    off = a.offer
    assert off is not None
    pkg = oem.package(off.update_id)
    step("install", f"Установка драйвера {pkg.vendor}")
    # В командах Lenovo встречается %PACKAGEPATH% — это папка, куда скачан пакет.
    args = [re.sub("%PACKAGEPATH%", lambda _: str(exe.parent), x, flags=re.I) for x in pkg.silent]
    proc = subprocess.run([str(exe), *args], capture_output=True, timeout=1800,
                          cwd=str(exe.parent), **powershell.NO_WINDOW)
    exe.unlink(missing_ok=True)
    code = proc.returncode
    if code in pkg.ok_codes:
        return InstallResult(a.device.name, True, f"установлен драйвер {pkg.vendor} {off.version}",
                             reboot=code in pkg.reboot_codes)
    return InstallResult(a.device.name, False, f"установщик {pkg.vendor} завершился с кодом {code}")


def prepare_offline(a: Assessment, workspace: Path, log: Log, step: Step = _no_step) -> Path:
    """Встроенный в программу драйвер сети: интернет не нужен. Сверяем контрольную сумму и распаковываем."""
    from .providers import offline
    off = a.offer
    assert off is not None
    step("verify", "Проверяю встроенный драйвер")
    src, sha = offline.package_file(off.update_id)
    offline.verify(src, sha)
    pkg_dir = workspace / ("offline_" + off.update_id)
    files = pkg_dir / "files"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    if src.suffix.lower() == ".cab":
        step("extract", "Распаковка")
        expand_cab(src, files)
    else:
        shutil.copytree(src, files, dirs_exist_ok=True)
    if not list(files.rglob("*.inf")):
        raise RuntimeError("во встроенном пакете нет .inf")
    log(f"    встроенный драйвер готов: {off.title}")
    return files


def install_catalog(a: Assessment, files: Path, step: Step = _no_step) -> InstallResult:
    off = a.offer
    assert off is not None
    name = a.device.name
    step("install", "Установка драйвера")
    code, out = pnputil_install(files)
    if code in (PNP_OK, PNP_REBOOT):
        return InstallResult(name, True, f"установлен {off.version or off.title}", code == PNP_REBOOT)
    if code == PNP_NOT_NEWER:
        return InstallResult(name, True, "Windows оставила текущий драйвер (он не хуже)")
    return InstallResult(name, False, f"pnputil вернул {code}: {out.strip()[-300:]}")


def install_from_catalog(a: Assessment, workspace: Path, log: Log, step: Step = _no_step) -> InstallResult:
    """Скачать и сразу установить (для совместимости)."""
    return install_catalog(a, prepare_catalog(a, workspace, log, step), step)


def installed_version(instance_id: str) -> str:
    out = powershell.run_json(
        "$d = Get-CimInstance Win32_PnPSignedDriver | Where-Object { $_.DeviceID -eq "
        f"{powershell.ps_quote(instance_id)} }} | Select-Object -First 1\n"
        "ConvertTo-Json -Compress -InputObject ([ordered]@{v=[string]$d.DriverVersion})")
    return (out or {}).get("v", "")


def prepare_nvidia(a: Assessment, workspace: Path, log: Log, step: Step = _no_step) -> Path:
    """Скачать драйвер с сайта NVIDIA и проверить подпись NVIDIA."""
    from .providers import nvidia
    off = a.offer
    assert off is not None and off.download_url
    pkg = workspace / ("nvidia_" + off.version)
    pkg.mkdir(parents=True, exist_ok=True)
    log(f"    скачивание с сайта NVIDIA: {off.download_url}")
    exe = with_network_retry(
        lambda: download(off.download_url, pkg, hosts=nvidia.DOWNLOAD_HOSTS,
                         on_bytes=download_step(step, "Скачивание с сайта NVIDIA")),
        off.download_url, step)
    step("verify", "Проверка цифровой подписи NVIDIA")
    signer = verify_signature(exe, (nvidia.SIGNER,))
    log(f"    подпись в порядке: {signer.split(',')[0]}")
    return exe


def install_nvidia_exe(a: Assessment, exe: Path, log: Log, step: Step = _no_step) -> InstallResult:
    """Тихая установка → сверить установленную версию → удалить установщик."""
    from .providers import nvidia
    off = a.offer
    assert off is not None
    log("    установка (несколько минут, экран может мигать)…")
    step("install", "Установка — обычно 2–5 минут, экран может мигать")
    proc = subprocess.run([str(exe), "-s", "-noreboot", "-noeula"], capture_output=True,
                          timeout=3600, **powershell.NO_WINDOW)
    exe.unlink(missing_ok=True)
    step("check", "Проверяю, что новая версия встала")
    now = nvidia.windows_to_nvidia(installed_version(a.device.instance_id))
    if now == off.version:
        return InstallResult(a.device.name, True, f"установлен драйвер NVIDIA {off.version}", reboot=True)
    return InstallResult(a.device.name, False,
                         f"установщик NVIDIA завершился с кодом {proc.returncode}, "
                         f"сейчас стоит версия {now or 'неизвестно'}")


def install_nvidia(a: Assessment, workspace: Path, log: Log, step: Step = _no_step) -> InstallResult:
    return install_nvidia_exe(a, prepare_nvidia(a, workspace, log, step), log, step)


def breaks_network(a: Assessment) -> bool:
    """Драйверы, после установки которых интернет на время пропадает, — ставим последними."""
    from . import classify
    return classify.effective_class(a.device, a.offer) in ("Net",)


def restart_device(instance_id: str) -> tuple[bool, str]:
    """Перезапуск устройства — как «отключить и включить» в Диспетчере устройств.
    Если не помогло — удаляем устройство из системы и просим Windows найти его заново."""
    q = powershell.ps_quote(instance_id)
    script = (
        f"$id = {q}\n"
        "$null = & pnputil /restart-device \"$id\" 2>&1\n"
        "Start-Sleep -Seconds 3\n"
        "$d = Get-PnpDevice -InstanceId $id -ErrorAction SilentlyContinue\n"
        "if (-not $d -or $d.Status -ne 'OK') {\n"
        "  $null = & pnputil /remove-device \"$id\" 2>&1\n"
        "  $null = & pnputil /scan-devices 2>&1\n"
        "  Start-Sleep -Seconds 5\n"
        "  $d = Get-PnpDevice -InstanceId $id -ErrorAction SilentlyContinue\n"
        "}\n"
        "ConvertTo-Json -Compress -InputObject ([ordered]@{status=[string]$d.Status; present=[bool]$d})")
    try:
        res = powershell.run_json(script, timeout=180) or {}
    except powershell.PowerShellError as e:
        return False, f"не удалось перезапустить устройство: {e}"
    if res.get("status") == "OK":
        return True, "Устройство перезапущено и теперь работает."
    if not res.get("present"):
        return False, ("Устройство пропало из системы. Переподключите его или перезагрузите компьютер — "
                       "Windows найдёт его заново.")
    return False, ("Перезапуск не помог. Попробуйте вставить устройство в другой USB-разъём или "
                   "перезагрузить компьютер.")


def remove_workspace(workspace: Path, report: Report) -> None:
    if not workspace.exists():
        return
    size = sum(f.stat().st_size for f in workspace.rglob("*") if f.is_file())
    shutil.rmtree(workspace, ignore_errors=True)
    if not workspace.exists():
        report.cleaned_bytes += size
        report.cleaned_paths.append(str(workspace))


def _catalog_fallback(a: Assessment, system, workspace: Path, log: Log, step: Step, done) -> None:
    """Windows Update перестал предлагать драйвер между поиском и установкой.
    Ищем тот же драйвер в каталоге Microsoft (там лежат все драйверы из Windows Update)."""
    from dataclasses import replace
    gone = ("Windows Update больше не предлагает этот драйвер — возможно, Windows уже поставила его сама. "
            "Перезагрузите компьютер и нажмите «Проверить снова»")
    if system is None:
        done(a, InstallResult(a.device.name, False, gone))
        return
    step("download", "Windows Update больше не предлагает — ищу в каталоге Microsoft…")
    try:
        off = with_network_retry(lambda: catalog.find_for_device(a.device, system), catalog.BASE, step)
    except Exception as e:  # noqa: BLE001
        log(f"  каталог: {e}")
        off = None
    if not off:
        done(a, InstallResult(a.device.name, False, gone))
        return
    log(f"  вместо Windows Update — каталог Microsoft: {off.title}")
    alt = replace(a, offer=off)
    try:
        res = install_catalog(alt, prepare_catalog(alt, workspace, log, step), step)
    except (RuntimeError, OSError, powershell.PowerShellError) as e:
        res = InstallResult(a.device.name, False, friendly_error(e))
    done(a, res)  # отчёт — под исходным драйвером, чтобы строка в окне обновилась


def install(plan: list[Assessment], log: Log = print, progress: Progress = _no_progress,
            system=None) -> Report:
    """Устанавливает драйверы из плана. Временные файлы удаляются в любом случае,
    даже если установка прервалась с ошибкой."""
    report = Report()

    succeeded: list[tuple] = []  # (устройство, источник) — для истории и отката

    def done(a: Assessment | None, res: InstallResult) -> None:
        res.key = offer_key(a) if a else res.key
        report.results.append(res)
        if a is not None and res.ok and a.offer is not None:
            succeeded.append((a.device, a.offer.source))
        progress(res.key, "ok" if res.ok else "error", res.message)

    started = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    workspace = Path(tempfile.mkdtemp(prefix="DriverUpdater_"))
    try:
        for a in plan:
            progress(offer_key(a), "waiting", "в очереди")
        # Сетевые драйверы — последними: после их установки интернет пропадает на время.
        plan = sorted(plan, key=breaks_network)  # sorted устойчив: остальной порядок сохраняется
        wu = [a for a in plan if a.offer and a.offer.source == "windows_update"]
        local = [a for a in plan if a.offer and a.offer.source in ("catalog", "nvidia", "offline", "oem")]

        def step_for(key: str):
            def step(stage: str, message: str, **kw) -> None:
                progress(key, "running", message, stage=stage, **kw)
            return step

        # 1. Скачиваем всё заранее, пока ничего не установлено и интернет точно работает.
        #    (Установка драйвера чипсета или сети может на 10–30 секунд оборвать связь.)
        prepared: dict[str, Path] = {}
        for a in local:
            key = offer_key(a)
            src = a.offer.source  # type: ignore[union-attr]
            nv = src == "nvidia"
            log(f"\n[{SOURCE_LOG[src]}] подготовка: {a.device.name}")
            try:
                prep = {"nvidia": prepare_nvidia, "offline": prepare_offline, "oem": prepare_oem}.get(src, prepare_catalog)
                prepared[key] = prep(a, workspace, log, step_for(key))
                progress(key, "waiting", "Скачано, ждёт установки", stage="ready")
            except (RuntimeError, OSError, powershell.PowerShellError) as e:
                done(a, InstallResult(a.device.name, False, friendly_error(e)))
                log(f"  ✘ {e}")

        # Перед установкой: запомнить текущие драйверы и сохранить их копии (для отката).
        before: dict = {}
        if powershell.is_windows():
            log("\nСохраняю копии текущих драйверов (чтобы можно было вернуть прежние)…")
            for a in plan:
                progress(offer_key(a), "waiting", "Сохраняю копию текущего драйвера", stage="ready")
            before = history.before_install([a.device for a in plan])

        # 2. Windows Update: сначала скачивает всё, потом ставит (сетевые — последними).
        if wu:
            log(f"\n[Windows Update] {len(wu)} драйвер(ов)…")
            by_id = {a.offer.update_id: a for a in wu}  # type: ignore[union-attr]
            not_offered: list[Assessment] = []

            def on_event(ev: dict) -> None:
                a = by_id.get(ev.get("update_id", ""))
                if not a:
                    return
                stage = ev.get("stage")
                if stage == "download":
                    progress(offer_key(a), "running", "Скачивание через Windows Update", stage="download")
                elif stage == "downloaded":
                    progress(offer_key(a), "waiting", "Скачано, ждёт установки", stage="ready")
                elif stage == "install":
                    progress(offer_key(a), "running", "Установка", stage="install", percent=None)
                elif stage == "missing":
                    by_id.pop(ev["update_id"], None)
                    if ev.get("installed"):
                        done(a, InstallResult(a.device.name, True,
                                              "Windows уже установила этот драйвер сама — нужна перезагрузка",
                                              reboot=True))
                    else:
                        not_offered.append(a)
                elif stage == "result":
                    by_id.pop(ev["update_id"], None)
                    ok = ev["result_code"] in (2, 3)
                    msg = "установлен" if ok else f"ошибка 0x{ev['hresult'] & 0xFFFFFFFF:08X}"
                    done(a, InstallResult(a.device.name, ok, msg, ev["reboot_required"]))
                    log(f"  {'✔' if ok else '✘'} {ev.get('title', a.device.name)}: {msg}")

            try:
                windows_update.install(list(by_id), on_event)
                not_offered.extend(by_id.values())  # старый скрипт без события «missing»
                by_id.clear()
                for a in not_offered:  # Windows Update больше не предлагает — пробуем каталог Microsoft
                    _catalog_fallback(a, system, workspace, log, step_for(offer_key(a)), done)
            except powershell.PowerShellError as e:
                for a in list(by_id.values()):
                    done(a, InstallResult(a.device.name, False, friendly_error(e)))
                log(f"  ✘ Windows Update: {e}")

        # 3. Устанавливаем скачанное — интернет для этого уже не нужен.
        for a in local:
            key = offer_key(a)
            if key not in prepared:
                continue
            nv = a.offer.source == "nvidia"  # type: ignore[union-attr]
            log(f"\n[{SOURCE_LOG[a.offer.source]}] установка: {a.device.name}")  # type: ignore[union-attr]
            try:
                if nv:
                    res = install_nvidia_exe(a, prepared[key], log, step_for(key))
                elif a.offer.source == "oem":  # type: ignore[union-attr]
                    res = install_oem(a, prepared[key], log, step_for(key))
                else:
                    res = install_catalog(a, prepared[key], step_for(key))
            except (RuntimeError, OSError, powershell.PowerShellError, subprocess.SubprocessError) as e:
                res = InstallResult(a.device.name, False, friendly_error(e))
            done(a, res)
            log(f"  {'✔' if res.ok else '✘'} {res.message}")
        if powershell.is_windows() and succeeded:
            try:
                for e in history.after_install(succeeded, before):
                    log(f"  в историю: {e.device_name}: {e.old.version or 'нет'} → {e.new.version}")
            except Exception as e:  # noqa: BLE001
                log(f"  не удалось записать историю установок: {e}")
    finally:
        log("\nУдаление установочных файлов…")
        progress("", "cleanup", "Удаление установочных файлов", stage="cleanup")
        remove_workspace(workspace, report)
        if any(a.offer and a.offer.source == "windows_update" for a in plan):
            try:
                info = windows_update.cleanup_cache(started)
                report.cleaned_bytes += int(info.get("bytes") or 0)
                if info.get("removed"):
                    report.cleaned_paths.append(
                        f"%SystemRoot%\\SoftwareDistribution\\Download ({info['removed']} пакет(ов))")
            except powershell.PowerShellError as e:
                log(f"  не удалось очистить кэш Windows Update: {e}")
    return report
