from __future__ import annotations

from pathlib import Path

from PyQt6.QtWidgets import QComboBox, QFileDialog, QFormLayout, QLineEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget

from gui.worker import CommandRunner


class KvmView(QWidget):
    def __init__(self, runner: CommandRunner, script_path: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)  # type: ignore[arg-type]
        self.runner = runner
        self.script_path = script_path
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.iso = QLineEdit()
        self.windows_device = QLineEdit()
        browse = QPushButton("Browse...")
        browse.clicked.connect(self._browse)
        self.windows_version = QComboBox()
        self.windows_version.addItems(["Windows 10", "Windows 11"])
        self.windows_version.setCurrentIndex(1)
        self.windows_version.currentTextChanged.connect(self._update_version)
        form.addRow("Windows version:", self.windows_version)
        form.addRow("Windows ISO:", self.iso)
        form.addRow("", browse)
        form.addRow("Existing Windows GPT disk:", self.windows_device)
        self.pci_hostdevs = QLineEdit()
        self.pci_hostdevs.setPlaceholderText("0000:03:00.0, 0000:03:00.1")
        form.addRow("PCIe host devices:", self.pci_hostdevs)
        self.disk_size = QSpinBox()
        self.disk_size.setRange(40, 2048)
        self.disk_size.setValue(80)
        self.disk_size.setSuffix(" GiB")
        form.addRow("Disk:", self.disk_size)
        layout.addLayout(form)
        self.provision = QPushButton("Provision Windows 11 VM")
        self.provision.clicked.connect(self._provision)
        register = QPushButton("Register existing VM")
        register.clicked.connect(lambda: self.runner.run_script(self.script_path, ["--register-only"], elevate=True))
        layout.addWidget(self.provision)
        layout.addWidget(register)
        layout.addStretch()

    def _browse(self) -> None:
        version = self.windows_version.currentText()
        path, _ = QFileDialog.getOpenFileName(self, f"Select {version} ISO", "", "ISO files (*.iso)")
        if path:
            self.iso.setText(path)

    def _update_version(self, version: str) -> None:
        self.provision.setText(f"Provision {version} VM")

    def _provision(self) -> None:
        windows_device = self.windows_device.text().strip()
        if windows_device:
            source_args = ["--windows-device", windows_device]
        elif Path(self.iso.text()).is_file():
            source_args = ["--iso", self.iso.text(), "--disk-gb", str(self.disk_size.value())]
        else:
            return
        pci_args: list[str] = []
        for address in self.pci_hostdevs.text().split(","):
            address = address.strip()
            if address:
                pci_args.extend(["--pci-hostdev", address])
        self.runner.run_script(
            self.script_path,
            [
                "--windows-version",
                "10" if self.windows_version.currentIndex() == 0 else "11",
                *source_args,
                *pci_args,
            ],
            elevate=True,
        )
