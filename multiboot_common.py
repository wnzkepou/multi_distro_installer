import platform
import subprocess
from collections.abc import Sequence
import hashlib
import os
import shutil
import stat
import tarfile
import urllib.request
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
ANDROID_OS_ID: Final[str] = "android_aosp"

super_mib = max(8192, ((artifacts.super_img.stat().st_size // (1024 * 1024)) + 64) & ~63)

# Fixed PARTLABEL names for single-install AOSP compatibility
ANDROID_GPT_SPECS: Final[list[tuple[str, int]]] = [
    ("misc", 4),          # 4 MiB zeroed BCB
    ("metadata", 32),     # 32 MiB ext4 for fs_mgr / dynamic partition state
    ("super", super_mib), # Variable size based on actual super.img size
]
ANDROID_DATA_LABEL: Final[str] = "userdata"
ANDROID_MIN_DATA_MIB: Final[int] = 16384  # 16 GiB minimum /data

# Additional host tools to verify in preflight_check()
ANDROID_HOST_TOOLS: Final[dict[str, tuple[str, str]]] = {
    # binary: (fedora_pkg, debian_pkg)
    "simg2img": ("android-tools", "android-sdk-libsparse-utils"),
    "mkfs.f2fs": ("f2fs-tools", "f2fs-tools"),
}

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

PAYLOAD_DUMPER_URLS: Final[dict[str, str]] = {
    "amd64": (
        f"https://github.com"
        f"{PAYLOAD_DUMPER_VERSION}/payload-dumper-go_{PAYLOAD_DUMPER_VERSION}_linux_amd64.tar.gz"
    ),
    "arm64": (
        f"https://github.com"
        f"{PAYLOAD_DUMPER_VERSION}/payload-dumper-go_{PAYLOAD_DUMPER_VERSION}_linux_arm64.tar.gz"
    ),
}

# Extend ANDROID_HOST_TOOLS with lpmake for assembling dynamic super.img from OTA partitions
ANDROID_HOST_TOOLS: Final[dict[str, tuple[str, str]]] = {
    "simg2img": ("android-tools", "android-sdk-libsparse-utils"),
    "lpmake": ("android-tools", "lpmake"),
    "mkfs.f2fs": ("f2fs-tools", "f2fs-tools"),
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

def extract_and_build_super_from_payload(
    payload_bin: Path,
    staging_dir: Path,
    payload_dumper_bin: Path,
) -> tuple[Path, Path | None, Path]:
    """Extracts OTA payload.bin and builds a dynamic super.img via lpmake."""
    ota_out = staging_dir / "ota_extracted"
    ota_out.mkdir(parents=True, exist_ok=True)

    # 1. Extract all partitions from payload.bin
    run_cmd([
        str(payload_dumper_bin),
        "-o",
        str(ota_out),
        str(payload_bin),
    ])

    boot_img = ota_out / "boot.img"
    if not boot_img.exists():
        raise FileNotFoundError("boot.img missing after payload.bin extraction")

    vendor_boot_img = ota_out / "vendor_boot.img"
    resolved_vendor_boot = vendor_boot_img if vendor_boot_img.exists() else None

    # 2. Collect present dynamic logical partitions and calculate total size
    found_parts: list[tuple[str, Path, int]] = []
    total_logical_bytes = 0
    for part_name in DYNAMIC_PARTITIONS:
        part_img = ota_out / f"{part_name}.img"
        if part_img.exists() and part_img.stat().st_size > 0:
            size = part_img.stat().st_size
            found_parts.append((part_name, part_img, size))
            total_logical_bytes += size

    if not found_parts:
        raise FileNotFoundError("No dynamic logical partitions (system/vendor) found in payload.bin")

    # 3. Assemble raw super.img (add 64 MiB metadata/alignment headroom, rounded to 4 MiB)
    super_img = staging_dir / "super.img"
    raw_super_size = ((total_logical_bytes + (64 * 1024 * 1024)) + 0x3FFFFF) & ~0x3FFFFF

    lpmake_cmd: list[str] = [
        "lpmake",
        "--metadata-size",
        "65536",
        "--super-name",
        "super",
        "--metadata-slots",
        "2",
        "--device",
        f"super:{raw_super_size}",
        "--group",
        f"main:{total_logical_bytes}",
    ]

    for part_name, part_img, size in found_parts:
        lpmake_cmd.extend([
            "--partition",
            f"{part_name}:readonly:{size}:main",
            "--image",
            f"{part_name}={part_img}",
        ])

    lpmake_cmd.extend(["--output", str(super_img)])
    run_cmd(lpmake_cmd)

    # Clean up intermediate extracted images to save /var/tmp space
    for _, part_img, _ in found_parts:
        part_img.unlink(missing_ok=True)

    return boot_img, resolved_vendor_boot, super_img

def extract_aosp_release_archive(
    archive_path: Path,
    staging_dir: Path,
    payload_dumper_bin: Path | None = None,
) -> ExtractedAndroidArtifacts:
    """Extracts kernel, initrd, dtb, and super.img from either fastboot or OTA zip."""
    staging_dir.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(archive_path, "r") as zf:
        members = {Path(name).name: name for name in zf.namelist() if not name.endswith("/")}

        if "payload.bin" in members:
            if payload_dumper_bin is None or not payload_dumper_bin.exists():
                raise RuntimeError(
                    "Archive contains payload.bin, but payload-dumper-go binary was not provided"
                )
            payload_path = Path(zf.extract(members["payload.bin"], staging_dir))
            boot_img, vendor_boot_img, super_img = extract_and_build_super_from_payload(
                payload_path, staging_dir, payload_dumper_bin
            )
            payload_path.unlink(missing_ok=True)
        else:
            # Fastboot image archive path (boot.img + super.img[.xz/.gz])
            if "boot.img" not in members:
                raise FileNotFoundError(f"Neither payload.bin nor boot.img found in {archive_path}")

            boot_img = Path(zf.extract(members["boot.img"], staging_dir))
            vendor_boot_img = (
                Path(zf.extract(members["vendor_boot.img"], staging_dir))
                if "vendor_boot.img" in members
                else None
            )

            super_key = next(
                (k for k in ("super.img", "super.img.xz", "super.img.gz") if k in members),
                None,
            )
            if not super_key:
                raise FileNotFoundError(f"super.img(.xz/.gz) not found inside {archive_path}")

            extracted_super = Path(zf.extract(members[super_key], staging_dir))
            super_img = staging_dir / "super.img"

            if extracted_super.suffix == ".xz":
                with lzma.open(extracted_super, "rb") as src, super_img.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                extracted_super.unlink()
            elif extracted_super.suffix == ".gz":
                with gzip.open(extracted_super, "rb") as src, super_img.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                extracted_super.unlink()

    # Unpack kernel + ramdisk (+ merge vendor_boot if Android 12+ GKI)
    kernel, initrd, dtb = unpack_android_boot_img(boot_img, staging_dir)
    if vendor_boot_img is not None:
        initrd, vendor_dtb = merge_vendor_boot_ramdisk(vendor_boot_img, initrd, staging_dir)
        if vendor_dtb is not None:
            dtb = vendor_dtb

    return ExtractedAndroidArtifacts(
        kernel=kernel,
        initrd=initrd,
        super_img=super_img,
        dtb=dtb,
    )

def _normalize_arch(arch: str) -> str:
    if arch in ("aarch64", "arm64"):
        return "arm64"
    if arch in ("x86_64", "amd64"):
        return "amd64"
    raise ValueError(f"Unsupported architecture for payload-dumper-go: {arch}")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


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
                f"SHA-256 mismatch for {artifact.archive_name}: "
                f"expected {artifact.sha256}, got {actual_hash}"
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
    cmd: Sequence[str | PathLike[str]],
    check: bool = True,
    input_text: str | None = None,
    capture_output: bool = False,
) -> subprocess.CompletedProcess[str]:
    print(f"[EXEC] {' '.join(map(str, cmd))}")
    return subprocess.run(cmd, check=check, text=True, input=input_text, capture_output=capture_output)