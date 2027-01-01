from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from gui.worker import CommandRunner
from multiboot_common import DISTROS
from multi_distro_installer import (
    discover_existing_installation_disks,
    discover_installed_distro_ids,
    mok_enrollment_password_required,
    validate_mok_backup_directory,
)


class FreshInstallerView(QWidget):
    def __init__(self, runner: CommandRunner, script_path: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)  # type: ignore[arg-type]
        self.runner = runner
        self.script_path = script_path
        self.os_checks: dict[str, QCheckBox] = {}
        self.installed_distro_ids: set[str] | None = set()
        self.additive_target_error = ""
        self.mok_enrollment_required = self._mok_enrollment_password_required()
        self._build_ui()
        self.refresh_drives()
        self.drive_combo.currentIndexChanged.connect(self._on_target_drive_changed)
        self.mok_import_dir.textChanged.connect(self._refresh_mok_state)
        for field in (
            self.android_source,
            self.username,
            self.user_password,
            self.root_password,
            self.mok_password,
            self.mok_backup_dir,
        ):
            field.textChanged.connect(self._update_dynamic_sections)
        self._update_dynamic_sections()

    @staticmethod
    def _mok_enrollment_password_required() -> bool:
        try:
            return mok_enrollment_password_required()
        except OSError as exc:
            print(f"Warning: Could not determine whether the local MOK is enrolled: {exc}")
            return True

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget()
        layout = QVBoxLayout(container)

        mode_group = QGroupBox("1. Installation Mode")
        mode_layout = QVBoxLayout(mode_group)
        self.install_mode = QComboBox()
        self.install_mode.addItem("Fresh install (erase target drive)", "wipe")
        self.install_mode.addItem("Add systems to existing Btrfs pool", "add")
        self.install_mode.currentIndexChanged.connect(self._on_install_mode_changed)
        mode_layout.addWidget(self.install_mode)
        layout.addWidget(mode_group)

        drive_group = QGroupBox("2. Target Block Device")
        drive_row = QHBoxLayout(drive_group)
        self.drive_combo = QComboBox()
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.refresh_drives)
        drive_row.addWidget(self.drive_combo, stretch=1)
        drive_row.addWidget(refresh)
        layout.addWidget(drive_group)

        os_group = QGroupBox("3. Target Operating Systems")
        os_grid = QGridLayout(os_group)
        for index, distro in enumerate(DISTROS.values()):
            checkbox = QCheckBox(f"{distro['name']} ({distro['id']})")
            checkbox.toggled.connect(self._update_dynamic_sections)
            self.os_checks[distro["id"]] = checkbox
            os_grid.addWidget(checkbox, index // 2, index % 2)
        self.additive_target_status = QLabel()
        self.additive_target_status.setWordWrap(True)
        os_grid.addWidget(self.additive_target_status, (len(DISTROS) + 1) // 2, 0, 1, 2)
        layout.addWidget(os_group)

        self.android_group = QGroupBox("4. Android Image & Userdata")
        android_form = QFormLayout(self.android_group)
        source_row = QHBoxLayout()
        self.android_source = QLineEdit()
        self.android_source.setPlaceholderText("Image directory, fastboot ZIP, OTA ZIP, or tar archive")
        folder_button = QPushButton("Folder...")
        file_button = QPushButton("Archive...")
        folder_button.clicked.connect(self._pick_android_directory)
        file_button.clicked.connect(self._pick_android_file)
        source_row.addWidget(self.android_source)
        source_row.addWidget(folder_button)
        source_row.addWidget(file_button)
        self.userdata_size = QSpinBox()
        self.userdata_size.setRange(16, 2048)
        self.userdata_size.setValue(32)
        self.userdata_size.setSuffix(" GiB")
        android_form.addRow("Source:", source_row)
        android_form.addRow("Userdata:", self.userdata_size)
        self.android_group.setVisible(False)
        layout.addWidget(self.android_group)

        options_group = QGroupBox("5. Graphics & Fonts")
        options_layout = QVBoxLayout(options_group)
        self.rocm_runtime = QCheckBox("Install optional ROCm runtime")
        self.rocm_dev = QCheckBox("Install ROCm development tools")
        self.rocm_dev.setEnabled(False)
        self.rocm_runtime.toggled.connect(self.rocm_dev.setEnabled)
        self.microsoft_fonts = QCheckBox("Install Microsoft core fonts (accepts Microsoft's EULA)")
        options_layout.addWidget(self.rocm_runtime)
        options_layout.addWidget(self.rocm_dev)
        options_layout.addWidget(self.microsoft_fonts)
        layout.addWidget(options_group)

        self.credentials_group = QGroupBox("6. Credentials")
        credentials = QFormLayout(self.credentials_group)
        self.username = QLineEdit("dev")
        self.user_password = QLineEdit()
        self.user_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.root_password = QLineEdit()
        self.root_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.mok_password = QLineEdit()
        self.mok_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.mok_password_label = QLabel("MOK enrollment password:")
        self.mok_import_dir = QLineEdit()
        self.mok_import_dir.setPlaceholderText("Directory containing MOK.key, MOK.crt, and MOK.der")
        import_row = QHBoxLayout()
        import_row.addWidget(self.mok_import_dir)
        self.mok_import_button = QPushButton("Import folder...")
        self.mok_import_button.clicked.connect(self._pick_mok_import_directory)
        import_row.addWidget(self.mok_import_button)
        self.mok_backup_dir = QLineEdit()
        self.mok_backup_dir.setPlaceholderText("Existing folder; backups are never overwritten")
        backup_row = QHBoxLayout()
        backup_row.addWidget(self.mok_backup_dir)
        self.mok_backup_button = QPushButton("Backup folder...")
        self.mok_backup_button.clicked.connect(self._pick_mok_backup_directory)
        backup_row.addWidget(self.mok_backup_button)
        credentials.addRow("Linux username:", self.username)
        credentials.addRow("User password:", self.user_password)
        credentials.addRow("Root password:", self.root_password)
        credentials.addRow("Import MOK key set:", import_row)
        credentials.addRow("Backup selected MOK:", backup_row)
        credentials.addRow(self.mok_password_label, self.mok_password)
        layout.addWidget(self.credentials_group)

        self.install_button = QPushButton("Wipe Target Drive & Install")
        self.install_button.setStyleSheet("background: #b91c1c; color: white; font-weight: bold; padding: 10px;")
        self.install_button.clicked.connect(self._start_install)
        layout.addWidget(self.install_button)
        layout.addStretch()

        scroll.setWidget(container)
        outer.addWidget(scroll)

    def refresh_drives(self) -> None:
        drive_signals = self.drive_combo.blockSignals(True)
        mode_signals = self.install_mode.blockSignals(True)
        self.drive_combo.clear()
        self.install_mode.setCurrentIndex(self.install_mode.findData("wipe"))
        windows_disks: dict[str, str] = {}
        try:
            from multiboot_maint import discover_windows_installations

            for installation in discover_windows_installations():
                disk = str(installation.get("disk", "")).strip()
                version = str(installation.get("version", "")).strip()
                if disk:
                    windows_disks[disk] = version
        except (OSError, RuntimeError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
            print(f"Warning: Could not detect Windows block devices: {exc}")

        try:
            existing_install_disks = set(discover_existing_installation_disks())
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
            print(f"Warning: Could not detect existing Btrfs installations: {exc}")
            existing_install_disks = set()

        existing_pool_indices: list[int] = []
        try:
            output = subprocess.check_output(
                ["lsblk", "-J", "-o", "NAME,SIZE,MODEL,TYPE,RO,MOUNTPOINTS"],
                text=True,
            )
            for device in json.loads(output).get("blockdevices", []):
                if device.get("type") != "disk" or device.get("ro"):
                    continue
                path = f"/dev/{device['name']}"
                mounts = [mount for mount in device.get("mountpoints") or [] if mount]
                warning = f" [MOUNTED: {', '.join(mounts)}]" if mounts else ""
                model = (device.get("model") or "Unknown model").strip()
                version = windows_disks.get(path)
                if version in ("10", "11"):
                    windows_label = f" [WINDOWS {version}]"
                elif path in windows_disks:
                    windows_label = " [WINDOWS]"
                else:
                    windows_label = ""
                pool_label = " [EXISTING BTRFS INSTALLATION]" if path in existing_install_disks else ""
                index = self.drive_combo.count()
                self.drive_combo.addItem(
                    f"{path} — {device.get('size', '?')} ({model}){warning}{windows_label}{pool_label}",
                    path,
                )
                if path in existing_install_disks:
                    existing_pool_indices.append(index)
                if path in windows_disks:
                    self.drive_combo.setItemData(index, QColor("#b91c1c"), Qt.ItemDataRole.BackgroundRole)
                    self.drive_combo.setItemData(index, QColor("#ffffff"), Qt.ItemDataRole.ForegroundRole)

            if len(existing_pool_indices) == 1:
                self.drive_combo.setCurrentIndex(existing_pool_indices[0])
                self.install_mode.setCurrentIndex(self.install_mode.findData("add"))
            elif len(existing_pool_indices) > 1:
                self.drive_combo.setCurrentIndex(-1)
                self.install_mode.setCurrentIndex(self.install_mode.findData("add"))
        except (OSError, subprocess.CalledProcessError, json.JSONDecodeError) as exc:
            self.drive_combo.addItem(f"Drive scan failed: {exc}", "")
        self.drive_combo.blockSignals(drive_signals)
        self.install_mode.blockSignals(mode_signals)
        self._refresh_additive_targets()
        self._update_dynamic_sections()

    def _pick_mok_import_directory(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Select MOK key directory")
        if directory:
            self.mok_import_dir.setText(directory)

    def _pick_mok_backup_directory(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Select MOK backup directory")
        if directory:
            self.mok_backup_dir.setText(directory)

    def _pick_android_directory(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Select Android image directory")
        if directory:
            self.android_source.setText(directory)

    def _pick_android_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Android archive",
            "",
            "Android archives (*.zip *.tar *.tgz *.tar.gz *.tar.zst);;All files (*)",
        )
        if path:
            self.android_source.setText(path)

    def _refresh_mok_state(self) -> None:
        value = self.mok_import_dir.text().strip()
        try:
            import_dir = Path(value).expanduser() if value else None
            self.mok_enrollment_required = mok_enrollment_password_required(import_dir)
            self.mok_import_dir.setToolTip("")
        except (OSError, RuntimeError, ValueError) as exc:
            self.mok_enrollment_required = True
            self.mok_import_dir.setToolTip(f"The selected MOK could not be validated: {exc}")
        self._update_dynamic_sections()

    def _on_install_mode_changed(self) -> None:
        self._refresh_additive_targets()
        self._update_dynamic_sections()

    def _on_target_drive_changed(self) -> None:
        self._refresh_additive_targets()
        self._update_dynamic_sections()

    def _refresh_additive_targets(self) -> None:
        if self.install_mode.currentData() != "add":
            self.installed_distro_ids = set()
            self.additive_target_error = ""
            return
        device = self.drive_combo.currentData()
        if not device:
            self.installed_distro_ids = None
            self.additive_target_error = "Select a disk and verify its existing Btrfs pool before choosing systems."
            return
        try:
            self.installed_distro_ids = discover_installed_distro_ids(str(device))
            self.additive_target_error = ""
        except (OSError, RuntimeError, subprocess.SubprocessError, SystemExit, ValueError, json.JSONDecodeError) as exc:
            self.installed_distro_ids = None
            self.additive_target_error = f"Could not safely inspect installed systems: {exc}"
            print(f"Warning: {self.additive_target_error}")

    def _wipe_inputs_valid(self, selected: list[str]) -> bool:
        if not self.drive_combo.currentData() or not selected:
            return False

        has_linux = any(name != "android_aosp" for name in selected)
        if has_linux:
            username = self.username.text().strip()
            if not username or username == "root" or not username.isalnum() or not username.islower():
                return False
            if any(len(value.strip()) <= 3 for value in (self.user_password.text(), self.root_password.text())):
                return False

        if self.mok_enrollment_required and len(self.mok_password.text().strip()) <= 3:
            return False

        import_dir = self.mok_import_dir.text().strip()
        if import_dir and self.mok_import_dir.toolTip():
            return False

        backup_dir = self.mok_backup_dir.text().strip()
        if backup_dir:
            try:
                validate_mok_backup_directory(Path(backup_dir).expanduser())
            except (OSError, RuntimeError, ValueError):
                return False

        if "android_aosp" in selected:
            try:
                if not Path(self.android_source.text().strip()).exists():
                    return False
            except (OSError, ValueError):
                return False

        return True

    def _update_dynamic_sections(self) -> None:
        adding = self.install_mode.currentData() == "add"
        for distro in DISTROS.values():
            checkbox = self.os_checks[distro["id"]]
            unsupported = adding and distro["type"] == "android"
            already_installed = adding and self.installed_distro_ids is not None and distro["id"] in self.installed_distro_ids
            inspection_failed = adding and self.installed_distro_ids is None and not unsupported
            if unsupported and checkbox.isChecked():
                checkbox.setChecked(False)
            if already_installed and checkbox.isChecked():
                checkbox.setChecked(False)
            checkbox.setEnabled(not unsupported and not already_installed and not inspection_failed)
            checkbox.setToolTip(
                "Android requires new GPT partitions; existing partitions are preserved in additive mode."
                if unsupported
                else (
                    "This system is already installed in the selected pool."
                    if already_installed
                    else (
                        "Installed systems could not be inspected; target selection is disabled for safety."
                        if inspection_failed
                        else ""
                    )
                )
            )
        self.additive_target_status.setVisible(adding)
        self.additive_target_status.setText(
            self.additive_target_error
            if adding and self.additive_target_error
            else (
                "Already installed systems are disabled."
                if adding and self.installed_distro_ids is not None
                else ""
            )
        )

        selected = [name for name, checkbox in self.os_checks.items() if checkbox.isChecked()]
        has_targets = bool(selected)
        has_android = "android_aosp" in selected
        has_linux = any(name != "android_aosp" for name in selected)
        self.android_group.setVisible(has_android)
        self.credentials_group.setEnabled(has_linux or not selected)
        if has_android and not has_linux:
            self.credentials_group.setEnabled(True)
            self.username.setEnabled(False)
            self.user_password.setEnabled(False)
            self.root_password.setEnabled(False)
        else:
            self.username.setEnabled(True)
            self.user_password.setEnabled(True)
            self.root_password.setEnabled(True)
        self.mok_password.setEnabled(has_targets and self.mok_enrollment_required)
        self.mok_password_label.setEnabled(has_targets and self.mok_enrollment_required)
        self.mok_import_dir.setEnabled(has_targets)
        self.mok_import_button.setEnabled(has_targets)
        self.mok_backup_dir.setEnabled(has_targets)
        self.mok_backup_button.setEnabled(has_targets)
        mok_tooltip = (
            "Set a temporary password only when this MOK needs to be enrolled on reboot."
            if self.mok_enrollment_required
            else "The selected MOK is already enrolled; no enrollment password is needed."
        )
        if not has_targets:
            mok_tooltip = "Select at least one system before choosing MOK options."
        self.mok_password.setToolTip(mok_tooltip)
        self.mok_password_label.setToolTip(mok_tooltip)
        self.mok_backup_dir.setToolTip(
            "Backs up the selected key set to a new protected subdirectory; existing backups are not overwritten."
        )
        if adding:
            self.install_button.setText("Add Systems (Preserve Existing Partitions)")
            self.install_button.setStyleSheet("background: #166534; color: white; font-weight: bold; padding: 10px;")
        else:
            self.install_button.setText("Wipe Target Drive & Install")
            color = "#166534" if self._wipe_inputs_valid(selected) else "#b91c1c"
            self.install_button.setStyleSheet(f"background: {color}; color: white; font-weight: bold; padding: 10px;")
        self.install_button.setEnabled(not adding or self.installed_distro_ids is not None)

    def _start_install(self) -> None:
        device = self.drive_combo.currentData()
        selected = [name for name, checkbox in self.os_checks.items() if checkbox.isChecked()]
        has_linux = any(name != "android_aosp" for name in selected)
        if not device or not selected:
            QMessageBox.warning(self, "Missing input", "Select a target disk and at least one system.")
            return
        if self.install_mode.currentData() == "add" and self.installed_distro_ids is None:
            QMessageBox.warning(self, "Pool inspection failed", self.additive_target_error)
            return
        if "android_aosp" in selected and not Path(self.android_source.text().strip()).exists():
            QMessageBox.warning(self, "Invalid Android source", "Select a valid Android image directory or archive.")
            return
        if (self.mok_enrollment_required and not self.mok_password.text()) or (
            has_linux and (not self.username.text() or not self.user_password.text() or not self.root_password.text())
        ):
            QMessageBox.warning(self, "Missing credentials", "Fill in all required password fields.")
            return

        adding = self.install_mode.currentData() == "add"
        confirmation_title = "Confirm additive installation" if adding else "Confirm disk wipe"
        confirmation_message = (
            f"No partitions on {device} will be formatted or moved. The Btrfs partition may grow only into "
            "directly adjacent unallocated space. Existing data and subvolumes are preserved; Fedora targets "
            "may add or update kernel files on the shared /boot partition. A rEFInd boot entry will be added.\n"
            f"Type {device} to continue:"
            if adding
            else f"All data on {device} will be erased.\nType {device} to continue:"
        )
        confirmation, accepted = QInputDialog.getText(
            self,
            confirmation_title,
            confirmation_message,
        )
        if not accepted or confirmation.strip() != device:
            return

        payload = {
            "device": device,
            "targets": selected,
            "install_mode": "add" if adding else "wipe",
            "username": self.username.text().strip(),
            "user_password": self.user_password.text(),
            "root_password": self.root_password.text(),
            "mok_password": self.mok_password.text(),
            "mok_import_dir": self.mok_import_dir.text().strip(),
            "mok_backup_dir": self.mok_backup_dir.text().strip() if self.mok_backup_dir.isEnabled() else "",
            "rocm_runtime": self.rocm_runtime.isChecked(),
            "rocm_dev": self.rocm_dev.isChecked() and self.rocm_runtime.isChecked(),
            "install_ms_fonts": self.microsoft_fonts.isChecked(),
            "android_source": self.android_source.text().strip() if "android_aosp" in selected else None,
            "android_userdata_gib": self.userdata_size.value() if "android_aosp" in selected else None,
        }
        descriptor, config_path = tempfile.mkstemp(prefix="multiboot_spec_", suffix=".json")
        config = Path(config_path)
        os.chmod(config, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        self.runner.run_script(
            self.script_path,
            ["--config-json", str(config)],
            elevate=True,
            cleanup_paths=[config],
        )
