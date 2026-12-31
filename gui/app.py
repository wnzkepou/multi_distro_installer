from __future__ import annotations

import sys
from pathlib import Path

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPlainTextEdit,
    QProgressBar,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from gui.theme import DARK_STYLE
from gui.views.installer_view import FreshInstallerView
from gui.views.kvm_view import KvmView
from gui.views.maint_view import MaintenanceView
from gui.views.wsl_view import WslView
from gui.worker import CommandRunner


class MainWindow(QMainWindow):
    def __init__(self, repository_root: Path | None = None) -> None:
        super().__init__()
        root = repository_root or Path(__file__).resolve().parents[1]
        self.setWindowTitle("Multi-Distro Installer & Provisioner")
        self.resize(1100, 720)
        self.runner = CommandRunner(self)

        central = QWidget()
        self.setCentralWidget(central)
        layout = QHBoxLayout(central)
        self.navigation = QListWidget()
        self.navigation.setFixedWidth(210)
        self.pages = QStackedWidget()

        if sys.platform == "win32":
            sections = (
                ("WSL2 / WSA-Next", WslView(self.runner, str(root / "wsl_multi_distro_installer.py"))),
                (
                    "WSL2 Maintenance",
                    MaintenanceView(
                        self.runner,
                        str(root / "wsl_maint.py"),
                        actions=(
                            ("List distributions", ["list"]),
                            ("Mount shared disks", ["mount"]),
                            ("Unmount shared disks", ["unmount"]),
                        ),
                    ),
                ),
            )
        else:
            sections = (
                ("Fresh Installer", FreshInstallerView(self.runner, str(root / "multi_distro_installer.py"))),
                (
                    "Pool & Maintenance",
                    MaintenanceView(
                        self.runner,
                        str(root / "multiboot_maint.py"),
                        swap_resize_action=True,
                    ),
                ),
                ("Windows 10/11 KVM", KvmView(self.runner, str(root / "win11_vm.py"))),
            )

        for label, page in sections:
            item = QListWidgetItem(label)
            item.setSizeHint(QSize(0, self.navigation.fontMetrics().height() + 24))
            self.navigation.addItem(item)
            self.pages.addWidget(page)
        self.navigation.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.navigation.setCurrentRow(0)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.console = QPlainTextEdit()
        self.console.setReadOnly(True)
        self.console.setFont(QFont("Monospace", 10))
        self.runner.output_received.connect(self._append_log)
        self.runner.progress_changed.connect(self.progress.setValue)
        self.runner.finished.connect(lambda _code: self.progress.setValue(100))

        right = QSplitter(Qt.Orientation.Vertical)
        right.addWidget(self.pages)
        log_container = QWidget()
        log_layout = QVBoxLayout(log_container)
        log_layout.addWidget(self.progress)
        log_layout.addWidget(self.console)
        right.addWidget(log_container)
        right.setSizes([500, 220])
        layout.addWidget(self.navigation)
        layout.addWidget(right)

    def _append_log(self, text: str) -> None:
        cursor = self.console.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.console.setTextCursor(cursor)
        self.console.insertPlainText(text)
        self.console.ensureCursorVisible()


def main() -> int:
    app = QApplication(sys.argv)
    app.setStyleSheet(DARK_STYLE)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
