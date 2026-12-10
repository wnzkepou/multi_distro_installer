import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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

        device, targets, credentials, font_policy, rocm, rocm_dev = multi_distro_installer.validate_install_config(
            config
        )

        self.assertEqual(device, "/dev/test-disk")
        self.assertEqual([target["id"] for target in targets], ["fedora_kde", "android_aosp"])
        self.assertEqual(credentials["root_password"], "root-secret")
        self.assertEqual(credentials["mok_password"], "mok-secret")
        self.assertEqual(font_policy, multi_distro_installer.FONT_POLICY_ALTERNATIVES)
        self.assertTrue(rocm)
        self.assertTrue(rocm_dev)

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
