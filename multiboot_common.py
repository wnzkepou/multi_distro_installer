import os
import platform
import re
import shutil
import stat
import subprocess
import tarfile
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, NotRequired, TypedDict

from android_image import sha256_file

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


def get_iommu_kernel_options(cpuinfo_path: str | Path = "/proc/cpuinfo") -> str:
    """Return distro-neutral IOMMU boot options for the running CPU."""
    try:
        cpuinfo = Path(cpuinfo_path).read_text(encoding="utf-8", errors="replace").lower()
    except OSError:
        cpuinfo = ""

    vendor_option = ""
    if "genuineintel" in cpuinfo:
        vendor_option = "intel_iommu=on"
    elif "authenticamd" in cpuinfo:
        vendor_option = "amd_iommu=on"
    return " ".join(option for option in (vendor_option, "iommu=pt") if option)


def get_effective_uid() -> int:
    """Return the effective UID, with a Windows-compatible default."""
    geteuid = getattr(os, "geteuid", None)
    return int(geteuid()) if callable(geteuid) else 0


class DistroConfig(TypedDict):
    id: str
    name: str
    type: str
    desktop: str
    initial_packages: NotRequired[list[str]]
    software_center_packages: NotRequired[list[str]]
    refind_icon: NotRequired[str]
    dm: str | None
    dm_subvol: str | None
    dm_mount: str | None
    swap_gb: int


DISTROS: Final[dict[str, DistroConfig]] = {
    "1": {
        "id": "fedora_kde",
        "name": "Fedora KDE",
        "type": "fedora",
        "desktop": "@kde-desktop-environment",
        "refind_icon": "os_fedora.png",
        "software_center_packages": ["plasma-discover", "plasma-discover-flatpak", "plasma-discover-snap"],
        "dm": "sddm",
        "dm_subvol": "@sddm",
        "dm_mount": "/var/lib/sddm",
        "swap_gb": 2,
    },
    "2": {
        "id": "fedora_gnome",
        "name": "Fedora GNOME",
        "type": "fedora",
        "desktop": "@workstation-product-environment",
        "refind_icon": "os_fedora.png",
        "initial_packages": ["gparted"],
        "software_center_packages": ["gnome-software"],
        "dm": "gdm",
        "dm_subvol": "@gdm",
        "dm_mount": "/var/lib/gdm",
        "swap_gb": 2,
    },
    "3": {
        "id": "debian_gnome",
        "name": "Debian GNOME",
        "type": "debian",
        "desktop": "task-gnome-desktop",
        "refind_icon": "os_debian.png",
        "initial_packages": ["gparted"],
        "software_center_packages": [
            "gnome-software",
            "gnome-software-plugin-flatpak",
            "gnome-software-plugin-snap",
        ],
        "dm": "gdm3",
        "dm_subvol": "@gdm3",
        "dm_mount": "/var/lib/gdm3",
        "swap_gb": 2,
    },
    "4": {
        "id": "debian_kde",
        "name": "Debian KDE",
        "type": "debian",
        "desktop": "task-kde-desktop",
        "refind_icon": "os_debian.png",
        "software_center_packages": [
            "plasma-discover",
            "plasma-discover-backend-flatpak",
            "plasma-discover-backend-snap",
        ],
        "dm": "sddm",
        "dm_subvol": "@sddm",
        "dm_mount": "/var/lib/sddm",
        "swap_gb": 2,
    },
    "5": {
        "id": "alpine_xfce",
        "name": "Alpine XFCE",
        "type": "alpine",
        "refind_icon": "os_alpine.png",
        "desktop": "xfce4 xfce4-terminal lightdm lightdm-gtk-greeter",
        "initial_packages": [
            "dbus-openrc",
            "elogind",
            "elogind-openrc",
            "lightdm-openrc",
            "xorg-server",
            "xf86-input-libinput",
            "mesa-dri-gallium",
            "mesa-gl",
            "mesa-egl",
            "polkit",
            "font-dejavu",
            "font-terminus",
            "kbd",
            "kbd-openrc",
        ],
        "dm": "lightdm",
        "dm_subvol": None,
        "dm_mount": None,
        "swap_gb": 2,
    },
    "6": {
        "id": "alpine_sway",
        "name": "Alpine Sway",
        "type": "alpine",
        "refind_icon": "os_alpine.png",
        "desktop": "sway swaylock swayidle foot waybar wmenu seatd",
        "initial_packages": [
            "seatd-openrc",
            "elogind",
            "elogind-openrc",
            "shadow-login",
            "font-terminus",
            "kbd",
            "kbd-openrc",
        ],
        "dm": None,
        "dm_subvol": None,
        "dm_mount": None,
        "swap_gb": 2,
    },
    "7": {
        "id": "android_aosp",
        "name": "Android (AOSP / LineageOS)",
        "type": "android",
        "desktop": "Android",
        "dm": None,
        "dm_subvol": None,
        "dm_mount": None,
        "swap_gb": 0,
    },
}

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
ANDROID_OS_ID: Final[str] = "android_aosp"

ANDROID_GPT_SPECS: Final[tuple[tuple[str, int], ...]] = (
    ("misc", 4),
    ("metadata", 32),
)
ANDROID_DATA_LABEL: Final[str] = "userdata"
ANDROID_MIN_DATA_MIB: Final[int] = 16384  # 16 GiB minimum /data
ANDROID_SUPER_MIN_MIB: Final[int] = 8192

PAYLOAD_DUMPER_VERSION: Final[str] = "2.1.0"


@dataclass(frozen=True)
class ReleaseArtifact:
    url: str
    sha256: str
    archive_name: str


PAYLOAD_DUMPER_ARTIFACTS: Final[dict[str, ReleaseArtifact]] = {
    "amd64": ReleaseArtifact(
        url=(
            f"https://github.com/ssut/payload-dumper-go/releases/download/"
            f"{PAYLOAD_DUMPER_VERSION}/payload-dumper-go_{PAYLOAD_DUMPER_VERSION}_linux_amd64.tar.gz"
        ),
        sha256="bbbb53a71955c69272afdef7bc7e83a1bb1770f453d0c21dcaf61a3ba0463c11",
        archive_name=f"payload-dumper-go_{PAYLOAD_DUMPER_VERSION}_linux_amd64.tar.gz",
    ),
    "arm64": ReleaseArtifact(
        url=(
            f"https://github.com/ssut/payload-dumper-go/releases/download/"
            f"{PAYLOAD_DUMPER_VERSION}/payload-dumper-go_{PAYLOAD_DUMPER_VERSION}_linux_arm64.tar.gz"
        ),
        sha256="5743a39b48d0c4dab948ad6e5d9ff275e649528e5dfd2b7db4b6893093b70f6c",
        archive_name=f"payload-dumper-go_{PAYLOAD_DUMPER_VERSION}_linux_arm64.tar.gz",
    ),
}

CACHE_DIR: Final[Path] = Path("/var/tmp/multiboot_installer_cache")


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
    family = _ARCHITECTURE_ALIASES.get(arch.lower())
    if family is None:
        raise ValueError(f"Unsupported Android architecture: {arch}")
    if family == "arm64":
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


def android_super_partition_mib(image_size: int) -> int:
    if image_size <= 0:
        raise ValueError("Android super image must not be empty")
    mib = (image_size + 1024 * 1024 - 1) // (1024 * 1024)
    return max(ANDROID_SUPER_MIN_MIB, ((mib + 63) // 64) * 64)


def remove_android_refind_stanza(refind_conf: Path) -> None:
    if not refind_conf.is_file():
        return
    content = refind_conf.read_text()
    stanza_pattern = r'(?ms)^menuentry "Android \(LineageOS / AOSP\)" \{\n.*?^\}\s*'
    refind_conf.write_text(re.sub(stanza_pattern, "", content))


def upsert_android_refind_stanza(refind_conf: Path, stanza: str) -> None:
    if refind_conf.is_file():
        content = refind_conf.read_text()
        stanza_pattern = r'(?ms)^menuentry "Android \(LineageOS / AOSP\)" \{\n.*?^\}\s*'
        content = re.sub(stanza_pattern, "", content).rstrip()
    else:
        refind_conf.parent.mkdir(parents=True, exist_ok=True)
        content = ""
    refind_conf.write_text(f"{content}\n\n{stanza}" if content else stanza)


def _normalize_arch(arch: str) -> str:
    family = _ARCHITECTURE_ALIASES.get(arch.lower())
    if family == "arm64":
        return "arm64"
    if family == "amd64":
        return "amd64"
    raise ValueError(f"Unsupported architecture for payload-dumper-go: {arch}")


def _sha256_file(path: Path) -> str:
    return sha256_file(path)


def ensure_payload_dumper_go(
    arch: str,
    cache_dir: Path = CACHE_DIR,
    persistent_cache_dir: Path | None = None,
) -> Path:
    """
    Ensures payload-dumper-go is downloaded, SHA-256 verified, and executable.
    Reuses cached binary/tarball from /var/tmp or shared/@libvirt cache if present.
    """
    norm_arch = _normalize_arch(arch)
    artifact = PAYLOAD_DUMPER_ARTIFACTS[norm_arch]

    cache_dir.mkdir(parents=True, exist_ok=True)
    bin_dir = cache_dir / f"payload-dumper-go-{PAYLOAD_DUMPER_VERSION}-{norm_arch}"
    bin_path = bin_dir / "payload-dumper-go"

    # 1. Fast path: already extracted and executable
    if bin_path.is_file() and os.access(bin_path, os.X_OK):
        return bin_path

    # 2. Check persistent target cache (shared/@libvirt/.multiboot_installer_cache) first
    tarball_path = cache_dir / artifact.archive_name
    if persistent_cache_dir is not None:
        persisted_tar = persistent_cache_dir / artifact.archive_name
        if persisted_tar.is_file() and _sha256_file(persisted_tar) == artifact.sha256:
            shutil.copy2(persisted_tar, tarball_path)

    # 3. Download if missing or corrupted
    if not tarball_path.is_file() or _sha256_file(tarball_path) != artifact.sha256:
        tmp_download = tarball_path.with_suffix(".tmp")
        req = urllib.request.Request(
            artifact.url,
            headers={"User-Agent": "multi_distro_installer/1.0"},
        )
        with urllib.request.urlopen(req, timeout=60) as resp, tmp_download.open("wb") as out:
            shutil.copyfileobj(resp, out)

        actual_hash = _sha256_file(tmp_download)
        if actual_hash != artifact.sha256:
            tmp_download.unlink(missing_ok=True)
            raise RuntimeError(
                f"SHA-256 mismatch for {artifact.archive_name}: expected {artifact.sha256}, got {actual_hash}"
            )
        tmp_download.replace(tarball_path)

    # Mirror verified tarball to persistent cache if available
    if persistent_cache_dir is not None and persistent_cache_dir.is_dir():
        persisted_tar = persistent_cache_dir / artifact.archive_name
        if not persisted_tar.is_file():
            shutil.copy2(tarball_path, persisted_tar)

    # 4. Safely extract only the payload-dumper-go binary
    bin_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tarball_path, "r:gz") as tf:
        target_member = next(
            (m for m in tf.getmembers() if m.isfile() and Path(m.name).name == "payload-dumper-go"),
            None,
        )
        if target_member is None:
            raise FileNotFoundError(f"payload-dumper-go binary not found inside {tarball_path}")

        extracted_stream = tf.extractfile(target_member)
        if extracted_stream is None:
            raise RuntimeError(f"Failed to read {target_member.name} from {tarball_path}")

        with extracted_stream, bin_path.open("wb") as out_bin:
            shutil.copyfileobj(extracted_stream, out_bin)

    bin_path.chmod(bin_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return bin_path


def run_command(
    cmd: Sequence[str | os.PathLike[str]],
    check: bool = True,
    input_text: str | None = None,
    capture_output: bool = False,
) -> subprocess.CompletedProcess[str]:
    print(f"[EXEC] {' '.join(map(str, cmd))}")
    return subprocess.run(cmd, check=check, text=True, input=input_text, capture_output=capture_output)
