import unittest
import xml.etree.ElementTree as ET
from unittest import mock

from driverupdater.models import Device, SystemInfo
from driverupdater.providers import oem

LENOVO_PKG = b"""<?xml version="1.0" encoding="UTF-8"?>
<Package name="N2XAU07W" id="n2xau07w" version="1.0.1" hide="False">
  <Title default="EN"><Desc id="EN">Lenovo Hotkey Features Integration Driver for Windows 11</Desc></Title>
  <Version>10.2311.25.1</Version>
  <ReleaseDate>2024-01-15</ReleaseDate>
  <DetectInstall><_Driver><HardwareID><![CDATA[ACPI\\LEN0268]]></HardwareID><Version>10.2311.25.1^</Version></_Driver></DetectInstall>
  <Dependencies><_PnPID><![CDATA[ACPI\\LEN0268]]></_PnPID></Dependencies>
  <Files><Installer><File><Name>n2xau07w.exe</Name>
    <CRC>4f7e7d6bb7c42d1fcbd5a4d4b4a9b0f2d0c6b8e2e1a9e2f1b0c6d7e8f9a0b1c2</CRC><Size>12345678</Size></File></Installer></Files>
  <Install rc="0,3010" type="cmd"><Cmdline>%PACKAGEPATH%\\n2xau07w.exe /VERYSILENT /NORESTART</Cmdline></Install>
</Package>"""

DELL_INDEX = """<ManifestIndex>
  <GroupManifest><SupportedSystems><Brand><Model systemID="0A1D"><Display>7420</Display></Model></Brand></SupportedSystems>
    <ManifestInformation path="FOLDER123/1/Latitude_0A1D.cab"/></GroupManifest>
  <GroupManifest><SupportedSystems><Brand><Model systemID="0B11"/></Brand></SupportedSystems>
    <ManifestInformation path="FOLDER999/1/Other.cab"/></GroupManifest>
</ManifestIndex>"""

DELL_MODEL = """<Manifest xmlns="openmanage/cm/dm">
  <SoftwareComponent path="FOLDER111/2/Realtek-High-Definition-Audio-Driver_X1.EXE" vendorVersion="6.0.9500.1"
      dellVersion="A12" releaseDate="2024-02-01" hashMD5="abc" size="1000">
    <Name><Display>Realtek High Definition Audio Driver</Display></Name>
    <ComponentType value="DRVR"><Display>Driver</Display></ComponentType>
    <SupportedDevices><Device><PCIInfo deviceID="51C8" vendorID="8086" subDeviceID="0A1D" subVendorID="1028"/></Device></SupportedDevices>
    <SupportedOperatingSystems><OperatingSystem osCode="W11P4"/></SupportedOperatingSystems>
  </SoftwareComponent>
  <SoftwareComponent path="FOLDER222/1/Latitude_7420_BIOS.exe" vendorVersion="1.30.0">
    <ComponentType value="BIOS"/>
  </SoftwareComponent>
</Manifest>"""

HP_REF = """<ImagePal><Solutions>
  <UpdateInfo><Id>sp150000</Id><Name>Realtek Audio Driver</Name><Category>Driver - Audio</Category>
    <Version>6.0.9600.1</Version><Url>ftp.hp.com/pub/softpaq/sp150001-150500/sp150000.exe</Url>
    <ReleaseDate>2024-03-01</ReleaseDate><Devices><Device>HDAUDIO\\FUNC_01&amp;VEN_10EC&amp;DEV_0236</Device></Devices>
  </UpdateInfo>
  <UpdateInfo><Id>sp150099</Id><Name>HP BIOS</Name><Category>BIOS</Category><Url>ftp.hp.com/x.exe</Url></UpdateInfo>
</Solutions></ImagePal>"""


class OemTests(unittest.TestCase):
    def test_lenovo_package(self):
        p = oem.parse_lenovo_package(LENOVO_PKG, "https://download.lenovo.com/pccbbs/mobiles/n2xau07w_2_.xml",
                                     "ThinkPad Hotkey")
        self.assertEqual(p.url, "https://download.lenovo.com/pccbbs/mobiles/n2xau07w.exe")
        self.assertEqual(p.driver_version, "10.2311.25.1")
        self.assertEqual(p.silent, ["/VERYSILENT", "/NORESTART"])
        self.assertEqual(p.hwids, ["ACPI\\LEN0268"])
        self.assertEqual(len(p.sha256), 64)
        self.assertEqual(oem.lenovo_mtm(SystemInfo(model="20XW00HKRT")), "20XW")

    def test_dell_index_and_model(self):
        self.assertEqual(oem.dell_model_catalog(ET.fromstring(DELL_INDEX), "0a1d"), "FOLDER123/1/Latitude_0A1D.cab")
        pkgs = oem.parse_dell_catalog(oem._strip_ns(ET.fromstring(DELL_MODEL)), SystemInfo(os_build=26100))
        self.assertEqual(len(pkgs), 1)  # BIOS не берём
        self.assertEqual(pkgs[0].hwids, ["PCI\\VEN_8086&DEV_51C8"])
        self.assertTrue(pkgs[0].url.startswith("https://downloads.dell.com/FOLDER111/"))
        self.assertEqual(oem.parse_dell_catalog(oem._strip_ns(ET.fromstring(DELL_MODEL)), SystemInfo(os_build=19045)), [])

    def test_hp_reference(self):
        pkgs = oem.parse_hp_reference(ET.fromstring(HP_REF))
        self.assertEqual([p.id for p in pkgs], ["hp:sp150000"])
        self.assertTrue(pkgs[0].url.startswith("https://ftp.hp.com/"))
        self.assertTrue(oem.host_ok(pkgs[0].url, "HP"))
        self.assertFalse(oem.host_ok("https://evil.example.com/sp.exe", "HP"))

    def test_offer_only_when_newer_or_broken(self):
        pkg = oem.parse_lenovo_package(LENOVO_PKG, "https://download.lenovo.com/pccbbs/mobiles/n2xau07w_2_.xml", "x")
        old = Device(instance_id="ACPI\\LEN0268\\1", name="Lenovo Hotkey", hardware_ids=["ACPI\\LEN0268"],
                     driver_version="10.2205.1.0", inf_name="oem3.inf")
        same = Device(instance_id="ACPI\\LEN0268\\2", name="Lenovo Hotkey", hardware_ids=["ACPI\\LEN0268"],
                      driver_version="10.2311.25.1", inf_name="oem3.inf")
        missing = Device(instance_id="ACPI\\LEN0268\\3", name="Неизвестное устройство", problem_code=28,
                         hardware_ids=["ACPI\\LEN0268"])
        sys_ = SystemInfo(manufacturer="LENOVO", model="20XW00HKRT", os_build=26100, arch="x64")
        with mock.patch.object(oem, "packages_for", return_value=[pkg]):
            offers = oem.find_offers(sys_, [old, same, missing])
        self.assertIn(old.instance_id, offers)
        self.assertNotIn(same.instance_id, offers)  # та же версия — не предлагаем
        self.assertIn(missing.instance_id, offers)
        self.assertEqual(offers[old.instance_id].provider, "Lenovo")
        self.assertIs(oem.package(offers[old.instance_id].update_id), pkg)

    def test_not_a_supported_laptop_vendor(self):
        self.assertEqual(oem.find_offers(SystemInfo(manufacturer="Micro-Star International Co., Ltd.", arch="x64"), []), {})


if __name__ == "__main__":
    unittest.main()
