from __future__ import annotations

from PyQt6.QtWidgets import QHBoxLayout, QInputDialog, QPushButton, QVBoxLayout, QWidget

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

    def _run(self, arguments: list[str]) -> None:
        self.runner.run_script(self.script_path, arguments, elevate=True)
