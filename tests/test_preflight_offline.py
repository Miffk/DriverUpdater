import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from driverupdater import engine, preflight
from driverupdater.models import Device, SystemInfo
from driverupdater.providers import offline


class PreflightTests(unittest.TestCase):
    def test_not_enough_disk_space_blocks(self):
        with mock.patch.object(preflight, "free_space", return_value=300 << 20), \
                mock.patch.object(preflight, "battery", return_value=None):
            n = preflight.install_checks(900 << 20)
        self.assertEqual([x.level for x in n if x.key == "disk"], ["block"])

    def test_firmware_on_battery_blocks_and_battery_warns(self):
        with mock.patch.object(preflight, "free_space", return_value=100 << 30), \
                mock.patch.object(preflight, "battery", return_value=(True, 20)):
            fw = preflight.install_checks(10 << 20, has_firmware=True)
            normal = preflight.install_checks(10 << 20)
        self.assertEqual(fw[0].key, "battery_fw")
        self.assertEqual(fw[0].level, "block")
        self.assertEqual((normal[0].key, normal[0].level), ("battery", "warn"))
        self.assertIn("20%", normal[0].text)

    def test_reboot_pending_warns_on_windows(self):
        with mock.patch.object(preflight, "free_space", return_value=100 << 30), \
                mock.patch.object(preflight, "battery", return_value=None), \
                mock.patch.object(preflight.powershell, "is_windows", return_value=True), \
                mock.patch.object(preflight, "reboot_pending", return_value=True):
            n = preflight.install_checks(1 << 20)
        self.assertEqual([x.key for x in n], ["reboot"])

    def test_offline_notice_depends_on_built_in_pack(self):
        with mock.patch.object(preflight.powershell, "is_windows", return_value=False):
            with_pack = preflight.startup_checks(False, True)[0].text
            without = preflight.startup_checks(False, False)[0].text
        self.assertIn("Встроен в программу", with_pack)
        self.assertIn("DriverUpdater-Offline.exe", without)


class OfflinePackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        cab = root / "pkg1.cab"
        cab.write_bytes(b"fake cab")
        manifest = {"packages": [
            {"id": "pkg1", "file": "pkg1.cab", "title": "Intel Wi-Fi 23.20", "version": "23.20.0.4",
             "date": "2024-01-15", "products": "Windows 10 and later drivers", "size": 8,
             "sha256": hashlib.sha256(b"fake cab").hexdigest(), "hwids": ["PCI\\VEN_8086&DEV_2723"]},
            {"id": "pkg2", "file": "pkg2.cab", "title": "Realtek 8852 (Win11)", "version": "6001.1",
             "date": "2024-03-01", "products": "Windows 11 Client, version 22H2 and later, Servicing Drivers",
             "size": 1, "sha256": "x", "hwids": ["PCI\\VEN_10EC&DEV_B852"]},
        ]}
        (root / "manifest.json").write_text(json.dumps(manifest), "utf-8")
        self.p = mock.patch.object(offline, "pack_dir", return_value=root)
        self.p.start()
        offline.manifest.cache_clear()

    def tearDown(self):
        self.p.stop()
        offline.manifest.cache_clear()
        self.tmp.cleanup()

    def _dev(self, hwid):
        return Device(instance_id=hwid + "\\1", name="Сетевой контроллер", problem_code=28,
                      hardware_ids=[hwid + "&SUBSYS_00848086&REV_1A"])

    def test_match_by_hardware_id(self):
        off = offline.find_for_device(self._dev("PCI\\VEN_8086&DEV_2723"), SystemInfo(os_build=19045, arch="x64"))
        self.assertEqual((off.source, off.update_id), ("offline", "pkg1"))

    def test_win11_only_package_not_offered_on_win10(self):
        dev = self._dev("PCI\\VEN_10EC&DEV_B852")
        self.assertIsNone(offline.find_for_device(dev, SystemInfo(os_build=19045, arch="x64")))
        self.assertIsNotNone(offline.find_for_device(dev, SystemInfo(os_build=26100, arch="x64")))

    def test_checksum(self):
        path, sha = offline.package_file("pkg1")
        offline.verify(path, sha)
        with self.assertRaises(RuntimeError):
            offline.verify(path, "0" * 64)

    def test_no_internet_uses_only_built_in(self):
        dev = self._dev("PCI\\VEN_8086&DEV_2723")
        with mock.patch.object(engine.windows_update, "search") as wu, \
                mock.patch.object(engine.catalog, "find_for_device") as cat:
            offers, _ = engine.find_offers(SystemInfo(os_build=26100, arch="x64"), [dev], online=False)
        wu.assert_not_called()
        cat.assert_not_called()
        self.assertEqual(offers[dev.instance_id].source, "offline")

    def test_inf_parsing(self):
        inf = '%NIC% = Install, PCI\\VEN_8086&DEV_2723&SUBSYS_00848086\n%U% = X, USB\\VID_2357&PID_0138'
        self.assertEqual(offline.inf_hardware_ids(inf), {"PCI\\VEN_8086&DEV_2723", "USB\\VID_2357&PID_0138"})



class PowerShellEnvTests(unittest.TestCase):
    def test_psmodulepath_not_inherited(self):
        # Запуск из PowerShell 7 ломал Get-AuthenticodeSignature в Windows PowerShell 5.1.
        import os
        from driverupdater import powershell
        with mock.patch.dict(os.environ, {"PSModulePath": r"C:\Program Files\PowerShell\7\Modules", "X": "1"}):
            env = powershell._env()
        self.assertNotIn("PSModulePath", env)
        self.assertEqual(env["X"], "1")


if __name__ == "__main__":
    unittest.main()
