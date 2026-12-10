import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import wsa_host_orchestrator as orchestrator


class WsaHostOrchestratorTests(unittest.TestCase):
    def test_range_server_supports_full_partial_and_invalid_ranges(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            release = Path(temp_dir) / "release"
            release.mkdir()
            (release / "manifest.json").write_text('{"version":"15.0.1"}')
            payload = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
            (release / "system.vhdx.zst").write_bytes(payload)

            with orchestrator.serve_wsa_release(release) as manifest_url:
                base_url = manifest_url.rsplit("/", 1)[0]
                with urllib.request.urlopen(manifest_url) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.read(), b'{"version":"15.0.1"}')

                request = urllib.request.Request(
                    f"{base_url}/system.vhdx.zst",
                    headers={"Range": "bytes=10-19"},
                )
                with urllib.request.urlopen(request) as response:
                    self.assertEqual(response.status, 206)
                    self.assertEqual(response.headers["Content-Range"], f"bytes 10-19/{len(payload)}")
                    self.assertEqual(response.read(), b"ABCDEFGHIJ")

                tail_request = urllib.request.Request(
                    f"{base_url}/system.vhdx.zst",
                    headers={"Range": "bytes=30-"},
                )
                with urllib.request.urlopen(tail_request) as response:
                    self.assertEqual(response.read(), b"UVWXYZ")

                invalid_request = urllib.request.Request(
                    f"{base_url}/system.vhdx.zst",
                    headers={"Range": "bytes=999-1000"},
                )
                with self.assertRaises(urllib.error.HTTPError) as raised:
                    urllib.request.urlopen(invalid_request)
                self.assertEqual(raised.exception.code, 416)
                raised.exception.close()

    def test_install_invokes_wsa_next_cli(self):
        commands: list[list[str]] = []

        def fake_run(command: list[str], **_kwargs):
            commands.append(command)
            return subprocess.CompletedProcess(command, 0)

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            exe = root / "WSA-Next.exe"
            exe.write_bytes(b"MZ")
            release = root / "release"
            release.mkdir()
            (release / "manifest.json").write_text("{}")
            projects = root / "projects"
            projects.mkdir()

            with patch.object(orchestrator.subprocess, "run", side_effect=fake_run):
                orchestrator.install_wsa_from_release(
                    exe,
                    release,
                    root / "install",
                    projects,
                    enable_adb=True,
                )

        install_command = commands[0]
        self.assertEqual(install_command[1], "install")
        self.assertTrue(install_command[install_command.index("--source") + 1].startswith("http://127.0.0.1:"))
        self.assertEqual(commands[1], [str(exe), "windows-folders", "add", str(projects.resolve())])
        self.assertEqual(commands[2], [str(exe), "developer-mode", "on"])

    def test_maintenance_actions_map_to_wsa_next_cli(self):
        commands: list[list[str]] = []

        def fake_run(command: list[str], **_kwargs):
            commands.append(command)
            return subprocess.CompletedProcess(command, 0)

        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.object(orchestrator.subprocess, "run", side_effect=fake_run),
        ):
            exe = Path(temp_dir) / "WSA-Next.exe"
            backup = Path(temp_dir) / "backup"
            orchestrator.run_wsa_maint_action(exe, "status")
            orchestrator.run_wsa_maint_action(exe, "mount")
            orchestrator.run_wsa_maint_action(exe, "unmount")
            orchestrator.run_wsa_maint_action(exe, "export", backup)
            orchestrator.run_wsa_maint_action(exe, "remove")

        self.assertEqual(
            commands,
            [
                [str(exe), "status"],
                [str(exe), "android-drive", "on"],
                [str(exe), "android-drive", "off"],
                [str(exe), "stop"],
                [str(exe), "backup", str(backup)],
                [str(exe), "uninstall", "--all", "--yes"],
            ],
        )


if __name__ == "__main__":
    unittest.main()
