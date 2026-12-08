from __future__ import annotations

import platform
import subprocess
from collections.abc import Sequence
from os import PathLike
from dataclasses import dataclass
from pathlib import Path
from typing import Final

VIRTIO_WIN_URL = "https://fedorapeople.org/groups/virt/virtio-win/direct-downloads/stable-virtio/virtio-win.iso"
FLATPAK_PACKAGE = "flatpak"
FLATHUB_REMOTE_NAME = "flathub"
FLATHUB_REMOTE_URL = "https://dl.flathub.org/repo/flathub.flatpakrepo"
SNAPD_PACKAGE = "snapd"
SNAPD_SOCKET = "snapd.socket"
SNAP_CLASSIC_PATH = "/var/lib/snapd/snap"
RPMFUSION_APPSTREAM_PACKAGES = (
    "rpmfusion-free-appstream-data",
    "rpmfusion-nonfree-appstream-data",
)
EXTREPO_PACKAGE = "extrepo"

_ARCHITECTURES = {
    "arm64": {
        "family": "arm64",
        "fedora_arch": "aarch64",
        "debian_arch": "arm64",
        "alpine_arch": "aarch64",
        "efi_suffix": "aa64",
        "qemu_system": "qemu-system-aarch64",
        "debian_qemu_pkg": "qemu-system-arm",
        "debian_efi_pkg": "qemu-efi-aarch64",
        "fedora_efi_pkg": "edk2-aarch64",
        "alpine_efi_pkg": "aavmf",
        "libvirt_arch": "aarch64",
        "machine": "virt",
        "win_arch": "arm64",
        "driver_arch": "ARM64",
        "tpm_model": "tpm-tis-device",
    },
    "amd64": {
        "family": "amd64",
        "fedora_arch": "x86_64",
        "debian_arch": "amd64",
        "alpine_arch": "x86_64",
        "efi_suffix": "x64",
        "qemu_system": "qemu-system-x86_64",
        "debian_qemu_pkg": "qemu-system-x86",
        "debian_efi_pkg": "ovmf",
        "fedora_efi_pkg": "edk2-ovmf",
        "alpine_efi_pkg": "ovmf",
        "libvirt_arch": "x86_64",
        "machine": "q35",
        "win_arch": "amd64",
        "driver_arch": "amd64",
        "tpm_model": "tpm-crb",
    },
}

_ARCHITECTURE_ALIASES = {
    "aarch64": "arm64",
    "arm64": "arm64",
    "x86_64": "amd64",
    "amd64": "amd64",
}

_INSTALLER_ARCH_KEYS = (
    "family",
    "fedora_arch",
    "debian_arch",
    "alpine_arch",
    "efi_suffix",
    "qemu_system",
    "debian_qemu_pkg",
    "debian_efi_pkg",
    "fedora_efi_pkg",
    "alpine_efi_pkg",
)

_VM_ARCH_KEYS = ("family", "libvirt_arch", "machine", "win_arch", "driver_arch", "tpm_model")
# Fixed PARTLABEL names for single-install AOSP compatibility
ANDROID_OS_ID: Final[str] = "android_aosp"
# Fixed PARTLABEL names for single-install AOSP compatibility
ANDROID_GPT_SPECS: Final[list[tuple[str, int]]] = [
    ("misc", 4),          # 4 MiB zeroed BCB
    ("metadata", 32),     # 32 MiB ext4 for fs_mgr / dynamic partition state
    ("super", 8192),      # 8 GiB raw slice for simg2img super.img
]
ANDROID_DATA_LABEL: Final[str] = "userdata"
ANDROID_MIN_DATA_MIB: Final[int] = 16384  # 16 GiB minimum /data

# Additional host tools to verify in preflight_check()
ANDROID_HOST_TOOLS: Final[dict[str, tuple[str, str]]] = {
    # binary: (fedora_pkg, debian_pkg)
    "simg2img": ("android-tools", "android-sdk-libsparse-utils"),
    "mkfs.f2fs": ("f2fs-tools", "f2fs-tools"),
}

@dataclass(frozen=True)
class AndroidArchConfig:
    arch: str
    kernel_name: str
    boot_hardware: str
    extra_cmdline: str


def _get_architecture_spec() -> dict[str, str]:
    machine = platform.machine().lower()
    family = _ARCHITECTURE_ALIASES.get(machine)
    if family is None:
        raise ValueError(machine)
    return _ARCHITECTURES[family]


def get_installer_arch_spec() -> dict[str, str]:
    spec = _get_architecture_spec()
    return {key: spec[key] for key in _INSTALLER_ARCH_KEYS}


def get_vm_arch_spec() -> dict[str, str]:
    spec = _get_architecture_spec()
    return {key: spec[key] for key in _VM_ARCH_KEYS}

def get_android_arch_config(arch: str) -> AndroidArchConfig:
    if arch in ("aarch64", "arm64"):
        return AndroidArchConfig(
            arch="arm64",
            kernel_name="Image",
            boot_hardware="android_arm64",
            extra_cmdline="androidboot.selinux=permissive",
        )
    return AndroidArchConfig(
        arch="amd64",
        kernel_name="kernel",
        boot_hardware="android_x86_64",
        extra_cmdline="androidboot.selinux=permissive",
    )

def run_command(
    cmd: Sequence[str | PathLike[str]],
    check: bool = True,
    input_text: str | None = None,
    capture_output: bool = False,
) -> subprocess.CompletedProcess[str]:
    print(f"[EXEC] {' '.join(map(str, cmd))}")
    return subprocess.run(cmd, check=check, text=True, input=input_text, capture_output=capture_output)
