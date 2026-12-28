import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import multiboot_common
import multiboot_maint
import win11_vm


class WindowsVmTests(unittest.TestCase):
    def test_virtio_iso_is_downloaded_only_when_missing(self):
        with TemporaryDirectory() as temp_dir:
            iso = Path(temp_dir) / "virtio-win.iso"
            partial = iso.with_name("virtio-win.iso.part")

            def download(_command):
                partial.write_bytes(b"virtio")

            with patch.object(win11_vm, "VIRTIO_ISO", iso), patch.object(win11_vm, "run", side_effect=download) as run:
                win11_vm.ensure_virtio_win_iso()

                run.assert_called_once()
                win11_vm.ensure_virtio_win_iso()

        self.assertEqual(run.call_count, 1)

    def test_iommu_kernel_options_include_vendor_and_passthrough(self):
        with TemporaryDirectory() as temp_dir:
            cpuinfo = Path(temp_dir) / "cpuinfo"
            cpuinfo.write_text("vendor_id : GenuineIntel\n", encoding="utf-8")
            self.assertEqual(
                multiboot_common.get_iommu_kernel_options(cpuinfo),
                "intel_iommu=on iommu=pt",
            )

    def test_validates_and_normalizes_pci_hostdev_addresses(self):
        addresses = win11_vm.validate_pci_hostdev_addresses(["03:00.0", "0000:03:00.0", "0000:04:00.1"])

        self.assertEqual(addresses, ["0000:03:00.0", "0000:04:00.1"])

    def test_rejects_invalid_pci_hostdev_address(self):
        with self.assertRaisesRegex(ValueError, "Invalid PCI address"):
            win11_vm.validate_pci_hostdev_addresses(["nvme0"])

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

    def test_discovers_windows_block_device_installation(self):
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
            efi_boot = mount_root.with_name(f"{mount_root.name}_efi") / "EFI" / "Microsoft" / "Boot"
            efi_boot.mkdir(parents=True)
            (efi_boot / "bootmgfw.efi").write_bytes(b"boot")

            def mount_device(device, target):
                if device == "/dev/nvme0n1p4":
                    return False
                return False

            with (
                patch.object(multiboot_maint, "_lsblk_windows_partitions", return_value=partitions),
                patch.object(multiboot_maint, "_mount_read_only", side_effect=mount_device),
                patch.object(multiboot_maint, "_windows_version_from_ntoskrnl", return_value="11"),
                patch.object(
                    multiboot_maint,
                    "_disk_for_partition",
                    side_effect=lambda device: (
                        device.rsplit("p", 1)[0] if device.startswith("/dev/nvme") else device[:-1]
                    ),
                ),
                patch.object(multiboot_maint, "WINDOWS_MOUNT", mount_root),
            ):
                systems = multiboot_maint.discover_windows_installations()

        self.assertEqual(systems[0]["device"], "/dev/nvme0n1p4")
        self.assertEqual(systems[0]["efi"], "/dev/nvme0n1p1")
        self.assertEqual(systems[0]["version"], "11")

    def test_discovers_windows_sata_installation(self):
        partitions = [
            {"path": "/dev/sda1", "type": "part", "fstype": "vfat", "mountpoints": []},
            {"path": "/dev/sda4", "type": "part", "fstype": "ntfs", "mountpoints": []},
        ]
        with TemporaryDirectory() as temp_dir:
            mount_root = Path(temp_dir)
            windows_root = mount_root / "Windows" / "System32" / "config"
            windows_root.mkdir(parents=True)
            (windows_root / "SYSTEM").write_bytes(b"system")
            efi_boot = mount_root.with_name(f"{mount_root.name}_efi") / "EFI" / "Microsoft" / "Boot"
            efi_boot.mkdir(parents=True)
            (efi_boot / "bootmgfw.efi").write_bytes(b"boot")

            with (
                patch.object(multiboot_maint, "_lsblk_windows_partitions", return_value=partitions),
                patch.object(multiboot_maint, "_mount_read_only", return_value=False),
                patch.object(multiboot_maint, "_windows_version_from_ntoskrnl", return_value="10"),
                patch.object(multiboot_maint, "_disk_for_partition", side_effect=lambda device: device[:-1]),
                patch.object(multiboot_maint, "WINDOWS_MOUNT", mount_root),
            ):
                systems = multiboot_maint.discover_windows_installations()

        self.assertEqual(systems[0]["device"], "/dev/sda4")
        self.assertEqual(systems[0]["disk"], "/dev/sda")
        self.assertEqual(systems[0]["efi"], "/dev/sda1")

    def test_lsblk_partition_discovery_flattens_children(self):
        lsblk_json = (
            '{"blockdevices":[{"path":"/dev/nvme0n1","type":"disk","children":[{"path":"/dev/nvme0n1p1",'
            '"type":"part","fstype":"vfat"},{"path":"/dev/nvme0n1p4","type":"part","fstype":"ntfs"}]}]}'
        )
        with patch.object(multiboot_maint.subprocess, "check_output", return_value=lsblk_json):
            partitions = multiboot_maint._lsblk_windows_partitions()

        self.assertEqual([partition["path"] for partition in partitions], ["/dev/nvme0n1p1", "/dev/nvme0n1p4"])

    def test_builds_windows_refind_stanza(self):
        windows = [
            {
                "device": "/dev/nvme0n1p4",
                "disk": "/dev/nvme0n1",
                "efi": "/dev/nvme0n1p1",
                "version": "11",
            }
        ]
        with patch.object(multiboot_maint.subprocess, "check_output", return_value="1234-5678\n"):
            stanza = multiboot_maint.build_windows_refind_stanzas(windows)

        self.assertIn('menuentry "Windows 11 (/dev/nvme0n1)"', stanza[0])
        self.assertIn("volume 1234-5678", stanza[1])
        self.assertIn("loader /EFI/Microsoft/Boot/bootmgfw.efi", stanza[2])

    def test_block_device_import_refuses_mounted_disk(self):
        with (
            patch.object(
                win11_vm,
                "resolve_windows_block_device",
                return_value={"device": "/dev/sda4", "disk": "/dev/sda", "efi": "/dev/sda1"},
            ),
            patch.object(win11_vm, "_device_mountpoints", return_value=["/mnt/windows"]),
            self.assertRaisesRegex(RuntimeError, "Refusing to attach mounted block device"),
        ):
            win11_vm.provision_windows_device_vm("win11-sda", Path("/dev/sda"), "11")

    def test_resolves_windows_disk_to_largest_ntfs_partition(self):
        lsblk_json = (
            '{"blockdevices":[{"path":"/dev/sda","type":"disk","pttype":"gpt","children":[{"path":"/dev/sda1",'
            '"type":"part","fstype":"vfat","size":"536870912"},{"path":"/dev/sda4","type":"part",'
            '"fstype":"ntfs","size":"107374182400"},{"path":"/dev/sda5","type":"part","fstype":"ntfs",'
            '"size":"1073741824"}]}]}'
        )
        with patch.object(win11_vm.subprocess, "check_output", return_value=lsblk_json):
            resolved = win11_vm.resolve_windows_block_device("/dev/sda")

        self.assertEqual(resolved["device"], "/dev/sda4")
        self.assertEqual(resolved["disk"], "/dev/sda")
        self.assertEqual(resolved["efi"], "/dev/sda1")

    def test_resolves_windows_disk_from_flat_lsblk_output(self):
        lsblk_json = (
            '{"blockdevices":[{"path":"/dev/nvme0n1","type":"disk","pttype":"gpt"},'
            '{"path":"/dev/nvme0n1p1","type":"part","fstype":"vfat","pkname":"nvme0n1","size":"536870912"},'
            '{"path":"/dev/nvme0n1p3","type":"part","fstype":"ntfs","pkname":"nvme0n1",'
            '"size":"107374182400"}]}'
        )
        with patch.object(win11_vm.subprocess, "check_output", return_value=lsblk_json):
            resolved = win11_vm.resolve_windows_block_device("/dev/nvme0n1")

        self.assertEqual(
            resolved,
            {
                "device": "/dev/nvme0n1p3",
                "disk": "/dev/nvme0n1",
                "efi": "/dev/nvme0n1p1",
            },
        )

    def test_rejects_partition_as_windows_device(self):
        lsblk_json = '{"blockdevices":[{"path":"/dev/sda4","type":"part","fstype":"ntfs","pttype":null}]}'
        with patch.object(win11_vm.subprocess, "check_output", return_value=lsblk_json):
            with self.assertRaisesRegex(RuntimeError, "whole block device"):
                win11_vm.resolve_windows_block_device("/dev/sda4")

    def test_rejects_non_gpt_windows_disk(self):
        lsblk_json = '{"blockdevices":[{"path":"/dev/sda","type":"disk","pttype":"dos","children":[]}]}'
        with patch.object(win11_vm.subprocess, "check_output", return_value=lsblk_json):
            with self.assertRaisesRegex(RuntimeError, "must use GPT"):
                win11_vm.resolve_windows_block_device("/dev/sda")

    def test_external_refind_targets_include_target_and_external_disks(self):
        disks = [
            {
                "path": "/dev/nvme0n1",
                "type": "disk",
                "pttype": "gpt",
                "children": [
                    {
                        "path": "/dev/nvme0n1p1",
                        "type": "part",
                        "fstype": "vfat",
                        "partuuid": "target",
                    }
                ],
            },
            {
                "path": "/dev/sda",
                "type": "disk",
                "pttype": "gpt",
                "children": [
                    {
                        "path": "/dev/sda1",
                        "type": "part",
                        "fstype": "vfat",
                        "partuuid": "external",
                    }
                ],
            },
        ]
        with TemporaryDirectory() as temp_dir:
            mount_root = Path(temp_dir)
            loader = mount_root / "EFI" / "ubuntu" / "shimx64.efi"
            loader.parent.mkdir(parents=True)
            loader.write_bytes(b"efi")

            with (
                patch.object(multiboot_maint, "_lsblk_block_devices", return_value=disks),
                patch.object(multiboot_maint, "_disk_for_partition", return_value="/dev/nvme0n1"),
                patch.object(multiboot_maint, "_mount_read_only", return_value=False),
                patch.object(multiboot_maint, "EXTERNAL_OS_MOUNT", mount_root),
            ):
                targets = multiboot_maint.discover_external_refind_targets("/dev/nvme0n1p3")

        self.assertEqual({target["disk"] for target in targets}, {"/dev/nvme0n1", "/dev/sda"})
        self.assertTrue(all(target["loader"] == "/EFI/ubuntu/shimx64.efi" for target in targets))
        self.assertTrue(all(target["label"] == "Ubuntu" for target in targets))

    def test_prominent_linux_efi_targets_have_specific_labels(self):
        labels = {
            "/EFI/debian/shimx64.efi": "Debian",
            "/EFI/fedora/shimx64.efi": "Fedora",
            "/EFI/arch/grubx64.efi": "Arch Linux",
            "/EFI/manjaro/grubx64.efi": "Manjaro",
            "/EFI/opensuse/grubx64.efi": "openSUSE",
            "/EFI/linuxmint/shimx64.efi": "Linux Mint",
        }
        for loader, expected in labels.items():
            with self.subTest(loader=loader):
                self.assertEqual(multiboot_maint._efi_target_label(loader), expected)

    def test_builds_external_refind_stanza(self):
        targets = [
            {
                "disk": "/dev/sda",
                "efi": "/dev/sda1",
                "loader": "/EFI/ubuntu/shimx64.efi",
                "partuuid": "external",
                "label": "Ubuntu Linux",
            }
        ]
        stanza = multiboot_maint.build_external_refind_stanzas(targets)

        self.assertIn('menuentry "Ubuntu Linux (/dev/sda)"', stanza[0])
        self.assertIn("volume external", stanza[1])
        self.assertIn("loader /EFI/ubuntu/shimx64.efi", stanza[2])

    def test_windows_efi_target_is_registered_as_kvm(self):
        targets = [
            {
                "disk": "/dev/sda",
                "efi": "/dev/sda1",
                "loader": "/EFI/Microsoft/Boot/bootmgfw.efi",
                "partuuid": "windows",
                "label": "Windows",
                "windows": "true",
            }
        ]
        with patch.object(win11_vm, "provision_windows_device_vm") as provision:
            count = multiboot_maint.register_discovered_windows_installations([], targets)

        self.assertEqual(count, 1)
        provision.assert_called_once_with("win11-sda", Path("/dev/sda"), "11")

    def test_windows_efi_target_is_not_duplicated_in_refind(self):
        windows = [{"disk": "/dev/sda", "efi": "/dev/sda1", "version": "11"}]
        external = [
            {
                "disk": "/dev/sda",
                "efi": "/dev/sda1",
                "loader": "/EFI/Microsoft/Boot/bootmgfw.efi",
                "partuuid": "windows",
                "label": "Windows",
                "windows": "true",
            }
        ]

        direct = multiboot_maint.build_windows_refind_stanzas(windows, external)
        external_stanzas = multiboot_maint.build_external_refind_stanzas(external)

        self.assertEqual(direct, [])
        self.assertIn('menuentry "Windows (/dev/sda)"', external_stanzas[0])


if __name__ == "__main__":
    unittest.main()
