import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from driverupdater import history
from driverupdater.history import DriverState
from driverupdater.models import Device


def dev(iid, name="Realtek PCIe GbE", inf="oem12.inf", ver="10.68"):
    return Device(instance_id=iid, name=name, device_class="Net", inf_name=inf, driver_version=ver,
                  hardware_ids=["PCI\\VEN_10EC&DEV_8168"])


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"LOCALAPPDATA": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def _export(self, inf, dest):
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "driver.inf").write_text("x")
        return True

    def test_backup_and_history_entry(self):
        d1, d2 = dev("PCI\\A\\1"), dev("PCI\\B\\2", name="Звук", inf="hdaudio.inf", ver="10.0")
        before_states = {"PCI\\A\\1": DriverState("oem12.inf", "10.68", "2023-08-15", "Realtek"),
                         "PCI\\B\\2": DriverState("hdaudio.inf", "10.0", "2006-06-21", "Microsoft")}
        with mock.patch.object(history, "current_drivers", return_value=before_states), \
                mock.patch.object(history, "export_driver", side_effect=self._export) as exp:
            before = history.before_install([d1, d2])
        exp.assert_called_once()  # стандартный драйвер Windows (hdaudio.inf) не копируем
        self.assertTrue(before["PCI\\A\\1"][1])
        self.assertEqual(before["PCI\\B\\2"][1], "")

        after_states = {"PCI\\A\\1": DriverState("oem44.inf", "10.70", "2024-05-01", "Realtek"),
                        "PCI\\B\\2": DriverState("hdaudio.inf", "10.0", "2006-06-21", "Microsoft")}
        with mock.patch.object(history, "current_drivers", return_value=after_states):
            added = history.after_install([(d1, "catalog"), (d2, "windows_update")], before)
        self.assertEqual(len(added), 1)  # у звука драйвер не сменился — в историю не пишем
        e = history.load()[0]
        self.assertEqual((e.old.version, e.new.version, e.new.inf), ("10.68", "10.70", "oem44.inf"))
        self.assertTrue(history.can_roll_back(e)[0])

    def test_roll_back_order(self):
        backup = Path(self.tmp.name) / "bk"
        backup.mkdir()
        e = history.Entry(id="e1", date="d", instance_id="PCI\\A\\1", device_name="Realtek", source="catalog",
                          old=DriverState("oem12.inf", "10.68"), new=DriverState("oem44.inf", "10.70"),
                          backup_dir=str(backup))
        history.save([e])
        calls = []
        with mock.patch.object(history, "_run", side_effect=lambda args, timeout=600: (calls.append(args) or (0, ""))), \
                mock.patch.object(history, "current_drivers",
                                  return_value={"PCI\\A\\1": DriverState("oem12.inf", "10.68")}):
            ok, msg = history.roll_back("e1", log=lambda m: None)
        self.assertTrue(ok)
        self.assertIn("10.68", msg)
        self.assertEqual([c[1] for c in calls], ["/add-driver", "/delete-driver", "/scan-devices"])
        self.assertEqual(calls[1][2], "oem44.inf")
        self.assertTrue(history.load()[0].rolled_back)
        self.assertFalse(history.can_roll_back(history.load()[0])[0])  # второй раз — нельзя

    def test_cannot_roll_back_inbox_or_missing_backup(self):
        inbox = history.Entry(id="a", date="d", instance_id="x", device_name="n", source="s",
                              old=DriverState("oem1.inf", "1"), new=DriverState("display.inf", "2"))
        self.assertFalse(history.can_roll_back(inbox)[0])
        lost = history.Entry(id="b", date="d", instance_id="x", device_name="n", source="s",
                             old=DriverState("oem1.inf", "1"), new=DriverState("oem2.inf", "2"),
                             backup_dir=str(Path(self.tmp.name) / "нет"))
        self.assertFalse(history.can_roll_back(lost)[0])
        from_inbox = history.Entry(id="c", date="d", instance_id="x", device_name="n", source="s",
                                   old=DriverState("hdaudio.inf", "1"), new=DriverState("oem2.inf", "2"))
        self.assertTrue(history.can_roll_back(from_inbox)[0])  # вернётся стандартный драйвер Windows


if __name__ == "__main__":
    unittest.main()
