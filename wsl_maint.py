#!/usr/bin/env python3
"""Maintenance commands for WSL2 distributions and shared ext4 VHDX disks."""

from __future__ import annotations

import argparse
import platform
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

from wsl_multi_distro_installer import (
    WslCommandRunner,
    WslDistroManager,
    WslLayout,
    WslStorageManager,
)


class WslMaintenance:
    def __init__(
        self,
        layout: WslLayout,
        storage: WslStorageManager,
        distros: WslDistroManager,
    ) -> None:
        self.layout = layout
        self.storage = storage
        self.distros = distros

    def list_distributions(self) -> list[str]:
        return self.distros.list_names()

    def export(self, name: str, archive: Path) -> None:
        if name not in self.distros.list_names():
            raise ValueError(f"WSL distribution does not exist: {name}")
        self.distros.export_distro(name, archive)

    def mount_shared(self) -> None:
        for disk in self.layout.shared_disks:
            if disk.target.is_file():
                self.storage.mount_vhdx(disk)

    def unmount_shared(self) -> None:
        for disk in reversed(self.layout.shared_disks):
            self.storage.unmount_vhdx(disk)

    def remove(self, name: str) -> None:
        if name not in self.distros.list_names():
            raise ValueError(f"WSL distribution does not exist: {name}")
        self.distros.unregister(name)
        install_dir = self.layout.distros / name
        if install_dir.exists():
            shutil.rmtree(install_dir)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.home() / "WSL")
    subparsers = parser.add_subparsers(dest="action", required=True)

    list_parser = subparsers.add_parser("list", help="List installed WSL distributions")
    list_parser.set_defaults(handler="list")

    export_parser = subparsers.add_parser("export", help="Export a distribution to a tar archive")
    export_parser.add_argument("name")
    export_parser.add_argument("archive", type=Path)
    export_parser.set_defaults(handler="export")

    mount_parser = subparsers.add_parser("mount", help="Mount configured shared VHDX disks")
    mount_parser.set_defaults(handler="mount")

    unmount_parser = subparsers.add_parser("unmount", help="Unmount configured shared VHDX disks")
    unmount_parser.set_defaults(handler="unmount")

    remove_parser = subparsers.add_parser("remove", help="Unregister a distribution and delete its VHDX directory")
    remove_parser.add_argument("name")
    remove_parser.set_defaults(handler="remove")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if platform.system().lower() != "windows":
        raise RuntimeError("wsl_maint.py must run on Windows.")

    layout = WslLayout.create(args.root.expanduser().resolve())
    runner = WslCommandRunner()
    maintenance = WslMaintenance(layout, WslStorageManager(runner), WslDistroManager(runner))

    if args.handler == "list":
        for name in maintenance.list_distributions():
            print(name)
    elif args.handler == "export":
        maintenance.export(args.name, args.archive)
    elif args.handler == "mount":
        maintenance.mount_shared()
    elif args.handler == "unmount":
        maintenance.unmount_shared()
    elif args.handler == "remove":
        maintenance.remove(args.name)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        sys.exit(f"Error: {exc}")
