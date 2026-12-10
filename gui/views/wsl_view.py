from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from PyQt6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from gui.worker import CommandRunner
from multiboot_common import DISTROS


class WslView(QWidget):
    def __init__(self, runner: CommandRunner, script_path: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)  # type: ignore[arg-type]
        self.runner = runner
        self.script_path = script_path
        self.checks: dict[str, QCheckBox] = {}
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.root = QLineEdit(str(Path.home() / "WSL"))
        self.helper = QLineEdit()
        self.username = QLineEdit("dev")
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.rootfs_directory = QLineEdit()
        self.android_source = QLineEdit()
        self.wsa_exe = QLineEdit(r"C:\Program Files\WSA-Next\WSA-Next.exe")
        form.addRow("WSL root:", self.root)
        form.addRow("Helper distro:", self.helper)
        form.addRow("Username:", self.username)
        form.addRow("Password:", self.password)
        form.addRow("Rootfs directory:", self.rootfs_directory)
        form.addRow("Android source:", self.android_source)
        form.addRow("WSA-Next.exe:", self.wsa_exe)
        layout.addLayout(form)
        for distro in DISTROS.values():
            checkbox = QCheckBox(distro["name"])
            self.checks[distro["id"]] = checkbox
            layout.addWidget(checkbox)
        browse = QPushButton("Browse Android source...")
        browse.clicked.connect(self._browse_android)
        layout.addWidget(browse)
        install = QPushButton("Install selected WSL/WSA targets")
        install.clicked.connect(self._install)
        layout.addWidget(install)
        layout.addStretch()

    def _browse_android(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Select WSA Android source")
        if directory:
            self.android_source.setText(directory)

    def _install(self) -> None:
        selected = [name for name, checkbox in self.checks.items() if checkbox.isChecked()]
        linux_selected = [name for name in selected if name != "android_aosp"]
        if linux_selected and not self.rootfs_directory.text():
            return
        if not selected or not self.password.text():
            return
        rootfs_mappings = [f"{name}={Path(self.rootfs_directory.text()) / f'{name}.tar'}" for name in linux_selected]
        payload = {
            "root": self.root.text(),
            "distro": selected,
            "rootfs": rootfs_mappings,
            "username": self.username.text(),
            "password": self.password.text(),
            "helper_distro": self.helper.text() or None,
            "android_source": self.android_source.text() or None,
            "wsa_next_exe": self.wsa_exe.text(),
            "force": False,
        }
        descriptor, config_path = tempfile.mkstemp(prefix="wsl_spec_", suffix=".json")
        config = Path(config_path)
        os.chmod(config, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        self.runner.run_script(
            self.script_path,
            ["--config-json", str(config)],
            elevate=False,
            cleanup_paths=[config],
        )
