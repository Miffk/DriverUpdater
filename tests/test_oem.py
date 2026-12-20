import unittest
import xml.etree.ElementTree as ET
from unittest import mock

from driverupdater.models import Device, SystemInfo
from driverupdater.providers import oem

# Отрывки настоящих каталогов (сокращены): формат сверен с download.lenovo.com,
# downloads.dell.com и hpia.hpcloud.hp.com.
LENOVO_INDEX = """\ufeff<?xml version="1.0" encoding="utf-8"?><packages count="2">
  <package>
    <location>https://download.lenovo.com/pccbbs/mobiles/n32ww12w_2_.xml</location>
    <category>Bluetooth and Modem</category>
    <checksum type="sha256">f997523cba14978f3a9ec96dfefe89a40596f3401572792a080ac1876af2eb37</checksum>
  </package>
  <package>
    <location>https://download.lenovo.com/pccbbs/mobiles/n32r99w.xml</location>
    <category>BIOS UEFI</category>
  </package>
</packages>""".encode("utf-8")

LENOVO_PKG = b"""<?xml version="1.0" encoding="utf-8"?>
<?pcdDescriptor version="0230"?>
<Package name="BT_N32WW" id="n32ww12w" version="23.40.0.2" hide="False">
  <Title default="EN"><Desc id="EN">Intel AX201 Bluetooth Driver - 10 (1809 or Later)/11 (21H2 or Later)</Desc></Title>
  <DetectVersion type="Inf"><_PnPID><![CDATA[USB\\VID_8087&PID_0026]]></_PnPID></DetectVersion>
  <ReleaseDate>2024-05-09</ReleaseDate>
  <Install rc="0,259,3010" type="cmd" default="EN">
    <Cmdline id="EN">%PACKAGEPATH%\\n32ww12w.exe /verysilent /DIR=%PACKAGEPATH%\\TMP</Cmdline>
  </Install>
  <DetectInstall><_Driver>
    <HardwareID><![CDATA[USB\\VID_8087&PID_0026]]></HardwareID>
    <Date>2024-02-22</Date><Version>23.40.0.2^</Version>
  </_Driver></DetectInstall>
  <Files><Installer><File><Name>n32ww12w.exe</Name>
    <CRC>4FB9389E094A9DBEC3E1E5B9AA974EE4643AD697AB6239A99821DF04F557AD87</CRC><Size>3605576</Size>
  </File></Installer></Files>
</Package>"""

# Пакет, который ставит не скачанный файл, а программу из распакованного архива.
LENOVO_FW = b"""<?xml version="1.0" encoding="utf-8"?>
<Package name="FWU" id="n32pg02w_v2" version="n32pg02w_v2">
  <Title default="EN"><Desc id="EN">PMIC Firmware Update</Desc></Title>
  <Install rc="0" type="cmd"><Cmdline id="EN">%PACKAGEPATH%\\paradeanalogix.exe /silent</Cmdline></Install>
  <Files><Installer><File><Name>n32pg02w_v2.exe</Name><CRC>75</CRC><Size>1</Size></File></Installer></Files>
</Package>"""

DELL_INDEX = """<?xml version="1.0" encoding="utf-16"?>
<ManifestIndex baseLocation="downloads.dell.com" xmlns="openmanage/cm/dm">
  <GroupManifest type="MTPDK">
    <SupportedSystems><Brand key="25" prefix="INS"><Model systemID="0A6E" systemIDType="BIOS">
      <Display lang="en">G15 5515</Display></Model></Brand></SupportedSystems>
    <ManifestInformation path="FOLDER15361626M/1/Inspiron_0A6E.cab" size="175936"/>
  </GroupManifest>
  <GroupManifest type="MTPDK">
    <SupportedSystems><Brand><Model systemID="07E8"/></Brand></SupportedSystems>
    <ManifestInformation path="FOLDER14968537M/1/Inspiron_Desktop_07E8.cab"/>
  </GroupManifest>
</ManifestIndex>""".encode("utf-16")

DELL_MODEL = """<?xml version="1.0" encoding="utf-16"?>
<Manifest xmlns="openmanage/cm/dm">
  <SoftwareComponent releaseDate="May 08, 2026" vendorVersion="3.1121.1159" dellVersion="A00"
      path="FOLDER111/2/Killer-Wi-Fi-Driver_X1_WIN64_3.1121.1159_A00.EXE" size="1000">
    <Name><Display lang="en">Killer 1690/1650/1675 Wi-Fi Controller Driver</Display></Name>
    <ComponentType value="DRVR"><Display lang="en">Driver</Display></ComponentType>
    <Category value="NI"><Display lang="en">Network</Display></Category>
    <SupportedDCHDevices>
      <Device componentID="1" version="22.100.0.3">
        <PCIInfo deviceID="7A70" vendorID="8086" subDeviceID="1691" subVendorID="1A56"/>
      </Device>
      <Device componentID="2" version="3.1121.1109.2">
        <Generic>SWC\\VID_8086&amp;PID_KILLER</Generic>
      </Device>
    </SupportedDCHDevices>
    <SupportedOperatingSystems>
      <OperatingSystem osCode="W21H4" osArch="x64"><Display lang="en">Windows 11</Display></OperatingSystem>
    </SupportedOperatingSystems>
    <Cryptography>
      <Hash algorithm="MD5">5513f26f6d98f4f029ad415a8b984fc2</Hash>
      <Hash algorithm="SHA256">dd3e778838bb21f4260dcc2127c9ad658587d70f54607dfe39462f23b680ff81</Hash>
    </Cryptography>
  </SoftwareComponent>
  <SoftwareComponent path="FOLDER222/1/BIOS.exe" vendorVersion="1.30.0">
    <ComponentType value="BIOS"/>
  </SoftwareComponent>
</Manifest>""".encode("utf-16")

HP_REF = """\ufeff<?xml version="1.0" encoding="utf-8"?>
<ImagePal>
  <Devices>
    <Device><ClassName>System</ClassName><DeviceId>ACPI\\HPIC000C</DeviceId><HardwareId />
      <DriverVersion>1.88.4838.0</DriverVersion><Solutions><UpdateInfo IdRef="sp175010" /></Solutions></Device>
    <Device><DeviceId>ACPI\\INT3400</DeviceId><DriverVersion>8.7.10802.26924</DriverVersion>
      <Solutions><UpdateInfo IdRef="sp153223" /></Solutions></Device>
    <Device><DeviceId>PCI\\VEN_8086&amp;DEV_A0E8</DeviceId><Solutions><UpdateInfo IdRef="sp100001" /></Solutions></Device>
  </Devices>
  <Solutions>
    <UpdateInfo Supersedes="sp161485"><Id>sp175010</Id><Name>HP Application Enabling Software Driver</Name>
      <Category>Driver - Enabling</Category><Version>1.88.4843.0</Version><SilentInstall>HPUP.exe</SilentInstall>
      <Url>ftp.hp.com/pub/softpaq/sp175001-175500/sp175010.exe</Url><MD5>A4F6829B922F2A81A4291802911EAA69</MD5>
      <SHA256>28FA0C0074A9FB047393E56041C71DCC42196BCAB9FD1DB610CA122A08A828C3</SHA256><Size>88682728</Size>
      <DateReleased>2026-10-30</DateReleased></UpdateInfo>
    <UpdateInfo><Id>sp153223</Id><Name>Intel Dynamic Tuning Driver</Name><Category>Driver - Chipset</Category>
      <Version>8.7.10802.26924</Version><Url>ftp.hp.com/pub/softpaq/sp153001-153500/sp153223.exe</Url>
      <DateReleased>2024-03-01</DateReleased></UpdateInfo>
    <UpdateInfo><Id>sp100001</Id><Name>HP BIOS</Name><Category>BIOS - System Firmware</Category>
      <Url>ftp.hp.com/x.exe</Url></UpdateInfo>
  </Solutions>
  <Solutions-Superseded>
    <UpdateInfo><Id>sp161485</Id><Name>Old</Name><Category>Driver - Enabling</Category><Url>ftp.hp.com/old.exe</Url></UpdateInfo>
  </Solutions-Superseded>
</ImagePal>""".encode("utf-8")

# Ответ rog.asus.com/support/webapi/product/GetPDDrivers (сокращён).
ASUS_JSON = {"Result": {"Count": 2, "Obj": [
    {"Name": "Networking", "Files": [
        {"Id": "3@1448@0@8@52@67@WirelessLan_DCH_Realtek_Z_V2024.10.143.0_42585_1.exe",
         "Version": "V2024.10.143.0", "Title": "Realtek WLAN Driver", "ReleaseDate": "2025/03/18", "IsRelease": "1",
         "DownloadUrl": {"Global": "https://dlcdnets.asus.com/pub/ASUS/nb/Image/Driver/Networking/42585/"
                                   "WirelessLan_DCH_Realtek_Z_V2024.10.143.0_42585_1.exe?model=X515EA"},
         "ExeModule": "WirelessLan_DCH_Realtek_Z_V2024.10.143.0_42585_1.exe%%/SUPPRESSMSGBOXES /VERYSILENT /NORESTART",
         "sha256": "24E05413E438ED85B21D7C183B5FE13DD183F4902C1A1D80C7050EF3336F496F",
         "HardwareInfoList": [{"hardwareid": "PCI\\VEN_10EC&DEV_B822&SUBSYS_B82210EC", "version": None}]},
        {"Id": "x", "Version": "latest version at the MS store", "Title": "Realtek Audio Console", "IsRelease": "1",
         "DownloadUrl": {"Global": "https://www.microsoft.com/store/apps/9p2b8mcsvpln"}, "ExeModule": "",
         "HardwareInfoList": []}]},
    {"Name": "Software and Utility", "Files": [
        {"Id": "y", "Version": "V1.0", "Title": "MyASUS", "IsRelease": "1",
         "DownloadUrl": {"Global": "https://dlcdnets.asus.com/pub/a.exe"}, "ExeModule": "a.exe%%/S",
         "HardwareInfoList": [{"hardwareid": "ACPI\\ASUS2018"}]}]},
]}, "Status": "SUCCESS"}


class OemTests(unittest.TestCase):
    def test_lenovo_index_and_package(self):
        idx = oem._xml(LENOVO_INDEX)
        self.assertEqual([oem._child_text(p, "location") for p in idx.iter("package")][0],
                         "https://download.lenovo.com/pccbbs/mobiles/n32ww12w_2_.xml")
        p = oem.parse_lenovo_package(LENOVO_PKG, "https://download.lenovo.com/pccbbs/mobiles/n32ww12w_2_.xml",
                                     "Bluetooth and Modem")
        self.assertEqual(p.url, "https://download.lenovo.com/pccbbs/mobiles/n32ww12w.exe")
        self.assertEqual(p.driver_version, "23.40.0.2")
        self.assertEqual(p.silent, ["/verysilent", "/DIR=%PACKAGEPATH%\\TMP"])
        self.assertEqual(p.hwids, ["USB\\VID_8087&PID_0026"])
        self.assertEqual(p.ok_codes, (0, 259, 3010))
        self.assertEqual(len(p.sha256), 64)
        self.assertEqual(oem.lenovo_mtm(SystemInfo(model="20XW00HKRT")), "20XW")
        # пакет, который запускает программу из распакованного архива, пропускаем
        self.assertIsNone(oem.parse_lenovo_package(LENOVO_FW, "https://download.lenovo.com/pccbbs/mobiles/x.xml", "x"))

    def test_lenovo_packages_reads_location_element(self):
        def fake_get(url):
            return {"https://download.lenovo.com/catalog/20XW_Win11.xml": LENOVO_INDEX,
                    "https://download.lenovo.com/pccbbs/mobiles/n32ww12w_2_.xml": LENOVO_PKG}[url]
        with mock.patch.object(oem, "_get", side_effect=fake_get):
            pkgs = oem.lenovo_packages(SystemInfo(manufacturer="LENOVO", model="20XW00HKRT", os_build=26100))
        self.assertEqual([p.id for p in pkgs], ["lenovo:n32ww12w"])  # BIOS пропущен

    def test_dell_index_and_model(self):
        self.assertEqual(oem.dell_model_catalog(oem._xml(DELL_INDEX), "0a6e"), "FOLDER15361626M/1/Inspiron_0A6E.cab")
        pkgs = oem.parse_dell_catalog(oem._xml(DELL_MODEL), SystemInfo(os_build=26100))
        self.assertEqual(len(pkgs), 1)  # BIOS не берём
        p = pkgs[0]
        self.assertIn("PCI\\VEN_8086&DEV_7A70", p.hwids)
        self.assertEqual(len(p.sha256), 64)
        self.assertTrue(p.url.startswith("https://downloads.dell.com/FOLDER111/"))
        wifi = Device(instance_id="PCI\\X", name="Wi-Fi", hardware_ids=["PCI\\VEN_8086&DEV_7A70&SUBSYS_16911A56&REV_11"])
        self.assertEqual(oem.version_for(wifi, p), "22.100.0.3")  # версия именно для Wi-Fi, а не всего пакета
        self.assertEqual(oem.parse_dell_catalog(oem._xml(DELL_MODEL), SystemInfo(os_build=19045)), [])  # только Windows 11

    def test_hp_reference(self):
        pkgs = oem.parse_hp_reference(oem._xml(HP_REF))
        self.assertEqual(sorted(p.id for p in pkgs), ["hp:sp153223", "hp:sp175010"])  # без BIOS и устаревших
        en = next(p for p in pkgs if p.id == "hp:sp175010")
        self.assertEqual(en.hwids, ["ACPI\\HPIC000C"])
        self.assertEqual(en.driver_version, "1.88.4838.0")
        self.assertEqual(len(en.sha256), 64)
        self.assertTrue(en.url.startswith("https://ftp.hp.com/"))
        self.assertTrue(oem.host_ok(en.url, "HP"))
        self.assertFalse(oem.host_ok("https://evil.example.com/sp.exe", "HP"))

    def test_hp_platform_and_release_fallback(self):
        self.assertEqual(oem.hp_platform(SystemInfo(board_product="880D")), "880d")
        self.assertEqual(oem.hp_releases(SystemInfo(os_build=26100))[:2], ["24h2", "23h2"])
        import urllib.error
        seen = []

        def fake_get(url):
            seen.append(url)
            if "24h2" in url:
                raise urllib.error.HTTPError(url, 404, "nf", None, None)
            return b"cab"
        with mock.patch.object(oem, "_get", side_effect=fake_get), \
                mock.patch.object(oem, "_cab_xml", return_value=oem._xml(HP_REF)):
            pkgs = oem.hp_packages(SystemInfo(board_product="880D", os_build=26100))
        self.assertEqual(seen[-1], "https://hpia.hpcloud.hp.com/ref/880d/880d_64_11.0.23h2.cab")
        self.assertEqual(len(pkgs), 2)

    def test_asus(self):
        self.assertEqual(oem.asus_models(SystemInfo(model="VivoBook_ASUSLaptop X515EA_X515EA", board_product="X515EA")),
                         ["X515EA"])
        self.assertEqual(oem.asus_models(SystemInfo(model="ROG Strix G513QM_G513QM")), ["G513QM"])
        pkgs = oem.parse_asus(ASUS_JSON, "X515EA")
        self.assertEqual(len(pkgs), 1)  # без приложений из Store и без утилит
        p = pkgs[0]
        self.assertEqual(p.driver_version, "2024.10.143.0")
        self.assertEqual(p.silent, ["/SUPPRESSMSGBOXES", "/VERYSILENT", "/NORESTART"])
        self.assertEqual(p.date, "2025-03-18")
        self.assertTrue(oem.host_ok(p.url, "ASUS"))
        self.assertEqual(len(p.sha256), 64)
        self.assertIn("ASUSTeK", oem.signers("ASUS"))
        self.assertEqual(oem.signers("Dell"), ("Dell",))
        wifi = Device(instance_id="PCI\\W", name="Wi-Fi", hardware_ids=["PCI\\VEN_10EC&DEV_B822&SUBSYS_B82210EC&REV_00"],
                      driver_version="2024.10.138.3", inf_name="oem5.inf")
        other_line = Device(instance_id="PCI\\W2", name="Wi-Fi", hardware_ids=["PCI\\VEN_10EC&DEV_B822"],
                            driver_version="1.0.0.1", inf_name="oem5.inf")
        sys_ = SystemInfo(manufacturer="ASUSTeK COMPUTER INC.", model="X515EA", os_build=26100, arch="x64")
        with mock.patch.object(oem, "packages_for", return_value=pkgs):
            offers = oem.find_offers(sys_, [wifi, other_line])
        self.assertIn(wifi.instance_id, offers)
        # другая нумерация версий у пакета и у драйвера — не утверждаем, что пакет новее
        self.assertNotIn(other_line.instance_id, offers)

    def test_offer_only_when_newer_or_broken(self):
        pkg = oem.parse_lenovo_package(LENOVO_PKG, "https://download.lenovo.com/pccbbs/mobiles/n32ww12w_2_.xml", "x")
        hw = ["USB\\VID_8087&PID_0026&REV_0002", "USB\\VID_8087&PID_0026"]
        old = Device(instance_id="USB\\BT\\1", name="Intel Bluetooth", hardware_ids=hw,
                     driver_version="22.10.0.1", inf_name="oem3.inf")
        same = Device(instance_id="USB\\BT\\2", name="Intel Bluetooth", hardware_ids=hw,
                      driver_version="23.40.0.2", inf_name="oem3.inf")
        missing = Device(instance_id="USB\\BT\\3", name="Неизвестное устройство", problem_code=28,
                         hardware_ids=hw)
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
