from __future__ import annotations

from PyQt6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from gui.worker import CommandRunner


class MaintenanceView(QWidget):
    def __init__(
        self,
        runner: CommandRunner,
        script_path: str,
        *,
        actions: tuple[tuple[str, list[str]], ...] | None = None,
        swap_resize_action: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)  # type: ignore[arg-type]
        self.runner = runner
        self.script_path = script_path
        layout = QVBoxLayout(self)
        actions = actions or (
            ("Inspect pool", ["--action", "1"]),
            ("Detect systems & sync rEFInd", ["--action", "4"]),
            ("Set up Distrobox", ["--action", "14"]),
        )
        self.mok_import_dir: QLineEdit | None = None
        self.mok_backup_dir: QLineEdit | None = None
        self.mok_backup_button: QPushButton | None = None
        if any(arguments[:2] == ["--action", "4"] for _, arguments in actions):
            mok_form = QFormLayout()
            import_row = QHBoxLayout()
            mok_import_dir = QLineEdit()
            mok_import_dir.setPlaceholderText("Directory containing MOK.key, MOK.crt, and MOK.der")
            self.mok_import_dir = mok_import_dir
            import_row.addWidget(mok_import_dir)
            browse = QPushButton("Import folder...")
            browse.clicked.connect(self._pick_mok_directory)
            import_row.addWidget(browse)
            mok_form.addRow("MOK for Alpine signing:", import_row)
            backup_row = QHBoxLayout()
            mok_backup_dir = QLineEdit()
            mok_backup_dir.setPlaceholderText("Optional; backup destination must already exist")
            self.mok_backup_dir = mok_backup_dir
            backup_row.addWidget(mok_backup_dir)
            backup_button = QPushButton("Backup folder...")
            backup_button.clicked.connect(self._pick_mok_backup_directory)
            self.mok_backup_button = backup_button
            backup_row.addWidget(backup_button)
            mok_form.addRow("Backup imported MOK:", backup_row)
            mok_import_dir.textChanged.connect(self._update_mok_backup_state)
            self._update_mok_backup_state()
            layout.addLayout(mok_form)
        row = QHBoxLayout()
        for label, arguments in actions:
            button = QPushButton(label)
            button.clicked.connect(lambda _checked=False, value=arguments: self._run(value))
            row.addWidget(button)
        if swap_resize_action:
            button = QPushButton("Resize swapfiles")
            button.clicked.connect(self._resize_swapfiles)
            row.addWidget(button)
        layout.addLayout(row)
        layout.addStretch()

    def _resize_swapfiles(self) -> None:
        size, accepted = QInputDialog.getInt(
            self,
            "Resize swapfiles",
            "New swapfile size for all installed distros (GiB; 0 disables swapfiles):",
            value=8,
            min=0,
            max=2_147_483_647,
        )
        if accepted:
            self._run(["--action", "21", "--swap-size-gib", str(size)])

    def _pick_mok_directory(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Select MOK key directory")
        if directory and self.mok_import_dir is not None:
            self.mok_import_dir.setText(directory)

    def _pick_mok_backup_directory(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Select MOK backup directory")
        if directory and self.mok_backup_dir is not None:
            self.mok_backup_dir.setText(directory)

    def _update_mok_backup_state(self) -> None:
        enabled = self.mok_import_dir is not None and bool(self.mok_import_dir.text().strip())
        if self.mok_backup_dir is not None:
            self.mok_backup_dir.setEnabled(enabled)
        if self.mok_backup_button is not None:
            self.mok_backup_button.setEnabled(enabled)

    def _run(self, arguments: list[str]) -> None:
        command_arguments = list(arguments)
        if command_arguments[:2] == ["--action", "4"]:
            import_dir = self.mok_import_dir.text().strip() if self.mok_import_dir is not None else ""
            backup_dir = self.mok_backup_dir.text().strip() if self.mok_backup_dir is not None else ""
            if backup_dir and not import_dir:
                QMessageBox.warning(self, "MOK import required", "Choose an imported MOK before selecting a backup folder.")
                return
            if import_dir:
                command_arguments.extend(["--mok-import-dir", import_dir])
                if backup_dir:
                    command_arguments.extend(["--mok-backup-dir", backup_dir])
        self.runner.run_script(self.script_path, command_arguments, elevate=True)
