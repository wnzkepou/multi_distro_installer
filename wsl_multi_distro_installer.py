#!/usr/bin/env python3
"""Install multiple Linux distributions into WSL2 using isolated ext4 VHDX disks."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import platform
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from multiboot_common import DISTROS, DistroConfig, get_installer_arch_spec
from wsa_host_orchestrator import install_wsa_from_release

ANDROID_OS_ID = "android_aosp"
DEFAULT_WSA_NEXT_EXE = Path(r"C:\Program Files\WSA-Next\WSA-Next.exe")


@dataclass(frozen=True)
class WslDiskSpec:
    label: str
    mount_name: str
    size_gb: int
    target: Path


@dataclass(frozen=True)
class WslLayout:
    root: Path
    distros: Path
    shared: Path
    projects: WslDiskSpec
    containers: WslDiskSpec
    libvirt: WslDiskSpec

    @classmethod
    def create(cls, root: Path) -> WslLayout:
        distros = root / "distros"
        shared = root / "shared"
        return cls(
            root=root,
            distros=distros,
            shared=shared,
            projects=WslDiskSpec("shared_projects", "shared_projects", 64, shared / "projects.vhdx"),
            containers=WslDiskSpec("shared_containers", "shared_containers", 64, shared / "containers.vhdx"),
            libvirt=WslDiskSpec("shared_libvirt", "shared_libvirt", 128, shared / "libvirt.vhdx"),
        )

    @property
    def shared_disks(self) -> tuple[WslDiskSpec, ...]:
        return (self.projects, self.containers, self.libvirt)

    @property
    def shared_projects_dir(self) -> Path:
        return self.root / "shared_projects"


@dataclass(frozen=True)
class WslInstallRequest:
    distro: DistroConfig
    rootfs: Path
    username: str
    password: str


class CommandRunner:
    def run(
        self,
        command: Sequence[str | os.PathLike[str]],
        *,
        input_text: str | None = None,
        check: bool = True,
        capture_output: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        print(f"[EXEC] {' '.join(map(str, command))}")
        return subprocess.run(
            command,
            check=check,
            text=True,
            input=input_text,
            capture_output=capture_output,
        )


class WslCommandRunner(CommandRunner):
    def wsl(
        self,
        arguments: Sequence[str],
        *,
        input_text: str | None = None,
        check: bool = True,
        capture_output: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        return self.run(
            ["wsl.exe", *arguments],
            input_text=input_text,
            check=check,
            capture_output=capture_output,
        )


class WslStorageManager:
    def __init__(self, runner: WslCommandRunner) -> None:
        self.runner = runner

    def create_vhdx(self, disk: WslDiskSpec, *, force: bool = False) -> bool:
        disk.target.parent.mkdir(parents=True, exist_ok=True)
        if disk.target.exists():
            if not force:
                return False
            disk.target.unlink()

        escaped_path = str(disk.target).replace("'", "''")
        script = (
            "$ErrorActionPreference = 'Stop'; "
            f"New-VHD -Path '{escaped_path}' -SizeBytes {disk.size_gb * 1024**3} -Dynamic"
        )
        try:
            self.runner.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script])
        except subprocess.CalledProcessError:
            try:
                diskpart_script = disk.target.with_suffix(".diskpart")
                diskpart_script.write_text(
                    f'create vdisk file="{disk.target}" maximum={disk.size_gb * 1024} type=expandable\n',
                    encoding="ascii",
                )
                self.runner.run(["diskpart.exe", "/s", str(diskpart_script)])
            except (OSError, subprocess.CalledProcessError) as fallback_exc:
                raise RuntimeError(
                    f"Unable to create {disk.target} with New-VHD or diskpart; create it manually."
                ) from fallback_exc
            finally:
                diskpart_script.unlink(missing_ok=True)
        return True

    def format_vhdx(self, disk: WslDiskSpec, helper_distro: str) -> None:
        before = self._attached_disks(helper_distro)
        self.runner.wsl(["--mount", str(disk.target), "--vhd", "--bare"])
        try:
            after = self._attached_disks(helper_distro)
            new_disks = sorted(after - before)
            if len(new_disks) != 1:
                raise RuntimeError(
                    f"Expected one newly attached disk for {disk.target}, found {len(new_disks)}: "
                    f"{', '.join(new_disks) or 'none'}"
                )
            device = new_disks[0]
            script = f"set -eu; mkfs.ext4 -F -L {disk.label} {device}; sync"
            self.runner.wsl(
                ["-d", helper_distro, "-u", "root", "--exec", "/bin/sh", "-c", script],
            )
        finally:
            self.runner.wsl(["--unmount", str(disk.target)], check=False)

    def mount_vhdx(self, disk: WslDiskSpec) -> None:
        self.runner.wsl(["--mount", str(disk.target), "--vhd", "--name", disk.mount_name])

    def unmount_vhdx(self, disk: WslDiskSpec) -> None:
        self.runner.wsl(["--unmount", str(disk.target)], check=False)

    def configure_startup(self, layout: WslLayout) -> None:
        script_path = layout.root / "mount-shared-vhdx.ps1"
        script_path.parent.mkdir(parents=True, exist_ok=True)
        commands = [
            f"wsl.exe --mount '{str(disk.target).replace(chr(39), chr(39) * 2)}' --vhd --name {disk.mount_name}"
            for disk in layout.shared_disks
        ]
        script_path.write_text(
            "$ErrorActionPreference = 'Stop'\n" + "\n".join(commands) + "\n",
            encoding="utf-8",
        )

        escaped_script = str(script_path).replace("'", "''")
        task_script = (
            "$ErrorActionPreference = 'Stop'; "
            "$action = New-ScheduledTaskAction -Execute 'powershell.exe' "
            f"-Argument '-NoProfile -WindowStyle Hidden -File ''{escaped_script}'''; "
            "$trigger = New-ScheduledTaskTrigger -AtLogOn; "
            "$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -RunLevel Highest; "
            "Register-ScheduledTask -TaskName 'MultiDistroWSLSharedDisks' "
            "-Action $action -Trigger $trigger -Principal $principal -Force"
        )
        self.runner.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", task_script])

    def _attached_disks(self, distro: str) -> set[str]:
        result = self.runner.wsl(
            ["-d", distro, "-u", "root", "--exec", "/bin/sh", "-c", "lsblk -b -dnpo PATH,TYPE"],
            capture_output=True,
        )
        return {
            fields[0] for line in result.stdout.splitlines() if len(fields := line.split()) == 2 and fields[1] == "disk"
        }


class WslDistroManager:
    def __init__(self, runner: WslCommandRunner) -> None:
        self.runner = runner

    def list_names(self) -> list[str]:
        result = self.runner.wsl(["--list", "--quiet"], capture_output=True)
        return [line.strip().rstrip("\r") for line in result.stdout.splitlines() if line.strip()]

    def import_distro(self, distro: DistroConfig, rootfs: Path, install_dir: Path, *, force: bool = False) -> None:
        name = distro["id"]
        if name in self.list_names():
            if not force:
                raise RuntimeError(f"WSL distribution already exists: {name}")
            self.unregister(name)
        install_dir.mkdir(parents=True, exist_ok=True)
        self.runner.wsl(["--import", name, str(install_dir), str(rootfs), "--version", "2"])

    def unregister(self, name: str) -> None:
        self.runner.wsl(["--unregister", name])

    def export_distro(self, name: str, archive: Path) -> None:
        archive.parent.mkdir(parents=True, exist_ok=True)
        self.runner.wsl(["--export", name, str(archive)])

    def configure(self, request: WslInstallRequest) -> None:
        name = request.distro["id"]
        self._create_user(name, request)
        self._write_wsl_conf(name, request)
        self._configure_shared_mounts(name, request.username)

    def _create_user(self, name: str, request: WslInstallRequest) -> None:
        if request.distro["type"] == "alpine":
            script = (
                "set -eu; "
                f"if ! id {request.username} >/dev/null 2>&1; then "
                f"addgroup -g 1000 {request.username}; "
                f"adduser -D -u 1000 -G {request.username} -s /bin/bash {request.username}; "
                "fi; "
                "chpasswd"
            )
        else:
            script = (
                "set -eu; "
                f"if ! id {request.username} >/dev/null 2>&1; then "
                f"groupadd -g 1000 {request.username}; "
                f"useradd -m -u 1000 -g 1000 -s /bin/bash {request.username}; "
                "fi; "
                "chpasswd"
            )
        self.runner.wsl(
            ["-d", name, "-u", "root", "--exec", "/bin/sh", "-c", script],
            input_text=f"{request.username}:{request.password}\n",
        )

    def _write_wsl_conf(self, name: str, request: WslInstallRequest) -> None:
        systemd = request.distro["type"] != "alpine"
        boot = "systemd=true" if systemd else 'command="rc-service dbus start; rc-service etckeeper start"'
        config = (
            "[boot]\n"
            f"{boot}\n"
            "[automount]\n"
            "enabled=true\n"
            'options="metadata,umask=22,fmask=11"\n'
            "[user]\n"
            f"default={request.username}\n"
        )
        self.runner.wsl(
            ["-d", name, "-u", "root", "--exec", "/bin/sh", "-c", "cat > /etc/wsl.conf"],
            input_text=config,
        )

    def _configure_shared_mounts(self, name: str, username: str) -> None:
        script = (
            "set -eu; "
            "mkdir -p /srv/projects /var/lib/containers /var/lib/libvirt/images; "
            "chown 1000:1000 /srv/projects /var/lib/containers /var/lib/libvirt/images; "
            "for entry in "
            "'/mnt/wsl/shared_projects /srv/projects none bind,defaults 0 0' "
            "'/mnt/wsl/shared_containers /var/lib/containers none bind,defaults 0 0' "
            "'/mnt/wsl/shared_libvirt /var/lib/libvirt/images none bind,defaults 0 0'; do "
            'grep -qxF "$entry" /etc/fstab || printf \'%s\\n\' "$entry" >> /etc/fstab; '
            "done; "
            "mountpoint -q /srv/projects || mount /srv/projects; "
            "mountpoint -q /var/lib/containers || mount /var/lib/containers; "
            "mountpoint -q /var/lib/libvirt/images || mount /var/lib/libvirt/images; "
            f"su -s /bin/sh {username} -c 'ln -sfn /srv/projects \"$HOME/Projects\"'"
        )
        self.runner.wsl(["-d", name, "-u", "root", "--exec", "/bin/sh", "-c", script])


class WslInstaller:
    def __init__(
        self,
        layout: WslLayout,
        storage: WslStorageManager,
        distros: WslDistroManager,
    ) -> None:
        self.layout = layout
        self.storage = storage
        self.distros = distros

    def install(self, requests: Sequence[WslInstallRequest], *, force: bool = False) -> None:
        created = [disk for disk in self.layout.shared_disks if self.storage.create_vhdx(disk, force=force)]
        helper_distro = self._helper_distro() if created else None
        for disk in created:
            if helper_distro is None:
                raise AssertionError("helper distro is required for newly created disks")
            self.storage.format_vhdx(disk, helper_distro)

        try:
            for disk in self.layout.shared_disks:
                self.storage.mount_vhdx(disk)
            for request in requests:
                install_dir = self.layout.distros / request.distro["id"]
                self.distros.import_distro(request.distro, request.rootfs, install_dir, force=force)
                self.distros.configure(request)
        finally:
            for disk in reversed(self.layout.shared_disks):
                self.storage.unmount_vhdx(disk)
        self.storage.configure_startup(self.layout)

    def _helper_distro(self) -> str:
        names = self.distros.list_names()
        if not names:
            raise RuntimeError("A helper WSL distribution is required to format shared ext4 VHDX disks.")
        return names[0]


def parse_rootfs_map(values: Sequence[str]) -> dict[str, Path]:
    result: dict[str, Path] = {}
    wsl_distro_ids = {distro["id"] for distro in DISTROS.values() if distro["type"] != "android"}
    for value in values:
        if "=" not in value:
            raise ValueError(f"Invalid --rootfs value {value!r}; expected <distro-id>=<path>")
        distro_id, path_text = value.split("=", maxsplit=1)
        if distro_id not in wsl_distro_ids:
            raise ValueError(f"Unsupported distro id: {distro_id}")
        path = Path(path_text).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Rootfs archive does not exist: {path}")
        result[distro_id] = path
    return result


def select_distro_ids(values: Sequence[str]) -> list[str]:
    if values:
        selected = list(values)
    else:
        print("Available WSL distributions:")
        for key, distro in DISTROS.items():
            print(f"  [{key}] {distro['name']} ({distro['id']})")
        choices = input("Enter comma-separated system numbers: ").strip().split(",")
        selected = [DISTROS[choice.strip()]["id"] for choice in choices if choice.strip() in DISTROS]

    supported_distro_ids = {distro["id"] for distro in DISTROS.values()}
    invalid = [distro_id for distro_id in selected if distro_id not in supported_distro_ids]
    if invalid:
        raise ValueError(f"Unsupported distro ids: {', '.join(invalid)}")
    if not selected:
        raise ValueError("No WSL distributions selected.")
    return selected


def prompt_credentials(username: str | None) -> tuple[str, str]:
    username = username or input("Enter initial username (lowercase): ").strip()
    if not username or username == "root" or not username.isalnum() or not username.islower():
        raise ValueError("Username must be lowercase alphanumeric and cannot be 'root'.")
    while True:
        password = getpass.getpass(f"Enter password for '{username}': ")
        confirmation = getpass.getpass("Confirm password: ")
        if password and password == confirmation:
            return username, password
        print("Passwords did not match or were empty.")


def build_requests(
    distro_ids: Sequence[str],
    rootfs_by_id: dict[str, Path],
    username: str,
    password: str,
) -> list[WslInstallRequest]:
    linux_distro_ids = {distro["id"] for distro in DISTROS.values() if distro["type"] != "android"}
    invalid = [distro_id for distro_id in distro_ids if distro_id not in linux_distro_ids]
    if invalid:
        raise ValueError(f"Unsupported WSL distro ids: {', '.join(invalid)}")
    missing = [distro_id for distro_id in distro_ids if distro_id not in rootfs_by_id]
    if missing:
        raise ValueError(f"Missing rootfs archives for: {', '.join(missing)}")
    distro_by_id = {distro["id"]: distro for distro in DISTROS.values()}
    return [
        WslInstallRequest(
            distro=distro_by_id[distro_id],
            rootfs=rootfs_by_id[distro_id],
            username=username,
            password=password,
        )
        for distro_id in distro_ids
    ]


def to_wsl_path(runner: WslCommandRunner, helper_distro: str, windows_path: Path) -> str:
    result = runner.wsl(
        ["-d", helper_distro, "--", "wslpath", "-a", "-u", str(windows_path.resolve())],
        capture_output=True,
    )
    translated = result.stdout.strip()
    if not translated:
        raise RuntimeError(f"WSL could not translate Windows path: {windows_path}")
    return translated


def validate_wsl_android_abi_args(
    selected_distros: Sequence[str],
    native_bridge: Path | None,
    strict_abi: bool,
) -> None:
    """Reject Android-specific ABI flags when android_aosp was not selected."""
    if (native_bridge is not None or strict_abi) and ANDROID_OS_ID not in selected_distros:
        raise ValueError("--native-bridge and --strict-abi require --distro android_aosp.")
    if native_bridge is not None and not native_bridge.is_dir():
        raise FileNotFoundError(f"Native bridge directory not found: {native_bridge}")


def build_wsa_packager_command(
    packager_script: str,
    *,
    source_dir: str,
    output_dir: str,
    cache_dir: str,
    arch: str,
    native_bridge: Path | None = None,
    strict_abi: bool = False,
) -> list[str]:
    """Build the argv executed inside the helper distro; optional flags stay conditional."""
    command = [
        "python3",
        packager_script,
        "--source-dir",
        source_dir,
        "--output-dir",
        output_dir,
        "--cache-dir",
        cache_dir,
        "--arch",
        arch,
    ]
    if native_bridge is not None:
        command.extend(["--native-bridge", str(native_bridge.resolve())])
    if strict_abi:
        command.append("--strict-abi")
    return command


def provision_android_wsa(
    layout: WslLayout,
    runner: WslCommandRunner,
    helper_distro: str,
    android_source: Path,
    wsa_next_exe: Path,
    arch: str,
    *,
    native_bridge: Path | None = None,
    strict_abi: bool = False,
) -> None:
    if not android_source.is_dir():
        raise ValueError(f"Android source directory does not exist: {android_source}")
    if not wsa_next_exe.is_file():
        raise FileNotFoundError(f"WSA-Next.exe not found at {wsa_next_exe}")

    android_dir = layout.root / ANDROID_OS_ID
    release_dir = android_dir / "release"
    install_dir = android_dir / "install"
    cache_dir = android_dir / "cache"
    for directory in (release_dir, cache_dir, layout.shared_projects_dir):
        directory.mkdir(parents=True, exist_ok=True)

    repo_dir = Path(__file__).resolve().parent
    packager_script = to_wsl_path(runner, helper_distro, repo_dir / "wsa_vhdx_packager.py")
    wsl_source = to_wsl_path(runner, helper_distro, android_source)
    wsl_output = to_wsl_path(runner, helper_distro, release_dir)
    wsl_cache = to_wsl_path(runner, helper_distro, cache_dir)
    packager_command = build_wsa_packager_command(
        packager_script,
        source_dir=wsl_source,
        output_dir=wsl_output,
        cache_dir=wsl_cache,
        arch=arch,
        native_bridge=native_bridge,
        strict_abi=strict_abi,
    )
    runner.wsl(["-d", helper_distro, "--", *packager_command])
    install_wsa_from_release(
        wsa_next_exe=wsa_next_exe,
        release_dir=release_dir,
        install_dir=install_dir,
        shared_projects_dir=layout.shared_projects_dir,
        enable_adb=True,
    )


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(os.environ.get("USERPROFILE", ".")) / "WSL")
    parser.add_argument("--distro", action="append", default=[], help="Distro id; repeat for multiple distributions")
    parser.add_argument(
        "--rootfs",
        action="append",
        default=[],
        metavar="DISTRO_ID=PATH",
        help="Local rootfs tar for a selected distro; repeat for each distro",
    )
    parser.add_argument("--username")
    parser.add_argument("--helper-distro", help="Existing WSL distro used to package Android images")
    parser.add_argument("--android-source", type=Path, help="AOSP/WSA image directory for android_aosp")
    parser.add_argument(
        "--native-bridge",
        type=Path,
        default=None,
        help="Directory containing a libndk_translation/libhoudini overlay for x86_64 Android builds",
    )
    parser.add_argument(
        "--strict-abi",
        action="store_true",
        help="Fail Android packaging when cross-architecture ABI translation is missing",
    )
    parser.add_argument(
        "--wsa-next-exe",
        type=Path,
        default=DEFAULT_WSA_NEXT_EXE,
        help="Path to a self-built WSA-Next.exe",
    )
    parser.add_argument("--force", action="store_true", help="Replace existing VHDX files and WSL distributions")
    parser.add_argument("--config-json", type=Path, help="Non-interactive WSL installation configuration")
    return parser.parse_args(argv)


def load_wsl_config(config_path: Path) -> dict:
    if not config_path.is_file():
        raise FileNotFoundError(f"WSL configuration does not exist: {config_path}")
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid WSL configuration JSON: {exc}") from exc
    if not isinstance(config, dict):
        raise ValueError("WSL configuration must be a JSON object")
    return config


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if platform.system().lower() != "windows":
        raise RuntimeError("wsl_multi_distro_installer.py must run on Windows.")
    if shutil.which("wsl.exe") is None:
        raise RuntimeError("wsl.exe is not available; enable WSL2 and install a helper distribution.")

    config_path = args.config_json
    config: dict | None = None
    try:
        if config_path is not None:
            config = load_wsl_config(config_path)
            distro_ids = select_distro_ids(config.get("distro", []))
            rootfs_by_id = parse_rootfs_map(config.get("rootfs", []))
            username = config.get("username")
            password = config.get("password")
            if not isinstance(username, str) or not username:
                raise ValueError("WSL configuration requires a username")
            if not isinstance(password, str) or not password:
                raise ValueError("WSL configuration requires a password")
            root = Path(config.get("root", args.root)).expanduser()
            helper_distro = config.get("helper_distro")
            android_source = Path(config["android_source"]).expanduser() if config.get("android_source") else None
            wsa_next_exe = Path(config.get("wsa_next_exe", DEFAULT_WSA_NEXT_EXE)).expanduser()
            native_bridge = Path(config["native_bridge"]).expanduser() if config.get("native_bridge") else None
            strict_abi = config.get("strict_abi") is True
            force = config.get("force") is True
        else:
            distro_ids = select_distro_ids(args.distro)
            rootfs_by_id = parse_rootfs_map(args.rootfs)
            username, password = prompt_credentials(args.username)
            root = args.root
            helper_distro = args.helper_distro
            android_source = args.android_source
            wsa_next_exe = args.wsa_next_exe
            native_bridge = args.native_bridge
            strict_abi = args.strict_abi
            force = args.force
    finally:
        if config_path is not None:
            config_path.unlink(missing_ok=True)

    validate_wsl_android_abi_args(distro_ids, native_bridge, strict_abi)

    host_arch = get_installer_arch_spec()["family"]
    wsa_arch = "x86_64" if host_arch == "amd64" else "arm64"
    layout = WslLayout.create(root.expanduser().resolve())
    runner = WslCommandRunner()
    linux_distro_ids = [distro_id for distro_id in distro_ids if distro_id != ANDROID_OS_ID]
    if linux_distro_ids:
        requests = build_requests(linux_distro_ids, rootfs_by_id, username, password)
        print(f"Installing WSL2 distributions for {host_arch}: {', '.join(linux_distro_ids)}")
        installer = WslInstaller(layout, WslStorageManager(runner), WslDistroManager(runner))
        installer.install(requests, force=force)

    if ANDROID_OS_ID in distro_ids:
        if not helper_distro:
            raise ValueError("--helper-distro is required when --distro android_aosp is selected")
        if android_source is None:
            raise ValueError("--android-source is required when --distro android_aosp is selected")
        print(f"Installing WSA-Next Android for {wsa_arch}")
        provision_android_wsa(
            layout,
            runner,
            helper_distro,
            android_source,
            wsa_next_exe,
            wsa_arch,
            native_bridge=native_bridge,
            strict_abi=strict_abi,
        )
    print("WSL2 installation complete.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (FileNotFoundError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Error: {exc}")
