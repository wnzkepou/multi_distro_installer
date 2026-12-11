import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import multiboot_maint
import win11_vm


class WindowsVmTests(unittest.TestCase):
    def test_windows_10_uses_compatible_virtio_drivers(self):
        xml = win11_vm.build_autounattend_xml("amd64", "amd64", "10")

        self.assertIn(r"D:\vioscsi\w10\amd64", xml)
        self.assertIn(r"E:\NetKVM\w10\amd64", xml)
        self.assertNotIn("BypassTPMCheck", xml)

    def test_windows_11_keeps_compatibility_checks(self):
        xml = win11_vm.build_autounattend_xml("amd64", "amd64", "11")

        self.assertIn(r"D:\vioscsi\w11\amd64", xml)
        self.assertIn("BypassTPMCheck", xml)
        self.assertIn("BypassSecureBootCheck", xml)

    def test_windows_profiles_select_osinfo(self):
        self.assertEqual(win11_vm.WINDOWS_VERSIONS["10"]["osinfo"], "win10")
        self.assertEqual(win11_vm.WINDOWS_VERSIONS["11"]["osinfo"], "win11")

    def test_windows_version_must_be_supported(self):
        with self.assertRaisesRegex(ValueError, "Unsupported Windows version"):
            win11_vm.build_autounattend_xml("amd64", "amd64", "8")

    def test_discovers_windows_10_and_11_guest_definitions(self):
        with TemporaryDirectory() as temp_dir:
            images = Path(temp_dir)
            (images / "win10-amd64.xml").write_text(
                "<domain><name>win10-amd64</name><metadata><title>Windows 10</title></metadata></domain>"
            )
            (images / "custom.xml").write_text(
                '<domain><name>custom-windows</name><disk><source file="/iso/Win11_24H2.iso"/></disk></domain>'
            )
            (images / "ignored.xml").write_text("<domain><name>linux-test</name></domain>")

            with patch.object(win11_vm, "LIBVIRT_IMAGES", images):
                guests = multiboot_maint.discover_windows_kvm_guests()

        self.assertEqual([guest["version"] for guest in guests], ["10", "11"])
        self.assertEqual([guest["name"] for guest in guests], ["win10-amd64", "custom-windows"])

    def test_registers_each_discovered_windows_guest(self):
        guests = [
            {"name": "win10-amd64", "version": "10", "xml": "/tmp/win10.xml"},
            {"name": "win11-amd64", "version": "11", "xml": "/tmp/win11.xml"},
        ]
        with patch.object(multiboot_maint, "register_existing_vm") as register:
            count = multiboot_maint.register_discovered_windows_guests(guests)

        self.assertEqual(count, 2)
        self.assertEqual([call.args[0] for call in register.call_args_list], ["win10-amd64", "win11-amd64"])

    def test_rebuilds_android_refind_entry_from_installed_files(self):
        with TemporaryDirectory() as temp_dir:
            efi_mount = Path(temp_dir)
            android_efi = efi_mount / "EFI" / "android"
            android_efi.mkdir(parents=True)
            (android_efi / "kernel").write_bytes(b"kernel")
            (android_efi / "initrd.img").write_bytes(b"initrd")

            with (
                patch.object(multiboot_maint, "EFI_MNT", efi_mount),
                patch.object(multiboot_maint, "_android_disk_from_pool_partition", return_value=Path("/dev/test")),
                patch.object(multiboot_maint, "_android_partitions_exist", return_value=True),
                patch.object(multiboot_maint.installer, "get_arch_spec", return_value={"family": "amd64"}),
                patch.object(multiboot_maint, "resolve_android_boot_device", return_value="test"),
            ):
                stanza = multiboot_maint.build_existing_android_refind_stanza("/dev/test-btrfs")

        self.assertIn('menuentry "Android (LineageOS / AOSP)"', stanza)
        self.assertIn("loader   /EFI/android/kernel", stanza)
        self.assertIn("androidboot.boot_devices=test", stanza)


if __name__ == "__main__":
    unittest.main()
