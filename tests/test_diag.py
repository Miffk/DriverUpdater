import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from driverupdater import diag


class DiagTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {
            "LOCALAPPDATA": self.tmp.name,
            "USERPROFILE": r"C:\Users\Ivan.Petrov",
            "USERNAME": "Ivan.Petrov",
            "COMPUTERNAME": "IVAN-GAMING-PC",
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_report_has_no_personal_data(self):
        diag.logs_dir()
        diag.log_file().write_text(
            r"2026-12-19 скачивание в C:\Users\Ivan.Petrov\AppData\Local\Temp\DriverUpdater_x" "\n"
            "Компьютер IVAN-GAMING-PC, пользователь Ivan.Petrov\n"
            r"путь D:\Users\Someone\file" "\n", "utf-8")
        text = diag.build_report({"computer": "Настольный ПК MSI"},
                                 [{"name": "Realtek PCIe GbE", "hwid": "PCI\\VEN_10EC&DEV_8168", "problem": 0}])
        self.assertNotIn("Ivan.Petrov", text)
        self.assertNotIn("IVAN-GAMING-PC", text)
        self.assertNotIn("Someone", text)
        self.assertIn("%USERPROFILE%", text)
        self.assertIn("<компьютер>", text)
        self.assertIn("PCI\\VEN_10EC&DEV_8168", text)  # коды оборудования нужны для разбора ошибок
        self.assertIn("Версия программы", text)

    def test_save_report_falls_back_to_logs_folder(self):
        path = diag.save_report("тест")
        self.assertTrue(path.exists())
        self.assertEqual(path.read_text("utf-8-sig"), "тест")
        self.assertEqual(path.parent, diag.logs_dir())  # Рабочего стола в тестовой папке нет

    def test_data_dir_under_localappdata(self):
        self.assertEqual(diag.data_dir(), Path(self.tmp.name) / "DriverUpdater")



class SettingsAndBetaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"LOCALAPPDATA": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_settings_roundtrip_and_validation(self):
        from driverupdater import settings
        self.assertFalse(settings.load()["beta"])
        settings.save({"beta": True, "unknown": 1, "restore_point": "да"})  # чужие ключи и типы — игнор
        s = settings.load()
        self.assertTrue(s["beta"])
        self.assertTrue(s["restore_point"])
        self.assertNotIn("unknown", s)

    def test_beta_channel_sees_prerelease_stable_does_not(self):
        import json as _json
        from driverupdater import updater
        stable = {"version": "0.3.7", "available": False, "asset": None}
        releases = [{"tag_name": "v0.4.0b1", "prerelease": True, "assets": []},
                    {"tag_name": "v0.3.7", "prerelease": False, "assets": []}]
        with mock.patch.object(updater, "latest_tag", return_value="v0.3.7"), \
                mock.patch.object(updater, "from_tag", return_value=stable), \
                mock.patch.object(updater, "_get", return_value=_json.dumps(releases).encode()), \
                mock.patch.object(updater, "local_version", return_value="0.3.7"):
            self.assertEqual(updater.check(beta=False)["version"], "0.3.7")
            beta = updater.check(beta=True)
        self.assertEqual(beta["version"], "0.4.0b1")
        self.assertTrue(beta["available"] and beta["prerelease"])


if __name__ == "__main__":
    unittest.main()
