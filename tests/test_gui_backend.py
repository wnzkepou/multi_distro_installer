import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

import multi_distro_installer
import wsl_multi_distro_installer


class GuiBackendTests(unittest.TestCase):
    def test_fresh_installer_config_validation(self):
        config = {
            "device": "/dev/test-disk",
            "targets": ["fedora_kde", "android_aosp"],
            "username": "dev",
            "user_password": "user-secret",
            "root_password": "root-secret",
            "mok_password": "mok-secret",
            "install_ms_fonts": False,
            "rocm_runtime": True,
            "rocm_dev": True,
        }

        with patch.object(Path, "is_block_device", return_value=True):
            device, targets, credentials, font_policy, rocm, rocm_dev = (
                multi_distro_installer.validate_install_config(config)
            )

        self.assertEqual(device, "/dev/test-disk")
        self.assertEqual([target["id"] for target in targets], ["fedora_kde", "android_aosp"])
        self.assertEqual(credentials["root_password"], "root-secret")
        self.assertEqual(credentials["mok_password"], "mok-secret")
        self.assertEqual(font_policy, multi_distro_installer.FONT_POLICY_ALTERNATIVES)
        self.assertTrue(rocm)
        self.assertTrue(rocm_dev)

    def test_installer_config_allows_empty_mok_password_for_enrolled_key(self):
        config = {
            "device": "/dev/test-disk",
            "targets": ["debian_gnome"],
            "install_mode": "add",
            "username": "dev",
            "user_password": "user",
            "root_password": "root",
            "mok_password": "",
        }
        with (
            patch.object(Path, "is_block_device", return_value=True),
            patch.object(
                multi_distro_installer,
                "mok_enrollment_password_required",
                return_value=False,
            ),
        ):
            _, _, credentials, _, _, _ = multi_distro_installer.validate_install_config(config)

        self.assertEqual(credentials["mok_password"], "")

    def test_installer_config_requires_mok_password_for_unenrolled_key(self):
        config = {
            "device": "/dev/test-disk",
            "targets": ["debian_gnome"],
            "install_mode": "add",
            "username": "dev",
            "user_password": "user",
            "root_password": "root",
            "mok_password": "",
        }
        with (
            patch.object(Path, "is_block_device", return_value=True),
            patch.object(
                multi_distro_installer,
                "mok_enrollment_password_required",
                return_value=True,
            ),
            self.assertRaisesRegex(ValueError, "unless its MOK is already enrolled"),
        ):
            multi_distro_installer.validate_install_config(config)

    def test_installer_config_checks_imported_key_enrollment_and_backup_directory(self):
        config = {
            "device": "/dev/test-disk",
            "targets": ["debian_gnome"],
            "install_mode": "add",
            "username": "dev",
            "user_password": "user",
            "root_password": "root",
            "mok_password": "",
            "mok_import_dir": "/keys",
            "mok_backup_dir": "/backups",
        }
        imported_mok = {"key": Path("/keys/MOK.key"), "crt": Path("/keys/MOK.crt"), "der": Path("/keys/MOK.der")}
        with (
            patch.object(Path, "is_block_device", return_value=True),
            patch.object(multi_distro_installer, "load_mok_keyset", return_value=imported_mok),
            patch.object(multi_distro_installer, "mok_certificate_is_enrolled", return_value=True),
            patch.object(multi_distro_installer, "validate_mok_backup_directory", return_value=Path("/backups")),
        ):
            _, _, credentials, _, _, _ = multi_distro_installer.validate_install_config(config)

        self.assertEqual(credentials["mok_import_dir"], "/keys")
        self.assertEqual(credentials["mok_backup_dir"], "/backups")

    def test_installer_config_requires_password_for_unenrolled_imported_key(self):
        config = {
            "device": "/dev/test-disk",
            "targets": ["debian_gnome"],
            "username": "dev",
            "user_password": "user",
            "root_password": "root",
            "mok_password": "",
            "mok_import_dir": "/keys",
        }
        imported_mok = {"key": Path("/keys/MOK.key"), "crt": Path("/keys/MOK.crt"), "der": Path("/keys/MOK.der")}
        with (
            patch.object(Path, "is_block_device", return_value=True),
            patch.object(multi_distro_installer, "load_mok_keyset", return_value=imported_mok),
            patch.object(multi_distro_installer, "mok_certificate_is_enrolled", return_value=False),
            self.assertRaisesRegex(ValueError, "unless its MOK is already enrolled"),
        ):
            multi_distro_installer.validate_install_config(config)

    def test_fresh_installer_config_requires_secure_target(self):
        with self.assertRaisesRegex(ValueError, "valid /dev target"):
            multi_distro_installer.validate_install_config(
                {
                    "device": "disk",
                    "targets": ["fedora_kde"],
                    "username": "dev",
                    "user_password": "user",
                    "root_password": "root",
                    "mok_password": "mok",
                }
            )

    def test_fresh_installer_config_rejects_non_block_device(self):
        config = {
            "device": "/dev/not-a-block-device",
            "targets": ["fedora_kde"],
            "username": "dev",
            "user_password": "user",
            "root_password": "root",
            "mok_password": "mok",
        }

        with (
            patch.object(Path, "is_block_device", return_value=False),
            self.assertRaisesRegex(ValueError, "not a block device"),
        ):
            multi_distro_installer.validate_install_config(config)

    def test_target_block_device_prompt_rejects_blank_and_non_block_input(self):
        with (
            patch.object(multi_distro_installer, "discover_existing_installation_disks", return_value=[]),
            patch.object(
                Path,
                "is_block_device",
                autospec=True,
                side_effect=lambda path: path.as_posix() == "/dev/nvme0n1",
            ),
            patch("builtins.input", side_effect=["", "/dev/not-a-block-device", "/dev/nvme0n1"]) as mock_input,
            patch("builtins.print") as mock_print,
        ):
            device = multi_distro_installer.prompt_target_block_device()

        self.assertEqual(device, "/dev/nvme0n1")
        self.assertEqual(mock_input.call_count, 3)
        printed = "\n".join(str(call.args[0]) for call in mock_print.call_args_list)
        self.assertIn("target block device is required", printed)
        self.assertIn("/dev/not-a-block-device is not a valid block device", printed)

    def test_target_block_device_prompt_defaults_to_unique_existing_installation(self):
        with (
            patch.object(Path, "is_block_device", return_value=True),
            patch("builtins.input", return_value="") as mock_input,
        ):
            device = multi_distro_installer.prompt_target_block_device(["/dev/nvme0n1"])

        self.assertEqual(device, "/dev/nvme0n1")
        self.assertIn("detected existing installation: /dev/nvme0n1", mock_input.call_args.args[0])

    def test_install_mode_defaults_to_add_for_detected_pool_and_allows_wipe(self):
        with patch("builtins.input", return_value="") as mock_input:
            self.assertEqual(
                multi_distro_installer.prompt_install_mode("/dev/nvme0n1", ["/dev/nvme0n1"]),
                "add",
            )
        self.assertIn("default", mock_input.call_args.args[0])

        with patch("builtins.input", return_value="w"):
            self.assertEqual(
                multi_distro_installer.prompt_install_mode("/dev/nvme0n1", ["/dev/nvme0n1"]),
                "wipe",
            )

        with patch("builtins.input", side_effect=AssertionError("unexpected prompt")):
            self.assertEqual(multi_distro_installer.prompt_install_mode("/dev/sda", []), "wipe")

    def test_disk_wipe_confirmation_can_be_preapproved_by_gui(self):
        lsblk = subprocess.CompletedProcess(
            ["lsblk"],
            0,
            stdout='{"blockdevices":[{"path":"/dev/test","mountpoints":[]}]}',
            stderr="",
        )
        with (
            patch.object(Path, "is_block_device", return_value=True),
            patch.object(Path, "read_text", return_value="Filename Type Size Used Priority\n"),
            patch.object(multi_distro_installer.subprocess, "run", return_value=lsblk),
            patch.object(multi_distro_installer, "run"),
            patch("builtins.input", side_effect=AssertionError("interactive confirmation was used")),
        ):
            multi_distro_installer.check_and_wipe_disk("/dev/test", confirmed=True)

    def test_config_file_is_deleted_after_loading(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "spec.json"
            config_path.write_text(json.dumps({"device": "/dev/test"}))
            with (
                patch.object(multi_distro_installer.os, "geteuid", return_value=0, create=True),
                patch.object(multi_distro_installer, "prepare_installer_cache"),
                patch.object(multi_distro_installer, "preflight_check"),
            ):
                with self.assertRaises(ValueError):
                    multi_distro_installer.main(["--config-json", str(config_path)])
            self.assertFalse(config_path.exists())

    def test_gui_launch_installs_missing_dependency_after_confirmation(self):
        gui_app = ModuleType("gui.app")
        gui_main = Mock(return_value=0)
        gui_app.main = gui_main
        with (
            patch.dict("sys.modules", {"PyQt6": None, "gui.app": gui_app}),
            patch("builtins.input", return_value="y"),
            patch.object(multi_distro_installer, "run") as run,
            patch.object(
                multi_distro_installer.shutil,
                "which",
                side_effect=lambda command: "/usr/bin/dnf" if command == "dnf" else None,
            ),
        ):
            run.side_effect = lambda *_args: multi_distro_installer.sys.modules.__setitem__(
                "PyQt6", ModuleType("PyQt6")
            )
            result = multi_distro_installer.launch_gui()

        self.assertEqual(result, 0)
        run.assert_called_once_with(["dnf", "-y", "install", "python3-pyqt6"])
        gui_main.assert_called_once_with()

    def test_gui_dependency_install_uses_debian_package(self):
        with (
            patch.object(
                multi_distro_installer.shutil,
                "which",
                side_effect=lambda command: "/usr/bin/apt-get" if command == "apt-get" else None,
            ),
            patch.object(multi_distro_installer, "run") as run,
        ):
            multi_distro_installer.install_gui_dependencies()

        self.assertEqual(
            [call.args[0] for call in run.call_args_list],
            [["apt-get", "update"], ["apt-get", "install", "-y", "python3-pyqt6"]],
        )

    def test_gui_launch_aborts_when_dependency_install_is_declined(self):
        with (
            patch.dict("sys.modules", {"PyQt6": None}),
            patch("builtins.input", return_value="n"),
            self.assertRaisesRegex(SystemExit, "Aborted due to missing GUI dependencies"),
        ):
            multi_distro_installer.launch_gui()

    def test_gui_argument_runs_installer_preflight_before_launch(self):
        with (
            patch.object(multi_distro_installer.os, "geteuid", return_value=0, create=True),
            patch.object(multi_distro_installer, "prepare_installer_cache") as prepare_installer_cache,
            patch.object(multi_distro_installer, "preflight_check") as preflight_check,
            patch.object(multi_distro_installer, "launch_gui", return_value=0) as launch_gui,
            self.assertRaises(SystemExit) as exit_result,
        ):
            with patch("multiboot_maint.sync_existing_systems_on_gui_startup") as sync_existing:
                multi_distro_installer.main(["--gui"])

        self.assertEqual(exit_result.exception.code, 0)
        prepare_installer_cache.assert_called_once_with()
        preflight_check.assert_called_once_with()
        launch_gui.assert_called_once_with()
        sync_existing.assert_called_once_with()

    def test_wsl_config_loads_non_interactive_values(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "wsl.json"
            config_path.write_text(
                json.dumps(
                    {
                        "root": temp_dir,
                        "distro": ["fedora_kde"],
                        "rootfs": [f"fedora_kde={temp_dir}/fedora.tar"],
                        "username": "dev",
                        "password": "secret",
                    }
                )
            )
            config = wsl_multi_distro_installer.load_wsl_config(config_path)

        self.assertEqual(config["username"], "dev")
        self.assertEqual(config["distro"], ["fedora_kde"])


if __name__ == "__main__":
    unittest.main()
