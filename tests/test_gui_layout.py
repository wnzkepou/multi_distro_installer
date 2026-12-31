import importlib.util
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


if __name__ == "__main__":
    unittest.main()
