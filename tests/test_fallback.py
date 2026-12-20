"""Запасное окно (нет WebView2): выбор режима при запуске и что показывать."""

import json
import unittest
from pathlib import Path
from unittest import mock

from driverupdater.webui import app, fallback, webview2
from driverupdater.webui.bridge import Bridge

FIX = Path(__file__).parent / "fixtures"


def scan_items():
    b = Bridge(from_file=str(FIX / "snapshot.json"), offers_file=str(FIX / "wu_offers.json"))
    b._spawn = lambda fn: fn()
    events = []
    b._bind(lambda t, d: events.append((t, d)))
    b.start()
    return next(d for t, d in events if t == "items")["items"]


class ChooseTests(unittest.TestCase):
    def test_modes(self):
        c = fallback.choose
        self.assertEqual(c(has_runtime=True, online=False, has_pack=False, tk=False), fallback.WEBVIEW)
        self.assertEqual(c(has_runtime=False, online=True, has_pack=True, tk=True), fallback.INSTALL_RUNTIME)
        self.assertEqual(c(has_runtime=False, online=False, has_pack=True, tk=True), fallback.SIMPLE)
        # Обычная версия: драйверов сети внутри нет — запасное окно ничем не поможет.
        self.assertEqual(c(has_runtime=False, online=False, has_pack=False, tk=False), fallback.NO_WAY)
        self.assertEqual(c(has_runtime=False, online=False, has_pack=True, tk=False), fallback.NO_WAY)

    def test_items_for_simple_window(self):
        items = scan_items()
        net = fallback.network_items(items)
        self.assertEqual([i["cls"] for i in net], ["Net"] * len(net))
        self.assertTrue(net and all(i["offer"] and i["installable"] for i in net))
        self.assertIn("установить драйвер", fallback.item_label(net[0]))
        self.assertGreaterEqual(fallback.missing_count(items), 0)
        json.dumps(net)


class StartupTests(unittest.TestCase):
    """app._without_webview2: что происходит при запуске на компьютере без WebView2."""

    def run_startup(self, *, online, has_pack, tk, ensure=False, box=0):
        args = mock.Mock(from_file=None, offers_file=None, selftest=False)
        with mock.patch.object(webview2, "runtime_version", return_value=""), \
             mock.patch("driverupdater.preflight.internet_ok", return_value=online), \
             mock.patch("driverupdater.providers.offline.available", return_value=has_pack), \
             mock.patch.object(fallback, "has_tk", return_value=tk), \
             mock.patch.object(webview2, "ensure", return_value=ensure) as ens, \
             mock.patch.object(webview2, "message_box", return_value=box) as mb, \
             mock.patch.object(app, "_simple_window", return_value=0) as simple:
            code = app._without_webview2(args)
        return code, ens, mb, simple

    def test_online_installs_runtime(self):
        code, ens, _, simple = self.run_startup(online=True, has_pack=False, tk=False, ensure=True)
        self.assertIsNone(code)  # дальше откроется обычное окно
        ens.assert_called_once_with(simple_available=False)
        simple.assert_not_called()

    def test_offline_edition_without_internet_opens_simple_window(self):
        code, ens, mb, simple = self.run_startup(online=False, has_pack=True, tk=True)
        self.assertEqual(code, 0)
        simple.assert_called_once()
        ens.assert_not_called()
        mb.assert_not_called()

    def test_offline_edition_declined_runtime_opens_simple_window(self):
        code, ens, _, simple = self.run_startup(online=True, has_pack=True, tk=True, ensure=False)
        self.assertEqual(code, 0)
        ens.assert_called_once_with(simple_available=True)
        simple.assert_called_once()

    def test_standard_edition_without_internet_explains(self):
        code, _, mb, simple = self.run_startup(online=False, has_pack=False, tk=False, box=2)  # «Отмена»
        self.assertEqual(code, 4)
        self.assertIn("DriverUpdater-Offline.exe", mb.call_args[0][0])
        simple.assert_not_called()


if __name__ == "__main__":
    unittest.main()
