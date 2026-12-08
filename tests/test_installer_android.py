import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import multi_distro_installer
import multiboot_maint


class AndroidDistributionTests(unittest.TestCase):
    def test_android_is_available_in_the_single_target_selector(self):
        arch = {"family": "amd64", "fedora_arch": "x86_64"}
        with (
            patch.object(multi_distro_installer, "get_arch_spec", return_value=arch),
            patch("builtins.input", return_value="7"),
        ):
            selected = multi_distro_installer.select_distros(single_mode=True)

        self.assertEqual([distro["id"] for distro in selected], ["android_aosp"])

    def test_android_target_does_not_create_linux_btrfs_subvolumes(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                patch.object(multi_distro_installer, "MOUNT_ROOT", Path(temp_dir)),
                patch.object(multi_distro_installer, "run") as run,
            ):
                multi_distro_installer.create_btrfs_subvolumes(
                    "/dev/test-btrfs",
                    [multi_distro_installer.DISTROS["7"]],
                )

        commands = [call.args[0] for call in run.call_args_list]
        self.assertFalse(any("android_aosp" in command[-1] for command in commands))

    def test_maintenance_add_or_reinstall_routes_android_to_image_installer(self):
        with (
            patch.object(multiboot_maint.installer, "prepare_installer_cache"),
            patch.object(
                multiboot_maint.installer,
                "select_distros",
                return_value=[multi_distro_installer.DISTROS["7"]],
            ),
            patch.object(multiboot_maint, "install_or_reinstall_android") as install_android,
        ):
            multiboot_maint.add_or_reinstall_single_os("/dev/efi", "/dev/boot", "/dev/btrfs")

        install_android.assert_called_once_with("/dev/efi", "/dev/btrfs")

    def test_generic_wipe_selector_routes_android_partitions(self):
        with (
            patch.object(multiboot_maint, "list_installed_os_folders", return_value=[]),
            patch.object(multiboot_maint, "_android_disk_from_pool_partition", return_value=Path("/dev/disk")),
            patch.object(multiboot_maint, "_android_partitions_exist", return_value=True),
            patch("builtins.input", return_value="1"),
            patch.object(multiboot_maint, "wipe_android") as wipe_android,
        ):
            multiboot_maint.wipe_single_os("/dev/efi", "/dev/btrfs")

        wipe_android.assert_called_once_with("/dev/efi", "/dev/btrfs")


if __name__ == "__main__":
    unittest.main()
