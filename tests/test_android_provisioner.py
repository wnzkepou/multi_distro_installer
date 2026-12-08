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
