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

    def test_discovers_windows_nvme_installation(self):
        partitions = [
            {
                "path": "/dev/nvme0n1p1",
                "type": "part",
                "fstype": "vfat",
                "mountpoints": [],
            },
            {
                "path": "/dev/nvme0n1p4",
                "type": "part",
                "fstype": "ntfs",
                "mountpoints": [],
            },
        ]
        with TemporaryDirectory() as temp_dir:
            mount_root = Path(temp_dir)
            windows_root = mount_root / "Windows" / "System32" / "config"
            windows_root.mkdir(parents=True)
            (windows_root / "SYSTEM").write_bytes(b"system")
            efi_boot = mount_root / "efi" / "EFI" / "Microsoft" / "Boot"
            efi_boot.mkdir(parents=True)
            (efi_boot / "bootmgfw.efi").write_bytes(b"boot")

            def mount_device(device, target):
                if device == "/dev/nvme0n1p4":
                    return False
                return False

            with (
                patch.object(multiboot_maint, "_lsblk_nvme_partitions", return_value=partitions),
                patch.object(multiboot_maint, "_mount_read_only", side_effect=mount_device),
                patch.object(multiboot_maint, "_windows_version_from_ntoskrnl", return_value="11"),
                patch.object(multiboot_maint, "WINDOWS_NVME_MOUNT", mount_root),
            ):
                systems = multiboot_maint.discover_windows_nvme_installations()

        self.assertEqual(systems[0]["device"], "/dev/nvme0n1p4")
        self.assertEqual(systems[0]["efi"], "/dev/nvme0n1p1")
        self.assertEqual(systems[0]["version"], "11")

    def test_lsblk_nvme_partition_discovery_flattens_children(self):
        lsblk_json = (
            '{"blockdevices":[{"path":"/dev/nvme0n1","type":"disk","children":[{"path":"/dev/nvme0n1p1",'
            '"type":"part","fstype":"vfat"},{"path":"/dev/nvme0n1p4","type":"part","fstype":"ntfs"}]}]}'
        )
        with patch.object(multiboot_maint.subprocess, "check_output", return_value=lsblk_json):
            partitions = multiboot_maint._lsblk_nvme_partitions()

        self.assertEqual([partition["path"] for partition in partitions], ["/dev/nvme0n1p1", "/dev/nvme0n1p4"])

    def test_builds_windows_nvme_refind_stanza(self):
        windows = [
            {
                "device": "/dev/nvme0n1p4",
                "disk": "/dev/nvme0n1",
                "efi": "/dev/nvme0n1p1",
                "version": "11",
            }
        ]
        with patch.object(multiboot_maint.subprocess, "check_output", return_value="1234-5678\n"):
            stanza = multiboot_maint.build_windows_nvme_refind_stanzas(windows)

        self.assertIn('menuentry "Windows 11 (/dev/nvme0n1)"', stanza[0])
        self.assertIn("volume 1234-5678", stanza[1])
        self.assertIn("loader /EFI/Microsoft/Boot/bootmgfw.efi", stanza[2])

    def test_nvme_import_refuses_mounted_disk(self):
        with (
            patch.object(win11_vm, "_nvme_disk_for_partition", return_value="/dev/nvme0n1"),
            patch.object(win11_vm, "_device_mountpoints", return_value=["/mnt/windows"]),
            self.assertRaisesRegex(RuntimeError, "Refusing to attach mounted NVMe disk"),
        ):
            win11_vm.provision_windows_nvme_vm("win11-nvme0n1", Path("/dev/nvme0n1p4"), "11")


if __name__ == "__main__":
    unittest.main()
