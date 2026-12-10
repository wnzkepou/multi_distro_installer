#!/usr/bin/env python3
"""Serve WSA-Next releases and orchestrate its Windows-host CLI."""

from __future__ import annotations

import contextlib
import functools
import http.server
import re
import socketserver
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path

RANGE_HEADER_RE = re.compile(r"^bytes=(\d+)-(\d*)$")


class RangeHTTPRequestHandler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".zst": "application/zstd",
        ".cat": "application/vnd.ms-pki.seccat",
        ".json": "application/json",
        ".msi": "application/x-msi",
    }

    def send_head(self):
        path = Path(self.translate_path(self.path))
        if not path.is_file():
            return super().send_head()

        range_header = self.headers.get("Range")
        if not range_header:
            return super().send_head()

        match = RANGE_HEADER_RE.match(range_header.strip())
        if not match:
            self.send_error(416, "Requested Range Not Satisfiable")
            return None

        file_size = path.stat().st_size
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) else file_size - 1
        if start >= file_size or end >= file_size or start > end:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{file_size}")
            self.end_headers()
            return None

        handle = path.open("rb")
        handle.seek(start)
        length = end - start + 1
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(str(path)))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
        self.send_header("Content-Length", str(length))
        self.end_headers()
        self._range_remaining = length
        return handle

    def copyfile(self, source, outputfile) -> None:
        remaining = getattr(self, "_range_remaining", None)
        if remaining is None:
            super().copyfile(source, outputfile)
            return
        while remaining > 0:
            chunk = source.read(min(64 * 1024, remaining))
            if not chunk:
                break
            outputfile.write(chunk)
            remaining -= len(chunk)

    def log_message(self, format: str, *args: object) -> None:
        return


class ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


@contextlib.contextmanager
def serve_wsa_release(release_dir: Path, host: str = "127.0.0.1", port: int = 0) -> Iterator[str]:
    if not (release_dir / "manifest.json").is_file():
        raise FileNotFoundError(f"manifest.json not found in {release_dir}")
    handler = functools.partial(RangeHTTPRequestHandler, directory=str(release_dir))
    server = ThreadedHTTPServer((host, port), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{server.server_address[1]}/manifest.json"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def install_wsa_from_release(
    wsa_next_exe: Path,
    release_dir: Path,
    install_dir: Path,
    shared_projects_dir: Path | None = None,
    enable_adb: bool = True,
) -> None:
    if not wsa_next_exe.is_file():
        raise FileNotFoundError(f"WSA-Next.exe not found at {wsa_next_exe}")
    with serve_wsa_release(release_dir) as manifest_url:
        subprocess.run(
            [
                str(wsa_next_exe),
                "install",
                "--source",
                manifest_url,
                "--dir",
                str(install_dir),
                "--yes",
            ],
            check=True,
        )
    if shared_projects_dir is not None and shared_projects_dir.is_dir():
        subprocess.run(
            [str(wsa_next_exe), "windows-folders", "add", str(shared_projects_dir.resolve())],
            check=True,
        )
    if enable_adb:
        subprocess.run([str(wsa_next_exe), "developer-mode", "on"], check=True)


def run_wsa_maint_action(wsa_next_exe: Path, action: str, target_dir: Path | None = None) -> None:
    if action == "status":
        subprocess.run([str(wsa_next_exe), "status"], check=True)
    elif action == "mount":
        subprocess.run([str(wsa_next_exe), "android-drive", "on"], check=True)
    elif action == "unmount":
        subprocess.run([str(wsa_next_exe), "android-drive", "off"], check=True)
        subprocess.run([str(wsa_next_exe), "stop"], check=True)
    elif action == "export":
        if target_dir is None:
            raise ValueError("target_dir is required for 'export'")
        target_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run([str(wsa_next_exe), "backup", str(target_dir)], check=True)
    elif action == "remove":
        subprocess.run([str(wsa_next_exe), "uninstall", "--all", "--yes"], check=True)
    else:
        raise ValueError(f"Unsupported WSA maintenance action: {action}")
