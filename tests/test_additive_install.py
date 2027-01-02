import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from contextlib import ExitStack, nullcontext, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch

import multi_distro_installer as installer
import multiboot_maint


class AdditiveInstallTests(unittest.TestCase):
    def test_etckeeper_excludes_private_signing_keys_without_deleting_them(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            etc_dir = Path(temp_dir) / "etc"
            key_dir = etc_dir / "secureboot-mok"
            etc_dir.mkdir(parents=True)
            key_dir.mkdir()
            key_path = key_dir / "MOK.key"
            key_path.write_text("private key")
            subprocess.run(["git", "-C", str(etc_dir), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(etc_dir), "add", "-f", "secureboot-mok/MOK.key"], check=True)

            installer.configure_etckeeper_secret_excludes(Path(temp_dir))

            self.assertTrue(key_path.is_file())
            self.assertIn("/secureboot-mok/MOK.key", (etc_dir / ".gitignore").read_text())
            self.assertIn("/pki/akmods/private/private_key.priv", (etc_dir / ".gitignore").read_text())
            tracked = subprocess.run(
                ["git", "-C", str(etc_dir), "ls-files", "--", "secureboot-mok/MOK.key"],
                check=True,
                capture_output=True,
                text=True,
            )
            ignored = subprocess.run(
                ["git", "-C", str(etc_dir), "check-ignore", "--quiet", "--", "secureboot-mok/MOK.key"],
                check=False,
            )

        self.assertEqual(tracked.stdout, "")
        self.assertEqual(ignored.returncode, 0)

    def test_default_locale_is_c_utf8_for_each_supported_distro(self):
        cases = (
            ("fedora", "etc/locale.conf", "LANG=C.UTF-8"),
            ("debian", "etc/default/locale", "LANG=C.UTF-8"),
            ("alpine", "etc/profile.d/locale.sh", "export LANG=C.UTF-8"),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            for distro_type, relative_path, expected in cases:
                with self.subTest(distro_type=distro_type):
                    target = Path(temp_dir) / distro_type
                    installer.configure_default_locale(target, distro_type)
                    self.assertEqual((target / relative_path).read_text(), f"{expected}\n")

    def test_debian_grub_config_is_regenerated_and_syntax_checked(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)

            def chroot_side_effect(_target, command, **_kwargs):
                if command[0] == "grub-mkconfig":
                    grub_config = target / "boot" / "grub" / "grub.cfg"
                    grub_config.parent.mkdir(parents=True, exist_ok=True)
                    grub_config.write_text("set timeout=5\n")
                return subprocess.CompletedProcess(command, 0)

            with patch.object(installer, "chroot_run", side_effect=chroot_side_effect) as chroot_run:
                self.assertTrue(installer.ensure_debian_grub_config(target))

        self.assertEqual(
            [call.args[1] for call in chroot_run.call_args_list],
            [
                ["grub-mkconfig", "-o", "/boot/grub/grub.cfg"],
                ["grub-script-check", "/boot/grub/grub.cfg"],
            ],
        )

    def test_debian_grub_config_failure_is_reported_without_blocking_refind(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                patch.object(
                    installer,
                    "chroot_run",
                    return_value=subprocess.CompletedProcess([], 1),
                ),
                redirect_stdout(io.StringIO()) as output,
            ):
                self.assertFalse(installer.ensure_debian_grub_config(Path(temp_dir)))

        self.assertIn("separate rEFInd boot entries", output.getvalue())

    def test_fedora_gpu_support_filters_packages_by_architecture(self):
        for fedora_arch, unavailable in (
            ("aarch64", ("xorg-x11-drv-fbdev", "rocm", "rocm-devel")),
            ("x86_64", ()),
        ):
            with self.subTest(fedora_arch=fedora_arch), patch.object(installer, "run") as run:
                installer.install_fedora_amd_gpu_support(
                    Path("/target"),
                    {"fedora_arch": fedora_arch},
                    [],
                    install_rocm=True,
                    install_rocm_dev=True,
                )
                packages = run.call_args.args[0]

            for package in unavailable:
                self.assertNotIn(package, packages)
            if fedora_arch == "x86_64":
                self.assertIn("xorg-x11-drv-fbdev", packages)
                self.assertIn("rocm", packages)
                self.assertIn("rocm-devel", packages)

    def test_refind_efi_entry_matching_requires_same_partition_and_loader(self):
        output = (
            "Boot0005* rEFInd Secure Boot HD(1,GPT,other-guid,0x800,0x200000)/"
            "File(\\EFI\\refind\\shimaa64.efi)\n"
            "Boot0006* Old label HD(1,GPT,target-guid,0x800,0x200000)/"
            "File(\\EFI\\refind\\shimaa64.efi)\n"
            "Boot0007* rEFInd Secure Boot HD(1,GPT,target-guid,0x800,0x200000)/"
            "File(\\EFI\\refind\\other.efi)\n"
        )

        self.assertEqual(
            installer.find_matching_efi_boot_entry(
                output,
                "TARGET-GUID",
                "/EFI/refind/shimaa64.efi",
            ),
            "0006",
        )

    def test_existing_refind_efi_entry_is_reused_without_creating_another(self):
        efi_partuuid = "target-guid"
        existing_entries = subprocess.CompletedProcess(
            ["efibootmgr", "-v"],
            0,
            stdout=(
                "Boot0006* Old label HD(1,GPT,target-guid,0x800,0x200000)/"
                "File(\\EFI\\refind\\shimaa64.efi)\n"
            ),
            stderr="",
        )
        with (
            patch.object(installer.subprocess, "check_output", return_value=efi_partuuid),
            patch.object(installer.subprocess, "run", return_value=existing_entries),
            patch.object(installer, "run") as create,
        ):
            installer.ensure_refind_efi_boot_entry(
                "/dev/nvme0n1",
                "/dev/nvme0n1p1",
                "shimaa64.efi",
                "rEFInd Secure Boot (arm64)",
            )

        create.assert_not_called()

    def test_configure_snapd_creates_classic_mount_target_and_link(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)

            with (
                patch.object(installer, "chroot_env", return_value=nullcontext()),
                patch.object(installer, "chroot_run") as chroot_run,
            ):
                installer.configure_snapd(target)

            snap_mount = target / "var" / "lib" / "snapd" / "snap"
            snap_link = target / "snap"
            self.assertTrue(snap_mount.is_dir())
            self.assertTrue(snap_link.is_symlink())
            self.assertEqual(os.readlink(snap_link), installer.SNAP_CLASSIC_PATH)
            chroot_run.assert_called_once_with(target, ["systemctl", "enable", installer.SNAPD_SOCKET])

    def test_configured_hostname_is_resolvable_from_target_hosts_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            etc_dir = target / "etc"
            etc_dir.mkdir()
            hosts_file = etc_dir / "hosts"
            hosts_file.write_text(
                "127.0.0.1 localhost\n"
                "127.0.1.1 old-host # preserve comment\n"
                "::1 localhost ip6-localhost\n"
            )

            installer.configure_target_hostname(target, "dev-debian-kde")
            first_result = hosts_file.read_text()
            installer.configure_target_hostname(target, "dev-debian-kde")

            self.assertEqual((etc_dir / "hostname").read_text(), "dev-debian-kde\n")
            self.assertEqual(hosts_file.read_text(), first_result)
            self.assertIn("127.0.1.1 old-host dev-debian-kde # preserve comment\n", first_result)
            self.assertEqual(first_result.count("dev-debian-kde"), 1)

    def test_swapfile_is_skipped_when_storage_needs_installation_reserve(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            (target / "swap").mkdir()
            filesystem = SimpleNamespace(f_blocks=100, f_bavail=8, f_frsize=1024**3)
            with (
                patch.object(installer.os, "statvfs", return_value=filesystem),
                patch.object(installer, "run") as run,
                redirect_stdout(io.StringIO()) as output,
            ):
                installer.create_distro_swapfile(
                    target,
                    "debian_kde",
                    8,
                    swap_budget=installer.SwapBudget(8 * 1024**3, 8 * 1024**3),
                )

        run.assert_not_called()
        self.assertIn("continuing without a swapfile", output.getvalue())

    def test_swapfile_is_created_when_requested_size_and_reserve_fit(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            (target / "swap").mkdir()
            filesystem = SimpleNamespace(f_blocks=100, f_bavail=9, f_frsize=1024**3)
            with (
                patch.object(installer.os, "statvfs", return_value=filesystem),
                patch.object(installer, "run") as run,
            ):
                installer.create_distro_swapfile(
                    target,
                    "debian_kde",
                    8,
                    swap_budget=installer.SwapBudget(8 * 1024**3, 8 * 1024**3),
                )

        run.assert_called_once_with(
            ["btrfs", "filesystem", "mkswapfile", "--size", "8g", str(target / "swap" / "swapfile_debian_kde")]
        )

    def test_swapfile_is_skipped_when_remaining_shared_budget_is_below_minimum(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            swap_dir = target / "swap"
            swap_dir.mkdir()
            existing_swap = swap_dir / "swapfile_fedora_kde"
            existing_swap.touch()
            with existing_swap.open("r+b") as swap_handle:
                swap_handle.truncate(2 * 1024**3)
            filesystem = SimpleNamespace(f_blocks=20, f_bavail=20, f_frsize=1024**3)

            with (
                patch.object(installer.os, "statvfs", return_value=filesystem),
                patch.object(installer, "run") as run,
                redirect_stdout(io.StringIO()) as output,
            ):
                installer.create_distro_swapfile(
                    target,
                    "debian_kde",
                    2,
                    swap_budget=installer.SwapBudget(3 * 1024**3, 3 * 1024**3),
                )

        run.assert_not_called()
        self.assertIn("below the 2G minimum", output.getvalue())

    def test_precomputed_fresh_install_budget_is_used_for_each_distro(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            swap_dir = target / "swap"
            swap_dir.mkdir()
            existing_swap = swap_dir / "swapfile_fedora_kde"
            existing_swap.touch()
            with existing_swap.open("r+b") as swap_handle:
                swap_handle.truncate(2 * 1024**3)

            with (
                patch.object(
                    installer.os,
                    "statvfs",
                    return_value=SimpleNamespace(f_blocks=100, f_bavail=100, f_frsize=1024**3),
                ),
                patch.object(installer, "run") as run,
                redirect_stdout(io.StringIO()) as output,
            ):
                installer.create_distro_swapfile(
                    target,
                    "debian_kde",
                    2,
                    swap_budget=installer.SwapBudget(3 * 1024**3, 3 * 1024**3),
                )

        run.assert_not_called()
        self.assertIn("below the 2G minimum", output.getvalue())

    def test_swap_budget_divides_btrfs_cap_by_distros_but_not_ram_cap(self):
        filesystem = SimpleNamespace(f_blocks=400, f_frsize=1024**3)
        with patch.object(installer, "host_ram_size_bytes", return_value=12 * 1024**3):
            budget = installer.calculate_swap_budget(filesystem, linux_distro_count=4)

        self.assertEqual(budget.total_limit_bytes, 72 * 1024**3)
        self.assertEqual(budget.per_distro_limit_bytes, 12 * 1024**3)

    def test_swapfile_uses_per_distro_upper_limit_when_it_exceeds_minimum(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            (target / "swap").mkdir()
            filesystem = SimpleNamespace(f_blocks=100, f_bavail=20, f_frsize=1024**3)
            with (
                patch.object(installer.os, "statvfs", return_value=filesystem),
                patch.object(installer, "run") as run,
            ):
                installer.create_distro_swapfile(
                    target,
                    "debian_kde",
                    2,
                    swap_budget=installer.SwapBudget(24 * 1024**3, 12 * 1024**3),
                )

        run.assert_called_once_with(
            [
                "btrfs",
                "filesystem",
                "mkswapfile",
                "--size",
                "12g",
                str(target / "swap" / "swapfile_debian_kde"),
            ]
        )

    def test_all_linux_distros_use_two_gib_fresh_install_swapfiles(self):
        self.assertEqual(
            {distro["swap_gb"] for distro in installer.DISTROS.values() if distro["type"] != "android"},
            {2},
        )

    def test_fresh_btrfs_swap_limit_is_captured_before_subvolumes_are_created(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            mount_root = Path(temp_dir)
            run_calls = []
            statvfs_result = SimpleNamespace(f_blocks=100, f_frsize=1024**3)

            def read_empty_filesystem(path):
                self.assertEqual(path, mount_root / "btrfs_top")
                self.assertFalse(any(args[:3] == ["btrfs", "subvolume", "create"] for args in run_calls))
                return statvfs_result

            with (
                patch.object(installer, "MOUNT_ROOT", mount_root),
                patch.object(installer, "run", side_effect=lambda args, **_kwargs: run_calls.append(args)),
                patch.object(installer.os, "statvfs", side_effect=read_empty_filesystem) as statvfs,
                patch.object(installer, "host_ram_size_bytes", return_value=32 * 1024**3),
                patch.object(installer.os.path, "ismount", return_value=True),
            ):
                swap_limit = installer.create_btrfs_subvolumes(
                    "/dev/btrfs",
                    [installer.DISTROS["1"], installer.DISTROS["2"]],
                )

        self.assertEqual(swap_limit, installer.SwapBudget(18 * 1024**3, 9 * 1024**3))
        statvfs.assert_called_once_with(mount_root / "btrfs_top")

    def test_additive_swap_budget_counts_installed_and_selected_linux_distros(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            mount_root = Path(temp_dir)
            filesystem = SimpleNamespace(f_blocks=100, f_frsize=1024**3)
            with (
                patch.object(installer, "MOUNT_ROOT", mount_root),
                patch.object(installer, "verify_existing_installation_pool"),
                patch.object(installer, "validate_resumable_install_targets"),
                patch.object(
                    installer,
                    "installed_distro_ids",
                    return_value={"fedora_kde", "debian_gnome"},
                ),
                patch.object(installer, "ensure_shared_subvolumes"),
                patch.object(installer, "create_single_os_subvolumes"),
                patch.object(installer.os, "statvfs", return_value=filesystem),
                patch.object(installer, "host_ram_size_bytes", return_value=64 * 1024**3),
                patch.object(installer, "run"),
                patch.object(installer.os.path, "ismount", return_value=True),
            ):
                swap_budget = installer.create_btrfs_subvolumes(
                    "/dev/btrfs",
                    [installer.DISTROS["4"]],
                    additive=True,
                )

        self.assertEqual(
            swap_budget,
            installer.SwapBudget(18 * 1024**3, 6 * 1024**3),
        )

    def test_fstab_only_enables_a_swapfile_that_was_created(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            swap_dir = target / "swap"
            swap_dir.mkdir()
            distro = installer.DISTROS["4"]
            with patch.object(installer.subprocess, "check_output", return_value="test-uuid"):
                installer.generate_fstab(target, "/dev/efi", "/dev/boot", "/dev/btrfs", distro)
                fstab = (target / "etc" / "fstab").read_text()
                self.assertNotIn("/swap/swapfile_debian_kde", fstab)

                (swap_dir / "swapfile_debian_kde").touch()
                installer.generate_fstab(target, "/dev/efi", "/dev/boot", "/dev/btrfs", distro)
                fstab = (target / "etc" / "fstab").read_text()

        self.assertIn("/swap/swapfile_debian_kde  none                   swap", fstab)

    def test_initial_fedora_user_database_resolves_uid_1000(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            (target / "etc").mkdir()
            (target / "etc" / "passwd").write_text(
                "root:x:0:0:root:/root:/bin/bash\n"
            )
            (target / "etc" / "group").write_text("root:x:0:\n")

            installer.ensure_initial_user_uid_database(target, "alesh", 1000, 1000)

            passwd = (target / "etc" / "passwd").read_text()
            group = (target / "etc" / "group").read_text()
            self.assertIn("alesh:x:1000:1000::/home/alesh:/bin/bash", passwd)
            self.assertIn("alesh:x:1000:", group)
            self.assertTrue((target / "home" / "alesh").is_dir())

    def test_refind_partial_setup_requires_matching_mok_marker(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            refind_dir = Path(temp_dir) / "EFI" / "refind"
            refind_dir.mkdir(parents=True)
            installed_mok = refind_dir / "MOK.der"
            current_mok = Path(temp_dir) / "current-MOK.der"
            installed_mok.write_bytes(b"current MOK")
            current_mok.write_bytes(b"current MOK")

            self.assertTrue(installer.refind_has_matching_mok(refind_dir, current_mok))

            current_mok.write_bytes(b"different MOK")
            self.assertFalse(installer.refind_has_matching_mok(refind_dir, current_mok))

            current_mok.unlink()
            self.assertFalse(installer.refind_has_matching_mok(refind_dir, current_mok))

    def test_additive_install_preserves_shared_signed_efi_when_installed_mok_differs(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            mount_root = root / "mounts"
            efi_mount = mount_root / "efi_setup"
            refind_dir = efi_mount / "EFI" / "refind"
            fedora_efi = efi_mount / "EFI" / "fedora"
            driver_dir = refind_dir / "drivers_x64"
            driver_dir.mkdir(parents=True)
            fedora_efi.mkdir(parents=True)
            (fedora_efi / "shimx64.efi").write_bytes(b"shim")
            refind_fedora = refind_dir / "fedora"
            refind_fedora.mkdir()
            (refind_fedora / "vmlinuz-test").write_bytes(b"old kernel")
            (refind_fedora / "initramfs-test.img").write_bytes(b"old initramfs")
            (refind_dir / "refind.conf").write_text(
                '# Generated by Multi-Distro\nmenuentry "Existing" {\n    loader /old.efi\n}\n'
            )
            (refind_dir / "MOK.der").write_bytes(b"old certificate")
            signed_loader = refind_dir / "grubx64.efi"
            signed_loader.write_bytes(b"old signed rEFInd")
            shared_shim = refind_dir / "shimx64.efi"
            shared_shim.write_bytes(b"old shared shim")
            signed_driver = driver_dir / "btrfs_x64.efi"
            signed_driver.write_bytes(b"old signed driver")

            mok_probe = mount_root / "mok_probe" / "fedora_kde" / "@" / "etc"
            (mok_probe / "secureboot-mok").mkdir(parents=True)
            (mok_probe / "fedora-release").touch()
            (mok_probe / "passwd").write_text("user:x:1000:1000::/home/user:/bin/bash\n")
            (mok_probe / "secureboot-mok" / "MOK.der").write_bytes(b"old certificate")

            legacy_etc = mount_root / "mok_probe" / "root" / "etc"
            (legacy_etc / "secureboot-mok").mkdir(parents=True)
            (legacy_etc / "fedora-release").touch()
            (legacy_etc / "passwd").write_text("user:x:1000:1000::/home/user:/bin/bash\n")
            (legacy_etc / "secureboot-mok" / "MOK.der").write_bytes(b"old certificate")

            sources = root / "sources"
            sources.mkdir()
            source_icons = sources / "icons"
            source_icons.mkdir()
            (source_icons / "os_debian.png").write_bytes(b"Debian icon")
            (source_icons / "os_fedora.png").write_bytes(b"Fedora icon")
            refind_binary = sources / "refind_x64.efi"
            btrfs_driver = sources / "btrfs_x64.efi"
            refind_binary.write_bytes(b"new rEFInd")
            btrfs_driver.write_bytes(b"new driver")
            new_mok = {
                "key": sources / "MOK.key",
                "crt": sources / "MOK.crt",
                "der": sources / "MOK.der",
            }
            for path in new_mok.values():
                path.write_bytes(b"new MOK")

            boot_mount = mount_root / "boot_setup"
            boot_mount.mkdir(parents=True)
            (boot_mount / "vmlinuz-test").write_bytes(b"new kernel")
            (boot_mount / "initramfs-test.img").write_bytes(b"new initramfs")

            with (
                patch.object(installer, "MOUNT_ROOT", mount_root),
                patch.object(installer, "get_arch_spec", return_value={"family": "test", "efi_suffix": "x64"}),
                patch.object(installer, "locate_refind_assets", return_value=(refind_binary, btrfs_driver)),
                patch.object(
                    installer,
                    "get_iommu_kernel_options",
                    return_value="intel_iommu=on iommu=pt",
                ),
                patch.object(installer.subprocess, "check_output", return_value="test-uuid\n"),
                patch.object(installer, "run") as run,
                patch.object(multiboot_maint, "sync_existing_systems_for_installer") as sync_existing,
            ):
                installer.setup_refind_and_shim(
                    "/dev/disk",
                    "/dev/efi",
                    "/dev/boot",
                    "/dev/btrfs",
                    [
                        {
                            "distro": installer.DISTROS["3"],
                            "kernel": "/boot/vmlinuz-test",
                            "initrd": "/boot/initrd-test",
                        },
                        {
                            "distro": next(
                                distro
                                for distro in installer.DISTROS.values()
                                if distro["id"] == "fedora_gnome"
                            ),
                            "kernel": "/boot/vmlinuz-test",
                            "initrd": "/boot/initramfs-test.img",
                        },
                    ],
                    new_mok,
                    {},
                    additive=True,
                )

            self.assertEqual(signed_loader.read_bytes(), b"old signed rEFInd")
            self.assertEqual(signed_driver.read_bytes(), b"old signed driver")
            self.assertEqual(shared_shim.read_bytes(), b"old shared shim")
            self.assertEqual((refind_fedora / "vmlinuz-test").read_bytes(), b"old kernel")
            self.assertEqual((refind_fedora / "initramfs-test.img").read_bytes(), b"old initramfs")
            self.assertEqual((refind_fedora / "fedora_gnome" / "vmlinuz-test").read_bytes(), b"new kernel")
            self.assertEqual((refind_dir / "MOK.der").read_bytes(), b"old certificate")
            refind_conf = (refind_dir / "refind.conf").read_text()
            self.assertIn("Debian GNOME (Secure Boot)", refind_conf)
            self.assertIn("icon /EFI/refind/icons/os_debian.png", refind_conf)
            self.assertIn("icon /EFI/refind/icons/os_fedora.png", refind_conf)
            debian_entry = refind_conf.split('menuentry "Debian GNOME (Secure Boot)" {', 1)[1].split("\n}", 1)[0]
            fedora_entry = refind_conf.split('menuentry "Fedora GNOME (Secure Boot)" {', 1)[1].split("\n}", 1)[0]
            self.assertNotIn("iommu=", debian_entry)
            self.assertIn("iommu=pt", fedora_entry)
            self.assertEqual(
                (refind_dir / "icons" / "os_alpine.png").read_bytes(),
                (installer.PROJECT_ROOT / "config" / "refind" / "icons" / "os_alpine.png").read_bytes(),
            )
            self.assertFalse(any(command.args[0][0] == "sbsign" for command in run.call_args_list))
            sync_existing.assert_not_called()

    def test_existing_local_mok_is_detected_and_cached_key_is_preferred(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            cache = Path(temp_dir) / "mok"
            cache.mkdir()
            for name in ("MOK.key", "MOK.crt", "MOK.der"):
                (cache / name).touch()

            with patch.object(installer, "MOK_DIR", cache):
                self.assertEqual(
                    installer.find_existing_local_mok(),
                    {
                        "key": cache / "MOK.key",
                        "crt": cache / "MOK.crt",
                        "der": cache / "MOK.der",
                    },
                )

    def test_mok_enrollment_check_accepts_existing_local_keyset(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            cache = Path(temp_dir) / "mok"
            cache.mkdir()
            for name in ("MOK.key", "MOK.crt", "MOK.der"):
                (cache / name).touch()

            with (
                patch.object(installer, "MOK_DIR", cache),
                patch.object(installer, "mok_certificate_is_enrolled", return_value=True) as enrolled,
            ):
                self.assertFalse(installer.mok_enrollment_password_required())

        enrolled.assert_called_once_with(cache / "MOK.der")

    def test_imported_mok_keyset_requires_matching_certificate_and_private_key(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            (directory / "MOK.key").write_bytes(b"private")
            (directory / "MOK.crt").write_bytes(b"certificate")
            (directory / "MOK.der").write_bytes(b"certificate DER")
            openssl_results = [
                subprocess.CompletedProcess([], 0, b"certificate DER", b""),
                subprocess.CompletedProcess([], 0, b"public DER", b""),
                subprocess.CompletedProcess([], 0, b"certificate public PEM", b""),
                subprocess.CompletedProcess([], 0, b"public DER", b""),
            ]
            with patch.object(installer.subprocess, "run", side_effect=openssl_results):
                mok = installer.load_mok_keyset(directory)

        self.assertEqual(
            mok,
            {
                "key": (directory / "MOK.key").resolve(),
                "crt": (directory / "MOK.crt").resolve(),
                "der": (directory / "MOK.der").resolve(),
            },
        )

    def test_imported_mok_keyset_rejects_mismatched_der_certificate(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            (directory / "MOK.key").write_bytes(b"private")
            (directory / "MOK.crt").write_bytes(b"certificate")
            (directory / "MOK.der").write_bytes(b"not the DER file")
            result = subprocess.CompletedProcess([], 0, b"expected DER", b"")
            with (
                patch.object(installer.subprocess, "run", return_value=result),
                self.assertRaisesRegex(ValueError, "MOK.der does not match"),
            ):
                installer.load_mok_keyset(directory)

    def test_imported_mok_does_not_replace_the_default_cached_key(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            cache = Path(temp_dir) / "cache"
            selected = {
                "key": Path("/keys/MOK.key"),
                "crt": Path("/keys/MOK.crt"),
                "der": Path("/keys/MOK.der"),
            }
            with (
                patch.object(installer, "MOK_DIR", cache),
                patch.object(installer, "load_mok_keyset", return_value=selected),
            ):
                self.assertEqual(installer.generate_local_mok(Path("/keys")), selected)

            self.assertFalse(cache.exists())

    def test_mok_backup_is_private_and_never_overwrites_existing_backup(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            mok_dir = root / "mok"
            backup_dir = root / "backups"
            mok_dir.mkdir()
            backup_dir.mkdir()
            for name in ("MOK.key", "MOK.crt", "MOK.der"):
                path = mok_dir / name
                path.write_bytes(name.encode())
            mok = {
                "key": mok_dir / "MOK.key",
                "crt": mok_dir / "MOK.crt",
                "der": mok_dir / "MOK.der",
            }

            backup = installer.backup_mok_keyset(mok, backup_dir)

            self.assertEqual(backup.stat().st_mode & 0o777, 0o700)
            self.assertEqual((backup / "MOK.key").stat().st_mode & 0o777, 0o600)
            self.assertEqual(installer.backup_mok_keyset(mok, backup_dir), backup)
            (mok_dir / "MOK.key").write_text("different key")
            with self.assertRaisesRegex(FileExistsError, "Refusing to overwrite"):
                installer.backup_mok_keyset(mok, backup_dir)

    def test_installed_distro_detection_excludes_resumable_distrobox_roots(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            top = Path(temp_dir)
            installed_root = top / "debian_kde" / "@"
            (installed_root / "etc").mkdir(parents=True)
            (installed_root / "etc" / "debian_version").touch()
            (installed_root / "etc" / "passwd").write_text("user:x:1000:1000::/home/user:/bin/bash\n")

            incomplete_root = top / "fedora_kde" / "@"
            metadata = incomplete_root / "etc" / "multiboot"
            metadata.mkdir(parents=True)
            (incomplete_root / "etc" / "fedora-release").touch()
            (incomplete_root / "etc" / "passwd").write_text("user:x:1000:1000::/home/user:/bin/bash\n")
            (metadata / "os-id").write_text("fedora_kde\n")
            (metadata / "initial-user").write_text("user\n")

            self.assertEqual(installer.installed_distro_ids(top), {"debian_kde"})

    def test_enrolled_mok_skips_import_and_unenrolled_mok_requires_password(self):
        mok = {"der": Path("/tmp/MOK.der")}
        with (
            patch.object(installer, "mok_certificate_is_enrolled", return_value=True),
            patch.object(installer, "run") as run,
            redirect_stdout(io.StringIO()),
        ):
            installer.queue_mok_enrollment_if_needed(mok, "")
        run.assert_not_called()

        with (
            patch.object(installer, "mok_certificate_is_enrolled", return_value=False),
            patch.object(installer, "run") as run,
            self.assertRaisesRegex(ValueError, "password is required"),
        ):
            installer.queue_mok_enrollment_if_needed(mok, "")
        run.assert_not_called()

        with (
            patch.object(installer, "mok_certificate_is_enrolled", return_value=False),
            patch.object(installer, "run") as run,
            redirect_stdout(io.StringIO()),
        ):
            installer.queue_mok_enrollment_if_needed(mok, "temporary")
        run.assert_called_once_with(
            ["mokutil", "--import", str(mok["der"])],
            input_text="temporary\ntemporary\n",
            check=False,
        )

    def test_available_alpine_packages_treats_no_match_as_unavailable(self):
        output = io.StringIO()
        with (
            patch.object(
                installer,
                "chroot_run",
                return_value=subprocess.CompletedProcess(["apk"], 1, "", ""),
            ) as chroot_run,
            redirect_stdout(output),
        ):
            available = installer.available_alpine_packages(Path("/target"), ("libamdhip64",))

        self.assertEqual(available, [])
        self.assertIn("Skipping unavailable Alpine packages: libamdhip64", output.getvalue())
        chroot_run.assert_called_once_with(
            Path("/target"),
            ["/sbin/apk", "search", "-x", "libamdhip64"],
            check=False,
            capture_output=True,
        )

    def test_available_alpine_packages_preserves_apk_search_errors(self):
        result = subprocess.CompletedProcess(["apk"], 1, "", "ERROR: repository unavailable")
        with patch.object(installer, "chroot_run", return_value=result):
            with self.assertRaises(subprocess.CalledProcessError):
                installer.available_alpine_packages(Path("/target"), ("libamdhip64",))

    def test_box64_binfmt_accepts_alternatives_symlink_inside_target_root(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            box64_link = target / "usr" / "bin" / "box64"
            box64_link.parent.mkdir(parents=True)
            box64_link.symlink_to("/etc/alternatives/box64")
            box64_alternative = target / "etc" / "alternatives" / "box64"
            box64_alternative.parent.mkdir(parents=True)
            box64_alternative.symlink_to("/usr/bin/box64.aarch64")
            (target / "usr" / "bin" / "box64.aarch64").write_text("binary")

            with patch.object(installer, "chroot_run") as chroot_run:
                chroot_run.return_value = subprocess.CompletedProcess([], 0, "", "")
                installer.configure_box64_binfmt(target, "fedora")

            self.assertEqual(
                (target / "etc" / "binfmt.d" / "box64.conf").read_text().splitlines()[-1].split(":")[-2],
                "/usr/bin/box64",
            )
            self.assertEqual(chroot_run.call_args_list[0].args[1], ["test", "-x", "/usr/bin/box64"])
            self.assertIn(
                call(target, ["systemctl", "enable", "box64-binfmt-check.service"]),
                chroot_run.call_args_list,
            )

    def test_available_alpine_packages_returns_matching_packages(self):
        with patch.object(
            installer,
            "chroot_run",
            return_value=subprocess.CompletedProcess(["apk"], 0, "mesa-vulkan-ati-1.0\n", ""),
        ):
            available = installer.available_alpine_packages(Path("/target"), ("mesa-vulkan-ati",))

        self.assertEqual(available, ["mesa-vulkan-ati"])

    def test_alpine_vmware_guest_and_desktop_packages_are_selected_when_available(self):
        with patch.object(installer, "_alpine_package_available", return_value=True):
            available = installer.available_alpine_packages(
                Path("/target"), installer.ALPINE_VMWARE_TOOLS_PACKAGES
            )

        self.assertEqual(available, list(installer.ALPINE_VMWARE_TOOLS_PACKAGES))

    def test_arm64_alpine_multiarch_builds_box64_when_apk_search_has_no_match(self):
        target = Path("/target")
        search_result = subprocess.CompletedProcess(["apk"], 1, "", "")
        with (
            patch.object(installer, "chroot_run", return_value=search_result) as chroot_run,
            patch.object(installer, "_build_box64_from_source") as build_box64,
            patch.object(installer, "configure_box64_binfmt") as configure_binfmt,
        ):
            configured = installer.configure_arm64_multiarch(target, "alpine")

        self.assertTrue(configured)
        build_box64.assert_called_once_with(target)
        configure_binfmt.assert_called_once_with(target, "alpine")
        self.assertNotIn(
            call(target, ["/sbin/apk", "add", "box64"]),
            chroot_run.call_args_list,
        )
        self.assertTrue(
            any(
                call_args.args[1][:3] == ["/sbin/apk", "add", "git"]
                and "linux-headers" in call_args.args[1]
                and "musl-obstack-dev" in call_args.args[1]
                and "musl-fts-dev" in call_args.args[1]
                and "libucontext-dev" in call_args.args[1]
                for call_args in chroot_run.call_args_list
            )
        )

    def test_box64_source_build_patches_musl_compatibilities(self):
        target = Path("/target")
        with patch.object(installer, "chroot_run") as chroot_run:
            installer._build_box64_from_source(target)

        command = chroot_run.call_args.args[1]
        self.assertEqual(command[:2], ["sh", "-c"])
        self.assertIn("--branch v0.4.6", command[2])
        self.assertIn("-type f -name '*.c'", command[2])
        self.assertIn("-exec sed -i 's/isnanf(/isnan(/g' {} +", command[2])
        self.assertIn("-exec grep -l 'isnanf(' {} + | grep -q .", command[2])
        self.assertIn("static inline int pthread_rwlockattr_getkind_np", command[2])
        self.assertIn("#define PTHREAD_RWLOCK_DEFAULT_NP 0", command[2])
        self.assertIn("Could not find Box64 allocator macros for the musl workaround", command[2])
        self.assertIn("Could not find the Box64 pthread header for the musl rwlock workaround", command[2])
        self.assertIn("res_query(dname, class, type, answer, anslen)", command[2])
        self.assertIn("res_search(dname, class, type, answer, anslen)", command[2])
        self.assertIn("Could not find both Box64 glibc resolver reserved-field copies", command[2])
        self.assertIn("Could not find Box64 getaddrinfo_a wrapper for the musl workaround", command[2])
        self.assertIn("errno = ENOSYS;", command[2])
        self.assertIn("PY\ncmake -S \"$src/source\"", command[2])
        self.assertIn('cmake --build "$src/build" --parallel 2', command[2])

    def test_box64_musl_allocator_patch_uses_standard_allocator_apis(self):
        with patch.object(installer, "chroot_run") as chroot_run:
            installer._build_box64_from_source(Path("/target"))

        command = chroot_run.call_args.args[1][2]
        heredoc = "python3 - \"$src/source/src/include/debug.h\" <<'PY'\n"
        patch_script = command.split(heredoc, 1)[1].split("\nPY\n", 1)[0]
        original = (
            "#if defined(ANDROID) || defined(STATICBUILD)\n"
            "#define box_malloc      malloc\n"
            "#define box_realloc     realloc\n"
            "#define box_calloc      calloc\n"
            "#define box_free        free\n"
            "#define box_memalign    memalign\n"
            "#define box_strdup      strdup\n"
            "#define box_realpath    realpath\n"
            "#else\n"
            "extern size_t (*box_malloc_usable_size)(void*);\n"
            "extern void* __libc_malloc(size_t);\n"
            "extern void* __libc_realloc(void*, size_t);\n"
            "extern void* __libc_calloc(size_t, size_t);\n"
            "extern void  __libc_free(void*);\n"
            "extern void* __libc_memalign(size_t, size_t);\n"
            "#define box_malloc      __libc_malloc\n"
            "#define box_realloc     __libc_realloc\n"
            "#define box_calloc      __libc_calloc\n"
            "#define box_free        __libc_free\n"
            "#define box_memalign    __libc_memalign\n"
            "extern char* box_strdup(const char* s);\n"
            "extern char* box_realpath(const char* path, char* ret);\n"
            "#endif\n"
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "debug.h"
            source_path.write_text(original)

            for _ in range(2):
                subprocess.run([sys.executable, "-c", patch_script, str(source_path)], check=True)

            patched_source = source_path.read_text()
            self.assertIn("#elif defined(__GLIBC__)\n", patched_source)
            self.assertIn("#define box_malloc      __libc_malloc\n", patched_source)
            self.assertIn("#define box_malloc      malloc\n", patched_source)
            musl_branch = patched_source.split("#elif defined(__GLIBC__)\n", 1)[1].split("#else\n", 1)[1]
            musl_branch = musl_branch.split("#endif\n", 1)[0]
            self.assertNotIn("__libc_", musl_branch)
            self.assertIn("extern size_t (*box_malloc_usable_size)(void*);", musl_branch)
            for mapping in (
                "#define box_malloc      malloc\n",
                "#define box_realloc     realloc\n",
                "#define box_calloc      calloc\n",
                "#define box_free        free\n",
                "#define box_memalign    memalign\n",
            ):
                self.assertIn(mapping, musl_branch)

    def test_box64_musl_rwlock_patch_inserts_default_kind_shim(self):
        with patch.object(installer, "chroot_run") as chroot_run:
            installer._build_box64_from_source(Path("/target"))

        command = chroot_run.call_args.args[1][2]
        heredoc = "python3 - \"$src/source/src/libtools/threads32.c\" <<'PY'\n"
        patch_script = command.split(heredoc, 1)[1].split("\nPY\n", 1)[0]
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "threads32.c"
            source_path.write_text(
                "#include <pthread.h>\n"
                "int test_rwlock_kind(const void *attr, int *kind) {\n"
                "    return pthread_rwlockattr_getkind_np(attr, kind);\n"
                "}\n"
            )

            subprocess.run([sys.executable, "-c", patch_script, str(source_path)], check=True)

            patched_source = source_path.read_text()
            self.assertIn("#define PTHREAD_RWLOCK_DEFAULT_NP 0", patched_source)
            self.assertIn(
                "static inline int pthread_rwlockattr_getkind_np(const void *attr, int *kind)",
                patched_source,
            )
            self.assertIn("return pthread_rwlockattr_getkind_np(attr, kind);", patched_source)

    def test_box64_musl_resolver_patch_uses_supported_global_apis(self):
        with patch.object(installer, "chroot_run") as chroot_run:
            installer._build_box64_from_source(Path("/target"))

        command = chroot_run.call_args.args[1][2]
        heredoc = "python3 - \"$src/source/src/libtools/libc_net32.c\" <<'PY'\n"
        patch_script = command.split(heredoc, 1)[1].split("\nPY\n", 1)[0]
        reserved_copy = (
            "    memcpy(dst->_u._ext.__glibc_reserved, src->_u._ext.__glibc_reserved, "
            "sizeof(dst->_u._ext.__glibc_reserved));\n"
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "libc_net32.c"
            source_path.write_text(
                reserved_copy * 2
                + "    int ret = res_ninit(st);\n"
                + "    convert_res_state_to_32(statp, st);\n"
                + "    res_nclose(st);\n"
                + "    convert_res_state_to_32(statp, st);\n"
                + "    __res_iclose(st, free_addr);\n"
                + "    convert_res_state_to_32(statp, st);\n"
                + "    int ret = res_nquery(st, dname, class, type, answer, anslen);\n"
                + "    convert_res_state_to_32(statp, st);\n"
                + "    emu->libc_herr = h_errno;\n"
                + "    return ret;\n"
                + "    int ret = res_nsearch(st, dname, class, type, answer, anslen);\n"
                + "    convert_res_state_to_32(statp, st);\n"
                + "    emu->libc_herr = h_errno;\n"
                + "    return ret;\n"
            )

            subprocess.run([sys.executable, "-c", patch_script, str(source_path)], check=True)

            patched_source = source_path.read_text()
            self.assertEqual(patched_source.count("#if defined(__GLIBC__)"), 7)
            self.assertEqual(patched_source.count(reserved_copy), 2)
            self.assertIn("    int ret = res_init();\n", patched_source)
            self.assertIn("    int ret = res_query(dname, class, type, answer, anslen);\n", patched_source)
            self.assertIn("    int ret = res_search(dname, class, type, answer, anslen);\n", patched_source)
            self.assertIn("    (void)emu; (void)statp;\n", patched_source)
            self.assertIn("    (void)emu; (void)statp; (void)free_addr;\n", patched_source)

    def test_box64_musl_async_resolver_patch_returns_unsupported_error(self):
        with patch.object(installer, "chroot_run") as chroot_run:
            installer._build_box64_from_source(Path("/target"))

        command = chroot_run.call_args.args[1][2]
        heredoc = "python3 - \"$src/source/src/wrapped/wrappedlibc.c\" <<'PY'\n"
        patch_script = command.split(heredoc, 1)[1].split("\nPY\n", 1)[0]
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "wrappedlibc.c"
            source_path.write_text(
                "#ifndef ANDROID\n"
                "EXPORT int my_getaddrinfo_a(x64emu_t* emu, int mode, void* list, int nitems, struct sigevent* sevp)\n"
                "{\n"
                "    struct sigevent sevent;\n"
                "    return getaddrinfo_a(mode, list, nitems, sevp ? &sevent : NULL);\n"
                "}\n"
                "#endif\n"
            )

            subprocess.run([sys.executable, "-c", patch_script, str(source_path)], check=True)

            patched_source = source_path.read_text()
            self.assertIn("#if defined(__GLIBC__)\n", patched_source)
            self.assertIn(
                "    return getaddrinfo_a(mode, list, nitems, sevp ? &sevent : NULL);\n",
                patched_source,
            )
            self.assertIn(
                "#else\n"
                "    (void)emu; (void)mode; (void)list; (void)nitems; (void)sevp;\n"
                "    errno = ENOSYS;\n"
                "    return EAI_SYSTEM;\n"
                "#endif\n",
                patched_source,
            )

    def test_box64_musl_strfroml_patch_uses_snprintf_fallback(self):
        with patch.object(installer, "chroot_run") as chroot_run:
            installer._build_box64_from_source(Path("/target"))

        command = chroot_run.call_args.args[1][2]
        heredoc = "python3 - \"$src/source/src/wrapped32/wrappedlibc.c\" <<'PY'\n"
        patch_script = command.split(heredoc, 1)[1].split("\nPY\n", 1)[0]
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "wrappedlibc.c"
            source_path.write_text("    return strfroml(s, n, fmt, f);\n")

            for _ in range(2):
                subprocess.run([sys.executable, "-c", patch_script, str(source_path)], check=True)

            patched_source = source_path.read_text()
            self.assertEqual(patched_source.count("#if defined(__GLIBC__)"), 1)
            self.assertIn("    return strfroml(s, n, fmt, f);\n", patched_source)
            self.assertIn("    return snprintf(s, n, fmt, f);\n", patched_source)

    def test_hyperv_support_configuration_writes_graphics_modules(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            with patch.object(
                installer,
                "chroot_run",
                return_value=subprocess.CompletedProcess([], 0),
            ) as chroot_run:
                installer.configure_hyperv_support(target, "fedora")

            self.assertEqual(
                (target / "etc" / "modules-load.d" / "hyperv-graphics.conf").read_text(),
                "hv_vmbus\nhv_balloon\nhv_utils\nhv_netvsc\nhv_storvsc\n"
                "hid_hyperv\nhyperv_drm\n",
            )
            commands = [call.args[1] for call in chroot_run.call_args_list]
            self.assertIn(["dracut", "--regenerate-all", "--force"], commands)
            self.assertIn(["systemctl", "enable", "hypervkvpd.service"], commands)
            self.assertIn(["systemctl", "enable", "hypervvssd.service"], commands)
            self.assertIn(["systemctl", "enable", "hypervfcopyd.service"], commands)

    def test_virgl_support_configuration_writes_virtio_gpu_settings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)

            installer.configure_virgl_support(target)

            self.assertEqual(
                (target / "etc" / "modprobe.d" / "virtio-gpu.conf").read_text(),
                "options virtio-gpu modeset=1\n",
            )

    def test_amdgpu_support_configuration_writes_module_settings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            with patch.object(installer, "chroot_run") as chroot_run:
                installer.configure_amdgpu_support(target, "fedora")

            self.assertEqual(
                (target / "etc" / "modules-load.d" / "amdgpu.conf").read_text(),
                "amdgpu\n",
            )
            self.assertEqual(
                (target / "etc" / "modprobe.d" / "amdgpu.conf").read_text(),
                "options amdgpu modeset=1\n",
            )
            chroot_run.assert_called_once_with(
                target,
                ["dracut", "--regenerate-all", "--force"],
                check=False,
            )

    def test_nouveau_support_configuration_writes_module_settings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            with patch.object(installer, "chroot_run") as chroot_run:
                installer.configure_nouveau_support(target, "fedora")

            self.assertEqual(
                (target / "etc" / "modules-load.d" / "nouveau.conf").read_text(),
                "nouveau\n",
            )
            self.assertEqual(
                (target / "etc" / "modprobe.d" / "nouveau.conf").read_text(),
                "options nouveau modeset=1\n",
            )
            chroot_run.assert_called_once_with(
                target,
                ["dracut", "--regenerate-all", "--force"],
                check=False,
            )

    def test_distro_gpu_package_lists_cover_supported_families(self):
        self.assertIn("amd-gpu-firmware", installer.FEDORA_AMD_GPU_PACKAGES)
        self.assertIn("firmware-amd-graphics", installer.DEBIAN_AMD_GPU_PACKAGES)
        self.assertIn("linux-firmware-amdgpu", installer.ALPINE_AMD_GPU_PACKAGES)
        self.assertIn("virglrenderer", installer.FEDORA_VIRGL_PACKAGES)
        self.assertIn("virglrenderer", installer.DEBIAN_VIRGL_PACKAGES)
        self.assertIn("virglrenderer", installer.ALPINE_VIRGL_PACKAGES)
        self.assertIn("hyperv-daemons", installer.FEDORA_HYPERV_GPU_PACKAGES)
        self.assertIn("hyperv-daemons", installer.DEBIAN_HYPERV_GPU_PACKAGES)
        self.assertIn("hyperv-daemons", installer.ALPINE_HYPERV_GPU_PACKAGES)
        self.assertIn("xorg-x11-drv-nouveau", installer.FEDORA_NOUVEAU_GPU_PACKAGES)
        self.assertIn("xserver-xorg-video-nouveau", installer.DEBIAN_NOUVEAU_GPU_PACKAGES)
        self.assertIn("xf86-video-nouveau", installer.ALPINE_NOUVEAU_GPU_PACKAGES)

    def test_alpine_openrc_setup_enables_utf8_and_console_font(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            syslog_service = target / "etc" / "init.d" / "syslog"
            syslog_service.parent.mkdir(parents=True)
            syslog_service.touch()

            with patch.object(installer, "chroot_run") as chroot_run:
                installer.configure_alpine_openrc_services(target, installer.DISTROS["5"], "dev")

            self.assertEqual(
                (target / "etc" / "conf.d" / "loadkeys").read_text(),
                'keymap="us"\nunicode="YES"\n',
            )
            self.assertEqual(
                (target / "etc" / "conf.d" / "consolefont").read_text(),
                'consolefont="ter-v16n.psf.gz"\n',
            )
            consolefont_service = target / "etc" / "init.d" / "consolefont"
            self.assertIn(
                '/usr/sbin/setfont "/usr/share/consolefonts/${consolefont}"',
                consolefont_service.read_text(),
            )
            self.assertTrue(consolefont_service.stat().st_mode & 0o111)
            commands = [call.args[1] for call in chroot_run.call_args_list]
            self.assertIn(["rc-update", "add", "syslog", "boot"], commands)
            self.assertNotIn(["/sbin/apk", "add", "busybox-openrc"], commands)
            self.assertIn(["rc-update", "del", "loadkmap", "boot"], commands)
            self.assertIn(["rc-update", "add", "loadkeys", "boot"], commands)
            self.assertIn(["rc-update", "add", "consolefont", "boot"], commands)
            self.assertFalse(any(command[:3] == ["rc-update", "add", "seatd"] for command in commands))

    def test_alpine_desktops_install_unicode_console_font_support(self):
        for distro_id in ("5", "6"):
            packages = installer.DISTROS[distro_id]["initial_packages"]
            self.assertIn("font-terminus", packages)
            self.assertIn("kbd", packages)
            self.assertIn("kbd-openrc", packages)

    def test_alpine_openrc_setup_installs_missing_syslog_service(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            syslog_service = target / "etc" / "init.d" / "syslog"

            def install_busybox_openrc(_target, command, **_kwargs):
                if command == ["/sbin/apk", "add", "busybox-openrc"]:
                    syslog_service.parent.mkdir(parents=True)
                    syslog_service.touch()
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch.object(installer, "chroot_run", side_effect=install_busybox_openrc) as chroot_run:
                installer.configure_alpine_openrc_services(target, installer.DISTROS["5"], "dev")

            commands = [call.args[1] for call in chroot_run.call_args_list]
            self.assertIn(["/sbin/apk", "add", "busybox-openrc"], commands)
            self.assertIn(["rc-update", "add", "syslog", "boot"], commands)

    def test_alpine_sway_installs_and_enables_seatd_openrc_service(self):
        distro = installer.DISTROS["6"]
        self.assertIn("seatd-openrc", distro["initial_packages"])
        self.assertIn("elogind", distro["initial_packages"])
        self.assertIn("elogind-openrc", distro["initial_packages"])
        self.assertIn("shadow-login", distro.get("initial_packages", []))

        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            syslog_service = target / "etc" / "init.d" / "syslog"
            syslog_service.parent.mkdir(parents=True)
            syslog_service.touch()
            (target / "etc" / "init.d" / "open-vm-tools").touch()

            with patch.object(installer, "chroot_run") as chroot_run:
                installer.configure_alpine_openrc_services(target, distro, "dev")

        commands = [call.args[1] for call in chroot_run.call_args_list]
        self.assertIn(["rc-update", "add", "open-vm-tools", "default"], commands)
        self.assertIn(["rc-update", "add", "elogind", "default"], commands)
        self.assertIn(["rc-update", "add", "seatd", "default"], commands)
        self.assertIn(["rc-update", "add", "dbus", "default"], commands)
        self.assertIn(["usermod", "-aG", "seat", "dev"], commands)

    def test_alpine_libvirt_images_have_group_access(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)

            with patch.object(installer, "chroot_run") as chroot_run:
                installer.configure_libvirt_images_access(target, "dev")

            commands = [call.args[1] for call in chroot_run.call_args_list]
            self.assertIn(
                ["chown", "root:libvirt", "/var/lib/libvirt/images"],
                commands,
            )
            self.assertIn(
                ["chmod", "2775", "/var/lib/libvirt/images"],
                commands,
            )
            self.assertIn(["usermod", "-aG", "libvirt", "dev"], commands)
            self.assertTrue((target / "var" / "lib" / "libvirt" / "images").is_dir())

    def test_alpine_sway_configures_tty1_autologin_and_profile_start(self):
        distro = installer.DISTROS["6"]
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            (target / "etc").mkdir()
            (target / "etc" / "inittab").write_text("tty1::respawn:/sbin/getty 38400 tty1\n")

            installer.configure_alpine_sway_autologin(target, distro, "dev")

            inittab = (target / "etc" / "inittab").read_text()
            self.assertIn("alpine-sway-autologin", inittab)
            autologin = target / "usr" / "local" / "sbin" / "alpine-sway-autologin"
            self.assertEqual(autologin.read_text(), "#!/bin/sh\nexec /bin/login -f dev\n")
            profile = (target / "home" / "dev" / ".zprofile").read_text()
            self.assertIn('exec dbus-run-session sway', profile)
            self.assertIn('[ -n "${XDG_RUNTIME_DIR:-}" ]', profile)
            self.assertFalse((target / "home" / "dev" / ".profile").exists())

    def test_alpine_xfce_configures_lightdm_session_without_autologin(self):
        distro = installer.DISTROS["5"]
        self.assertIn("font-dejavu", distro["initial_packages"])
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)

            installer.configure_alpine_sway_autologin(target, distro, "dev")
            installer.configure_alpine_xfce_session(target, distro, "dev")

            lightdm_conf = (
                target / "etc" / "lightdm" / "lightdm.conf.d" / "10-multiboot.conf"
            ).read_text()
            self.assertIn("autologin-user=\n", lightdm_conf)
            self.assertNotIn("autologin-session=", lightdm_conf)
            self.assertIn("user-session=xfce", lightdm_conf)
            dmrc = (target / "home" / "dev" / ".dmrc").read_text()
            self.assertIn("Session=xfce", dmrc)
            self.assertFalse((target / "home" / "dev" / ".zprofile").exists())
            self.assertFalse((target / "usr" / "local" / "sbin" / "alpine-sway-autologin").exists())

    def test_alpine_xfce_openrc_enables_lightdm_and_session_dependencies(self):
        distro = installer.DISTROS["5"]
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            keymap = target / "usr" / "share" / "bkeymaps" / "us" / "us.bmap.gz"
            keymap.parent.mkdir(parents=True)
            keymap.touch()
            syslog_service = target / "etc" / "init.d" / "syslog"
            syslog_service.parent.mkdir(parents=True)
            syslog_service.touch()

            with patch.object(installer, "chroot_run") as chroot_run:
                installer.configure_alpine_openrc_services(target, distro, "dev")

            commands = [call.args[1] for call in chroot_run.call_args_list]
            self.assertIn(["rc-update", "add", "dbus", "default"], commands)
            self.assertIn(["rc-update", "add", "elogind", "default"], commands)
            self.assertIn(["rc-update", "add", "lightdm", "default"], commands)

    def test_alpine_xfce_boot_normalizes_initramfs_and_lightdm(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            mkinitfs_dir = target / "etc" / "mkinitfs"
            mkinitfs_dir.mkdir(parents=True)
            (mkinitfs_dir / "mkinitfs.conf").write_text('features="base"\n')

            with patch.object(installer, "chroot_run") as chroot_run:
                installer.configure_alpine_xfce_boot(target)

            mkinitfs_conf = (mkinitfs_dir / "mkinitfs.conf").read_text()
            self.assertIn("btrfs", mkinitfs_conf)
            self.assertIn("kms", mkinitfs_conf)
            self.assertIn("nvme", mkinitfs_conf)
            self.assertEqual(
                (target / "etc" / "conf.d" / "xdm").read_text(),
                'DISPLAYMANAGER="lightdm"\n',
            )
            commands = [call.args[1] for call in chroot_run.call_args_list]
            self.assertIn(["rc-update", "add", "lightdm", "default"], commands)
            self.assertTrue(any(command[:2] == ["sh", "-c"] for command in commands))

    def test_gnome_desktop_does_not_create_panel_customizations(self):
        for distro_id in ("2", "3"):
            with tempfile.TemporaryDirectory() as temp_dir:
                target = Path(temp_dir)
                pin_db = (
                    target / "etc" / "dconf" / "db" / "local.d" / "00-multiboot-desktop-pins"
                )
                pin_db.parent.mkdir(parents=True)
                pin_db.write_text(
                    "[org/gnome/shell]\n"
                    "favorite-apps=['org.gnome.Terminal.desktop']\n"
                )
                profile = target / "etc" / "dconf" / "profile" / "user"
                profile.parent.mkdir(parents=True)
                profile.write_text("user-db:user\nsystem-db:local\n")

                installer.configure_desktop_pinned_terminal(
                    target,
                    installer.DISTROS[distro_id],
                    "dev",
                )

                self.assertFalse(pin_db.exists())
                self.assertFalse(profile.exists())

    def test_kde_desktop_pins_konsole_and_install_autostart_fallback(self):
        for distro_id in ("1", "4"):
            with tempfile.TemporaryDirectory() as temp_dir:
                target = Path(temp_dir)
                installer.configure_desktop_pinned_terminal(
                    target,
                    installer.DISTROS[distro_id],
                    "dev",
                )

                autostart = target / "home" / "dev" / ".config" / "autostart"
                script = autostart / "multiboot-pin-konsole.sh"
                self.assertIn("org.kde.konsole.desktop", script.read_text())
                desktop = (autostart / "multiboot-pin-konsole.desktop").read_text()
                self.assertIn("OnlyShowIn=KDE;", desktop)

    def test_display_manager_package_preset_is_respected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            unit_dir = target / "usr" / "lib" / "systemd" / "system"
            unit_dir.mkdir(parents=True)
            (unit_dir / "plasmalogin.service").touch()

            with (
                patch.object(
                    Path,
                    "is_symlink",
                    autospec=True,
                    side_effect=lambda path: path.name == "display-manager.service",
                ),
                patch.object(installer.os, "readlink", return_value="/usr/lib/systemd/system/plasmalogin.service"),
            ):
                self.assertTrue(installer.display_manager_is_preset(target))

    def test_cli_exposes_add_to_existing_mode(self):
        self.assertTrue(installer.parse_args(["--add-to-existing"]).add_to_existing)

    def _lsblk_result(
        self, *, installer_labels: bool = False, flat: bool = False
    ) -> subprocess.CompletedProcess:
        efi_label = "EFI" if installer_labels else None
        boot_label = "FEDORA_BOOT" if installer_labels else "boot"
        btrfs_label = "MULTIBOOT_POOL" if installer_labels else "fedora"
        payload = {
            "blockdevices": [
                {
                    "path": "/dev/nvme0n1",
                    "type": "disk",
                    "pttype": "gpt",
                    "size": 20_000_000_000,
                    "children": [
                        {
                            "path": "/dev/nvme0n1p1",
                            "type": "part",
                            "parttype": installer.EFI_SYSTEM_PARTITION_GUID,
                            "partn": 1,
                            "fstype": "vfat",
                            "label": efi_label,
                            "size": 1_000_000_000,
                        },
                        {
                            "path": "/dev/nvme0n1p2",
                            "type": "part",
                            "partn": 2,
                            "fstype": "ext4",
                            "label": boot_label,
                            "size": 2_000_000_000,
                        },
                        {
                            "path": "/dev/nvme0n1p3",
                            "type": "part",
                            "partn": 3,
                            "fstype": "btrfs",
                            "label": btrfs_label,
                            "size": 16_000_000_000,
                            "mountpoints": ["/"] if not installer_labels else [],
                        },
                    ],
                }
            ]
        }
        if flat:
            device = payload["blockdevices"][0]
            partitions = device.pop("children")
            for partition in partitions:
                partition["pkname"] = "/dev/nvme0n1"
            payload["blockdevices"].extend(partitions)
        return subprocess.CompletedProcess(["lsblk"], 0, json.dumps(payload), "")

    def test_detects_standard_fedora_partitions_by_type_and_filesystem(self):
        with (
            patch.object(Path, "is_block_device", return_value=True),
            patch.object(installer.subprocess, "run", return_value=self._lsblk_result()),
        ):
            efi, boot, btrfs, info = installer.existing_fedora_partitions("/dev/nvme0n1")

        self.assertEqual((efi, boot, btrfs), ("/dev/nvme0n1p1", "/dev/nvme0n1p2", "/dev/nvme0n1p3"))
        self.assertTrue(info["partitions_mounted"])

    def test_detects_installer_pool_labels(self):
        with (
            patch.object(Path, "is_block_device", return_value=True),
            patch.object(
                installer.subprocess,
                "run",
                return_value=self._lsblk_result(installer_labels=True),
            ),
        ):
            efi, boot, btrfs, _ = installer.existing_fedora_partitions("/dev/nvme0n1")

        self.assertEqual((efi, boot, btrfs), ("/dev/nvme0n1p1", "/dev/nvme0n1p2", "/dev/nvme0n1p3"))

    def test_detects_flat_lsblk_json_output(self):
        with (
            patch.object(Path, "is_block_device", return_value=True),
            patch.object(
                installer.subprocess,
                "run",
                return_value=self._lsblk_result(flat=True),
            ),
        ):
            efi, boot, btrfs, _ = installer.existing_fedora_partitions("/dev/nvme0n1")

        self.assertEqual((efi, boot, btrfs), ("/dev/nvme0n1p1", "/dev/nvme0n1p2", "/dev/nvme0n1p3"))

    def test_add_mode_rejects_android_that_requires_new_gpt_partitions(self):
        config = {
            "device": "/dev/nvme0n1",
            "targets": ["android_aosp"],
            "username": "dev",
            "user_password": "user",
            "root_password": "root",
            "mok_password": "mok",
            "install_mode": "add",
        }
        with (
            patch.object(Path, "is_block_device", return_value=True),
            self.assertRaisesRegex(ValueError, "Android cannot be added"),
        ):
            installer.validate_install_config(config)

    def test_add_mode_grows_only_into_confirmed_adjacent_free_space(self):
        info = {
            "btrfs_number": 3,
            "partitions_mounted": False,
        }
        layout = subprocess.CompletedProcess(
            ["parted"],
            0,
            "BYT;\n/dev/nvme0n1:20000000000B:scsi:512:512:gpt:disk;\n"
            "1:1000000B:1000000000B:999000000B:fat32:EFI:boot, esp;\n"
            "2:1001000000B:3001000000B:2000000000B:ext4:boot;\n"
            "3:3001000000B:19000000000B:16000000000B:btrfs:fedora;\n"
            ":19000000001B:19999000000B:999000000B:Free Space;\n",
            "",
        )
        with (
            patch.object(installer.subprocess, "run", return_value=layout),
            patch.object(installer, "run") as run,
        ):
            self.assertTrue(installer.grow_btrfs_partition_if_safe("/dev/nvme0n1", "/dev/nvme0n1p3", info))

        self.assertEqual(
            [call.args[0] for call in run.call_args_list],
            [
                ["parted", "-s", "/dev/nvme0n1", "resizepart", "3", "19999000000B"],
                ["partprobe", "/dev/nvme0n1"],
            ],
        )

    def test_partition_growth_ignores_free_space_before_btrfs(self):
        layout = (
            "BYT;\n/dev/nvme0n1:20000000000B:scsi:512:512:gpt:disk;\n"
            "1:1000000B:1000000000B:999000000B:fat32:EFI:boot, esp;\n"
            ":1000000001B:2000000000B:999000000B:Free Space;\n"
            "3:2000000001B:19000000000B:16999000000B:btrfs:fedora;\n"
        )
        self.assertIsNone(installer.adjacent_free_partition_end(layout, 3))

    def test_add_mode_does_not_resize_a_mounted_btrfs_partition(self):
        info = {
            "btrfs_number": 3,
            "partitions_mounted": True,
        }
        with patch.object(installer, "run") as run:
            self.assertFalse(installer.grow_btrfs_partition_if_safe("/dev/nvme0n1", "/dev/nvme0n1p3", info))

        run.assert_not_called()

    def test_existing_installation_disk_detection_matches_supported_btrfs_labels(self):
        lsblk = subprocess.CompletedProcess(
            ["lsblk"],
            0,
            json.dumps(
                {
                    "blockdevices": [
                        {
                            "path": "/dev/nvme0n1",
                            "type": "disk",
                            "children": [
                                {"path": "/dev/nvme0n1p3", "type": "part", "fstype": "btrfs", "label": "MULTIBOOT_POOL"}
                            ],
                        },
                        {
                            "path": "/dev/sda",
                            "type": "disk",
                            "children": [{"path": "/dev/sda3", "type": "part", "fstype": "btrfs", "label": "fedora"}],
                        },
                        {
                            "path": "/dev/sdb",
                            "type": "disk",
                            "children": [{"path": "/dev/sdb1", "type": "part", "fstype": "btrfs", "label": "data"}],
                        },
                    ]
                }
            ),
            "",
        )
        with patch.object(installer.subprocess, "run", return_value=lsblk) as run:
            disks = installer.discover_existing_installation_disks()

        self.assertEqual(disks, ["/dev/nvme0n1", "/dev/sda"])
        self.assertEqual(run.call_args.args[0][:4], ["lsblk", "--json", "--paths", "--tree"])

    def test_add_mode_refuses_an_existing_folder_without_installer_subvolumes(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            top = Path(temp_dir) / "btrfs_top"
            (top / "debian_gnome").mkdir(parents=True)
            with (
                patch.object(installer, "MOUNT_ROOT", Path(temp_dir)),
                patch.object(installer, "verify_existing_installation_pool"),
                patch.object(installer.os.path, "ismount", return_value=True),
                patch.object(installer, "run") as run,
                self.assertRaisesRegex(SystemExit, "no recognizable installer subvolumes"),
            ):
                installer.create_btrfs_subvolumes(
                    "/dev/nvme0n1p3",
                    [installer.DISTROS["3"]],
                    additive=True,
                )

        self.assertFalse(any(call.args[0][:3] == ["btrfs", "subvolume", "create"] for call in run.call_args_list))

    def test_add_mode_resumes_an_incomplete_installer_subvolume_tree(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            top = Path(temp_dir) / "btrfs_top"
            root_subvolume = top / "debian_gnome" / "@"
            root_subvolume.mkdir(parents=True)
            with (
                patch.object(installer, "MOUNT_ROOT", Path(temp_dir)),
                patch.object(installer, "verify_existing_installation_pool"),
                patch.object(
                    installer.subprocess,
                    "run",
                    return_value=subprocess.CompletedProcess(["btrfs"], 0, "", ""),
                ),
                patch.object(installer.os.path, "ismount", return_value=True),
                patch.object(installer, "run") as run,
            ):
                installer.create_btrfs_subvolumes(
                    "/dev/nvme0n1p3",
                    [installer.DISTROS["3"]],
                    additive=True,
                )

        created_subvolumes = [
            call.args[0][3]
            for call in run.call_args_list
            if call.args[0][:3] == ["btrfs", "subvolume", "create"]
        ]
        self.assertNotIn(str(root_subvolume), created_subvolumes)
        self.assertIn(str(root_subvolume.parent / "@home"), created_subvolumes)

    def test_add_mode_refuses_to_overwrite_a_recognizable_installation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            top = Path(temp_dir)
            root_subvolume = top / "debian_gnome" / "@"
            (root_subvolume / "etc").mkdir(parents=True)
            (root_subvolume / "etc" / "debian_version").touch()
            (root_subvolume / "etc" / "passwd").write_text(
                "root:x:0:0:root:/root:/bin/bash\nuser:x:1000:1000::/home/user:/bin/bash\n"
            )
            with (
                patch.object(
                    installer.subprocess,
                    "run",
                    return_value=subprocess.CompletedProcess(["btrfs"], 0, "", ""),
                ),
                self.assertRaisesRegex(SystemExit, "already installed"),
            ):
                installer.validate_resumable_install_targets(top, [installer.DISTROS["3"]])

    def test_add_mode_resumes_base_install_before_uid1000_user_creation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            top = Path(temp_dir)
            root_subvolume = top / "fedora_gnome" / "@"
            (root_subvolume / "etc").mkdir(parents=True)
            (root_subvolume / "etc" / "fedora-release").touch()
            (root_subvolume / "etc" / "passwd").write_text("root:x:0:0:root:/root:/bin/bash\n")
            with patch.object(
                installer.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(["btrfs"], 0, "", ""),
            ):
                installer.validate_resumable_install_targets(top, [installer.DISTROS["2"]])

    def test_add_mode_recognizes_interrupted_distrobox_setup_as_resumable(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            top = Path(temp_dir)
            root_subvolume = top / "fedora_gnome" / "@"
            metadata = root_subvolume / "etc" / "multiboot"
            metadata.mkdir(parents=True)
            (root_subvolume / "etc" / "fedora-release").touch()
            (root_subvolume / "etc" / "passwd").write_text(
                "root:x:0:0:root:/root:/bin/bash\nalesh:x:1000:1000::/home/alesh:/bin/bash\n"
            )
            (metadata / "os-id").write_text("fedora_gnome\n")
            (metadata / "initial-user").write_text("alesh\n")
            with patch.object(
                installer.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(["btrfs"], 0, "", ""),
            ):
                installer.validate_resumable_install_targets(top, [installer.DISTROS["2"]])

    def test_bootstrap_resumes_after_distrobox_setup_failure(self):
        distro = installer.DISTROS["2"]
        username = "alesh"
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / distro["id"]
            metadata = target / "etc" / "multiboot"
            metadata.mkdir(parents=True)
            (target / "etc" / "fedora-release").touch()
            (target / "etc" / "passwd").write_text(
                f"root:x:0:0:root:/root:/bin/bash\n{username}:x:1000:1000::/home/{username}:/bin/bash\n"
            )
            (metadata / "os-id").write_text(f"{distro['id']}\n")
            (metadata / "initial-user").write_text(f"{username}\n")
            (target / "boot").mkdir()
            (target / "boot" / "vmlinuz-6.0.0").touch()
            (target / "boot" / "initramfs-6.0.0.img").touch()
            with (
                patch.object(installer, "MOUNT_ROOT", Path(temp_dir)),
                patch.object(installer, "get_arch_spec", return_value={"efi_suffix": "x64"}),
                patch.object(installer, "run") as run,
                patch.object(installer, "configure_distrobox") as configure,
            ):
                entry = installer._bootstrap_distro(
                    "/dev/efi",
                    "/dev/boot",
                    "/dev/btrfs",
                    distro,
                    {"username": username},
                    {},
                    installer.FONT_POLICY_ALTERNATIVES,
                    False,
                    False,
                )

        configure.assert_called_once_with(target, distro, "/dev/btrfs", username)
        self.assertEqual(entry["kernel"], "/vmlinuz-6.0.0")
        self.assertEqual(entry["initrd"], "/initramfs-6.0.0.img")
        self.assertEqual(run.call_args_list[-1], call(["umount", "-R", str(target)]))

    def test_configure_distrobox_copies_workspace_launcher(self):
        distro = installer.DISTROS["2"]
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            (target / "etc").mkdir()
            (target / "etc" / "fstab").write_text("")
            with patch.object(installer.subprocess, "check_output", return_value="btrfs-uuid"):
                installer.configure_distrobox(target, distro, "/dev/nvme1n1p3", "alesh")

            source = Path(installer.__file__).resolve().with_name("multiboot_distrobox.sh")
            installed = target / "usr" / "local" / "bin" / "multiboot-distrobox"
            self.assertEqual(installed.read_bytes(), source.read_bytes())
            if os.name != "nt":
                self.assertTrue(installed.stat().st_mode & 0o111)

    def test_rpmfusion_release_rpms_are_installed_without_enabling_conflicting_repos(self):
        packages = ["https://example.test/free.rpm", "https://example.test/nonfree.rpm"]
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            key_dir = target / "usr" / "share" / "distribution-gpg-keys" / "rpmfusion"
            key_dir.mkdir(parents=True)
            for key_name in installer.RPMFUSION_GPG_KEY_FILES:
                (key_dir / key_name).touch()
            with (
                patch.object(installer, "run") as run,
                patch.object(installer, "chroot_run") as chroot_run,
            ):
                installer.install_fedora_rpmfusion_repositories(target, "x86_64", packages)

        run.assert_called_once_with(
            [
                "dnf",
                "-y",
                "--use-host-config",
                f"--installroot={target.as_posix()}",
                "--forcearch=x86_64",
                "--disablerepo=*",
                "--setopt=localpkg_gpgcheck=1",
                "install",
                *packages,
            ]
        )
        self.assertEqual(
            chroot_run.call_args_list,
            [
                call(
                    target,
                    [
                        "rpmkeys",
                        "--import",
                        f"/usr/share/distribution-gpg-keys/rpmfusion/{key_name}",
                    ],
                )
                for key_name in installer.RPMFUSION_GPG_KEY_FILES
            ],
        )

    def test_rpmfusion_release_rpms_fail_if_trusted_signing_keys_are_missing(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                patch.object(installer, "run") as run,
                self.assertRaisesRegex(FileNotFoundError, "Trusted RPM Fusion signing key"),
            ):
                installer.install_fedora_rpmfusion_repositories(
                    Path(temp_dir),
                    "aarch64",
                    ["https://example.test/free.rpm"],
                )

        run.assert_not_called()

    def test_missing_rpmfusion_release_aliases_are_copied_from_packaged_keys(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            key_dir = target / "usr" / "share" / "pki" / "rpm-gpg"
            key_dir.mkdir(parents=True)
            for repository in ("free", "nonfree"):
                key = key_dir / f"RPM-GPG-KEY-rpmfusion-{repository}-fedora-2020"
                key.write_bytes(f"{repository} signing key".encode())

            installer.ensure_fedora_rpmfusion_gpg_keys(target, "45")

            for repository in ("free", "nonfree"):
                source = key_dir / f"RPM-GPG-KEY-rpmfusion-{repository}-fedora-2020"
                alias = key_dir / f"RPM-GPG-KEY-rpmfusion-{repository}-fedora-45"
                self.assertEqual(alias.read_bytes(), source.read_bytes())

    def test_missing_rpmfusion_signing_key_fails_without_weakening_verification(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(RuntimeError, "RPM Fusion GPG key is missing"):
                installer.ensure_fedora_rpmfusion_gpg_keys(Path(temp_dir), "45")

    def test_rpmfusion_appstream_install_uses_host_visible_installroot_keys(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            key_dir = target / "usr" / "share" / "pki" / "rpm-gpg"
            key_dir.mkdir(parents=True)
            repo_dir = target / "etc" / "yum.repos.d"
            repo_dir.mkdir(parents=True)
            (repo_dir / "rpmfusion.repo").write_text(
                "[rpmfusion-free]\nenabled=1\n"
                "[rpmfusion-free-updates]\nenabled=1\n"
                "[rpmfusion-nonfree]\nenabled=1\n"
                "[rpmfusion-nonfree-updates]\nenabled=1\n"
                "[unrelated-repo]\nenabled=1\n"
            )
            dnf5_repo_dir = target / "usr" / "share" / "dnf5" / "repos.d"
            dnf5_repo_dir.mkdir(parents=True)
            (dnf5_repo_dir / "rpmfusion.repo").write_text("[rpmfusion-free-updates-testing]\nenabled=1\n")
            key_paths = [
                key_dir / f"RPM-GPG-KEY-rpmfusion-{repository}-fedora-45"
                for repository in ("free", "nonfree")
            ]
            for key_path in key_paths:
                key_path.write_text("RPM Fusion public key\n")

            with patch.object(installer, "run") as run:
                installer.install_rpmfusion_appstream_data(target, "x86_64", "45", ["--setopt=cachedir=/cache"])

        command = run.call_args.args[0]
        self.assertIn(f"--setopt=rpmfusion-free.gpgkey={key_paths[0].resolve().as_uri()}", command)
        self.assertIn(f"--setopt=rpmfusion-free-updates.gpgkey={key_paths[0].resolve().as_uri()}", command)
        self.assertIn(f"--setopt=rpmfusion-free-updates-testing.gpgkey={key_paths[0].resolve().as_uri()}", command)
        self.assertIn(f"--setopt=rpmfusion-nonfree.gpgkey={key_paths[1].resolve().as_uri()}", command)
        self.assertIn(f"--setopt=rpmfusion-nonfree-updates.gpgkey={key_paths[1].resolve().as_uri()}", command)
        self.assertFalse(any("unrelated-repo" in argument for argument in command))
        self.assertEqual(command[0:3], ["dnf", "-y", f"--installroot={target.as_posix()}"])
        self.assertIn("rpmfusion-free-appstream-data", command)

    def test_rpmfusion_appstream_install_fails_if_key_file_is_missing(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(FileNotFoundError, "RPM Fusion GPG key is missing"):
                installer.install_rpmfusion_appstream_data(Path(temp_dir), "x86_64", "45", [])

    def test_fedora_h264_install_failure_warns_without_aborting(self):
        target = Path("/target")
        output = io.StringIO()
        with (
            patch.object(
                installer,
                "chroot_run",
                side_effect=[
                    subprocess.CompletedProcess(["rpm"], 1, "", ""),
                    subprocess.CompletedProcess(["rpm"], 0, "", ""),
                    subprocess.CompletedProcess(["dnf"], 1, "", ""),
                ],
            ) as chroot_run,
            redirect_stdout(output),
        ):
            installer.enable_fedora_firefox_h264(target)

        self.assertEqual(
            chroot_run.call_args_list[-1],
            call(
                target,
                ["dnf", "-y", "--setopt=retries=1", "swap", "ffmpeg-free", "ffmpeg", "--allowerasing"],
                check=False,
            ),
        )
        self.assertIn("continuing without full Fedora H.264 support", output.getvalue())

    def test_microsoft_font_prerequisite_failure_warns_and_cleans_cached_rpm(self):
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "target"
            rpm_cache_path = Path(temp_dir) / installer.MSTTCORE_FONTS_RPM_NAME
            rpm_cache_path.write_bytes(b"verified rpm")
            with (
                patch.object(
                    installer,
                    "chroot_run",
                    return_value=subprocess.CompletedProcess(["dnf"], 1, "", ""),
                ) as chroot_run,
                redirect_stdout(output),
            ):
                installer.install_fedora_microsoft_fonts(target, rpm_cache_path)

            self.assertFalse(target.joinpath("var", "tmp", installer.MSTTCORE_FONTS_RPM_NAME).exists())
            self.assertIn("continuing without Microsoft fonts", output.getvalue())

        chroot_run.assert_called_once_with(
            target,
            [
                "dnf",
                "-y",
                "--setopt=retries=1",
                "install",
                "cabextract",
                "curl",
                "fontconfig",
                "xorg-x11-font-utils",
            ],
            check=False,
        )

    def test_microsoft_font_package_failure_warns_and_cleans_cached_rpm(self):
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "target"
            rpm_cache_path = Path(temp_dir) / installer.MSTTCORE_FONTS_RPM_NAME
            rpm_cache_path.write_bytes(b"verified rpm")
            with (
                patch.object(
                    installer,
                    "chroot_run",
                    side_effect=[
                        subprocess.CompletedProcess(["dnf"], 0, "", ""),
                        subprocess.CompletedProcess(["rpm"], 1, "", ""),
                    ],
                ) as chroot_run,
                redirect_stdout(output),
            ):
                installer.install_fedora_microsoft_fonts(target, rpm_cache_path)

            self.assertFalse(target.joinpath("var", "tmp", installer.MSTTCORE_FONTS_RPM_NAME).exists())
            self.assertIn("continuing without them", output.getvalue())

        self.assertEqual(
            chroot_run.call_args_list[-1],
            call(
                target,
                [
                    "rpm",
                    "--nosignature",
                    "--nodigest",
                    "-Uvh",
                    f"/var/tmp/{installer.MSTTCORE_FONTS_RPM_NAME}",
                ],
                check=False,
            ),
        )

    @unittest.skipIf(os.name == "nt", "POSIX resolver symlinks are unavailable on Windows")
    def test_chroot_env_uses_host_dns_and_restores_target_resolver_symlink(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            host_resolver = Path(temp_dir) / "host-resolv.conf"
            host_resolver.write_text("nameserver 192.0.2.53\n")
            target = Path(temp_dir) / "target"
            target_resolver = target / "etc" / "resolv.conf"
            target_resolver.parent.mkdir(parents=True)
            target_resolver.symlink_to("/run/systemd/resolve/stub-resolv.conf")

            with patch.object(installer, "HOST_RESOLV_CONF", host_resolver), patch.object(installer, "run"):
                with installer.chroot_env(target, mount_run=False, mount_efivars=False):
                    self.assertFalse(target_resolver.is_symlink())
                    self.assertEqual(target_resolver.read_text(), "nameserver 192.0.2.53\n")

            self.assertTrue(target_resolver.is_symlink())
            self.assertEqual(os.readlink(target_resolver), "/run/systemd/resolve/stub-resolv.conf")

    def test_chroot_env_restores_regular_target_resolver(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            host_resolver = Path(temp_dir) / "host-resolv.conf"
            host_resolver.write_text("nameserver 192.0.2.53\n")
            target = Path(temp_dir) / "target"
            target_resolver = target / "etc" / "resolv.conf"
            target_resolver.parent.mkdir(parents=True)
            target_resolver.write_text("nameserver 192.0.2.54\n")
            target_resolver.chmod(0o600)

            with patch.object(installer, "HOST_RESOLV_CONF", host_resolver), patch.object(installer, "run"):
                with installer.chroot_env(target, mount_run=False, mount_efivars=False):
                    self.assertEqual(target_resolver.read_text(), "nameserver 192.0.2.53\n")

            self.assertEqual(target_resolver.read_text(), "nameserver 192.0.2.54\n")
            if os.name != "nt":
                self.assertEqual(target_resolver.stat().st_mode & 0o777, 0o600)

    def test_flathub_remote_failure_warns_without_aborting(self):
        output = io.StringIO()
        target = Path("/target")
        with (
            patch.object(installer, "chroot_env", return_value=nullcontext()),
            patch.object(
                installer,
                "chroot_run",
                return_value=subprocess.CompletedProcess(["flatpak"], 1, "", ""),
            ) as chroot_run,
            redirect_stdout(output),
        ):
            installer.configure_flathub(target)

        self.assertIn("Could not add the Flathub remote", output.getvalue())
        self.assertEqual(chroot_run.call_args.kwargs, {"check": False})

    def test_debian_bootstrap_creates_grub_config_directory(self):
        distro = installer.DISTROS["3"]
        events = []
        arch = {
            "efi_suffix": "x64",
            "family": "amd64",
            "debian_arch": "amd64",
            "debian_qemu_pkg": "qemu-system-x86",
            "debian_efi_pkg": "grub-efi-amd64",
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / distro["id"]
            stale_swap = target / "swap" / f"swapfile_{distro['id']}"
            stale_swap.parent.mkdir(parents=True)
            stale_swap.touch()
            with ExitStack() as stack:
                stack.enter_context(patch.object(installer, "MOUNT_ROOT", Path(temp_dir)))
                stack.enter_context(patch.object(installer, "get_arch_spec", return_value=arch))
                stack.enter_context(
                    patch.object(installer, "prepare_target_package_cache", return_value=Path(temp_dir) / "cache")
                )
                stack.enter_context(patch.object(installer, "run"))
                stack.enter_context(patch.object(installer, "apply_debian_overlay"))
                stack.enter_context(patch.object(installer, "chroot_env", return_value=nullcontext()))
                stack.enter_context(
                    patch.object(
                        installer,
                        "available_debian_packages",
                        side_effect=lambda _target, candidates: (
                            list(candidates)
                            if candidates == installer.DEBIAN_VMWARE_TOOLS_PACKAGES
                            else []
                        ),
                    )
                )
                chroot_run = stack.enter_context(
                    patch.object(
                        installer,
                        "chroot_run",
                        side_effect=lambda *_args, **_kwargs: (
                            events.append("chroot") or subprocess.CompletedProcess([], 0)
                        ),
                    )
                )
                stack.enter_context(
                    patch.object(
                        installer,
                        "create_distro_swapfile",
                        side_effect=lambda *_args, **_kwargs: events.append("swap"),
                    )
                )
                stack.enter_context(
                    patch.object(installer, "generate_fstab", side_effect=lambda *_args: events.append("fstab"))
                )
                stack.enter_context(
                    patch.object(installer, "configure_post_chroot", side_effect=lambda *_args: events.append("post"))
                )
                for helper in (
                    "enable_debian_mozilla_repository",
                    "replace_debian_firefox_esr",
                    "configure_snapd",
                    "configure_flathub",
                    "configure_font_substitutions",
                    "configure_distrobox",
                    "get_distro_boot_entry",
                ):
                    stack.enter_context(patch.object(installer, helper))

                installer._bootstrap_distro(
                    "/dev/efi",
                    "/dev/boot",
                    "/dev/btrfs",
                    distro,
                    {"username": "dev"},
                    {},
                    installer.FONT_POLICY_ALTERNATIVES,
                    False,
                    False,
                )

            self.assertTrue((target / "boot" / "grub").is_dir())
            self.assertFalse(stale_swap.exists())
            self.assertLess(events.index("chroot"), events.index("swap"))
            self.assertLess(events.index("post"), events.index("swap"))
            self.assertLess(events.index("swap"), events.index("fstab"))
            debian_install = next(
                call.args[1]
                for call in chroot_run.call_args_list
                if len(call.args) > 1 and "apt-get" in call.args[1] and "install" in call.args[1]
            )
            self.assertIn("open-vm-tools-desktop", debian_install)

    def test_fedora_bootstrap_installs_rpmfusion_repositories(self):
        distro = next(item for item in installer.DISTROS.values() if item["type"] == "fedora")
        packages = [
            "https://example.test/rpmfusion-free-release-45.noarch.rpm",
            "https://example.test/rpmfusion-nonfree-release-45.noarch.rpm",
        ]
        arch = {
            "efi_suffix": "x64",
            "family": "amd64",
            "fedora_arch": "x86_64",
            "fedora_efi_pkg": "shim-x64",
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            target_root = Path(temp_dir) / distro["id"]
            package_cache = Path(temp_dir) / "cache"
            with ExitStack() as stack:
                stack.enter_context(patch.object(installer, "MOUNT_ROOT", Path(temp_dir)))
                stack.enter_context(patch.object(installer, "get_arch_spec", return_value=arch))
                stack.enter_context(patch.object(installer, "prepare_target_package_cache", return_value=package_cache))
                stack.enter_context(patch.object(installer, "get_rpmfusion_release_packages", return_value=packages))
                stack.enter_context(patch.object(installer, "chroot_env", return_value=nullcontext()))
                run = stack.enter_context(patch.object(installer, "run"))
                install_repos = stack.enter_context(patch.object(installer, "install_fedora_rpmfusion_repositories"))
                ensure_keys = stack.enter_context(patch.object(installer, "ensure_fedora_rpmfusion_gpg_keys"))
                for helper in (
                    "install_fedora_starship",
                    "configure_fedora_dnf",
                    "ensure_fedora_zram",
                    "install_fedora_amd_gpu_support",
                    "install_rpmfusion_appstream_data",
                    "enable_fedora_firefox_h264",
                    "create_distro_swapfile",
                    "configure_snapd",
                    "configure_flathub",
                    "configure_font_substitutions",
                    "chroot_run",
                    "generate_fstab",
                    "configure_post_chroot",
                    "configure_distrobox",
                ):
                    stack.enter_context(patch.object(installer, helper))
                installer._bootstrap_distro(
                    "/dev/efi",
                    "/dev/boot",
                    "/dev/btrfs",
                    distro,
                    {"username": "dev"},
                    {},
                    installer.FONT_POLICY_ALTERNATIVES,
                    False,
                    False,
                )

        install_repos.assert_called_once_with(target_root, "x86_64", packages)
        ensure_keys.assert_called_once_with(target_root, "45")
        base_dnf_command = next(call.args[0] for call in run.call_args_list if call.args[0][0] == "dnf")
        for package in packages:
            self.assertNotIn(package, base_dnf_command)
        self.assertIn("polkit", base_dnf_command)
        self.assertIn("polkit-pkla-compat", base_dnf_command)
        self.assertIn("distribution-gpg-keys", base_dnf_command)

    def test_fedora_starship_binaries_are_verified_and_installed_atomically(self):
        archive_buffer = io.BytesIO()
        with tarfile.open(fileobj=archive_buffer, mode="w:gz") as archive:
            content = b"starship binary"
            member = tarfile.TarInfo("starship")
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))

        with tempfile.TemporaryDirectory() as temp_dir:
            def cache_release(_url, destination, _sha256):
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(archive_buffer.getvalue())

            assets = (
                (
                    "x86_64",
                    "x86_64-unknown-linux-gnu",
                    installer.STARSHIP_X86_64_URL,
                    installer.STARSHIP_X86_64_SHA256,
                ),
                (
                    "aarch64",
                    "aarch64-unknown-linux-musl",
                    installer.STARSHIP_AARCH64_URL,
                    installer.STARSHIP_AARCH64_SHA256,
                ),
            )
            for architecture, target_triple, url, sha256 in assets:
                with self.subTest(architecture=architecture):
                    arch_dir = Path(temp_dir) / architecture
                    cache_dir = arch_dir / "cache"
                    target = arch_dir / "target"
                    with (
                        patch.object(installer, "CACHE_DIR", cache_dir),
                        patch.object(
                            installer,
                            "download_verified_file",
                            side_effect=cache_release,
                        ) as download,
                    ):
                        installer.install_fedora_starship(target, architecture)

                    starship = target / "usr" / "local" / "bin" / "starship"
                    self.assertEqual(starship.read_bytes(), b"starship binary")
                    if os.name != "nt":
                        self.assertTrue(starship.stat().st_mode & 0o111)
                    download.assert_called_once_with(
                        url,
                        cache_dir / f"starship-v{installer.STARSHIP_VERSION}-{target_triple}.tar.gz",
                        sha256,
                    )

    def test_fedora_starship_is_optional_on_unsupported_architectures(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.object(installer, "download_verified_file") as download:
                installer.install_fedora_starship(Path(temp_dir), "s390x")

        download.assert_not_called()

    def test_failed_bootstrap_cleans_stale_and_partial_mounts(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "debian_gnome"
            with (
                patch.object(installer, "MOUNT_ROOT", Path(temp_dir)),
                patch.object(installer, "unmount_target_mounts") as cleanup,
                patch.object(installer, "_bootstrap_distro", side_effect=RuntimeError("bootstrap failed")),
                self.assertRaisesRegex(RuntimeError, "bootstrap failed"),
            ):
                installer.bootstrap_distro(
                    "/dev/efi",
                    "/dev/boot",
                    "/dev/btrfs",
                    installer.DISTROS["3"],
                    {},
                    {},
                    installer.FONT_POLICY_ALTERNATIVES,
                    False,
                    False,
                )

        self.assertEqual(cleanup.call_args_list, [call(target), call(target)])

    def test_stale_target_mounts_are_recursively_unmounted(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "debian_gnome"
            target.mkdir()
            with (
                patch.object(
                    installer,
                    "mounted_targets_under",
                    side_effect=[[target / "dev"], []],
                ),
                patch.object(installer, "run") as run,
            ):
                installer.unmount_target_mounts(target)

        run.assert_called_once_with(["umount", "-R", str(target)])

    def test_add_mode_never_wipes_or_recreates_partitions(self):
        config = {
            "device": "/dev/nvme0n1",
            "targets": ["debian_gnome"],
            "username": "dev",
            "user_password": "user",
            "root_password": "root",
            "mok_password": "mok",
            "install_mode": "add",
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "install.json"
            config_path.write_text(json.dumps(config))
            with (
                patch.object(installer, "get_effective_uid", return_value=0),
                patch.object(Path, "is_block_device", return_value=True),
                patch.object(installer, "prepare_installer_cache"),
                patch.object(installer, "preflight_check"),
                patch.object(
                    installer,
                    "existing_fedora_partitions",
                    return_value=("/dev/nvme0n1p1", "/dev/nvme0n1p2", "/dev/nvme0n1p3", {}),
                ),
                patch.object(installer, "validate_existing_installation_pool"),
                patch.object(installer, "grow_btrfs_partition_if_safe", return_value=False),
                patch.object(
                    installer,
                    "generate_local_mok",
                    return_value={"key": Path("/mok.key"), "crt": Path("/mok.crt"), "der": Path("/mok.der")},
                ),
                patch.object(installer, "mok_certificate_is_enrolled", return_value=True),
                patch.object(installer, "create_btrfs_subvolumes") as create_subvolumes,
                patch.object(installer, "bootstrap_distro", return_value={"distro": installer.DISTROS["3"]}),
                patch.object(installer, "setup_refind_and_shim") as setup_refind,
                patch.object(installer, "check_and_wipe_disk") as wipe_disk,
                patch.object(installer, "create_partitions") as create_partitions,
            ):
                installer.main(["--config-json", str(config_path)])

        wipe_disk.assert_not_called()
        create_partitions.assert_not_called()
        create_subvolumes.assert_called_once_with(
            "/dev/nvme0n1p3",
            [installer.DISTROS["3"]],
            additive=True,
            grow_filesystem=True,
        )
        self.assertTrue(setup_refind.call_args.kwargs["additive"])

    def test_maintenance_resolves_efi_and_boot_from_the_selected_btrfs_disk(self):
        with (
            patch.object(
                multiboot_maint.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(["blkid"], 0, "", ""),
            ),
            patch("builtins.input", return_value="/dev/nvme0n1p3"),
            patch.object(multiboot_maint.subprocess, "check_output", return_value="nvme0n1"),
            patch.object(
                installer,
                "existing_fedora_partitions",
                return_value=("/dev/nvme0n1p1", "/dev/nvme0n1p2", "/dev/nvme0n1p3", {}),
            ),
        ):
            partitions = multiboot_maint.find_partitions()

        self.assertEqual(partitions, ("/dev/nvme0n1p1", "/dev/nvme0n1p2", "/dev/nvme0n1p3"))

    def test_maintenance_accepts_the_selected_whole_disk(self):
        with (
            patch.object(
                multiboot_maint.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(["blkid"], 0, "", ""),
            ),
            patch("builtins.input", return_value="/dev/nvme1n1"),
            patch.object(multiboot_maint.subprocess, "check_output", return_value="") as get_parent,
            patch.object(
                installer,
                "existing_fedora_partitions",
                return_value=("/dev/nvme1n1p1", "/dev/nvme1n1p2", "/dev/nvme1n1p3", {}),
            ) as detect_partitions,
        ):
            partitions = multiboot_maint.find_partitions()

        get_parent.assert_called_once_with(["lsblk", "-dn", "-o", "PKNAME", "/dev/nvme1n1"], text=True)
        detect_partitions.assert_called_once_with("/dev/nvme1n1")
        self.assertEqual(partitions, ("/dev/nvme1n1p1", "/dev/nvme1n1p2", "/dev/nvme1n1p3"))

    def test_refind_sync_copies_only_latest_non_rescue_fedora_kernel_pair(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            pool_mount = root / "pool"
            debian_boot = pool_mount / "debian_gnome" / "@" / "boot"
            debian_boot.mkdir(parents=True)
            (debian_boot / "vmlinuz-6.12.2").touch()
            (debian_boot / "initrd.img-6.12.2").touch()
            efi_mount = root / "efi"
            boot_mount = root / "boot"
            boot_mount.mkdir()
            for name in (
                "vmlinuz-6.12.2",
                "initramfs-6.12.2.img",
                "vmlinuz-6.11.8",
                "initramfs-6.11.8.img",
                "vmlinuz-0-rescue-machineid",
                "initramfs-0-rescue-machineid.img",
            ):
                (boot_mount / name).write_bytes(name.encode())

            fedora_efi = efi_mount / "EFI" / "refind" / "fedora"
            fedora_efi.mkdir(parents=True)
            for name in (
                "vmlinuz-6.11.8",
                "initramfs-6.11.8.img",
                "initramfs-0-rescue-old.img",
            ):
                (fedora_efi / name).write_bytes(b"old")

            with (
                patch.object(multiboot_maint, "POOL_MNT", pool_mount),
                patch.object(multiboot_maint, "EFI_MNT", efi_mount),
                patch.object(multiboot_maint, "BOOT_MNT", boot_mount),
                patch.object(
                    multiboot_maint,
                    "list_installed_os_folders",
                    return_value=["fedora_gnome", "debian_gnome"],
                ),
                patch.object(multiboot_maint, "build_existing_android_refind_stanza", return_value=""),
                patch.object(multiboot_maint.subprocess, "check_output", return_value="test-uuid\n"),
                patch.object(
                    multiboot_maint,
                    "get_iommu_kernel_options",
                    return_value="intel_iommu=on iommu=pt",
                ),
                patch.object(multiboot_maint, "run"),
            ):
                multiboot_maint.sync_refind_kernels(
                    "/dev/efi",
                    "/dev/boot",
                    "/dev/btrfs",
                    windows_devices=[],
                    external_refind=[],
                )

            self.assertEqual(
                {path.name for path in fedora_efi.iterdir()},
                {"vmlinuz-6.12.2", "initramfs-6.12.2.img"},
            )
            refind_conf = (efi_mount / "EFI" / "refind" / "refind.conf").read_text()
            self.assertIn("/EFI/refind/fedora/vmlinuz-6.12.2", refind_conf)
            self.assertIn("/EFI/refind/fedora/initramfs-6.12.2.img", refind_conf)
            self.assertIn("icon /EFI/refind/icons/os_fedora.png", refind_conf)
            self.assertIn("icon /EFI/refind/icons/os_debian.png", refind_conf)
            debian_entry = refind_conf.split('menuentry "Debian GNOME (Secure Boot)" {', 1)[1].split("\n}", 1)[0]
            fedora_entry = refind_conf.split('menuentry "Fedora GNOME (Secure Boot)" {', 1)[1].split("\n}", 1)[0]
            self.assertNotIn("iommu=", debian_entry)
            self.assertIn("iommu=pt", fedora_entry)
            self.assertNotIn("rescue", refind_conf)

    def test_alpine_refind_sync_uses_distro_icon(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            pool_mount = root / "pool"
            alpine_root = pool_mount / "alpine_sway" / "@"
            (alpine_root / "boot").mkdir(parents=True)
            (alpine_root / "boot" / "vmlinuz-lts").touch()
            (alpine_root / "boot" / "initramfs-lts").touch()
            efi_mount = root / "efi"

            with (
                patch.object(multiboot_maint, "POOL_MNT", pool_mount),
                patch.object(multiboot_maint, "EFI_MNT", efi_mount),
                patch.object(multiboot_maint, "BOOT_MNT", root / "boot"),
                patch.object(multiboot_maint, "list_installed_os_folders", return_value=["alpine_sway"]),
                patch.object(multiboot_maint, "build_existing_android_refind_stanza", return_value=""),
                patch.object(multiboot_maint.subprocess, "check_output", return_value="test-uuid\n"),
                patch.object(multiboot_maint, "run"),
                patch.object(multiboot_maint.installer, "chroot_env", return_value=nullcontext()),
                patch.object(multiboot_maint.installer, "chroot_run") as chroot_run,
                patch.object(multiboot_maint, "ensure_alpine_kernel_signed", return_value=True),
                patch.object(multiboot_maint, "ensure_alpine_kernel_update_hook"),
            ):
                multiboot_maint.sync_refind_kernels(
                    "/dev/efi",
                    "",
                    "/dev/btrfs",
                    windows_devices=[],
                    external_refind=[],
                )

            chroot_run.assert_called_once_with(alpine_root, ["/sbin/apk", "add", "shadow-login"])
            refind_conf = (efi_mount / "EFI" / "refind" / "refind.conf").read_text()
            self.assertIn("icon /EFI/refind/icons/os_alpine.png", refind_conf)

    def test_alpine_refind_sync_skips_secure_boot_entry_when_mok_is_unavailable(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            pool_mount = root / "pool"
            alpine_root = pool_mount / "alpine_sway" / "@"
            (alpine_root / "boot").mkdir(parents=True)
            (alpine_root / "boot" / "vmlinuz-lts").touch()
            (alpine_root / "boot" / "initramfs-lts").touch()
            efi_mount = root / "efi"
            cache_mok = root / "cache" / "mok"

            with (
                patch.object(multiboot_maint, "POOL_MNT", pool_mount),
                patch.object(multiboot_maint, "EFI_MNT", efi_mount),
                patch.object(multiboot_maint, "BOOT_MNT", root / "boot"),
                patch.object(multiboot_maint, "list_installed_os_folders", return_value=["alpine_sway"]),
                patch.object(multiboot_maint, "build_existing_android_refind_stanza", return_value=""),
                patch.object(multiboot_maint.subprocess, "check_output", return_value="test-uuid\n"),
                patch.object(multiboot_maint, "run"),
                patch.object(multiboot_maint.installer, "MOK_DIR", cache_mok),
                patch.object(multiboot_maint.installer, "chroot_env", return_value=nullcontext()),
                patch.object(multiboot_maint, "ensure_alpine_kernel_update_hook") as install_hook,
            ):
                multiboot_maint.sync_refind_kernels(
                    "/dev/efi",
                    "",
                    "/dev/btrfs",
                    windows_devices=[],
                    external_refind=[],
                )

            refind_conf = (efi_mount / "EFI" / "refind" / "refind.conf").read_text()
            self.assertNotIn("Alpine Sway", refind_conf)
            install_hook.assert_not_called()

    def test_alpine_refind_sync_restores_matching_mok_from_sibling_distro(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            pool_mount = root / "pool"
            alpine_root = pool_mount / "alpine_sway" / "@"
            kernel = alpine_root / "boot" / "vmlinuz-lts"
            kernel.parent.mkdir(parents=True)
            kernel.touch()
            sibling_mok = pool_mount / "fedora_kde" / "@" / "etc" / "secureboot-mok"
            sibling_mok.mkdir(parents=True)
            for name in ("MOK.key", "MOK.crt", "MOK.der"):
                (sibling_mok / name).write_text(name)

            def verify_candidate(command, **kwargs):
                cert_path = Path(command[2])
                return subprocess.CompletedProcess(command, int(cert_path not in (sibling_mok / "MOK.crt", alpine_root / "etc" / "secureboot-mok" / "MOK.crt")), "", "")

            with (
                patch.object(multiboot_maint.installer, "MOK_DIR", root / "cache" / "mok"),
                patch.object(multiboot_maint.shutil, "which", return_value="/usr/bin/sbverify"),
                patch.object(multiboot_maint.subprocess, "run", side_effect=verify_candidate),
            ):
                self.assertTrue(multiboot_maint.ensure_alpine_kernel_signed(alpine_root, kernel))

            recovered_mok = alpine_root / "etc" / "secureboot-mok"
            for name in ("MOK.key", "MOK.crt", "MOK.der"):
                self.assertEqual((recovered_mok / name).read_text(), name)
            self.assertEqual((recovered_mok / "MOK.key").stat().st_mode & 0o777, 0o600)

    def test_alpine_recovers_enrolled_mok_to_sign_an_unsigned_kernel(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            alpine_root = root / "pool" / "alpine_sway" / "@"
            kernel = alpine_root / "boot" / "vmlinuz-lts"
            kernel.parent.mkdir(parents=True)
            kernel.touch()
            cache_mok = root / "cache" / "mok"
            cache_mok.mkdir(parents=True)
            (cache_mok / "MOK.key").write_text("private key")
            (cache_mok / "MOK.crt").write_text("PEM certificate")
            (cache_mok / "MOK.der").write_bytes(b"DER certificate")
            signed = False

            def run_verification(command, **kwargs):
                nonlocal signed
                if command[0] == "sbverify":
                    return subprocess.CompletedProcess(command, 0 if signed else 1, "", "")
                if command[0] == "openssl":
                    return subprocess.CompletedProcess(command, 0, b"DER certificate", b"")
                if command[0] == "mokutil":
                    return subprocess.CompletedProcess(command, 0, "MOK is enrolled", "")
                raise AssertionError(f"Unexpected command: {command}")

            def sign_kernel(*_args):
                nonlocal signed
                signed = True

            with (
                patch.object(multiboot_maint.installer, "MOK_DIR", cache_mok),
                patch.object(multiboot_maint.shutil, "which", return_value="/usr/bin/tool"),
                patch.object(multiboot_maint.subprocess, "run", side_effect=run_verification),
                patch.object(multiboot_maint.installer, "sign_alpine_kernel", side_effect=sign_kernel) as sign,
            ):
                self.assertTrue(multiboot_maint.ensure_alpine_kernel_signed(alpine_root, kernel))

            recovered_mok = alpine_root / "etc" / "secureboot-mok"
            self.assertEqual((recovered_mok / "MOK.key").read_text(), "private key")
            self.assertEqual((recovered_mok / "MOK.der").read_bytes(), b"DER certificate")
            self.assertEqual((recovered_mok / "MOK.key").stat().st_mode & 0o777, 0o600)
            sign.assert_called_once_with(kernel, recovered_mok / "MOK.key", recovered_mok / "MOK.crt")

    def test_maintenance_import_replaces_alpine_mok_and_resigns_kernel(self):
            with tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                alpine_root = root / "alpine_sway" / "@"
                mok_dir = alpine_root / "etc" / "secureboot-mok"
                mok_dir.mkdir(parents=True)
                (mok_dir / "MOK.key").write_text("old key")
                (mok_dir / "MOK.crt").write_text("old cert")
                (mok_dir / "MOK.der").write_bytes(b"old der")
                kernel = alpine_root / "boot" / "vmlinuz-lts"
                kernel.parent.mkdir(parents=True)
                kernel.touch()

                imported_dir = root / "imported"
                imported_dir.mkdir()
                imported_mok = {}
                for name in ("MOK.key", "MOK.crt", "MOK.der"):
                    path = imported_dir / name
                    path.write_bytes(f"new {name}".encode())
                    imported_mok[{"MOK.key": "key", "MOK.crt": "crt", "MOK.der": "der"}[name]] = path

                with (
                    patch.object(multiboot_maint.shutil, "which", return_value="/usr/bin/sbverify"),
                    patch.object(
                        multiboot_maint.subprocess,
                        "run",
                        side_effect=[
                            subprocess.CompletedProcess(["sbverify"], 1, "", ""),
                            subprocess.CompletedProcess(["sbverify"], 0, "", ""),
                        ],
                    ),
                    patch.object(multiboot_maint.installer, "sign_alpine_kernel") as sign,
                    redirect_stdout(io.StringIO()),
                ):
                    self.assertTrue(multiboot_maint.ensure_alpine_kernel_signed(alpine_root, kernel, imported_mok))

                self.assertEqual((mok_dir / "MOK.der").read_bytes(), b"new MOK.der")
                self.assertEqual((mok_dir / "MOK.key").stat().st_mode & 0o777, 0o600)
                sign.assert_called_once_with(kernel, mok_dir / "MOK.key", mok_dir / "MOK.crt")

    def test_alpine_does_not_sign_with_an_unenrolled_recovery_mok(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            alpine_root = root / "pool" / "alpine_sway" / "@"
            kernel = alpine_root / "boot" / "vmlinuz-lts"
            kernel.parent.mkdir(parents=True)
            kernel.touch()
            cache_mok = root / "cache" / "mok"
            cache_mok.mkdir(parents=True)
            for name in ("MOK.key", "MOK.crt"):
                (cache_mok / name).write_text(name)
            (cache_mok / "MOK.der").write_bytes(b"DER certificate")

            def run_verification(command, **kwargs):
                if command[0] == "sbverify":
                    return subprocess.CompletedProcess(command, 1, "", "")
                if command[0] == "openssl":
                    return subprocess.CompletedProcess(command, 0, b"DER certificate", b"")
                if command[0] == "mokutil":
                    return subprocess.CompletedProcess(command, 1, "MOK is not enrolled", "")
                raise AssertionError(f"Unexpected command: {command}")

            with (
                patch.object(multiboot_maint.installer, "MOK_DIR", cache_mok),
                patch.object(multiboot_maint.shutil, "which", return_value="/usr/bin/tool"),
                patch.object(multiboot_maint.subprocess, "run", side_effect=run_verification),
                patch.object(multiboot_maint.installer, "sign_alpine_kernel") as sign,
            ):
                self.assertFalse(multiboot_maint.ensure_alpine_kernel_signed(alpine_root, kernel))

            sign.assert_not_called()
            self.assertFalse((alpine_root / "etc" / "secureboot-mok").exists())

    def test_existing_installation_verification_recognizes_fedora_and_installer_pools(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            top = Path(temp_dir)
            (top / "root" / "etc").mkdir(parents=True)
            (top / "root" / "etc" / "fedora-release").touch()
            installer.verify_existing_installation_pool(top)

            (top / "root").rename(top / "fedora_kde")
            (top / "fedora_kde" / "@").mkdir()
            (top / "fedora_kde" / "@" / "etc").mkdir()
            (top / "fedora_kde" / "@" / "etc" / "fedora-release").touch()
            installer.verify_existing_installation_pool(top)

            (top / "fedora_kde").rename(top / "debian_gnome")
            (top / "debian_gnome" / "@" / "etc" / "os-release").touch()
            installer.verify_existing_installation_pool(top)


if __name__ == "__main__":
    unittest.main()
