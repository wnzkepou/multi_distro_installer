import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import wsa_vhdx_packager as packager


class WsaVhdxPackagerTests(unittest.TestCase):
    def test_sparse_image_magic(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            sparse = root / "sparse.img"
            sparse.write_bytes(b"\x3a\xff\x26\xed" + b"\0" * 24)
            raw = root / "raw.img"
            raw.write_bytes(b"\0" * 28)

            self.assertTrue(packager.is_sparse_image(sparse))
            self.assertFalse(packager.is_sparse_image(raw))

    def test_packages_raw_partitions_and_records_integrity(self):
        commands: list[list[str]] = []

        def fake_run(command: list[str], **_kwargs):
            commands.append(command)
            if command[0] == "qemu-img":
                Path(command[-1]).write_bytes(b"DYNAMIC_VHDX")
            elif command[0] == "zstd":
                Path(command[command.index("-o") + 1]).write_bytes(b"ZSTD_STREAM")
            return subprocess.CompletedProcess(command, 0)

        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.object(packager.shutil, "which", return_value="/usr/bin/tool"),
            patch.object(packager.subprocess, "run", side_effect=fake_run),
        ):
            root = Path(temp_dir)
            source = root / "source"
            source.mkdir()
            for name in packager.REQUIRED_PARTITIONS:
                (source / f"{name}.img").write_bytes(f"EXT4_{name}".encode())
            (source / "vendor.img").write_bytes(b"EXT4_VENDOR")
            (source / "kernel").write_bytes(b"KERNEL")

            manifest_path = packager.package_wsa_release(
                source,
                root / "release",
                root / "cache",
                version="15.0.20261210.01",
            )
            manifest = json.loads(manifest_path.read_text())

        self.assertEqual(manifest["version"], "15.0.20261210.01")
        self.assertEqual(set(manifest["components"]), {"system", "system_ext", "product", "vendor", "kernel"})
        qemu_commands = [command for command in commands if command[0] == "qemu-img"]
        self.assertEqual(len(qemu_commands), 4)
        for command in qemu_commands:
            self.assertEqual(command[command.index("-O") + 1], "vhdx")
            self.assertIn("subformat=dynamic", command)
        debugfs_commands = [command for command in commands if command[0] == "debugfs"]
        self.assertIn("rm init.windows_x86_64.rc.backup", debugfs_commands[0])
        zstd_commands = [command for command in commands if command[0] == "zstd"]
        self.assertEqual(len(zstd_commands), 5)
        self.assertTrue(all("--long=31" in command for command in zstd_commands))

    def test_sparse_super_uses_cache_on_second_run(self):
        commands: list[list[str]] = []

        def fake_run(command: list[str], **_kwargs):
            commands.append(command)
            if command[0] == "simg2img":
                Path(command[-1]).write_bytes(b"RAW_SUPER")
            elif command[0] == "lpunpack":
                output = Path(command[-1])
                output.mkdir(parents=True, exist_ok=True)
                for name in packager.REQUIRED_PARTITIONS:
                    (output / f"{name}_a.img").write_bytes(f"RAW_{name}".encode())
            elif command[0] == "qemu-img":
                Path(command[-1]).write_bytes(b"DYNAMIC_VHDX")
            elif command[0] == "zstd":
                Path(command[command.index("-o") + 1]).write_bytes(b"ZSTD_STREAM")
            return subprocess.CompletedProcess(command, 0)

        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.object(packager.shutil, "which", return_value="/usr/bin/tool"),
            patch.object(packager.subprocess, "run", side_effect=fake_run),
        ):
            root = Path(temp_dir)
            source = root / "source"
            source.mkdir()
            (source / "super.img").write_bytes(b"\x3a\xff\x26\xedSPARSE")
            cache = root / "cache"
            packager.package_wsa_release(source, root / "release-1", cache, version="15.0.1")
            first_qemu_count = sum(command[0] == "qemu-img" for command in commands)
            packager.package_wsa_release(source, root / "release-2", cache, version="15.0.2")
            second_qemu_count = sum(command[0] == "qemu-img" for command in commands)

        self.assertEqual(first_qemu_count, 3)
        self.assertEqual(second_qemu_count, 3)

    def test_missing_tool_has_clear_error(self):
        with patch.object(packager.shutil, "which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "Missing required WSL2 packaging tools"):
                packager.ensure_tools(["qemu-img", "zstd"])

    def test_manifest_records_abi_support(self):
        def fake_run(command: list[str], **_kwargs):
            if command[0] == "qemu-img":
                Path(command[-1]).write_bytes(b"DYNAMIC_VHDX")
            elif command[0] == "zstd":
                Path(command[command.index("-o") + 1]).write_bytes(b"ZSTD_STREAM")
            return subprocess.CompletedProcess(command, 0)

        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.object(packager.shutil, "which", return_value="/usr/bin/tool"),
            patch.object(packager.subprocess, "run", side_effect=fake_run),
        ):
            root = Path(temp_dir)
            source = root / "source"
            source.mkdir()
            for name in packager.REQUIRED_PARTITIONS:
                (source / f"{name}.img").write_bytes(f"EXT4_{name}".encode())
            tree = source / "system"
            tree.mkdir(exist_ok=True)
            (tree / "build.prop").write_text(
                "ro.product.cpu.abilist=x86_64,x86,arm64-v8a\nro.dalvik.vm.native.bridge=libndk_translation.so\n",
                encoding="utf-8",
            )
            (tree / "lib64").mkdir()
            (tree / "lib64" / "libndk_translation.so").write_bytes(b"\x7fELF")

            manifest = json.loads(packager.package_wsa_release(source, root / "release", root / "cache").read_text())

        self.assertTrue(manifest["abi"]["supports_cross_arch"])
        self.assertEqual(manifest["abi"]["abilist"], ["x86_64", "x86", "arm64-v8a"])
        self.assertEqual(manifest["abi"]["native_bridge"], "libndk_translation.so")

    def test_strict_abi_rejects_image_without_cross_arch_support(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source"
            source.mkdir()
            tree = source / "system"
            tree.mkdir()
            (tree / "build.prop").write_text("ro.product.cpu.abilist=x86_64,x86\n", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "Strict ABI check failed"):
                packager.package_wsa_release(source, root / "release", root / "cache", strict_abi=True)

    def test_artifact_builder_deduplicates_manifest_entries(self):
        def fake_run(command: list[str], **_kwargs):
            if command[0] == "qemu-img":
                Path(command[-1]).write_bytes(b"DYNAMIC_VHDX")
            elif command[0] == "zstd":
                Path(command[command.index("-o") + 1]).write_bytes(b"ZSTD_STREAM")
            return subprocess.CompletedProcess(command, 0)

        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.object(packager.shutil, "which", return_value="/usr/bin/tool"),
            patch.object(packager.subprocess, "run", side_effect=fake_run),
        ):
            root = Path(temp_dir)
            raw = root / "system.img"
            raw.write_bytes(b"EXT4")
            (root / "cache").mkdir()
            builder = packager.ArtifactBuilder(output_dir=root / "release", cache_dir=root / "cache")
            first = builder.add_vhdx_component("system", raw)
            second = builder.add_vhdx_component("system", raw)
            manifest = builder.components_manifest()

        self.assertEqual(first.packed_filename, second.packed_filename)
        self.assertEqual(set(manifest), {"system"})


if __name__ == "__main__":
    unittest.main()
