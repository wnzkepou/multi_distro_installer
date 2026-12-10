from __future__ import annotations

import re
import sys
from pathlib import Path

from PyQt6.QtCore import QObject, QProcess, pyqtSignal

STEP_PATTERN = re.compile(r"\[STEP\s+(\d+)/(\d+)\]")


class CommandRunner(QObject):
    output_received = pyqtSignal(str)  # type: ignore[call-arg]
    progress_changed = pyqtSignal(int)  # type: ignore[call-arg]
    finished = pyqtSignal(int)  # type: ignore[call-arg]

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)  # type: ignore[arg-type]
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.readyReadStandardOutput.connect(self._handle_output)
        self.process.finished.connect(self._handle_finished)
        self.process.errorOccurred.connect(self._handle_error)
        self._cleanup_paths: list[Path] = []

    def run_script(
        self,
        script_path: str,
        args: list[str],
        *,
        elevate: bool = True,
        cleanup_paths: list[Path] | None = None,
    ) -> None:
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.output_received.emit("[WARN] A task is already running.\n")
            return

        script = Path(script_path).resolve()
        if not script.is_file():
            for path in cleanup_paths or []:
                path.unlink(missing_ok=True)
            self.output_received.emit(f"[ERROR] Script not found: {script}\n")
            self.finished.emit(1)
            return

        if elevate and sys.platform.startswith("linux"):
            program = "pkexec"
            command_args = [sys.executable, "-u", str(script), *args]
        else:
            program = sys.executable
            command_args = ["-u", str(script), *args]

        self._cleanup_paths = cleanup_paths or []
        self.output_received.emit(f"$ {program} {' '.join(command_args)}\n")
        self.process.start(program, command_args)

    def _handle_output(self) -> None:
        data = bytes(self.process.readAllStandardOutput()).decode("utf-8", errors="replace")
        if not data:
            return
        self.output_received.emit(data)
        for line in data.splitlines():
            match = STEP_PATTERN.search(line)
            if match:
                current, total = map(int, match.groups())
                self.progress_changed.emit(int(current * 100 / total))

    def _handle_finished(self, exit_code: int, _exit_status: object) -> None:
        for path in self._cleanup_paths:
            path.unlink(missing_ok=True)
        self._cleanup_paths = []
        self.output_received.emit(f"\n[Process exited with code {exit_code}]\n")
        self.finished.emit(exit_code)

    def _handle_error(self, error: QProcess.ProcessError) -> None:
        for path in self._cleanup_paths:
            path.unlink(missing_ok=True)
        self._cleanup_paths = []
        self.output_received.emit(f"[ERROR] Process failed to start: {error.name}\n")
