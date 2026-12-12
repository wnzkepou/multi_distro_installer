import argparse
import contextlib
import io
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import apk_abi_helper


class ApkAbiHelperTests(unittest.TestCase):
    def test_inspect_detects_x86_only_apk_with_dex(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            apk = Path(temp_dir) / "legacy.apk"
            with zipfile.ZipFile(apk, "w") as archive:
                archive.writestr("classes.dex", b"dex\n035\x00")
                archive.writestr("lib/x86/libstub.so", b"\x7fELF")

            report = apk_abi_helper.inspect_apk_abis(apk)

        self.assertTrue(report.is_x86_only)
        self.assertTrue(report.can_strip_to_universal)
        self.assertEqual(report.declared_abis, ("x86",))

    def test_inspect_treats_fat_apk_as_universal(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            apk = Path(temp_dir) / "universal.apk"
            with zipfile.ZipFile(apk, "w") as archive:
                archive.writestr("classes.dex", b"dex\n035\x00")
                archive.writestr("lib/x86_64/libcore.so", b"\x7fELF")
                archive.writestr("lib/arm64-v8a/libcore.so", b"\x7fELF")

            report = apk_abi_helper.inspect_apk_abis(apk)

        self.assertFalse(report.is_x86_only)
        self.assertFalse(report.can_strip_to_universal)
        self.assertEqual(report.declared_abis, ("arm64-v8a", "x86_64"))

    def test_inspect_rejects_missing_apk(self):
        with self.assertRaisesRegex(FileNotFoundError, "APK not found"):
            apk_abi_helper.inspect_apk_abis(Path("/nonexistent/app.apk"))

    def test_ensure_debug_keystore_reuses_existing_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            keystore = Path(temp_dir) / "debug.keystore"
            keystore.write_bytes(b"EXISTING")

            with patch.object(apk_abi_helper.shutil, "which", side_effect=AssertionError("keytool invoked")):
                resolved = apk_abi_helper.ensure_debug_keystore(keystore)

        self.assertEqual(resolved, keystore)

    def test_ensure_debug_keystore_requires_keytool(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.object(apk_abi_helper.shutil, "which", return_value=None):
                with self.assertRaisesRegex(FileNotFoundError, "keytool"):
                    apk_abi_helper.ensure_debug_keystore(Path(temp_dir) / "debug.keystore")

    def test_strip_removes_x86_entries_and_preserves_resources(self):
        captured: dict[str, object] = {}

        def fake_run(command, **_kwargs):
            if command[0] == "keytool":
                Path(command[command.index("-keystore") + 1]).write_bytes(b"KEYSTORE")
            elif command[0] == "zipalign":
                aligned = Path(command[-1])
                aligned.write_bytes(Path(command[-2]).read_bytes())
                with zipfile.ZipFile(Path(command[-2])) as archive:
                    captured["names"] = {info.filename for info in archive.infolist()}
                    resources = archive.getinfo("resources.arsc")
                    captured["resources_compress"] = resources.compress_type
            elif command[0] == "apksigner":
                Path(command[command.index("--out") + 1]).write_bytes(b"SIGNED")
            return subprocess.CompletedProcess(command, 0)

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            apk = root / "input.apk"
            with zipfile.ZipFile(apk, "w") as archive:
                archive.writestr("classes.dex", b"dex\n035\x00")
                archive.writestr("lib/x86/libjunk.so", b"\x7fELF")
                archive.writestr("lib/x86_64/libjunk.so", b"\x7fELF")
                archive.writestr("lib/arm64-v8a/libkeep.so", b"\x7fELF")
                archive.writestr("META-INF/CERT.SF", b"sig")
                archive.writestr("resources.arsc", b"RES", compress_type=zipfile.ZIP_DEFLATED)

            with (
                patch.object(apk_abi_helper.shutil, "which", return_value="/usr/bin/tool"),
                patch.object(apk_abi_helper.subprocess, "run", side_effect=fake_run),
            ):
                signed = apk_abi_helper.strip_x86_libs_and_resign(
                    apk,
                    root / "out" / "signed.apk",
                    keystore_path=root / "debug.keystore",
                )

            self.assertTrue(signed.is_file())

        names = captured["names"]
        self.assertIn("lib/arm64-v8a/libkeep.so", names)
        self.assertNotIn("lib/x86/libjunk.so", names)
        self.assertNotIn("lib/x86_64/libjunk.so", names)
        self.assertNotIn("META-INF/CERT.SF", names)
        self.assertEqual(captured["resources_compress"], zipfile.ZIP_STORED)

    def test_install_apk_via_adb_builds_command(self):
        commands: list[list[str]] = []

        def fake_run(command, **_kwargs):
            commands.append(list(command))
            return subprocess.CompletedProcess(command, 0)

        with tempfile.TemporaryDirectory() as temp_dir:
            apk = Path(temp_dir) / "app.apk"
            apk.write_bytes(b"APK")
            with (
                patch.object(apk_abi_helper.shutil, "which", return_value="/usr/bin/adb"),
                patch.object(apk_abi_helper.subprocess, "run", side_effect=fake_run),
            ):
                apk_abi_helper.install_apk_via_adb(apk, serial="127.0.0.1:58526")

        self.assertEqual(commands[0], ["adb", "-s", "127.0.0.1:58526", "install", "-r", str(apk)])

    def test_cli_inspects_and_rejects_dexless_strip(self):
        parser = argparse.ArgumentParser()
        subparsers = parser.add_subparsers(dest="action", required=True)
        apk_abi_helper.register_apk_subcommand(subparsers)

        with tempfile.TemporaryDirectory() as temp_dir:
            apk = Path(temp_dir) / "native_only.apk"
            with zipfile.ZipFile(apk, "w") as archive:
                archive.writestr("lib/x86/libnative.so", b"\x7fELF")

            inspect_args = parser.parse_args(["apk-sanitize", str(apk)])
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                result = inspect_args.func(inspect_args)

            self.assertEqual(result, 0)
            self.assertIn("x86-only:      True", output.getvalue())

            strip_args = parser.parse_args(["apk-sanitize", str(apk), "--strip-x86"])
            with self.assertRaisesRegex(ValueError, "no classes.dex"):
                strip_args.func(strip_args)


if __name__ == "__main__":
    unittest.main()
