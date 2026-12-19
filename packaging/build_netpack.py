"""Сборка набора встроенных драйверов сети для DriverUpdater-Offline.exe.

Запускается в GitHub Actions на Windows (нужны expand.exe и проверка подписи):
    python packaging/build_netpack.py [--limit-mb 450]

Для каждого кода из packaging/netpack_ids.txt:
  1. ищет драйвер в каталоге Microsoft (как программа);
  2. выбирает пакет, который подойдёт и для Windows 10, и для 11 (если такого нет — для 11
     с самой ранней поддерживаемой версией): так драйвер встанет на любую свежую установку;
  3. скачивает .cab, проверяет подпись Microsoft, распаковывает во временную папку
     и выписывает из INF все поддерживаемые коды устройств;
  4. кладёт .cab в driverupdater/netpack/ и записывает его в manifest.json (с SHA-256).
Одинаковые пакеты для разных кодов сохраняются один раз.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from driverupdater import installer  # noqa: E402
from driverupdater.models import SystemInfo  # noqa: E402
from driverupdater.providers import catalog, offline  # noqa: E402

OUT = ROOT / "driverupdater" / "netpack"
WIN10 = SystemInfo(os_build=19045, arch="x64")
WIN11 = SystemInfo(os_build=26100, arch="x64")


def read_ids(path: Path) -> list[tuple[str, str]]:
    out = []
    for line in path.read_text("utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        hwid, _, comment = line.partition(" ")
        out.append((hwid.strip(), comment.strip()))
    return out


def pick(offers: list) -> object | None:
    """Пакет, который встанет на как можно большее число систем."""
    both = [o for o in offers if catalog.suitable(o, WIN10)]
    if both:
        return max(both, key=lambda o: (o.date, o.version))
    win11 = [o for o in offers if catalog.suitable(o, WIN11)]
    if not win11:
        return None
    # Пакет «для Windows 11 версии 22H2 и новее» не встанет на 21H2 — берём самый «ранний»,
    # а среди одинаково ранних — самый свежий.
    earliest = min(offline._win11_min(o.products) for o in win11)
    return max((o for o in win11 if offline._win11_min(o.products) == earliest), key=lambda o: (o.date, o.version))


def main() -> int:
    # Консоль сервера сборки — в cp1252: без этого русский текст в журнале роняет скрипт.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit-mb", type=int, default=450)
    ap.add_argument("--ids", default=str(ROOT / "packaging" / "netpack_ids.txt"))
    args = ap.parse_args()
    limit = args.limit_mb << 20

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    packages: dict[str, dict] = {}
    total = 0
    missing = []

    for hwid, comment in read_ids(Path(args.ids)):
        try:
            offers = catalog.search_hwid(hwid)
        except OSError as e:
            print(f"  ! {hwid} ({comment}): каталог недоступен: {e}")
            missing.append(hwid)
            continue
        best = pick(offers)
        if not best:
            print(f"  - {hwid} ({comment}): подходящего драйвера в каталоге нет")
            missing.append(hwid)
            continue
        if best.update_id in packages:
            packages[best.update_id]["requested"].append(hwid)
            print(f"  = {hwid} ({comment}): тот же пакет, что уже взят — {best.title}")
            continue
        with tempfile.TemporaryDirectory() as tmp:
            tmpd = Path(tmp)
            urls = catalog.download_urls(best.update_id)
            if len(urls) != 1:
                print(f"  ! {hwid}: у пакета {len(urls)} файлов — пропускаю")
                missing.append(hwid)
                continue
            cab = installer.download(urls[0], tmpd)
            size = cab.stat().st_size
            if total + size > limit:
                print(f"  ! {hwid} ({comment}): не помещается в лимит {args.limit_mb} МБ — пропускаю")
                missing.append(hwid)
                continue
            try:
                signer = installer.verify_signature(cab)
            except RuntimeError as e:
                if "NotSigned" not in str(e):
                    print(f"  ! {hwid}: подпись не прошла проверку: {e}")
                    missing.append(hwid)
                    continue
                signer = ""
            files = tmpd / "x"
            installer.expand_cab(cab, files)
            if not signer:
                cats = list(files.rglob("*.cat"))
                if not cats:
                    print(f"  ! {hwid}: нет подписи ни у архива, ни у драйвера — пропускаю")
                    missing.append(hwid)
                    continue
                for c in cats:
                    installer.verify_signature(c)
            hwids: set[str] = set()
            for inf in files.rglob("*.inf"):
                raw = inf.read_bytes()
                text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("latin-1")
                hwids |= offline.inf_hardware_ids(text)
            if offline.short_id(hwid) not in hwids:
                print(f"  ! {hwid}: в INF пакета нет этого кода — пропускаю")
                missing.append(hwid)
                continue
            name = f"{best.update_id}.cab"
            shutil.copy2(cab, OUT / name)
            sha = hashlib.sha256((OUT / name).read_bytes()).hexdigest()
        total += size
        packages[best.update_id] = {
            "id": best.update_id, "file": name, "title": best.title, "version": best.version,
            "date": best.date, "products": best.products, "size": size, "sha256": sha,
            "hwids": sorted(hwids), "requested": [hwid],
        }
        print(f"  + {hwid} ({comment}): {best.title} — {size / (1 << 20):.1f} МБ, кодов в INF: {len(hwids)}")

    manifest = {"built": datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"),
                "packages": list(packages.values()), "missing": missing}
    (OUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), "utf-8")
    print(f"\nГотово: пакетов {len(packages)}, всего {total / (1 << 20):.0f} МБ, "
          f"не нашлось/пропущено кодов: {len(missing)}")
    return 0 if packages else 1


if __name__ == "__main__":
    sys.exit(main())
