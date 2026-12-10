from __future__ import annotations

from pathlib import Path

from PyQt6.QtWidgets import QFileDialog, QFormLayout, QLineEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget

from gui.worker import CommandRunner


class KvmView(QWidget):
    def __init__(self, runner: CommandRunner, script_path: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)  # type: ignore[arg-type]
        self.runner = runner
        self.script_path = script_path
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.iso = QLineEdit()
        browse = QPushButton("Browse...")
        browse.clicked.connect(self._browse)
        form.addRow("Windows 11 ISO:", self.iso)
        form.addRow("", browse)
        self.disk_size = QSpinBox()
        self.disk_size.setRange(40, 2048)
        self.disk_size.setValue(80)
        self.disk_size.setSuffix(" GiB")
        form.addRow("Disk:", self.disk_size)
        layout.addLayout(form)
        provision = QPushButton("Provision Windows 11 VM")
        provision.clicked.connect(self._provision)
        register = QPushButton("Register existing VM")
        register.clicked.connect(lambda: self.runner.run_script(self.script_path, ["--register-only"], elevate=True))
        layout.addWidget(provision)
        layout.addWidget(register)
        layout.addStretch()

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select Windows 11 ISO", "", "ISO files (*.iso)")
        if path:
            self.iso.setText(path)

    def _provision(self) -> None:
        if not Path(self.iso.text()).is_file():
            return
        self.runner.run_script(
            self.script_path,
            ["--iso", self.iso.text(), "--disk-gb", str(self.disk_size.value())],
            elevate=True,
        )
