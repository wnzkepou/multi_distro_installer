import os
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import android_provisioner
from multiboot_common import (
    android_super_partition_mib,
    get_android_arch_config,
    remove_android_refind_stanza,
    upsert_android_refind_stanza,
)


class AndroidProvisionerTests(unittest.TestCase):
    def test_selected_architecture_contract(self):
        arch = os.environ.get("ANDROID_TEST_ARCH", "x86_64")
        config = get_android_arch_config(arch)
        if arch in ("aarch64", "arm64"):
            self.assertEqual(config.arch, "arm64")
            self.assertEqual(config.kernel_name, "Image")
        else:
            self.assertEqual(config.arch, "amd64")
            self.assertEqual(config.kernel_name, "kernel")

    def test_android_architecture_and_super_partition_size(self):
        self.assertEqual(get_android_arch_config("aarch64").arch, "arm64")
        self.assertEqual(get_android_arch_config("amd64").arch, "amd64")
        with self.assertRaises(ValueError):
            get_android_arch_config("x86")

        self.assertEqual(android_super_partition_mib(1), 8192)
        self.assertEqual(android_super_partition_mib(8192 * 1024 * 1024 + 1), 8256)

    def test_sparse_super_image_expanded_size(self):
        header = bytearray(28)
        header[:4] = b"\x3a\xff\x26\xed"
        struct.pack_into("<I", header, 12, 4096)
        struct.pack_into("<I", header, 16, 3)

        with tempfile.TemporaryDirectory() as temp_dir:
            image = Path(temp_dir) / "super.img"
            image.write_bytes(header)
            self.assertEqual(android_provisioner.super_image_expanded_size(image), 12288)

    def test_boot_image_v2_reads_dtb_size_at_v2_offset(self):
        page_size = 4096
        kernel = b"kernel"
        ramdisk = b"ramdisk"
        second = b"second"
        dtbo_offset = 16384
        dtbo_size = 16
        dtb_offset = 20480
        dtb = b"dtb-data"
        image = bytearray(dtb_offset + len(dtb))
        image[:8] = b"ANDROID!"
        struct.pack_into(
            "<IIIIIIII",
            image,
            8,
            len(kernel),
            0,
            len(ramdisk),
            0,
            len(second),
            0,
            0,
            page_size,
        )
        struct.pack_into("<I", image, 40, 2)
        struct.pack_into("<I", image, 1632, dtbo_size)
        struct.pack_into("<Q", image, 1636, dtbo_offset)
        struct.pack_into("<I", image, 1644, 1660)
        struct.pack_into("<I", image, 1648, len(dtb))
        image[page_size : page_size + len(kernel)] = kernel
        ramdisk_offset = page_size * 2
        image[ramdisk_offset : ramdisk_offset + len(ramdisk)] = ramdisk
        image[dtb_offset : dtb_offset + len(dtb)] = dtb

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            boot_img = root / "boot.img"
            boot_img.write_bytes(image)
            kernel_path, initrd_path, dtb_path = android_provisioner.unpack_android_boot_img(boot_img, root / "out")

            self.assertEqual(kernel_path.read_bytes(), kernel)
            self.assertEqual(initrd_path.read_bytes(), ramdisk)
            self.assertIsNotNone(dtb_path)
            self.assertEqual(dtb_path.read_bytes(), dtb)

    def test_secure_boot_kernel_must_be_valid_pe_for_arch(self):
        header = bytearray(128)
        header[:2] = b"MZ"
        struct.pack_into("<I", header, 0x3C, 64)
        header[64:68] = b"PE\0\0"
        struct.pack_into("<H", header, 68, 0x8664)

        with tempfile.TemporaryDirectory() as temp_dir:
            kernel = Path(temp_dir) / "kernel"
            kernel.write_bytes(header)
            android_provisioner.validate_android_efi_kernel(kernel, "x86_64")

            arm64_header = bytearray(128)
            arm64_header[0x38:0x3C] = b"ARM\x64"
            struct.pack_into("<I", arm64_header, 0x3C, 64)
            arm64_header[64:68] = b"PE\0\0"
            struct.pack_into("<H", arm64_header, 68, 0x8664)
            kernel.write_bytes(arm64_header)
            with self.assertRaisesRegex(ValueError, "architecture mismatch"):
                android_provisioner.validate_android_efi_kernel(kernel, "arm64")

            struct.pack_into("<H", arm64_header, 68, 0xAA64)
            kernel.write_bytes(arm64_header)
            android_provisioner.validate_android_efi_kernel(kernel, "arm64")

    def test_partition_table_parser_keeps_full_labels(self):
        output = "  3  2048  2099199  1024.0 MiB  8300  MULTIBOOT_POOL\n"
        self.assertEqual(android_provisioner._parse_partition_table(output), [(3, 2048, 2099199, "MULTIBOOT_POOL")])

    def test_allocator_uses_computed_super_size(self):
        commands: list[list[str]] = []

        def fake_run(cmd: list[str], check: bool = True):
            commands.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with (
            patch.object(android_provisioner, "run_cmd", side_effect=fake_run),
            patch.object(android_provisioner.time, "sleep"),
        ):
            android_provisioner.allocate_android_gpt_partitions(Path("disk"), 16384, 8256)

        self.assertIn("--new=0:0:+8256M", [arg for cmd in commands for arg in cmd])

    def test_f2fs_failure_is_reported_without_ext4_fallback(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            image = root / "super.img"
            image.write_bytes(b"raw!")
            devices = {label: root / label for label in ("misc", "metadata", "super", "userdata")}
            for device in devices.values():
                device.touch()

            commands: list[list[str]] = []

            def fake_run(cmd: list[str], check: bool = True):
                commands.append(cmd)
                if cmd[0] == "blockdev":
                    return subprocess.CompletedProcess(cmd, 0, stdout="1024", stderr="")
                if cmd[0] == "mkfs.f2fs":
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unsupported feature")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with (
                patch.object(
                    android_provisioner, "_partition_device_by_label", side_effect=lambda _disk, label: devices[label]
                ),
                patch.object(android_provisioner, "run_cmd", side_effect=fake_run),
                self.assertRaisesRegex(RuntimeError, "unsupported feature"),
            ):
                android_provisioner.format_and_flash_android_partitions(image, Path("disk"))

            self.assertNotIn(
                ["mkfs.ext4", "-F", "-L", "userdata", str(devices["userdata"])],
                commands,
            )

    def test_android_refind_update_is_idempotent_and_preserves_other_entries(self):
        linux_stanza = 'menuentry "Linux" {\n    loader /vmlinuz\n}\n'
        android_stanza = 'menuentry "Android (LineageOS / AOSP)" {\n    loader /EFI/android/kernel\n}\n'
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / "refind.conf"
            config.write_text(linux_stanza)
            upsert_android_refind_stanza(config, android_stanza)
            upsert_android_refind_stanza(config, android_stanza)
            content = config.read_text()
            self.assertEqual(content.count('menuentry "Android'), 1)
            self.assertIn(linux_stanza.strip(), content)

            remove_android_refind_stanza(config)
            self.assertNotIn("Android", config.read_text())
            self.assertIn(linux_stanza.strip(), config.read_text())


if __name__ == "__main__":
    unittest.main()
