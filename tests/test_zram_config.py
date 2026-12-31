import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import multi_distro_installer as installer


class ZramConfigurationTests(unittest.TestCase):
    def test_fedora_zram_is_half_of_memtotal_without_default_cap(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            with patch.object(installer, "chroot_run") as chroot_run:
                installer.configure_zram(target, "fedora")

            config = target / "etc" / "systemd" / "zram-generator.conf.d" / "99-multiboot.conf"
            self.assertEqual(config.read_text(), "[zram0]\nzram-size = ram / 2\n")
            chroot_run.assert_not_called()

    def test_debian_zram_is_50_percent(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            config = target / "etc" / "default" / "zramswap"
            config.parent.mkdir(parents=True)
            config.write_text("# existing setting\nPERCENT=25\n")

            with patch.object(installer, "chroot_run") as chroot_run:
                installer.configure_zram(target, "debian")

            self.assertEqual(config.read_text(), "# existing setting\nPERCENT=50\n")
            chroot_run.assert_called_once_with(target, ["systemctl", "enable", "zramswap.service"])

    def test_alpine_zram_uses_half_of_runtime_memtotal(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            with patch.object(installer, "chroot_run") as chroot_run:
                installer.configure_zram(target, "alpine")

            config = target / "etc" / "conf.d" / "zram-init"
            self.assertIn("size0=$(awk '/^MemTotal:/ {print int($2 / 2048)}' /proc/meminfo)", config.read_text())
            chroot_run.assert_called_once_with(target, ["rc-update", "add", "zram-init", "boot"])


if __name__ == "__main__":
    unittest.main()
