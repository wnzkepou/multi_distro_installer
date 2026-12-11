from __future__ import annotations

from PyQt6.QtWidgets import QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from gui.worker import CommandRunner


class MaintenanceView(QWidget):
    def __init__(
        self,
        runner: CommandRunner,
        script_path: str,
        *,
        actions: tuple[tuple[str, list[str]], ...] | None = None,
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
        layout.addLayout(row)
        layout.addStretch()

    def _run(self, arguments: list[str]) -> None:
        self.runner.run_script(self.script_path, arguments, elevate=True)
