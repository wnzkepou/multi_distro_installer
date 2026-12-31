import importlib.util
import os
import unittest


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


if __name__ == "__main__":
    unittest.main()
