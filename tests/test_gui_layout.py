import importlib.util
import json
import os
import unittest
from unittest.mock import Mock, patch


@unittest.skipUnless(importlib.util.find_spec("PyQt6"), "PyQt6 GUI dependency is not installed")
class GuiLayoutTests(unittest.TestCase):
    def test_navigation_rows_have_enough_height_and_do_not_overlap(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        from gui.app import MainWindow

        app = QApplication.instance() or QApplication([])
        window = MainWindow()
        window.show()
        app.processEvents()

        try:
            navigation = window.navigation
            rows = [navigation.visualItemRect(navigation.item(index)) for index in range(navigation.count())]

            self.assertTrue(
                all(row.height() >= navigation.fontMetrics().height() + 24 for row in rows),
                "navigation rows must account for font height and vertical padding",
            )
            self.assertTrue(
                all(rows[index].bottom() < rows[index + 1].top() for index in range(len(rows) - 1)),
                "navigation rows must not overlap",
            )
        finally:
            window.close()

    def test_swap_resize_button_passes_size_as_cli_argument(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        from gui.views.maint_view import MaintenanceView

        app = QApplication.instance() or QApplication([])
        runner = Mock()
        view = MaintenanceView(runner, "/tmp/multiboot_maint.py", swap_resize_action=True)
        with patch("gui.views.maint_view.QInputDialog.getInt", return_value=(0, True)):
            view._resize_swapfiles()

        runner.run_script.assert_called_once_with(
            "/tmp/multiboot_maint.py",
            ["--action", "21", "--swap-size-gib", "0"],
            elevate=True,
        )
        view.close()

    def test_existing_pool_preselects_disk_and_additive_mode(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        from gui.views.installer_view import FreshInstallerView

        app = QApplication.instance() or QApplication([])
        runner = Mock()
        lsblk = {
            "blockdevices": [
                {
                    "name": "nvme0n1",
                    "type": "disk",
                    "ro": False,
                    "size": "1T",
                    "model": "Test disk",
                    "mountpoints": [],
                }
            ]
        }
        with (
            patch("gui.views.installer_view.discover_existing_installation_disks", return_value=["/dev/nvme0n1"]),
            patch("multiboot_maint.discover_windows_installations", return_value=[]),
            patch("gui.views.installer_view.subprocess.check_output", return_value=json.dumps(lsblk)),
        ):
            view = FreshInstallerView(runner, "/tmp/multi_distro_installer.py")

        try:
            self.assertEqual(view.drive_combo.currentData(), "/dev/nvme0n1")
            self.assertEqual(view.install_mode.currentData(), "add")
            self.assertIn("EXISTING BTRFS INSTALLATION", view.drive_combo.currentText())
        finally:
            view.close()

    def test_mok_password_is_disabled_for_already_enrolled_key_in_add_mode(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        from gui.views.installer_view import FreshInstallerView

        app = QApplication.instance() or QApplication([])
        runner = Mock()
        lsblk = {
            "blockdevices": [
                {
                    "name": "nvme0n1",
                    "type": "disk",
                    "ro": False,
                    "size": "1T",
                    "model": "Test disk",
                    "mountpoints": [],
                }
            ]
        }
        with (
            patch(
                "gui.views.installer_view.mok_enrollment_password_required",
                return_value=False,
            ),
            patch("gui.views.installer_view.discover_existing_installation_disks", return_value=["/dev/nvme0n1"]),
            patch("multiboot_maint.discover_windows_installations", return_value=[]),
            patch("gui.views.installer_view.subprocess.check_output", return_value=json.dumps(lsblk)),
        ):
            view = FreshInstallerView(runner, "/tmp/multi_distro_installer.py")

        try:
            self.assertEqual(view.install_mode.currentData(), "add")
            self.assertFalse(view.mok_password.isEnabled())
            self.assertFalse(view.mok_password_label.isEnabled())
        finally:
            view.close()

    def test_mok_password_stays_enabled_when_enrollment_is_required(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        from gui.views.installer_view import FreshInstallerView

        app = QApplication.instance() or QApplication([])
        runner = Mock()
        lsblk = {
            "blockdevices": [
                {
                    "name": "nvme0n1",
                    "type": "disk",
                    "ro": False,
                    "size": "1T",
                    "model": "Test disk",
                    "mountpoints": [],
                }
            ]
        }
        with (
            patch("gui.views.installer_view.mok_enrollment_password_required", return_value=True),
            patch(
                "gui.views.installer_view.discover_existing_installation_disks",
                return_value=["/dev/nvme0n1"],
            ),
            patch("multiboot_maint.discover_windows_installations", return_value=[]),
            patch(
                "gui.views.installer_view.subprocess.check_output",
                return_value=json.dumps(lsblk),
            ),
        ):
            view = FreshInstallerView(runner, "/tmp/multi_distro_installer.py")

        try:
            self.assertEqual(view.install_mode.currentData(), "add")
            self.assertTrue(view.mok_password.isEnabled())
            self.assertTrue(view.mok_password_label.isEnabled())
        finally:
            view.close()

    def test_no_existing_pool_keeps_fresh_install_defaults(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        from gui.views.installer_view import FreshInstallerView

        app = QApplication.instance() or QApplication([])
        runner = Mock()
        lsblk = {
            "blockdevices": [
                {"name": "sda", "type": "disk", "ro": False, "size": "1T", "model": "First disk"},
                {"name": "sdb", "type": "disk", "ro": False, "size": "2T", "model": "Second disk"},
            ]
        }
        with (
            patch("gui.views.installer_view.discover_existing_installation_disks", return_value=[]),
            patch("multiboot_maint.discover_windows_installations", return_value=[]),
            patch("gui.views.installer_view.subprocess.check_output", return_value=json.dumps(lsblk)),
        ):
            view = FreshInstallerView(runner, "/tmp/multi_distro_installer.py")

        try:
            self.assertEqual(view.drive_combo.currentData(), "/dev/sda")
            self.assertEqual(view.install_mode.currentData(), "wipe")
        finally:
            view.close()

    def test_multiple_existing_pools_require_explicit_target_selection(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        from gui.views.installer_view import FreshInstallerView

        app = QApplication.instance() or QApplication([])
        runner = Mock()
        lsblk = {
            "blockdevices": [
                {"name": "sda", "type": "disk", "ro": False, "size": "1T", "model": "First disk"},
                {"name": "sdb", "type": "disk", "ro": False, "size": "2T", "model": "Second disk"},
            ]
        }
        with (
            patch(
                "gui.views.installer_view.discover_existing_installation_disks",
                return_value=["/dev/sda", "/dev/sdb"],
            ),
            patch("multiboot_maint.discover_windows_installations", return_value=[]),
            patch("gui.views.installer_view.subprocess.check_output", return_value=json.dumps(lsblk)),
        ):
            view = FreshInstallerView(runner, "/tmp/multi_distro_installer.py")

        try:
            self.assertIsNone(view.drive_combo.currentData())
            self.assertEqual(view.install_mode.currentData(), "add")
        finally:
            view.close()


if __name__ == "__main__":
    unittest.main()
