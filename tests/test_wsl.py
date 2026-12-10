import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from multiboot_common import DISTROS
from wsl_multi_distro_installer import (
    WslDistroManager,
    WslInstaller,
    WslInstallRequest,
    WslLayout,
    WslStorageManager,
    build_requests,
    parse_rootfs_map,
)


class WslTests(unittest.TestCase):
    def test_rootfs_map_requires_real_archives(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            rootfs = Path(temp_dir) / "fedora.tar"
            rootfs.touch()
            result = parse_rootfs_map([f"fedora_kde={rootfs}"])

        self.assertEqual(result["fedora_kde"], rootfs.resolve())

    def test_build_requests_preserves_selected_distro_order(self):
        rootfs = Path("/tmp/fedora.tar")
        requests = build_requests(
            ["fedora_kde", "debian_gnome"],
            {"fedora_kde": rootfs, "debian_gnome": rootfs},
            "dev",
            "secret",
        )

        self.assertEqual([request.distro["id"] for request in requests], ["fedora_kde", "debian_gnome"])

    def test_distro_import_uses_wsl_v2_and_requested_directory(self):
        runner = Mock()
        runner.wsl.return_value.stdout = ""
        manager = WslDistroManager(runner)
        with tempfile.TemporaryDirectory() as temp_dir:
            rootfs = Path(temp_dir) / "rootfs.tar"
            rootfs.touch()
            manager.import_distro(DISTROS["1"], rootfs, Path(temp_dir) / "fedora")

        command = runner.wsl.call_args.args[0]
        self.assertEqual(command[:3], ["--import", "fedora_kde", command[2]])
        self.assertEqual(command[-2:], ["--version", "2"])

    def test_distro_configuration_passes_password_over_stdin(self):
        runner = Mock()
        manager = WslDistroManager(runner)
        request = WslInstallRequest(DISTROS["1"], Path("/tmp/rootfs.tar"), "dev", "secret")

        manager.configure(request)

        user_call = runner.wsl.call_args_list[0]
        self.assertNotIn("secret", " ".join(user_call.args[0]))
        self.assertEqual(user_call.kwargs["input_text"], "dev:secret\n")

    def test_storage_manager_formats_new_disk_and_always_detaches(self):
        runner = Mock()
        disk_reads = iter(
            [
                Mock(stdout="/dev/sda disk\n"),
                Mock(stdout="/dev/sda disk\n/dev/sdb disk\n"),
            ]
        )

        def wsl_result(arguments, **_kwargs):
            if "lsblk" in arguments[-1]:
                return next(disk_reads)
            return Mock(stdout="")

        runner.wsl.side_effect = wsl_result
        layout = WslLayout.create(Path("/tmp/wsl"))
        manager = WslStorageManager(runner)

        manager.format_vhdx(layout.projects, "Ubuntu")

        commands = [call.args[0] for call in runner.wsl.call_args_list]
        self.assertEqual(["--unmount", str(layout.projects.target)], commands[-1])
        format_command = next(command for command in commands if "mkfs.ext4" in command[-1])
        self.assertIn("mkfs.ext4", format_command[-1])

    def test_storage_manager_falls_back_to_diskpart(self):
        runner = Mock()
        runner.run.side_effect = [subprocess.CalledProcessError(1, "New-VHD"), Mock()]
        with tempfile.TemporaryDirectory() as temp_dir:
            layout = WslLayout.create(Path(temp_dir))
            created = WslStorageManager(runner).create_vhdx(layout.projects)

        self.assertTrue(created)
        fallback_command = runner.run.call_args_list[1].args[0]
        self.assertEqual(fallback_command[0], "diskpart.exe")

    def test_installer_mounts_shared_disks_before_import_and_detaches_after(self):
        layout = WslLayout.create(Path("/tmp/wsl"))
        storage = Mock()
        storage.create_vhdx.side_effect = [True, False, False]
        distros = Mock()
        distros.list_names.return_value = ["Ubuntu"]
        request = WslInstallRequest(DISTROS["1"], Path("/tmp/rootfs.tar"), "dev", "secret")
        installer = WslInstaller(layout, storage, distros)

        with (
            patch.object(distros, "import_distro") as import_distro,
            patch.object(distros, "configure") as configure,
        ):
            installer.install([request])

        self.assertEqual(storage.mount_vhdx.call_count, 3)
        self.assertEqual(storage.unmount_vhdx.call_count, 3)
        import_distro.assert_called_once()
        configure.assert_called_once_with(request)
        storage.configure_startup.assert_called_once_with(layout)

    def test_startup_script_mounts_every_shared_disk_and_registers_task(self):
        runner = Mock()
        manager = WslStorageManager(runner)
        with tempfile.TemporaryDirectory() as temp_dir:
            layout = WslLayout.create(Path(temp_dir))
            manager.configure_startup(layout)
            script = (layout.root / "mount-shared-vhdx.ps1").read_text()

        self.assertIn("--name shared_projects", script)
        self.assertIn("--name shared_containers", script)
        self.assertIn("--name shared_libvirt", script)
        task_command = runner.run.call_args.args[0]
        self.assertIn("Register-ScheduledTask", task_command[-1])


if __name__ == "__main__":
    unittest.main()
