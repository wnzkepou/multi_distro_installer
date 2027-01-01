import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import multiboot_maint as maintenance


class SwapfileMaintenanceTests(unittest.TestCase):
    def _create_installed_distro(self, pool: Path, os_id: str) -> Path:
        root = pool / os_id / "@"
        (root / "etc").mkdir(parents=True)
        distro_type = os_id.split("_", maxsplit=1)[0]
        release_marker = {
            "debian": "debian_version",
            "fedora": "fedora-release",
            "alpine": "alpine-release",
        }[distro_type]
        (root / "etc" / release_marker).touch()
        fstab = root / "etc" / "fstab"
        fstab.write_text(f"UUID=test  /  btrfs  subvol={os_id}/@  0 0\n")
        return fstab

    def _fake_run(self, command: list[str], **_kwargs):
        if command[:3] == ["btrfs", "filesystem", "mkswapfile"]:
            Path(command[-1]).touch()
        return subprocess.CompletedProcess(command, 0)

    def test_resizes_all_installed_linux_swapfiles_to_the_same_size(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            pool = Path(temp_dir)
            swap_root = pool / "shared" / "@swap"
            swap_root.mkdir(parents=True)
            fstab_paths = {
                os_id: self._create_installed_distro(pool, os_id)
                for os_id in ("debian_kde", "fedora_kde", "alpine_xfce")
            }
            proc_swaps = pool / "proc-swaps"
            proc_swaps.write_text("Filename Type Size Used Priority\n")

            with (
                patch.object(maintenance, "POOL_MNT", pool),
                patch.object(maintenance, "PROC_SWAPS", proc_swaps),
                patch.object(maintenance, "run", side_effect=self._fake_run) as run,
            ):
                maintenance.resize_swapfiles(4)

            self.assertEqual(run.call_count, 3)
            for os_id, fstab in fstab_paths.items():
                self.assertTrue((swap_root / f"swapfile_{os_id}").is_file())
                self.assertIn(f"/swap/swapfile_{os_id}  none  swap", fstab.read_text())

    def test_zero_removes_active_swapfile_without_touching_zram(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            pool = Path(temp_dir)
            swap_root = pool / "shared" / "@swap"
            swap_root.mkdir(parents=True)
            os_id = "debian_kde"
            fstab = self._create_installed_distro(pool, os_id)
            fstab.write_text(fstab.read_text() + f"/swap/swapfile_{os_id}  none  swap  defaults  0 0\n")
            swap_file = swap_root / f"swapfile_{os_id}"
            swap_file.write_bytes(b"old swap contents")
            proc_swaps = pool / "proc-swaps"
            proc_swaps.write_text(f"Filename Type Size Used Priority\n{swap_file} file 1 0 -2\n")
            zram_config = pool / os_id / "@" / "etc" / "zram.conf"
            zram_config.write_text("zram settings remain enabled\n")

            with (
                patch.object(maintenance, "POOL_MNT", pool),
                patch.object(maintenance, "PROC_SWAPS", proc_swaps),
                patch.object(maintenance, "run") as run,
            ):
                maintenance.resize_swapfiles(0)

            self.assertEqual(run.call_args.args[0], ["swapoff", str(swap_file)])
            self.assertFalse(swap_file.exists())
            self.assertNotIn(f"/swap/swapfile_{os_id}", fstab.read_text())
            self.assertEqual(zram_config.read_text(), "zram settings remain enabled\n")

    def test_resizes_active_swapfile_and_reenables_it(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            pool = Path(temp_dir)
            swap_root = pool / "shared" / "@swap"
            swap_root.mkdir(parents=True)
            os_id = "debian_kde"
            self._create_installed_distro(pool, os_id)
            swap_file = swap_root / f"swapfile_{os_id}"
            swap_file.write_bytes(b"old swap contents")
            proc_swaps = pool / "proc-swaps"
            proc_swaps.write_text(f"Filename Type Size Used Priority\n{swap_file} file 1 0 -2\n")

            with (
                patch.object(maintenance, "POOL_MNT", pool),
                patch.object(maintenance, "PROC_SWAPS", proc_swaps),
                patch.object(maintenance, "run", side_effect=self._fake_run) as run,
            ):
                maintenance.resize_swapfiles(4)

            self.assertEqual(
                [call.args[0][0] for call in run.call_args_list],
                ["btrfs", "swapoff", "swapon"],
            )
            self.assertTrue(swap_file.is_file())

    def test_failed_activation_restores_previous_file_and_fstab(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            pool = Path(temp_dir)
            swap_root = pool / "shared" / "@swap"
            swap_root.mkdir(parents=True)
            os_id = "debian_kde"
            fstab = self._create_installed_distro(pool, os_id)
            original_fstab = fstab.read_text() + f"/swap/swapfile_{os_id}  none  swap  defaults  0 0\n"
            fstab.write_text(original_fstab)
            swap_file = swap_root / f"swapfile_{os_id}"
            swap_file.write_bytes(b"old swap contents")
            proc_swaps = pool / "proc-swaps"
            proc_swaps.write_text(f"Filename Type Size Used Priority\n{swap_file} file 1 0 -2\n")
            swapon_count = 0

            def run(command: list[str], **_kwargs):
                nonlocal swapon_count
                if command[:3] == ["btrfs", "filesystem", "mkswapfile"]:
                    Path(command[-1]).touch()
                elif command[0] == "swapon":
                    swapon_count += 1
                    if swapon_count == 1:
                        raise subprocess.CalledProcessError(1, command)
                return subprocess.CompletedProcess(command, 0)

            with (
                patch.object(maintenance, "POOL_MNT", pool),
                patch.object(maintenance, "PROC_SWAPS", proc_swaps),
                patch.object(maintenance, "run", side_effect=run),
                self.assertRaisesRegex(RuntimeError, "Swapfile resize failed for: debian_kde"),
            ):
                maintenance.resize_swapfiles(4)

            self.assertEqual(swap_file.read_bytes(), b"old swap contents")
            self.assertEqual(fstab.read_text(), original_fstab)
            self.assertEqual(swapon_count, 2)

    def test_maintenance_action_accepts_shared_size(self):
        with patch.object(maintenance, "resize_swapfiles") as resize:
            self.assertTrue(maintenance.run_maintenance_action("21", "", "", "", 0))

        resize.assert_called_once_with(0)

    def test_maintenance_action_passes_imported_mok_to_system_sync(self):
        mok_directory = Path("/keys")
        with patch.object(maintenance, "discover_and_register_existing_systems") as sync:
            self.assertTrue(
                maintenance.run_maintenance_action(
                    "4",
                    "/dev/efi",
                    "/dev/boot",
                    "/dev/btrfs",
                    mok_import_dir=mok_directory,
                )
            )

        sync.assert_called_once_with("/dev/efi", "/dev/boot", "/dev/btrfs", mok_directory, None)

    def test_maintenance_parser_accepts_mok_import_and_backup_for_reinstall(self):
        with patch.object(
            sys,
            "argv",
            [
                "multiboot_maint.py",
                "--action",
                "5",
                "--mok-import-dir",
                "/keys",
                "--mok-backup-dir",
                "/backups",
            ],
        ):
            args = maintenance.parse_args()

        self.assertEqual(args.mok_import_dir, Path("/keys"))
        self.assertEqual(args.mok_backup_dir, Path("/backups"))

    def test_swap_size_parser_accepts_zero_and_rejects_negative(self):
        self.assertEqual(maintenance.non_negative_int("0"), 0)
        with self.assertRaisesRegex(maintenance.argparse.ArgumentTypeError, "must be 0 or"):
            maintenance.non_negative_int("-1")
        with patch.object(sys, "argv", ["multiboot_maint.py", "--action", "21", "--swap-size-gib", "0"]):
            args = maintenance.parse_args()
        self.assertEqual(args.action, "21")
        self.assertEqual(args.swap_size_gib, 0)


if __name__ == "__main__":
    unittest.main()
