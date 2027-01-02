#!/usr/bin/env python3
import argparse
import errno
import getpass
import hashlib
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from android_provisioner import AndroidInstallRequest
from multiboot_common import (
    DISTROS,
    EXTREPO_PACKAGE,
    FLATHUB_REMOTE_NAME,
    FLATHUB_REMOTE_URL,
    FLATPAK_PACKAGE,
    RPMFUSION_APPSTREAM_PACKAGES,
    SNAP_CLASSIC_PATH,
    SNAPD_PACKAGE,
    SNAPD_SOCKET,
    DistroConfig,
    get_effective_uid,
    get_installer_arch_spec,
    get_iommu_kernel_options,
)
from multiboot_common import run_command as run

CACHE_DIR = Path("/tmp/multiboot_installer_cache")
PROJECT_ROOT = Path(__file__).resolve().parent
LEGACY_CACHE_DIR = Path("/var/cache/multiboot_installer")
REFIND_CACHE_DIR = Path("/var/tmp/multiboot_installer_cache")
MOK_DIR = CACHE_DIR / "mok"
MOUNT_ROOT = Path("/mnt/multiboot_target")
HOST_RESOLV_CONF = Path("/etc/resolv.conf")
SWAP_BUDGET_PERCENT = 18
SWAP_MINIMUM_RESERVE_BYTES = 1024**3
GIB = 1024**3
BTRFS_OPTS = "defaults,noatime,compress=zstd:1,space_cache=v2"
BTRFS_NOCOW_OPTS = "defaults,noatime,nodatacow"
EFI_SYSTEM_PARTITION_GUID = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
REFIND_VERSION = "0.14.2"
REFIND_ZIP_URL = (
    f"https://sourceforge.net/projects/refind/files/{REFIND_VERSION}/refind-bin-{REFIND_VERSION}.zip/download"
)
MSTTCORE_FONTS_RPM_NAME = "msttcore-fonts-installer-2.6-1.noarch.rpm"
MSTTCORE_FONTS_RPM_URL = f"https://downloads.sourceforge.net/project/mscorefonts2/rpms/{MSTTCORE_FONTS_RPM_NAME}"
MSTTCORE_FONTS_RPM_SHA256 = "55d7f3a86533225634ff3ea2384b4356d9665a29cc7eeacff16602a1714afbb4"
STARSHIP_VERSION = "1.28.0"
STARSHIP_X86_64_URL = (
    f"https://github.com/starship/starship/releases/download/v{STARSHIP_VERSION}/"
    "starship-x86_64-unknown-linux-gnu.tar.gz"
)
STARSHIP_X86_64_SHA256 = "354eb37cf2e7ccbaead900d07e7b2f20e3e981ad0b2e6ea1390572fc5cb1d136"
STARSHIP_AARCH64_URL = (
    f"https://github.com/starship/starship/releases/download/v{STARSHIP_VERSION}/"
    "starship-aarch64-unknown-linux-musl.tar.gz"
)
STARSHIP_AARCH64_SHA256 = "d29296faadd11db877086492dca0a3e8bb042ddaf9c3501323102a35ea20a499"
FONT_POLICY_MICROSOFT = "microsoft"
FONT_POLICY_ALTERNATIVES = "alternatives"


@dataclass(frozen=True)
class SwapBudget:
    total_limit_bytes: int
    per_distro_limit_bytes: int


FEDORA_AMD_GPU_PACKAGES = (
    "amd-gpu-firmware",
    "mesa-dri-drivers",
    "mesa-va-drivers",
    "mesa-vulkan-drivers",
)
FEDORA_NOUVEAU_GPU_PACKAGES = (
    "xorg-x11-drv-nouveau",
)
FEDORA_VIRGL_PACKAGES = (
    "virglrenderer",
    "spice-vdagent",
)
FEDORA_HYPERV_GPU_PACKAGES = (
    "hyperv-daemons",
    "hyperv-tools",
)
FEDORA_FBDEV_GPU_PACKAGES = ("xorg-x11-drv-fbdev",)
FEDORA_ROCM_PACKAGES = ("rocm",)
FEDORA_ROCM_DEV_PACKAGES = ("rocm-devel",)
FEDORA_ROCM_SUPPORTED_ARCHES = frozenset({"x86_64"})
RPMFUSION_GPG_KEY_FILES = (
    "RPM-GPG-KEY-rpmfusion-free-fedora-2020",
    "RPM-GPG-KEY-rpmfusion-nonfree-fedora-2020",
)
ETCKEEPER_PRIVATE_KEY_PATHS = (
    "secureboot-mok/MOK.key",
    "pki/akmods/private/private_key.priv",
)
DEBIAN_AMD_GPU_PACKAGES = (
    "firmware-amd-graphics",
    "firmware-misc-nonfree",
    "libgl1-mesa-dri",
    "mesa-va-drivers",
    "mesa-vulkan-drivers",
)
DEBIAN_NOUVEAU_GPU_PACKAGES = (
    "xserver-xorg-video-nouveau",
)
DEBIAN_VIRGL_PACKAGES = (
    "virglrenderer",
    "spice-vdagent",
)
DEBIAN_HYPERV_GPU_PACKAGES = (
    "hyperv-daemons",
    "xserver-xorg-video-fbdev",
)
DEBIAN_VMWARE_TOOLS_PACKAGES = (
    "open-vm-tools-desktop",
)
DEBIAN_ROCM_PACKAGES = (
    "libamdhip64-5",
    "rocm-opencl-icd",
    "rocminfo",
    "rocm-smi",
)
DEBIAN_ROCM_DEV_PACKAGES = (
    "hipcc",
    "libamdhip64-dev",
    "librocblas-dev",
    "libhipblas-dev",
    "libmiopen-dev",
    "librocfft-dev",
    "libhipfft-dev",
    "librccl-dev",
    "librocrand-dev",
)
ALPINE_AMD_GPU_PACKAGES = (
    "linux-firmware-amdgpu",
    "mesa-dri-gallium",
    "mesa-va-gallium",
    "mesa-vulkan-ati",
)
ALPINE_NOUVEAU_GPU_PACKAGES = (
    "xf86-video-nouveau",
    "linux-firmware-nvidia",
)
ALPINE_VIRGL_PACKAGES = (
    "virglrenderer",
    "spice-vdagent",
)
ALPINE_HYPERV_GPU_PACKAGES = (
    "hyperv-daemons",
)
ALPINE_VMWARE_TOOLS_PACKAGES = (
    "open-vm-tools",
    "open-vm-tools-openrc",
    "open-vm-tools-gtk",
)
ALPINE_ROCM_PACKAGES = (
    "libamdhip64",
    "rocm-opencl-icd",
    "rocminfo",
    "rocm-smi",
)
ALPINE_ROCM_DEV_PACKAGES = ("hipcc",)
ALPINE_BRANCH = "v3.24"
ALPINE_VERSION = "3.24.4"
BOX64_RELEASE = "v0.4.6"
BOX86_COMMIT = "bb716a2a6576cc06da811bf55e31e2f6f03b7596"
EFI_PARTITION_END_MIB = 1025
BOOT_PARTITION_END_MIB = 5121
DEBIAN_I386_COMPAT_PACKAGES = [
    "libc6:i386",
    "libgcc-s1:i386",
    "libstdc++6:i386",
    "zlib1g:i386",
    "libncurses6:i386",
    "libtinfo6:i386",
    "libx11-6:i386",
    "libxext6:i386",
    "libxrender1:i386",
    "libxrandr2:i386",
    "libxfixes3:i386",
    "libxi6:i386",
    "libxcursor1:i386",
    "libxinerama1:i386",
    "libgl1:i386",
    "libglx-mesa0:i386",
    "libasound2t64:i386",
    "libpulse0:i386",
    "libfontconfig1:i386",
    "libfreetype6:i386",
]
FEDORA_I686_COMPAT_PACKAGES = [
    "glibc.i686",
    "libgcc.i686",
    "libstdc++.i686",
    "zlib-ng-compat.i686",
    "ncurses-libs.i686",
    "libX11.i686",
    "libXext.i686",
    "libXrender.i686",
    "libXrandr.i686",
    "libXfixes.i686",
    "libXi.i686",
    "libXcursor.i686",
    "libXinerama.i686",
    "mesa-libGL.i686",
    "alsa-lib.i686",
    "pulseaudio-libs.i686",
    "fontconfig.i686",
    "freetype.i686",
]
DEBIAN_ARMHF_COMPAT_PACKAGES = [
    "libc6:armhf",
    "libgcc-s1:armhf",
    "libstdc++6:armhf",
    "zlib1g:armhf",
    "libncurses6:armhf",
    "libtinfo6:armhf",
    "libx11-6:armhf",
    "libxext6:armhf",
    "libxrender1:armhf",
    "libxrandr2:armhf",
    "libxfixes3:armhf",
    "libxi6:armhf",
    "libxcursor1:armhf",
    "libxinerama1:armhf",
    "libgl1:armhf",
    "libglx-mesa0:armhf",
    "libasound2t64:armhf",
    "libpulse0:armhf",
    "libfontconfig1:armhf",
    "libfreetype6:armhf",
]


def get_arch_spec() -> dict[str, str]:
    try:
        return get_installer_arch_spec()
    except ValueError as exc:
        raw = str(exc)
        sys.exit(f"Error: Unsupported CPU architecture '{raw}'. Supported: arm64/aarch64, amd64/x86_64.")


def get_dm_subvolume_config(distro: DistroConfig) -> tuple[str, str] | None:
    dm_subvol = distro["dm_subvol"]
    dm_mount = distro["dm_mount"]
    if dm_subvol is None and dm_mount is None:
        return None
    if dm_subvol is None or dm_mount is None:
        raise ValueError(f"Incomplete display-manager mount configuration for '{distro['id']}'.")
    return dm_subvol, dm_mount


def get_rpmfusion_release_packages() -> list[str]:
    release = subprocess.run(
        ["rpm", "-E", "%fedora"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if not release.isdigit():
        raise RuntimeError(f"Unable to determine Fedora release version from rpm: {release!r}")

    return [
        f"https://mirrors.rpmfusion.org/free/fedora/rpmfusion-free-release-{release}.noarch.rpm",
        f"https://mirrors.rpmfusion.org/nonfree/fedora/rpmfusion-nonfree-release-{release}.noarch.rpm",
    ]


def install_fedora_rpmfusion_repositories(target: Path, fedora_arch: str, package_urls: list[str]):
    if not package_urls:
        return
    signing_key_dir = target / "usr" / "share" / "distribution-gpg-keys" / "rpmfusion"
    for key_name in RPMFUSION_GPG_KEY_FILES:
        key_path = signing_key_dir / key_name
        if key_path.is_symlink() or not key_path.is_file():
            raise FileNotFoundError(f"Trusted RPM Fusion signing key is missing: {key_path}")
        chroot_run(
            target,
            ["rpmkeys", "--import", f"/usr/share/distribution-gpg-keys/rpmfusion/{key_name}"],
        )
    run(
        [
            "dnf",
            "-y",
            "--use-host-config",
            f"--installroot={target.as_posix()}",
            f"--forcearch={fedora_arch}",
            "--disablerepo=*",
            "--setopt=localpkg_gpgcheck=1",
            "install",
            *package_urls,
        ]
    )


def ensure_fedora_rpmfusion_gpg_keys(target: Path, release: str):
    share_key_dir = target / "usr" / "share" / "pki" / "rpm-gpg"
    legacy_key_dir = target / "etc" / "pki" / "rpm-gpg"
    for repository in ("free", "nonfree"):
        key_name = f"RPM-GPG-KEY-rpmfusion-{repository}-fedora-{release}"
        key_path = share_key_dir / key_name
        if key_path.exists() or key_path.is_symlink():
            if key_path.is_file():
                continue
            raise RuntimeError(f"RPM Fusion GPG key alias is invalid: {key_path}")

        source_name = f"RPM-GPG-KEY-rpmfusion-{repository}-fedora-2020"
        source_path = next(
            (
                directory / source_name
                for directory in (share_key_dir, legacy_key_dir)
                if (directory / source_name).is_file()
            ),
            None,
        )
        if source_path is None:
            raise RuntimeError(f"RPM Fusion GPG key is missing from the Fedora installroot: {source_name}")

        share_key_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_path, key_path)


def install_fedora_starship(target: Path, fedora_arch: str):
    if fedora_arch == "x86_64":
        target_triple = "x86_64-unknown-linux-gnu"
        url = STARSHIP_X86_64_URL
        sha256 = STARSHIP_X86_64_SHA256
    elif fedora_arch == "aarch64":
        target_triple = "aarch64-unknown-linux-musl"
        url = STARSHIP_AARCH64_URL
        sha256 = STARSHIP_AARCH64_SHA256
    else:
        print(f"[WARN] Skipping optional Starship installation; no pinned Fedora binary for {fedora_arch}.")
        return

    archive_path = CACHE_DIR / f"starship-v{STARSHIP_VERSION}-{target_triple}.tar.gz"
    download_verified_file(url, archive_path, sha256)
    with tarfile.open(archive_path, "r:gz") as archive:
        try:
            member = archive.getmember("starship")
        except KeyError as exc:
            raise RuntimeError(f"Starship release archive does not contain its executable: {archive_path}") from exc
        if not member.isfile():
            raise RuntimeError(f"Starship release archive does not contain its executable: {archive_path}")
        binary = archive.extractfile(member)
        if binary is None:
            raise RuntimeError(f"Unable to read Starship executable from release archive: {archive_path}")
        destination = target / "usr" / "local" / "bin" / "starship"
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_name = tempfile.mkstemp(prefix=".starship.", dir=destination.parent)
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(fd, "wb") as temporary_file, binary:
                shutil.copyfileobj(binary, temporary_file)
            temporary_path.chmod(0o755)
            temporary_path.replace(destination)
        finally:
            temporary_path.unlink(missing_ok=True)


def install_rpmfusion_appstream_data(target: Path, fedora_arch: str, release: str, cache_arg: list[str]):
    key_args = []
    for repository in ("free", "nonfree"):
        key_path = (
            target
            / "usr"
            / "share"
            / "pki"
            / "rpm-gpg"
            / f"RPM-GPG-KEY-rpmfusion-{repository}-fedora-{release}"
        )
        if not key_path.is_file():
            raise FileNotFoundError(f"RPM Fusion GPG key is missing from the Fedora installroot: {key_path}")
        repo_prefix = f"rpmfusion-{repository}"
        repo_ids = set()
        for repo_dir in (target / "etc" / "yum.repos.d", target / "usr" / "share" / "dnf5" / "repos.d"):
            if not repo_dir.is_dir():
                continue
            for repo_file in repo_dir.glob("*.repo"):
                for line in repo_file.read_text(encoding="utf-8").splitlines():
                    section = line.strip()
                    if section.startswith("[") and section.endswith("]"):
                        repo_id = section[1:-1]
                        if repo_id == repo_prefix or repo_id.startswith(f"{repo_prefix}-"):
                            repo_ids.add(repo_id)
        if not repo_ids:
            raise RuntimeError(f"No RPM Fusion {repository} repository sections found in the Fedora installroot.")
        key_uri = key_path.resolve().as_uri()
        key_args.extend(f"--setopt={repo_id}.gpgkey={key_uri}" for repo_id in sorted(repo_ids))

    run(
        [
            "dnf",
            "-y",
            f"--installroot={target.as_posix()}",
            f"--forcearch={fedora_arch}",
            *key_args,
            "install",
            *RPMFUSION_APPSTREAM_PACKAGES,
            *cache_arg,
        ]
    )


def set_target_passwords(target: Path, username: str, password: str, root_password: str | None = None):
    if username == "root":
        raise ValueError("The initial username cannot be 'root'.")
    shadow_file = target / "etc" / "shadow"
    if shadow_file.is_symlink() or not shadow_file.is_file():
        raise RuntimeError(f"Target shadow password file is missing or invalid: {shadow_file}")

    def hash_password(password: str) -> str:
        result = subprocess.run(
            ["openssl", "passwd", "-6", "-stdin"],
            check=True,
            capture_output=True,
            text=True,
            input=f"{password}\n",
        )
        password_hash = result.stdout.strip()
        if not password_hash.startswith("$6$"):
            raise RuntimeError("OpenSSL did not produce a SHA-512 crypt password hash.")
        return password_hash

    hashes = {
        "root": hash_password(root_password if root_password is not None else password),
        username: hash_password(password),
    }
    changed = set()
    today = str(int(time.time() // 86400))
    lines = shadow_file.read_text(encoding="utf-8").splitlines()
    for index, line in enumerate(lines):
        fields = line.split(":")
        if fields[0] in hashes:
            if len(fields) < 9:
                raise RuntimeError(f"Malformed shadow entry for {fields[0]} in {shadow_file}")
            fields[1] = hashes[fields[0]]
            fields[2] = today
            lines[index] = ":".join(fields)
            changed.add(fields[0])

    missing = hashes.keys() - changed
    if missing:
        raise RuntimeError(f"Missing shadow entries in {shadow_file}: {', '.join(sorted(missing))}")

    metadata = shadow_file.stat()
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=shadow_file.parent, prefix=".shadow.", delete=False
        ) as temp_file:
            temp_path = Path(temp_file.name)
            temp_file.write("\n".join(lines) + "\n")
            temp_file.flush()
            os.fsync(temp_file.fileno())
        os.chown(temp_path, metadata.st_uid, metadata.st_gid)
        os.chmod(temp_path, stat.S_IMODE(metadata.st_mode))
        # The target is offline; update its shadow database without relying on PAM or its lock setup.
        os.replace(temp_path, shadow_file)
    finally:
        if temp_path and temp_path.exists():
            temp_path.unlink()
    print(f"[EXEC] Updated root and {username} passwords in {shadow_file}")


def merge_cache_directory(source: Path, destination: Path):
    if not source.exists():
        return
    destination.mkdir(parents=True, exist_ok=True)
    for entry in source.iterdir():
        dest_entry = destination / entry.name
        if entry.is_dir() and not entry.is_symlink():
            if dest_entry.is_dir() and not dest_entry.is_symlink():
                merge_cache_directory(entry, dest_entry)
            elif dest_entry.exists() or dest_entry.is_symlink():
                shutil.rmtree(entry)
            else:
                shutil.move(entry, dest_entry)
        elif dest_entry.exists() or dest_entry.is_symlink():
            entry.unlink()
        else:
            shutil.move(entry, dest_entry)
    source.rmdir()


def prepare_target_package_cache(target: Path) -> Path:
    cache_root = target / "var" / "lib" / "libvirt" / "images" / ".multiboot_installer_cache"
    if cache_root.is_symlink():
        sys.exit(f"Error: Package cache path must not be a symlink: {cache_root}")
    cache_root.mkdir(parents=True, exist_ok=True)

    for source_root in (CACHE_DIR, LEGACY_CACHE_DIR):
        if source_root.is_symlink() or not source_root.is_dir():
            continue
        for source in list(source_root.iterdir()):
            if (
                source.is_dir()
                and not source.is_symlink()
                and source.name.startswith(("fedora_", "debian_", "alpine_"))
            ):
                print(f"Moving package cache from {source} to target storage.")
                merge_cache_directory(source, cache_root / source.name)

    alpine_arch = get_arch_spec()["alpine_arch"]
    alpine_cache = cache_root / f"alpine_{alpine_arch}"
    alpine_cache.mkdir(parents=True, exist_ok=True)
    for source_root in (CACHE_DIR, LEGACY_CACHE_DIR, cache_root):
        if source_root.is_symlink() or not source_root.is_dir():
            continue
        for suffix in ("", ".part"):
            source = source_root / f"alpine-minirootfs-{alpine_arch}.tar.gz{suffix}"
            destination = alpine_cache / source.name
            if source == destination or source.is_symlink() or not source.is_file():
                continue
            if destination.is_symlink():
                sys.exit(f"Error: Alpine rootfs cache path must not be a symlink: {destination}")
            if destination.exists() and not destination.is_file():
                sys.exit(f"Error: Expected a file at the Alpine rootfs cache path: {destination}")
            if destination.is_file() and destination.stat().st_size >= source.stat().st_size:
                source.unlink()
                continue
            if destination.exists():
                destination.unlink()
            print(f"Moving cached Alpine rootfs download to target storage: {destination}")
            shutil.move(source, destination)
    return cache_root


def prepare_installer_cache():
    if CACHE_DIR.is_symlink():
        sys.exit(f"Error: Installer cache path must not be a symlink: {CACHE_DIR}")
    CACHE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not CACHE_DIR.is_dir() or CACHE_DIR.stat().st_uid != get_effective_uid():
        sys.exit(f"Error: Installer cache must be a directory owned by the current user: {CACHE_DIR}")
    CACHE_DIR.chmod(0o700)


def download_cached_file(url: str, destination: Path):
    if destination.is_file() and destination.stat().st_size > 0:
        print(f"[CACHE] Reusing {destination}")
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(f"{destination.name}.part")
    print(f"--- Downloading {url} ---")
    run(["curl", "-L", "--fail", "--continue-at", "-", "-o", str(partial), url])
    if not partial.is_file() or partial.stat().st_size == 0:
        raise RuntimeError(f"Download did not produce a non-empty cache file: {destination}")
    partial.replace(destination)


def download_verified_file(url: str, destination: Path, expected_sha256: str):
    download_cached_file(url, destination)
    actual_sha256 = hashlib.sha256(destination.read_bytes()).hexdigest()
    if actual_sha256.lower() != expected_sha256.lower():
        destination.unlink()
        raise ValueError(f"SHA-256 verification failed for downloaded file: {destination}")


def install_fedora_microsoft_fonts(target: Path, rpm_cache_path: Path):
    rpm_target_path = target / "var" / "tmp" / MSTTCORE_FONTS_RPM_NAME
    rpm_target_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(rpm_cache_path, rpm_target_path)
    try:
        dependencies = chroot_run(
            target,
            [
                "dnf",
                "-y",
                "--setopt=retries=1",
                "install",
                "cabextract",
                "curl",
                "fontconfig",
                "xorg-x11-font-utils",
            ],
            check=False,
        )
        if dependencies.returncode != 0:
            print(
                "[WARN] Could not install Microsoft font prerequisites; continuing without Microsoft fonts. "
                "Restore repository access and install the fonts later."
            )
            return
        # The verified SHA-256 pins this third-party RPM without trusting an external signing key.
        result = chroot_run(
            target,
            ["rpm", "--nosignature", "--nodigest", "-Uvh", f"/var/tmp/{MSTTCORE_FONTS_RPM_NAME}"],
            check=False,
        )
        if result.returncode != 0:
            print(
                "[WARN] Microsoft fonts could not be installed; continuing without them. "
                "Restore network access and retry the font package later."
            )
    finally:
        rpm_target_path.unlink(missing_ok=True)


def ensure_fedora_zram(target: Path, arch: dict[str, str], cache_args: list[str]):
    package_query = ["rpm", "-q", "zram-generator-defaults"]
    result = chroot_run(target, package_query, check=False, capture_output=True)
    if result.returncode == 0:
        return

    print("Fedora zram support is missing; installing zram-generator-defaults.")
    run(
        [
            "dnf",
            "-y",
            "--use-host-config",
            f"--installroot={target.as_posix()}",
            f"--forcearch={arch['fedora_arch']}",
            "install",
            "zram-generator-defaults",
            *cache_args,
        ]
    )
    chroot_run(target, package_query)


def install_fedora_amd_gpu_support(
    target: Path,
    arch: dict[str, str],
    cache_args: list[str],
    install_rocm: bool,
    install_rocm_dev: bool,
):
    fedora_arch = arch["fedora_arch"]
    packages: list[str] = list(FEDORA_AMD_GPU_PACKAGES)
    packages.extend(FEDORA_NOUVEAU_GPU_PACKAGES)
    packages.extend(FEDORA_VIRGL_PACKAGES)
    packages.extend(FEDORA_HYPERV_GPU_PACKAGES)
    if fedora_arch == "x86_64":
        packages.extend(FEDORA_FBDEV_GPU_PACKAGES)
    else:
        print(f"[INFO] Skipping Fedora fbdev driver packages for unsupported architecture {fedora_arch}.")
    if install_rocm:
        if fedora_arch in FEDORA_ROCM_SUPPORTED_ARCHES:
            packages.extend(FEDORA_ROCM_PACKAGES)
            if install_rocm_dev:
                packages.extend(FEDORA_ROCM_DEV_PACKAGES)
        else:
            print(f"[INFO] Skipping Fedora ROCm packages for unsupported architecture {fedora_arch}.")
    print("Installing AMD/Nouveau GPU graphics packages and selected ROCm packages from Fedora repositories.")
    run(
        [
            "dnf",
            "-y",
            "--use-host-config",
            f"--installroot={target.as_posix()}",
            f"--forcearch={arch['fedora_arch']}",
            "install",
            "--skip-unavailable",
            "--skip-broken",
            "--from-repo=fedora,updates",
            *packages,
            *cache_args,
        ]
    )


def available_debian_packages(target: Path, candidates: tuple[str, ...]) -> list[str]:
    available = []
    unavailable = []
    for package in candidates:
        result = chroot_run(target, ["apt-cache", "policy", package], capture_output=True)
        candidate = next(
            (
                line.split(":", 1)[1].strip()
                for line in (result.stdout or "").splitlines()
                if line.strip().startswith("Candidate:")
            ),
            None,
        )
        if candidate and candidate != "(none)":
            available.append(package)
        else:
            unavailable.append(package)
    if unavailable:
        print(f"Skipping unavailable Debian packages: {', '.join(unavailable)}")
    return available


def _alpine_package_available(target: Path, package: str) -> bool:
    result = chroot_run(
        target,
        ["/sbin/apk", "search", "-x", package],
        check=False,
        capture_output=True,
    )
    if result.returncode == 1:
        if (result.stdout or "").strip() or (result.stderr or "").strip():
            result.check_returncode()
        return False
    if result.returncode != 0:
        result.check_returncode()
    return bool((result.stdout or "").strip())


def available_alpine_packages(target: Path, candidates: tuple[str, ...]) -> list[str]:
    available = []
    unavailable = []
    for package in candidates:
        if _alpine_package_available(target, package):
            available.append(package)
        else:
            unavailable.append(package)
    if unavailable:
        print(f"Skipping unavailable Alpine packages: {', '.join(unavailable)}")
    return available


def locate_refind_assets() -> tuple[Path | None, Path | None]:
    """Finds refind_<arch>.efi and btrfs_<arch>.efi on the host live system."""
    arch = get_arch_spec()
    sfx = arch["efi_suffix"]
    refind_bin: Path | None = None
    btrfs_drv: Path | None = None

    search_roots = [
        Path("/usr/share/refind"),
        Path("/usr/lib/refind"),
        Path("/boot/efi/EFI/refind"),
    ]
    for root in search_roots:
        for candidate in [root / f"refind_{sfx}.efi", root / "refind" / f"refind_{sfx}.efi"]:
            if candidate.exists():
                refind_bin = candidate
                break
        for drv in [
            root / f"drivers_{sfx}" / f"btrfs_{sfx}.efi",
            root / "refind" / f"drivers_{sfx}" / f"btrfs_{sfx}.efi",
        ]:
            if drv.exists():
                btrfs_drv = drv
                break
        if refind_bin:
            break
    return refind_bin, btrfs_drv


def ensure_refind_distro_icons(refind_dir: Path, source_icons_dir: Path | None = None) -> None:
    icons_dir = refind_dir / "icons"
    icons_dir.mkdir(parents=True, exist_ok=True)
    if source_icons_dir is not None:
        for icon_name in ("os_debian.png", "os_fedora.png"):
            destination = icons_dir / icon_name
            if destination.is_file():
                continue
            source = source_icons_dir / icon_name
            if not source.is_file():
                raise FileNotFoundError(f"rEFInd distro icon is missing: {source}")
            shutil.copy2(source, destination)

    alpine_icon = icons_dir / "os_alpine.png"
    if not alpine_icon.is_file():
        shutil.copy2(PROJECT_ROOT / "config" / "refind" / "icons" / "os_alpine.png", alpine_icon)


def stage_upstream_refind():
    """Downloads and extracts upstream refind-bin into /usr/share/refind if missing."""
    if REFIND_CACHE_DIR.is_symlink():
        sys.exit(f"Error: rEFInd cache path must not be a symlink: {REFIND_CACHE_DIR}")
    REFIND_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    if not REFIND_CACHE_DIR.is_dir() or REFIND_CACHE_DIR.stat().st_uid != get_effective_uid():
        sys.exit(f"Error: rEFInd cache must be a directory owned by the current user: {REFIND_CACHE_DIR}")
    REFIND_CACHE_DIR.chmod(0o700)
    zip_path = REFIND_CACHE_DIR / f"refind-bin-{REFIND_VERSION}.zip"
    target_partial = zip_path.with_name(f"{zip_path.name}.part")
    if zip_path.is_symlink() or target_partial.is_symlink():
        sys.exit(f"Error: rEFInd cache files must not be symlinks: {zip_path}")
    if zip_path.exists() and not zip_path.is_file():
        sys.exit(f"Error: Expected a file at the rEFInd cache path: {zip_path}")
    if target_partial.exists() and not target_partial.is_file():
        sys.exit(f"Error: Expected a file at the partial rEFInd cache path: {target_partial}")

    cache_sources = (CACHE_DIR, LEGACY_CACHE_DIR)
    for source_root in cache_sources:
        if source_root.is_symlink() or not source_root.is_dir():
            continue
        cached_zip = source_root / zip_path.name
        if cached_zip.is_symlink() or not cached_zip.is_file() or cached_zip.stat().st_size == 0:
            continue
        if not zip_path.is_file() or cached_zip.stat().st_size > zip_path.stat().st_size:
            if zip_path.exists():
                zip_path.unlink()
            if target_partial.exists():
                target_partial.unlink()
            shutil.move(cached_zip, zip_path)
        else:
            cached_zip.unlink()

    if not zip_path.is_file() or zip_path.stat().st_size == 0:
        for source_root in cache_sources:
            if source_root.is_symlink() or not source_root.is_dir():
                continue
            cached_partial = source_root / f"{zip_path.name}.part"
            if cached_partial.is_symlink() or not cached_partial.is_file():
                continue
            if not target_partial.is_file() or cached_partial.stat().st_size > target_partial.stat().st_size:
                if target_partial.exists():
                    target_partial.unlink()
                shutil.move(cached_partial, target_partial)
            else:
                cached_partial.unlink()
    else:
        if target_partial.exists():
            target_partial.unlink()
        for source_root in cache_sources:
            if source_root.is_symlink() or not source_root.is_dir():
                continue
            cached_partial = source_root / f"{zip_path.name}.part"
            if cached_partial.is_file() and not cached_partial.is_symlink():
                cached_partial.unlink()
    extract_dir = REFIND_CACHE_DIR / "refind_extracted"

    download_cached_file(REFIND_ZIP_URL, zip_path)

    if extract_dir.exists():
        shutil.rmtree(extract_dir)
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(extract_dir)

    src_root = next(extract_dir.glob("refind-bin-*")) / "refind"
    dest_root = Path("/usr/share/refind")
    if dest_root.exists():
        shutil.rmtree(dest_root)
    shutil.copytree(src_root, dest_root)
    shutil.rmtree(extract_dir)


def preflight_check():
    """Validates host architecture, UEFI state, and required CLI tools before touching any disk."""
    arch = get_arch_spec()
    print(f"\n=== Running Preflight Environment Checks ({arch['family']} / {arch['fedora_arch']}) ===")

    if not Path("/sys/firmware/efi").is_dir():
        sys.exit("Error: System is not booted in UEFI mode (/sys/firmware/efi missing). Reboot in UEFI mode.")

    tool_packages = {
        "parted": ("parted", "parted"),
        "sgdisk": ("gdisk", "gdisk"),
        "wipefs": ("util-linux", "util-linux"),
        "blkid": ("util-linux", "util-linux"),
        "mkfs.fat": ("dosfstools", "dosfstools"),
        "mkfs.ext4": ("e2fsprogs", "e2fsprogs"),
        "mkfs.btrfs": ("btrfs-progs", "btrfs-progs"),
        "btrfs": ("btrfs-progs", "btrfs-progs"),
        "dnf": ("dnf5", "dnf"),
        "debootstrap": ("debootstrap", "debootstrap"),
        "curl": ("curl", "curl"),
        "tar": ("tar", "tar"),
        "openssl": ("openssl", "openssl"),
        "sbsign": ("sbsigntools", "sbsigntool"),
        "sbverify": ("sbsigntools", "sbverify"),
        "mokutil": ("mokutil", "mokutil"),
        "efibootmgr": ("efibootmgr", "efibootmgr"),
    }

    missing_tools = [tool for tool in tool_packages if shutil.which(tool) is None]
    if missing_tools:
        print(f"Missing required host tools: {', '.join(missing_tools)}")
        ans = input("Attempt to install missing packages automatically now? [Y/n]: ").strip().lower()
        if ans in ("", "y", "yes"):
            if shutil.which("dnf"):
                dnf_cache = CACHE_DIR / "host-dnf"
                dnf_cache.mkdir(parents=True, exist_ok=True)
                pkgs = sorted({tool_packages[t][0] for t in missing_tools})
                run(
                    [
                        "dnf",
                        "-y",
                        "--setopt=max_parallel_downloads=10",
                        f"--setopt=cachedir={dnf_cache}",
                        "--setopt=keepcache=True",
                        "install",
                        *pkgs,
                    ]
                )
            elif shutil.which("apt-get"):
                apt_cache = CACHE_DIR / "host-apt"
                apt_archives = apt_cache / "archives"
                apt_lists = apt_cache / "lists"
                for apt_dir in (apt_archives / "partial", apt_lists / "partial"):
                    apt_dir.mkdir(parents=True, exist_ok=True)
                apt_opts = [
                    "-o",
                    f"Dir::Cache::archives={apt_archives}",
                    "-o",
                    f"Dir::State::lists={apt_lists}",
                ]
                pkgs = sorted({tool_packages[t][1] for t in missing_tools})
                run(["apt-get", *apt_opts, "update"])
                run(["apt-get", *apt_opts, "install", "-y", *pkgs])
            else:
                sys.exit("No supported package manager (dnf/apt-get) found to auto-install dependencies.")
        else:
            sys.exit("Aborted due to missing host dependencies.")

    still_missing = [tool for tool in tool_packages if shutil.which(tool) is None]
    if still_missing:
        sys.exit(f"Error: The following required tools are still missing: {', '.join(still_missing)}")

    mkswap_check = subprocess.run(["btrfs", "filesystem", "mkswapfile", "--help"], capture_output=True, text=True)
    if mkswap_check.returncode != 0:
        sys.exit("Error: Installed btrfs-progs does not support 'btrfs filesystem mkswapfile' (requires >= 6.1).")

    refind_bin, _ = locate_refind_assets()
    if not refind_bin:
        print(f"rEFInd binary (refind_{arch['efi_suffix']}.efi) not found; staging upstream rEFInd.")
        stage_upstream_refind()
        refind_bin, _ = locate_refind_assets()
        if not refind_bin:
            sys.exit(f"Error: refind_{arch['efi_suffix']}.efi is required for UEFI Secure Boot setup.")

    print(f"[OK] Preflight checks passed for {arch['family']} UEFI environment.")


@contextmanager
def temporary_chroot_resolv_conf(target: Path):
    try:
        host_resolv_conf = HOST_RESOLV_CONF.read_bytes()
    except OSError as exc:
        raise RuntimeError(f"Unable to read host DNS configuration from {HOST_RESOLV_CONF}.") from exc
    if not host_resolv_conf.strip():
        raise RuntimeError(f"Host DNS configuration is empty: {HOST_RESOLV_CONF}.")

    target_resolv_conf = target / "etc" / "resolv.conf"
    target_resolv_conf.parent.mkdir(parents=True, exist_ok=True)
    original_link = os.readlink(target_resolv_conf) if target_resolv_conf.is_symlink() else None
    original_contents = None
    original_mode = 0o644
    if original_link is None and target_resolv_conf.exists():
        if not target_resolv_conf.is_file():
            raise RuntimeError(f"Unexpected resolver configuration path in target: {target_resolv_conf}.")
        original_contents = target_resolv_conf.read_bytes()
        original_mode = stat.S_IMODE(target_resolv_conf.stat().st_mode)

    try:
        if original_link is not None or original_contents is not None:
            target_resolv_conf.unlink()
        target_resolv_conf.write_bytes(host_resolv_conf)
        target_resolv_conf.chmod(0o644)
        yield
    finally:
        if target_resolv_conf.is_symlink() or target_resolv_conf.exists():
            target_resolv_conf.unlink()
        if original_link is not None:
            target_resolv_conf.symlink_to(original_link)
        elif original_contents is not None:
            target_resolv_conf.write_bytes(original_contents)
            target_resolv_conf.chmod(original_mode)


@contextmanager
def chroot_env(
    target: Path,
    extra_binds: list[tuple[Path, Path]] | None = None,
    mount_run: bool = True,
    mount_efivars: bool = True,
):
    binds = ["dev", "dev/pts", "proc", "sys"]
    if mount_run:
        binds.append("run")
    if mount_efivars and Path("/sys/firmware/efi/efivars").is_dir():
        binds.append("sys/firmware/efi/efivars")

    mounted = []
    with temporary_chroot_resolv_conf(target):
        try:
            for b in binds:
                src = Path("/") / b
                dst = target / b
                dst.mkdir(parents=True, exist_ok=True)
                run(["mount", "--bind", str(src), str(dst)])
                mounted.append(dst)
            for src, dst in extra_binds or []:
                src.mkdir(parents=True, exist_ok=True)
                dst.mkdir(parents=True, exist_ok=True)
                run(["mount", "--bind", str(src), str(dst)])
                mounted.append(dst)
            yield
        finally:
            for dst in reversed(mounted):
                run(["umount", "-l", str(dst)], check=False)


def chroot_run(
    target: Path,
    cmd: list,
    input_text: str | None = None,
    check: bool = True,
    capture_output: bool = False,
):
    return run(
        ["chroot", str(target), *map(str, cmd)],
        check=check,
        input_text=input_text,
        capture_output=capture_output,
    )


def get_part_path(disk: str, part_num: int) -> str:
    if any(disk.endswith(c) for c in "0123456789"):
        return f"{disk}p{part_num}"
    return f"{disk}{part_num}"


def prompt_user_config(include_mok_note: bool = True) -> dict:
    note = " & MOK Enrollment Password" if include_mok_note else ""
    print(f"\n--- Configure Initial User (UID 1000){note} ---")

    while True:
        username = input("Enter initial username (lowercase, e.g., dev): ").strip()
        if username and username != "root" and username.isalnum() and username.islower():
            break
        print("Invalid username. Use lowercase letters and numbers only; 'root' is reserved.")

    while True:
        pw1 = getpass.getpass(f"Enter password for '{username}' (applied to user & root): ")
        pw2 = getpass.getpass("Confirm password: ")
        if pw1 and pw1 == pw2:
            break
        print("Passwords did not match or were empty. Try again.")

    return {"username": username, "password": pw1, "uid": 1000, "gid": 1000}


def prompt_mok_enrollment_password() -> str:
    print("\n--- Configure Temporary MOK Enrollment Password ---")
    while True:
        password = getpass.getpass("Set a temporary MOK enrollment password: ")
        confirmation = getpass.getpass("Confirm the MOK enrollment password: ")
        if password and password == confirmation:
            return password
        print("Passwords did not match or were empty.")


def prompt_mok_key_paths(
    mok_import_dir: Path | None = None,
    mok_backup_dir: Path | None = None,
) -> tuple[Path | None, Path | None]:
    if mok_import_dir is None:
        import_value = input(
            "MOK import directory containing MOK.key, MOK.crt, and MOK.der (blank to reuse/generate): "
        )
        mok_import_dir = Path(import_value.strip()).expanduser() if import_value.strip() else None
    if mok_import_dir is not None:
        load_mok_keyset(mok_import_dir)
    if mok_backup_dir is None:
        backup_value = input("Backup directory for the selected MOK key set (blank to skip): ")
        mok_backup_dir = Path(backup_value.strip()).expanduser() if backup_value.strip() else None
    if mok_backup_dir is not None:
        validate_mok_backup_directory(mok_backup_dir)
    return mok_import_dir, mok_backup_dir


def load_install_config(config_path: Path) -> dict:
    if not config_path.is_file():
        raise FileNotFoundError(f"Install configuration does not exist: {config_path}")
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid install configuration JSON: {exc}") from exc
    if not isinstance(config, dict):
        raise ValueError("Install configuration must be a JSON object")
    return config


def validate_install_config(config: dict) -> tuple[str, list[DistroConfig], dict, str, bool, bool]:
    device = config.get("device")
    target_ids = config.get("targets")
    install_mode = config.get("install_mode", "wipe")
    if install_mode not in ("wipe", "add"):
        raise ValueError("Install mode must be 'wipe' or 'add'")
    if not isinstance(device, str) or not device.startswith("/dev/"):
        raise ValueError("Install configuration requires a valid /dev target device")
    if not Path(device).is_block_device():
        raise ValueError(f"Install target is not a block device: {device}")
    if not isinstance(target_ids, list) or not target_ids:
        raise ValueError("Install configuration requires at least one target")
    unknown = [target_id for target_id in target_ids if target_id not in {d["id"] for d in DISTROS.values()}]
    if unknown:
        raise ValueError(f"Unknown installation targets: {', '.join(unknown)}")
    selected = [next(distro for distro in DISTROS.values() if distro["id"] == target_id) for target_id in target_ids]

    if install_mode == "add":
        validate_add_targets(selected)

    has_linux = any(distro["type"] != "android" for distro in selected)
    username = config.get("username")
    user_password = config.get("user_password")
    root_password = config.get("root_password")
    mok_password = config.get("mok_password")
    if has_linux:
        if not isinstance(username, str) or not username or username == "root" or not username.isalnum():
            raise ValueError("Linux installs require a valid initial username")
        if not isinstance(user_password, str) or not user_password:
            raise ValueError("Linux installs require a user password")
        if not isinstance(root_password, str) or not root_password:
            raise ValueError("Linux installs require a root password")
    if not isinstance(mok_password, str):
        raise ValueError("Install configuration requires a MOK password")
    mok_import_dir = str(config.get("mok_import_dir") or "").strip()
    mok_backup_dir = str(config.get("mok_backup_dir") or "").strip()
    if mok_import_dir:
        selected_mok = load_mok_keyset(Path(mok_import_dir).expanduser())
        needs_mok_password = not mok_certificate_is_enrolled(selected_mok["der"])
    else:
        needs_mok_password = mok_enrollment_password_required()
    if mok_backup_dir:
        validate_mok_backup_directory(Path(mok_backup_dir).expanduser())
    if not mok_password and needs_mok_password:
        raise ValueError("Install configuration requires a MOK password unless its MOK is already enrolled")

    font_policy = FONT_POLICY_MICROSOFT if config.get("install_ms_fonts") is True else FONT_POLICY_ALTERNATIVES
    install_rocm = config.get("rocm_runtime") is True
    install_rocm_dev = install_rocm and config.get("rocm_dev") is True
    user_cfg = {
        "username": username or "",
        "password": user_password or "",
        "root_password": root_password or "",
        "mok_password": mok_password,
        "mok_import_dir": mok_import_dir,
        "mok_backup_dir": mok_backup_dir,
        "uid": 1000,
        "gid": 1000,
    }
    return device, selected, user_cfg, font_policy, install_rocm, install_rocm_dev


def validate_add_targets(selected_distros: list[DistroConfig]) -> None:
    unsupported = [distro["name"] for distro in selected_distros if distro["type"] == "android"]
    if unsupported:
        raise ValueError(
            "Android cannot be added without allocating new GPT partitions; "
            f"remove {', '.join(unsupported)} from the additive selection"
        )


def existing_fedora_partitions(disk: str) -> tuple[str, str, str, dict]:
    if not Path(disk).is_block_device():
        sys.exit(f"Error: {disk} is not a valid block device.")
    result = subprocess.run(
        [
            "lsblk",
            "--json",
            "--bytes",
            "--paths",
            "--output",
            "PATH,TYPE,PKNAME,PTTYPE,FSTYPE,LABEL,PARTLABEL,PARTTYPE,PARTN,SIZE,MOUNTPOINTS",
            disk,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    devices = json.loads(result.stdout).get("blockdevices", [])
    entries: list[dict] = []

    def collect_entries(device: dict) -> None:
        entries.append(device)
        for child in device.get("children") or []:
            collect_entries(child)

    for entry in devices:
        collect_entries(entry)

    disk_path = os.path.realpath(disk)
    matching_disks = [
        entry
        for entry in entries
        if entry.get("type") == "disk" and os.path.realpath(str(entry.get("path", ""))) == disk_path
    ]
    if len(matching_disks) != 1:
        sys.exit(f"Error: Could not inspect a single disk at {disk}.")
    device = matching_disks[0]
    if str(device.get("pttype") or "").lower() != "gpt":
        sys.exit(f"Error: {disk} must use a GPT partition table for additive installation.")
    partitions = [
        entry
        for entry in entries
        if entry.get("type") == "part"
        and (
            os.path.realpath(
                str(entry.get("pkname", ""))
                if str(entry.get("pkname", "")).startswith("/dev/")
                else f"/dev/{entry.get('pkname')}"
            )
            == disk_path
            or entry in (device.get("children") or [])
        )
    ]
    btrfs_parts = [part for part in partitions if str(part.get("fstype", "")).lower() == "btrfs"]
    if len(btrfs_parts) != 1:
        sys.exit(f"Error: Expected exactly one Btrfs partition on {disk}; found {len(btrfs_parts)}.")
    btrfs_part = btrfs_parts[0]

    efi_parts = [
        part
        for part in partitions
        if str(part.get("parttype", "")).lower() == EFI_SYSTEM_PARTITION_GUID
        or (
            str(part.get("fstype", "")).lower() in {"vfat", "fat", "fat32"}
            and str(part.get("label") or part.get("partlabel") or "").strip().lower()
            in {"efi", "efi-system", "efi system partition"}
        )
    ]
    if len(efi_parts) != 1:
        sys.exit(f"Error: Expected exactly one EFI System Partition on {disk}; found {len(efi_parts)}.")

    boot_parts = [
        part
        for part in partitions
        if str(part.get("label") or "").strip().lower() in {"boot", "fedora_boot"}
        or str(part.get("partlabel") or "").strip().lower() in {"boot", "fedora_boot"}
    ]
    if not boot_parts:
        efi_number = int(efi_parts[0].get("partn") or 0)
        btrfs_number = int(btrfs_part.get("partn") or 0)
        boot_parts = [
            part
            for part in partitions
            if str(part.get("fstype", "")).lower() == "ext4"
            and efi_number < int(part.get("partn") or 0) < btrfs_number
        ]
    if len(boot_parts) != 1:
        sys.exit(f"Error: Expected exactly one Fedora /boot partition on {disk}; found {len(boot_parts)}.")

    if not btrfs_part.get("partn"):
        sys.exit(f"Error: Could not determine the partition number for {btrfs_part.get('path')}.")
    disk_info = {
        "btrfs_number": int(btrfs_part["partn"]),
        "partitions_mounted": any(
            mount for part in partitions for mount in part.get("mountpoints") or []
        ),
    }
    return str(efi_parts[0]["path"]), str(boot_parts[0]["path"]), str(btrfs_part["path"]), disk_info


def adjacent_free_partition_end(parted_output: str, partition_number: int) -> str | None:
    partition_end: int | None = None
    free_regions: list[tuple[int, str, int]] = []
    for line in parted_output.splitlines():
        fields = line.rstrip(";").split(":")
        if len(fields) < 4:
            continue
        if fields[0].strip() == str(partition_number):
            partition_end = int(fields[2].removesuffix("B"))
        elif not fields[0].strip() and fields[-1].strip().lower() == "free space":
            free_start = int(fields[1].removesuffix("B"))
            free_end = int(fields[2].removesuffix("B"))
            free_regions.append((free_start, fields[2], free_end))

    if partition_end is None:
        raise RuntimeError(f"parted did not report partition {partition_number}")
    for free_start, free_end_text, free_end in free_regions:
        if partition_end < free_end and free_start <= partition_end + 1024 * 1024:
            return free_end_text
    return None


def grow_btrfs_partition_if_safe(disk: str, p_btrfs: str, disk_info: dict) -> bool:
    if disk_info["partitions_mounted"]:
        print(f"[INFO] A partition on {disk} is mounted; leaving partition boundaries unchanged.")
        return False
    layout = subprocess.run(
        ["parted", "-m", "-s", disk, "unit", "B", "print", "free"],
        capture_output=True,
        text=True,
        check=True,
    )
    free_end = adjacent_free_partition_end(layout.stdout, disk_info["btrfs_number"])
    if free_end is None:
        return False

    print(f"[INFO] Extending {p_btrfs} into directly adjacent unallocated space.")
    run(["parted", "-s", disk, "resizepart", str(disk_info["btrfs_number"]), free_end])
    run(["partprobe", disk])
    return True


def verify_existing_installation_pool(top_mnt: Path) -> None:
    fedora_roots = [top_mnt / "root"]
    fedora_roots.extend(
        item / "@"
        for item in top_mnt.iterdir()
        if item.is_dir() and not item.is_symlink() and item.name.startswith("fedora_")
    )
    if any((root / "etc" / "fedora-release").is_file() for root in fedora_roots):
        return

    supported_ids = {
        distro["id"] for distro in DISTROS.values() if distro["type"] in {"fedora", "debian", "alpine"}
    }
    installer_roots = (
        item / "@"
        for item in top_mnt.iterdir()
        if item.name in supported_ids
        and item.is_dir()
        and not item.is_symlink()
        and (item / "@").is_dir()
        and not (item / "@").is_symlink()
    )
    if not any((root / "etc" / "os-release").is_file() for root in installer_roots):
        sys.exit(
            "Error: The selected Btrfs filesystem does not contain a recognizable Fedora or "
            "Multi-Distro Installer Linux installation."
        )


def validate_existing_installation_pool(p_btrfs: str, selected_distros: list[DistroConfig]) -> None:
    top_mnt = MOUNT_ROOT / "btrfs_top"
    top_mnt.mkdir(parents=True, exist_ok=True)
    if os.path.ismount(top_mnt):
        sys.exit(f"Error: Refusing to inspect {p_btrfs}; {top_mnt} is already mounted.")
    run(["mount", "-o", "subvolid=5", p_btrfs, str(top_mnt)])
    try:
        verify_existing_installation_pool(top_mnt)
        validate_resumable_install_targets(top_mnt, selected_distros)

        shared_dir = top_mnt / "shared"
        if shared_dir.is_symlink():
            sys.exit("Error: Refusing to use a symlink at the Btrfs pool's shared directory.")
        for name in ("@projects", "@containers", "@swap", "@libvirt"):
            path = shared_dir / name
            if path.is_symlink():
                sys.exit(f"Error: Refusing to use a symlink at the shared Btrfs path {path}.")
            if path.exists():
                check = subprocess.run(
                    ["btrfs", "subvolume", "show", str(path)],
                    capture_output=True,
                    text=True,
                )
                if check.returncode != 0:
                    sys.exit(f"Error: Existing shared path {path} is not a Btrfs subvolume; leaving it untouched.")
    finally:
        if os.path.ismount(top_mnt):
            run(["umount", str(top_mnt)])


def find_existing_local_mok() -> dict[str, Path] | None:
    filenames = {"key": "MOK.key", "crt": "MOK.crt", "der": "MOK.der"}
    cached = {kind: MOK_DIR / name for kind, name in filenames.items()}
    if all(path.is_file() for path in cached.values()):
        return cached

    live_mok = Path("/etc/secureboot-mok")
    live = {kind: live_mok / name for kind, name in filenames.items()}
    if all(path.is_file() for path in live.values()):
        return live
    return None


def load_mok_keyset(directory: Path) -> dict[str, Path]:
    directory = directory.expanduser()
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f"MOK import path must be a non-symlink directory: {directory}")
    files = {name: directory / name for name in ("MOK.key", "MOK.crt", "MOK.der")}
    for name, path in files.items():
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"MOK import directory must contain a regular, non-symlink {name}: {path}")

    resolved = {name: path.resolve(strict=True) for name, path in files.items()}

    def openssl_bytes(args: list[str], *, description: str, input_bytes: bytes = b"") -> bytes:
        result = subprocess.run(
            ["openssl", *args],
            input=input_bytes,
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            detail = result.stderr.decode(errors="replace").strip()
            raise ValueError(f"Invalid MOK {description}: {detail or 'OpenSSL validation failed'}")
        return result.stdout

    cert_der = openssl_bytes(
        ["x509", "-in", str(resolved["MOK.crt"]), "-outform", "DER"],
        description="certificate",
    )
    if cert_der != resolved["MOK.der"].read_bytes():
        raise ValueError("MOK.der does not match the PEM certificate in MOK.crt")

    key_public = openssl_bytes(
        ["pkey", "-in", str(resolved["MOK.key"]), "-pubout", "-outform", "DER"],
        description="private key",
    )
    cert_public_pem = openssl_bytes(
        ["x509", "-in", str(resolved["MOK.crt"]), "-pubkey", "-noout"],
        description="certificate public key",
    )
    cert_public = openssl_bytes(
        ["pkey", "-pubin", "-outform", "DER"],
        input_bytes=cert_public_pem,
        description="certificate public key",
    )
    if key_public != cert_public:
        raise ValueError("MOK.key does not match the public key in MOK.crt")
    return {"key": resolved["MOK.key"], "crt": resolved["MOK.crt"], "der": resolved["MOK.der"]}


def validate_mok_backup_directory(directory: Path) -> Path:
    directory = directory.expanduser()
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f"MOK backup path must be an existing, non-symlink directory: {directory}")
    return directory.resolve(strict=True)


def backup_mok_keyset(mok: dict[str, Path], directory: Path) -> Path:
    backup_root = validate_mok_backup_directory(directory)
    digest = hashlib.sha256(mok["der"].read_bytes()).hexdigest()
    destination = backup_root / f"MOK-{digest}"
    files = {"MOK.key": mok["key"], "MOK.crt": mok["crt"], "MOK.der": mok["der"]}
    if destination.exists() or destination.is_symlink():
        if destination.is_symlink() or not destination.is_dir():
            raise FileExistsError(f"Refusing to overwrite existing MOK backup path: {destination}")
        if all(
            (destination / name).is_file()
            and not (destination / name).is_symlink()
            and (destination / name).read_bytes() == source.read_bytes()
            for name, source in files.items()
        ):
            if (
                stat.S_IMODE(destination.stat().st_mode) != 0o700
                or stat.S_IMODE((destination / "MOK.key").stat().st_mode) != 0o600
            ):
                raise PermissionError(f"Existing MOK backup permissions are not secure: {destination}")
            print(f"[INFO] This MOK is already backed up at {destination}; leaving it unchanged.")
            return destination
        raise FileExistsError(f"Refusing to overwrite an incomplete or different MOK backup: {destination}")

    destination.mkdir(mode=0o700)
    complete = False
    try:
        os.chmod(destination, 0o700)
        for name, source in files.items():
            shutil.copyfile(source, destination / name)
        os.chmod(destination / "MOK.key", 0o600)
        complete = True
    finally:
        if not complete:
            shutil.rmtree(destination)
    print(f"[INFO] Backed up the selected MOK key set to {destination}.")
    return destination


def mok_certificate_is_enrolled(certificate: Path) -> bool:
    result = subprocess.run(
        ["mokutil", "--test-key", str(certificate)],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0


def mok_enrollment_password_required(mok_import_dir: Path | None = None) -> bool:
    mok = load_mok_keyset(mok_import_dir) if mok_import_dir is not None else find_existing_local_mok()
    return mok is None or not mok_certificate_is_enrolled(mok["der"])


def queue_mok_enrollment_if_needed(mok: dict[str, Path], password: str) -> None:
    if mok_certificate_is_enrolled(mok["der"]):
        print("[INFO] Selected MOK is already enrolled; no enrollment request is needed.")
        return
    if not password:
        raise ValueError("A MOK enrollment password is required for an unenrolled certificate")
    print("\n--- Queuing Local MOK for UEFI MokManager Enrollment on First Reboot ---")
    run(["mokutil", "--import", str(mok["der"])], input_text=f"{password}\n{password}\n", check=False)


def generate_local_mok(
    mok_import_dir: Path | None = None,
    mok_backup_dir: Path | None = None,
) -> dict[str, Path]:
    """Selects an imported MOK, reuses the cached/live key, or creates and optionally backs up one."""
    if mok_import_dir is not None:
        mok = load_mok_keyset(mok_import_dir)
        if mok_backup_dir is not None:
            backup_mok_keyset(mok, mok_backup_dir)
        return mok
    if mok_backup_dir is not None:
        validate_mok_backup_directory(mok_backup_dir)

    MOK_DIR.mkdir(parents=True, exist_ok=True)
    mok_key = MOK_DIR / "MOK.key"
    mok_crt = MOK_DIR / "MOK.crt"
    mok_der = MOK_DIR / "MOK.der"
    existing_mok = find_existing_local_mok()
    if existing_mok is not None:
        for name, source in (
            ("MOK.key", existing_mok["key"]),
            ("MOK.crt", existing_mok["crt"]),
            ("MOK.der", existing_mok["der"]),
        ):
            destination = MOK_DIR / name
            if source != destination:
                shutil.copy2(source, destination)
        mok_key.chmod(0o600)
    else:
        print("\n--- Generating Local Machine Owner Key (MOK) for UEFI Secure Boot ---")
        run(
            [
                "openssl",
                "req",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                str(mok_key),
                "-new",
                "-x509",
                "-sha256",
                "-days",
                "3650",
                "-subj",
                "/CN=Local MultiBoot MOK/",
                "-out",
                str(mok_crt),
            ]
        )
        run(["openssl", "x509", "-outform", "DER", "-in", str(mok_crt), "-out", str(mok_der)])
        mok_key.chmod(0o600)

    mok = {"key": mok_key, "crt": mok_crt, "der": mok_der}
    if mok_backup_dir is not None:
        backup_mok_keyset(mok, mok_backup_dir)
    return mok


def check_and_wipe_disk(disk: str, *, confirmed: bool = False):
    if not Path(disk).is_block_device():
        sys.exit(f"Error: {disk} is not a valid block device.")

    def inspect_disk_usage() -> tuple[set[str], set[Path]]:
        result = subprocess.run(
            ["lsblk", "--json", "--paths", "--output", "PATH,MOUNTPOINTS", disk],
            capture_output=True,
            text=True,
            check=True,
        )
        device_paths: set[str] = set()
        mountpoints: set[Path] = set()

        def collect_devices(device: dict):
            device_paths.add(os.path.realpath(device["path"]))
            for mountpoint in device.get("mountpoints") or []:
                if mountpoint:
                    mountpoints.add(Path(mountpoint).resolve())
            for child in device.get("children") or []:
                collect_devices(child)

        for device in json.loads(result.stdout)["blockdevices"]:
            collect_devices(device)
        return device_paths, mountpoints

    print(f"\n--- Checking existing data on {disk} ---")
    run(["lsblk", "-o", "NAME,SIZE,FSTYPE,LABEL,MOUNTPOINT", disk], check=False)
    device_paths, mountpoints = inspect_disk_usage()
    mount_root = MOUNT_ROOT.resolve()
    mounts_outside_installer = sorted(
        mountpoint for mountpoint in mountpoints if not mountpoint.is_relative_to(mount_root)
    )
    if mounts_outside_installer:
        formatted_mounts = "\n".join(f"  {mountpoint}" for mountpoint in mounts_outside_installer)
        sys.exit(
            f"Error: Refusing to wipe {disk}; its partitions are mounted outside {mount_root}:\n"
            f"{formatted_mounts}\nUnmount them and retry."
        )

    active_swaps = []
    for line in Path("/proc/swaps").read_text().splitlines()[1:]:
        swap_path = line.split()[0]
        resolved_swap = os.path.realpath(swap_path)
        if resolved_swap in device_paths or Path(swap_path).resolve().is_relative_to(mount_root):
            active_swaps.append(swap_path)
    if active_swaps:
        formatted_swaps = "\n".join(f"  {swap_path}" for swap_path in active_swaps)
        sys.exit(
            f"Error: Refusing to wipe {disk}; active swap is using it:\n"
            f"{formatted_swaps}\nDisable the swap with swapoff and retry."
        )

    if mountpoints:
        print("Existing mounts under the installer mount root will be unmounted before wiping:")
        for mountpoint in sorted(mountpoints, key=lambda path: len(path.parts), reverse=True):
            print(f"  {mountpoint}")

    sig = subprocess.run(["wipefs", disk], capture_output=True, text=True)
    if sig.stdout.strip():
        print(f"\nExisting filesystem/partition signatures detected:\n{sig.stdout}")
    if not confirmed:
        confirm = input(f"\nWARNING: All data on {disk} will be DESTROYED. Type 'WIPE {disk}' to continue: ")
        if confirm.strip() != f"WIPE {disk}":
            sys.exit("Aborted by user.")

    for mountpoint in sorted(mountpoints, key=lambda path: len(path.parts), reverse=True):
        run(["umount", str(mountpoint)])

    remaining_devices, remaining_mountpoints = inspect_disk_usage()
    if remaining_mountpoints:
        formatted_mounts = "\n".join(f"  {mountpoint}" for mountpoint in sorted(remaining_mountpoints))
        sys.exit(f"Error: Refusing to wipe {disk}; these mounts remain active:\n{formatted_mounts}")
    if remaining_devices != device_paths:
        sys.exit(f"Error: The block-device layout for {disk} changed during cleanup; refusing to wipe it.")

    run(["wipefs", "--all", "--force", disk])
    run(["sgdisk", "--zap-all", disk])
    run(["partprobe", disk])


def create_partitions(disk: str) -> tuple[str, str, str]:
    print(f"\n--- Creating GPT & Partitions on {disk} ---")
    run(["parted", "-s", disk, "mklabel", "gpt"])
    run(["parted", "-s", disk, "mkpart", "EFI", "fat32", "1MiB", f"{EFI_PARTITION_END_MIB}MiB"])
    run(["parted", "-s", disk, "set", "1", "esp", "on"])
    run(
        [
            "parted",
            "-s",
            disk,
            "mkpart",
            "FEDORA_BOOT",
            "ext4",
            f"{EFI_PARTITION_END_MIB}MiB",
            f"{BOOT_PARTITION_END_MIB}MiB",
        ]
    )
    run(
        [
            "parted",
            "-s",
            disk,
            "mkpart",
            "MULTIBOOT_BTRFS",
            "btrfs",
            f"{BOOT_PARTITION_END_MIB}MiB",
            "100%",
        ]
    )
    run(["partprobe", disk])

    p_efi = get_part_path(disk, 1)
    p_boot = get_part_path(disk, 2)
    p_btrfs = get_part_path(disk, 3)
    run(["mkfs.fat", "-F32", "-n", "EFI", p_efi])
    run(["mkfs.ext4", "-F", "-L", "FEDORA_BOOT", p_boot])
    run(["mkfs.btrfs", "-f", "-L", "MULTIBOOT_POOL", p_btrfs])
    return p_efi, p_boot, p_btrfs


def discover_existing_installation_disks() -> list[str]:
    result = subprocess.run(
        [
            "lsblk",
            "--json",
            "--paths",
            "--tree",
            "--output",
            "PATH,TYPE,FSTYPE,LABEL",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    devices = json.loads(result.stdout).get("blockdevices", [])
    recognized_labels = {"multiboot_pool", "fedora"}
    disks: list[str] = []

    def contains_existing_pool(device: dict) -> bool:
        if (
            device.get("type") == "part"
            and str(device.get("fstype") or "").lower() == "btrfs"
            and str(device.get("label") or "").strip().lower() in recognized_labels
        ):
            return True
        return any(contains_existing_pool(child) for child in device.get("children") or [])

    for device in devices:
        path = device.get("path")
        if device.get("type") == "disk" and isinstance(path, str) and contains_existing_pool(device):
            disks.append(path)
    return disks


def prompt_target_block_device(existing_disks: list[str] | None = None) -> str:
    if existing_disks is None:
        try:
            existing_disks = discover_existing_installation_disks()
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
            print(f"Warning: Could not detect existing Btrfs installations: {exc}")
            existing_disks = []

    default_disk = existing_disks[0] if len(existing_disks) == 1 else None
    if len(existing_disks) > 1:
        print(f"Multiple existing Btrfs installations detected: {', '.join(existing_disks)}")

    while True:
        prompt = "\nEnter target block device (e.g., /dev/nvme0n1 or /dev/sda)"
        if default_disk:
            prompt += f" [detected existing installation: {default_disk}]"
        disk = input(f"{prompt}: ").strip() or default_disk or ""
        if not disk:
            print("A target block device is required.")
            continue
        if not Path(disk).is_block_device():
            print(f"Error: {disk} is not a valid block device.")
            continue
        return disk


def prompt_install_mode(disk: str, existing_disks: list[str]) -> str:
    if disk not in existing_disks:
        return "wipe"
    choice = input(
        f"\nAn existing Btrfs installation was detected on {disk}. "
        "Choose [A]dd systems (default) or [W]ipe and reinstall: "
    ).strip().lower()
    if choice in ("", "a", "add"):
        return "add"
    if choice in ("w", "wipe"):
        return "wipe"
    sys.exit("Invalid installation mode; choose Add or Wipe.")


def select_distros(single_mode: bool = False) -> list[DistroConfig]:
    arch = get_arch_spec()
    print(f"\n--- Select Target Systems ({arch['family']} / {arch['fedora_arch']}) ---")
    for key, info in DISTROS.items():
        print(f"  [{key}] {info['name']} ({info['id']})")

    if single_mode:
        choice = input("\nEnter single system number (e.g., 7): ").strip()
        if choice not in DISTROS:
            sys.exit("Invalid system selection.")
        return [DISTROS[choice]]

    choices = input("\nEnter comma-separated numbers (e.g., 1,3,7): ").strip().split(",")
    selected = [DISTROS[c.strip()] for c in choices if c.strip() in DISTROS]
    if not selected:
        sys.exit("No valid systems selected. Exiting.")
    return selected


def select_font_policy() -> str:
    print("\n--- Microsoft Fonts & Cambria/Calibri Alternatives ---")
    print("  [1] Install Microsoft fonts (requires accepting Microsoft's EULA)")
    print("  [2] Use open-source alternatives only")
    while True:
        choice = input("Select font policy [1-2]: ").strip()
        if choice == "1":
            return FONT_POLICY_MICROSOFT
        if choice == "2":
            return FONT_POLICY_ALTERNATIVES
        print("Invalid selection. Choose 1 or 2.")


def select_rocm_options() -> tuple[bool, bool]:
    print("\n--- ROCm Compute Support ---")
    while True:
        choice = input("Install ROCm runtime support where available? [y/N]: ").strip().lower()
        if choice in ("", "n", "no"):
            return False, False
        if choice in ("y", "yes"):
            break
        print("Please answer yes or no.")

    while True:
        choice = input("Also install ROCm development support (HIP compiler and headers)? [y/N]: ").strip().lower()
        if choice in ("", "n", "no"):
            return True, False
        if choice in ("y", "yes"):
            return True, True
        print("Please answer yes or no.")


def ensure_shared_subvolumes(top_mnt: Path):
    shared_dir = top_mnt / "shared"
    shared_dir.mkdir(parents=True, exist_ok=True)
    for sv in ["@projects", "@containers", "@swap", "@libvirt"]:
        sv_path = shared_dir / sv
        if not sv_path.exists():
            run(["btrfs", "subvolume", "create", str(sv_path)])
            if sv in ("@swap", "@libvirt"):
                run(["chattr", "+C", str(sv_path)])


def os_subvolume_names(distro: DistroConfig) -> list[str]:
    subvolumes = ["@", "@home", "@snapshots", "@var_log", "@var_cache", "@var_tmp"]
    dm_config = get_dm_subvolume_config(distro)
    if dm_config:
        subvolumes.append(dm_config[0])
    return subvolumes


def is_incomplete_distrobox_setup(root_subvolume: Path, distro_id: str) -> bool:
    metadata_dir = root_subvolume / "etc" / "multiboot"
    os_id_file = metadata_dir / "os-id"
    username_file = metadata_dir / "initial-user"
    passwd_file = root_subvolume / "etc" / "passwd"
    launcher = root_subvolume / "usr" / "local" / "bin" / "multiboot-distrobox"
    metadata_files = (os_id_file, username_file, passwd_file)
    if any(path.is_symlink() or not path.is_file() for path in metadata_files):
        return False
    if launcher.exists() or launcher.is_symlink():
        return False
    if os_id_file.read_text(encoding="utf-8").strip() != distro_id:
        return False
    username = username_file.read_text(encoding="utf-8").strip()
    if not username:
        return False
    return any(
        len(fields := line.split(":")) > 2 and fields[0] == username and fields[2].isdigit() and fields[2] != "0"
        for line in passwd_file.read_text(encoding="utf-8").splitlines()
    )


def validate_resumable_install_targets(top_mnt: Path, selected_distros: list[DistroConfig]):
    release_markers = {
        "fedora": ("etc/fedora-release",),
        "debian": ("etc/debian_version",),
        "alpine": ("etc/alpine-release",),
    }
    for distro in selected_distros:
        os_dir = top_mnt / distro["id"]
        if not os_dir.exists() and not os_dir.is_symlink():
            continue
        if os_dir.is_symlink() or not os_dir.is_dir():
            sys.exit(f"Error: Refusing to resume an unsafe existing system path: {os_dir}.")

        existing_subvolumes = []
        for name in os_subvolume_names(distro):
            subvolume = os_dir / name
            if subvolume.is_symlink():
                sys.exit(f"Error: Refusing to resume a symlink at {subvolume}.")
            if not subvolume.exists():
                continue
            check = subprocess.run(
                ["btrfs", "subvolume", "show", str(subvolume)],
                capture_output=True,
                text=True,
            )
            if check.returncode != 0:
                sys.exit(f"Error: Existing path {subvolume} is not an installer Btrfs subvolume; leaving it untouched.")
            existing_subvolumes.append(subvolume)

        if not existing_subvolumes:
            sys.exit(
                f"Error: Existing system folder {os_dir} has no recognizable installer subvolumes; "
                "leaving it untouched."
            )

        root_subvolume = os_dir / "@"
        has_release_marker = any((root_subvolume / marker).is_file() for marker in release_markers[distro["type"]])
        if has_release_marker:
            passwd_file = root_subvolume / "etc" / "passwd"
            has_initial_user = passwd_file.is_file() and any(
                len(fields := line.split(":")) > 2 and fields[2] == "1000"
                for line in passwd_file.read_text().splitlines()
            )
            if has_initial_user:
                if is_incomplete_distrobox_setup(root_subvolume, distro["id"]):
                    print(f"[RESUME] Completing interrupted Distrobox setup for {distro['name']}.")
                    continue
                sys.exit(
                    f"Error: {distro['name']} is already installed in {root_subvolume}. "
                    "Use the maintenance reinstall action to replace it."
                )
            print(f"[RESUME] Found an incomplete {distro['name']} install root without its UID 1000 user.")
            continue
        print(f"[RESUME] Reusing incomplete {distro['name']} subvolumes in {os_dir}.")


def installed_distro_ids(top_mnt: Path) -> set[str]:
    release_markers = {
        "fedora": ("etc/fedora-release",),
        "debian": ("etc/debian_version",),
        "alpine": ("etc/alpine-release",),
    }
    installed: set[str] = set()
    for distro in DISTROS.values():
        if distro["type"] not in release_markers:
            continue
        root = top_mnt / distro["id"] / "@"
        if root.is_symlink() or not root.is_dir():
            continue
        if not any((root / marker).is_file() for marker in release_markers[distro["type"]]):
            continue
        passwd_file = root / "etc" / "passwd"
        if not passwd_file.is_file():
            continue
        has_initial_user = any(
            len(fields := line.split(":")) > 2 and fields[2] == "1000"
            for line in passwd_file.read_text(encoding="utf-8").splitlines()
        )
        if has_initial_user and not is_incomplete_distrobox_setup(root, distro["id"]):
            installed.add(distro["id"])
    return installed


def discover_installed_distro_ids(disk: str) -> set[str]:
    _, _, p_btrfs, _ = existing_fedora_partitions(disk)
    top_mnt = MOUNT_ROOT / "gui_pool_probe"
    if top_mnt.is_symlink():
        raise RuntimeError(f"Refusing to inspect the selected pool through a symlink: {top_mnt}")
    top_mnt.mkdir(parents=True, exist_ok=True)
    if os.path.ismount(top_mnt):
        raise RuntimeError(f"Refusing to inspect the selected pool because {top_mnt} is already mounted.")
    mounted = False
    try:
        run(["mount", "-o", "ro,subvolid=5", p_btrfs, str(top_mnt)])
        mounted = True
        verify_existing_installation_pool(top_mnt)
        return installed_distro_ids(top_mnt)
    finally:
        if mounted and os.path.ismount(top_mnt):
            run(["umount", str(top_mnt)])


def create_single_os_subvolumes(top_mnt: Path, distro: DistroConfig):
    os_dir = top_mnt / distro["id"]
    os_dir.mkdir(parents=True, exist_ok=True)
    for sv in os_subvolume_names(distro):
        sv_path = os_dir / sv
        if not sv_path.exists():
            run(["btrfs", "subvolume", "create", str(sv_path)])


def wipe_os_folder_subvolumes(top_mnt: Path, os_id: str):
    os_dir = top_mnt / os_id
    if os_dir.exists():
        snap_dir = os_dir / "@snapshots"
        if snap_dir.exists():
            for sid_dir in sorted(snap_dir.iterdir()):
                snap_sv = sid_dir / "snapshot"
                if snap_sv.exists():
                    run(["btrfs", "subvolume", "delete", str(snap_sv)], check=False)
                if sid_dir.is_dir():
                    shutil.rmtree(sid_dir, ignore_errors=True)
        for sub in sorted(os_dir.iterdir()):
            if sub.is_dir():
                run(["btrfs", "subvolume", "delete", str(sub)], check=False)
        os_dir.rmdir()

    swapfile = top_mnt / "shared" / "@swap" / f"swapfile_{os_id}"
    if swapfile.exists():
        swapfile.unlink()


def create_btrfs_subvolumes(
    p_btrfs: str,
    selected_distros: list[DistroConfig],
    *,
    additive: bool = False,
    grow_filesystem: bool = False,
) -> SwapBudget | None:
    top_mnt = MOUNT_ROOT / "btrfs_top"
    top_mnt.mkdir(parents=True, exist_ok=True)
    run(["mount", "-o", "subvolid=5", p_btrfs, str(top_mnt)])
    swap_budget = None
    try:
        if additive:
            verify_existing_installation_pool(top_mnt)
            validate_resumable_install_targets(top_mnt, selected_distros)
        if grow_filesystem:
            run(["btrfs", "filesystem", "resize", "max", str(top_mnt)])
        linux_distro_ids = {
            distro["id"] for distro in selected_distros if distro["type"] != "android"
        }
        if additive:
            linux_distro_ids.update(installed_distro_ids(top_mnt))
        if linux_distro_ids:
            filesystem = os.statvfs(top_mnt)
            swap_budget = calculate_swap_budget(filesystem, len(linux_distro_ids))
        ensure_shared_subvolumes(top_mnt)
        for d in selected_distros:
            if d["type"] != "android":
                create_single_os_subvolumes(top_mnt, d)
    finally:
        if os.path.ismount(top_mnt):
            run(["umount", str(top_mnt)])
    return swap_budget


def host_ram_size_bytes() -> int:
    page_size = os.sysconf("SC_PAGE_SIZE")
    page_count = os.sysconf("SC_PHYS_PAGES")
    if page_size <= 0 or page_count <= 0:
        raise RuntimeError("Unable to determine physical RAM size for the swap budget.")
    return page_size * page_count


def calculate_swap_budget(filesystem: os.statvfs_result, linux_distro_count: int) -> SwapBudget:
    if linux_distro_count <= 0:
        raise ValueError("Swap budget requires at least one Linux distro.")
    total_limit_bytes = (
        filesystem.f_blocks * filesystem.f_frsize * SWAP_BUDGET_PERCENT // 100
    )
    per_distro_limit_bytes = min(
        total_limit_bytes // linux_distro_count,
        host_ram_size_bytes(),
    )
    return SwapBudget(total_limit_bytes, per_distro_limit_bytes)


def create_distro_swapfile(
    target_root: Path,
    distro_id: str,
    size_gb: int,
    *,
    swap_budget: SwapBudget | None = None,
    swap_distro_count: int = 1,
):
    swap_file = target_root / "swap" / f"swapfile_{distro_id}"
    if swap_file.exists():
        return
    filesystem = os.statvfs(swap_file.parent)
    if swap_budget is None:
        swap_budget = calculate_swap_budget(filesystem, swap_distro_count)
    swap_used = 0
    for existing_swap in swap_file.parent.glob("swapfile_*"):
        if existing_swap.is_symlink() or not existing_swap.is_file():
            raise RuntimeError(f"Refusing to account for an unexpected swapfile path: {existing_swap}")
        swap_used += existing_swap.stat().st_size
    available = filesystem.f_bavail * filesystem.f_frsize
    remaining_budget = min(
        swap_budget.per_distro_limit_bytes,
        swap_budget.total_limit_bytes - swap_used,
        available - SWAP_MINIMUM_RESERVE_BYTES,
    )
    actual_size_gb = remaining_budget // GIB
    if actual_size_gb < size_gb:
        print(
            f"[WARN] The available Btrfs/RAM swap budget for {distro_id} is below the "
            f"{size_gb}G minimum; continuing without a swapfile."
        )
        return
    print(f"Creating {actual_size_gb}G Btrfs swapfile for {distro_id}...")
    run(["btrfs", "filesystem", "mkswapfile", "--size", f"{actual_size_gb}g", str(swap_file)])


def prepare_fedora_installroot(target_root: Path):
    etc_dir = target_root / "etc"
    etc_dir.mkdir(parents=True, exist_ok=True)
    passwd_file = etc_dir / "passwd"
    group_file = etc_dir / "group"
    if not passwd_file.exists():
        passwd_file.write_text("root:x:0:0:root:/root:/bin/bash\n")
    if not group_file.exists():
        group_file.write_text("root:x:0:\n")


def configure_fedora_dnf(target_root: Path):
    dnf_conf = target_root / "etc" / "dnf" / "dnf.conf"
    dnf_conf.parent.mkdir(parents=True, exist_ok=True)
    lines = dnf_conf.read_text().splitlines() if dnf_conf.exists() else []
    main_start = next(
        (index for index, line in enumerate(lines) if line.strip().lower() == "[main]"),
        None,
    )
    if main_start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend(["[main]", "max_parallel_downloads=10", "keepcache=True"])
    else:
        main_end = next(
            (
                index
                for index in range(main_start + 1, len(lines))
                if lines[index].strip().startswith("[") and lines[index].strip().endswith("]")
            ),
            len(lines),
        )
        options = {"max_parallel_downloads": "10", "keepcache": "True"}
        for key, value in options.items():
            matching_lines = [
                index
                for index in range(main_start + 1, main_end)
                if lines[index].split("=", 1)[0].strip().lower() == key and "=" in lines[index]
            ]
            if matching_lines:
                lines[matching_lines[0]] = f"{key}={value}"
                for index in reversed(matching_lines[1:]):
                    del lines[index]
                    main_end -= 1
            else:
                lines.insert(main_end, f"{key}={value}")
                main_end += 1
    dnf_conf.write_text("\n".join(lines).rstrip() + "\n")


def prepare_alpine_cache(target_root: Path, cache_dir: Path):
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_link = target_root / "etc" / "apk" / "cache"
    cache_link.parent.mkdir(parents=True, exist_ok=True)
    if cache_link.is_symlink():
        if os.readlink(cache_link) == "/var/cache/apk":
            return
        cache_link.unlink()
    elif cache_link.exists():
        if not cache_link.is_dir():
            sys.exit(f"Error: Expected an APK cache directory or symlink at {cache_link}")
        merge_cache_directory(cache_link, cache_dir)
    os.symlink("/var/cache/apk", cache_link)


def enable_alpine_community_repositories(target_root: Path):
    repositories_file = target_root / "etc" / "apk" / "repositories"
    repositories_file.parent.mkdir(parents=True, exist_ok=True)
    lines = repositories_file.read_text().splitlines() if repositories_file.is_file() else []

    active_main_repositories = []
    commented_community_indexes = []
    has_active_community = False
    has_active_repository = False
    for index, line in enumerate(lines):
        repository = line.strip()
        if not repository:
            continue
        is_commented = repository.startswith("#")
        if is_commented:
            repository = repository[1:].strip()
        if not repository or repository.startswith("#"):
            continue

        normalized = repository.rstrip("/")
        if is_commented:
            if normalized.endswith("/community"):
                commented_community_indexes.append(index)
            continue

        has_active_repository = True
        if normalized.endswith("/community"):
            has_active_community = True
        elif normalized.endswith("/main"):
            active_main_repositories.append(normalized)

    if not has_active_community:
        if commented_community_indexes:
            for index in commented_community_indexes:
                lines[index] = lines[index].strip()[1:].strip()
        elif active_main_repositories:
            lines.extend(f"{repository.removesuffix('/main')}/community" for repository in active_main_repositories)
        else:
            if not has_active_repository:
                lines.append(f"https://dl-cdn.alpinelinux.org/alpine/{ALPINE_BRANCH}/main")
            lines.append(f"https://dl-cdn.alpinelinux.org/alpine/{ALPINE_BRANCH}/community")

    repositories_file.write_text("\n".join(lines).rstrip() + "\n")

def generate_fstab(target_root: Path, p_efi: str, p_boot: str, p_btrfs: str, distro: DistroConfig):
    did = distro["id"]
    uuid_btrfs = subprocess.check_output(["blkid", "-s", "UUID", "-o", "value", p_btrfs], text=True).strip()
    uuid_efi = subprocess.check_output(["blkid", "-s", "UUID", "-o", "value", p_efi], text=True).strip()
    uuid_boot = subprocess.check_output(["blkid", "-s", "UUID", "-o", "value", p_boot], text=True).strip()

    lines = [
        f"# /etc/fstab generated for {distro['name']} (Folder-isolated Btrfs + NVMe KVM layout)",
        f"UUID={uuid_btrfs}  /                        btrfs  subvol={did}/@,{BTRFS_OPTS}  0 0",
        f"UUID={uuid_btrfs}  /home                    btrfs  subvol={did}/@home,{BTRFS_OPTS}  0 0",
        f"UUID={uuid_btrfs}  /.snapshots              btrfs  subvol={did}/@snapshots,{BTRFS_OPTS}  0 0",
        f"UUID={uuid_btrfs}  /var/log                 btrfs  subvol={did}/@var_log,{BTRFS_OPTS}  0 0",
        f"UUID={uuid_btrfs}  /var/cache               btrfs  subvol={did}/@var_cache,{BTRFS_OPTS}  0 0",
        f"UUID={uuid_btrfs}  /var/tmp                 btrfs  subvol={did}/@var_tmp,{BTRFS_OPTS}  0 0",
        f"UUID={uuid_btrfs}  /srv/projects            btrfs  subvol=shared/@projects,{BTRFS_OPTS}  0 0",
        f"UUID={uuid_btrfs}  /var/lib/containers      btrfs  subvol=shared/@containers,{BTRFS_OPTS}  0 0",
        f"UUID={uuid_btrfs}  /var/lib/libvirt/images  btrfs  subvol=shared/@libvirt,{BTRFS_NOCOW_OPTS}  0 0",
        f"UUID={uuid_btrfs}  /swap                    btrfs  subvol=shared/@swap,{BTRFS_NOCOW_OPTS}  0 0",
        f"UUID={uuid_efi}    /boot/efi                vfat   umask=0077  0 2",
    ]
    if (target_root / "swap" / f"swapfile_{did}").is_file():
        lines.insert(-1, f"/swap/swapfile_{did}  none                   swap   defaults,pri=10  0 0")
    dm_config = get_dm_subvolume_config(distro)
    if dm_config:
        dm_subvol, dm_mount = dm_config
        lines.append(f"UUID={uuid_btrfs}  {dm_mount}  btrfs  subvol={did}/{dm_subvol},{BTRFS_OPTS}  0 0")
    if distro["type"] == "fedora":
        lines.append(f"UUID={uuid_boot}   /boot                ext4   defaults  0 2")

    fstab_path = target_root / "etc" / "fstab"
    fstab_path.parent.mkdir(parents=True, exist_ok=True)
    fstab_path.write_text("\n".join(lines) + "\n")


def configure_distrobox(
    target_root: Path,
    distro: DistroConfig,
    p_btrfs: str,
    initial_username: str,
):
    multiboot_dir = target_root / "etc" / "multiboot"
    multiboot_dir.mkdir(parents=True, exist_ok=True)
    (multiboot_dir / "os-id").write_text(f"{distro['id']}\n", encoding="utf-8")
    (multiboot_dir / "initial-user").write_text(f"{initial_username}\n", encoding="utf-8")

    script_source = Path(__file__).resolve().with_name("multiboot_distrobox.sh")
    if not script_source.is_file():
        raise FileNotFoundError(f"MultiBoot Distrobox launcher not found: {script_source}")
    script_target = target_root / "usr" / "local" / "bin" / "multiboot-distrobox"
    script_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(script_source, script_target)
    script_target.chmod(0o755)

    pool_mount = target_root / "mnt" / "multiboot-pool"
    pool_mount.mkdir(parents=True, exist_ok=True)
    fstab_path = target_root / "etc" / "fstab"
    fstab_lines = fstab_path.read_text(encoding="utf-8").splitlines() if fstab_path.is_file() else []
    fstab_lines = [line for line in fstab_lines if len(line.split()) < 2 or line.split()[1] != "/mnt/multiboot-pool"]
    pool_uuid = subprocess.check_output(
        ["blkid", "-s", "UUID", "-o", "value", p_btrfs],
        text=True,
    ).strip()
    fstab_lines.append(f"UUID={pool_uuid}  /mnt/multiboot-pool  btrfs  subvolid=5,noauto,{BTRFS_OPTS}  0 0")
    fstab_path.write_text("\n".join(fstab_lines) + "\n", encoding="utf-8")


def initial_username_from_target(target: Path) -> str:
    passwd_path = target / "etc" / "passwd"
    if not passwd_path.is_file():
        raise FileNotFoundError(f"Target passwd database not found: {passwd_path}")
    passwd_lines = passwd_path.read_text(encoding="utf-8").splitlines()
    initial_user_path = target / "etc" / "multiboot" / "initial-user"
    if initial_user_path.is_file():
        username = initial_user_path.read_text(encoding="utf-8").strip()
        if any(line.split(":", 1)[0] == username for line in passwd_lines):
            return username
        raise RuntimeError(f"Initial user '{username}' is missing from {passwd_path}")

    home_root = target.parent / "@home"
    candidates = []
    for line in passwd_lines:
        fields = line.split(":")
        if len(fields) < 7 or not fields[2].isdigit() or fields[2] == "0":
            continue
        username, home, shell = fields[0], fields[5], fields[6]
        if home != f"/home/{username}" or shell in ("/bin/false", "/sbin/nologin", "/usr/sbin/nologin"):
            continue
        if (home_root / username).is_dir():
            candidates.append(username)
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise RuntimeError(f"No initial user home found under {home_root} for {passwd_path}")
    raise RuntimeError(f"Multiple user homes found under {home_root}; set {initial_user_path} to the initial username")


def configure_rootless_podman_subids(target: Path, username: str):
    for subid_name in ("subuid", "subgid"):
        subid_path = target / "etc" / subid_name
        subid_path.parent.mkdir(parents=True, exist_ok=True)
        lines = subid_path.read_text(encoding="utf-8").splitlines() if subid_path.is_file() else []
        if any(line.startswith(f"{username}:") for line in lines):
            continue

        used_ranges = []
        for line in lines:
            fields = line.split(":")
            if len(fields) == 3 and fields[1].isdigit() and fields[2].isdigit():
                start = int(fields[1])
                used_ranges.append((start, start + int(fields[2])))
        start = 100000
        while any(start < range_end and start + 65536 > range_start for range_start, range_end in used_ranges):
            start += 65536
        lines.append(f"{username}:{start}:65536")
        subid_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def install_distrobox_packages(target: Path, distro_type: str):
    if distro_type == "fedora":
        chroot_run(target, ["dnf", "-y", "install", "podman", "distrobox", "fuse-overlayfs"])
    elif distro_type == "debian":
        chroot_run(target, ["apt-get", "update"])
        chroot_run(
            target,
            [
                "env",
                "DEBIAN_FRONTEND=noninteractive",
                "apt-get",
                "install",
                "-y",
                "podman",
                "distrobox",
                "uidmap",
                "fuse-overlayfs",
            ],
        )
    elif distro_type == "alpine":
        enable_alpine_community_repositories(target)
        chroot_run(target, ["env", "TMPDIR=/var/tmp", "/sbin/apk", "update"])
        chroot_run(
            target,
            ["env", "TMPDIR=/var/tmp", "/sbin/apk", "add", "podman", "distrobox", "fuse-overlayfs"],
        )
    else:
        raise ValueError(f"Unsupported distribution type for Distrobox: {distro_type}")


def configure_snapper_baseline(target: Path, p_btrfs: str, distro: DistroConfig, user_cfg: dict):
    did = distro["id"]
    dtype = distro["type"]
    if dtype == "alpine":
        print(
            f"Snapper is not available in Alpine {ALPINE_BRANCH} repositories; leaving its snapshots subvolume empty."
        )
        return

    uname = user_cfg["username"]
    snap_mnt = target / ".snapshots"
    snap_subvol_path = f"{did}/@snapshots"

    print(f"--- Configuring Snapper Baseline & Hooks for {distro['name']} ---")
    run(["umount", str(snap_mnt)])
    if snap_mnt.exists():
        try:
            snap_mnt.rmdir()
        except OSError as exc:
            raise RuntimeError(f"Expected an empty Snapper mountpoint at {snap_mnt}") from exc

    with chroot_env(target):
        chroot_run(target, ["snapper", "--no-dbus", "-c", "root", "create-config", "/"])
        chroot_run(target, ["btrfs", "subvolume", "delete", "/.snapshots"])

    snap_mnt.mkdir(parents=True, exist_ok=True)
    run(["mount", "-o", f"subvol={snap_subvol_path},{BTRFS_OPTS}", p_btrfs, str(snap_mnt)])
    snap_mnt.chmod(0o750)

    snap_cfg = target / "etc" / "snapper" / "configs" / "root"
    if snap_cfg.exists():
        cfg_text = snap_cfg.read_text()
        replacements = {
            'ALLOW_USERS=""': f'ALLOW_USERS="{uname}"',
            'TIMELINE_LIMIT_HOURLY="10"': 'TIMELINE_LIMIT_HOURLY="5"',
            'TIMELINE_LIMIT_DAILY="10"': 'TIMELINE_LIMIT_DAILY="7"',
            'TIMELINE_LIMIT_WEEKLY="0"': 'TIMELINE_LIMIT_WEEKLY="2"',
            'TIMELINE_LIMIT_MONTHLY="10"': 'TIMELINE_LIMIT_MONTHLY="1"',
            'TIMELINE_LIMIT_YEARLY="10"': 'TIMELINE_LIMIT_YEARLY="0"',
        }
        for old, new in replacements.items():
            cfg_text = cfg_text.replace(old, new)
        snap_cfg.write_text(cfg_text)

    with chroot_env(target):
        if dtype == "fedora":
            actions_dir = target / "etc" / "dnf" / "libdnf5-plugins" / "actions.d"
            actions_dir.mkdir(parents=True, exist_ok=True)
            (actions_dir / "snapper.actions").write_text(
                "# Automatic Snapper pre/post snapshots for DNF5\n"
                "pre_transaction::::/usr/bin/snapper create --type=pre --cleanup-algorithm=number "
                "--print-number --userdata=important=yes --description=dnf5_${{pid}}\n"
                "post_transaction::::/usr/bin/snapper create --type=post --cleanup-algorithm=number "
                "--pre-number=${{pre_snap_id}} --userdata=important=yes --description=dnf5_${{pid}}\n"
            )
            chroot_run(target, ["systemctl", "enable", "snapper-timeline.timer", "snapper-cleanup.timer"], check=False)
        elif dtype == "debian":
            chroot_run(target, ["systemctl", "enable", "snapper-timeline.timer", "snapper-cleanup.timer"], check=False)

        chroot_run(
            target,
            [
                "snapper",
                "--no-dbus",
                "-c",
                "root",
                "create",
                "--type",
                "single",
                "--cleanup-algorithm",
                "number",
                "--description",
                f"Baseline clean install ({distro['name']})",
            ],
        )


def configure_user_zsh(target: Path, username: str, uid: int, gid: int):
    chroot_run(target, ["usermod", "--shell", "/bin/zsh", username])
    home = target / "home" / username
    home.mkdir(parents=True, exist_ok=True)
    config_dir = Path(__file__).resolve().parent / "config" / "zsh"
    zshrc = home / ".zshrc"
    shutil.copyfile(config_dir / ".zshrc", zshrc)
    starship_config_dir = home / ".config"
    starship_config_dir.mkdir(parents=True, exist_ok=True)
    starship_config = starship_config_dir / "starship.toml"
    shutil.copyfile(config_dir / "starship.toml", starship_config)
    for path in (zshrc, starship_config_dir, starship_config):
        os.chown(path, uid, gid)
    zshrc.chmod(0o644)
    starship_config_dir.chmod(0o755)
    starship_config.chmod(0o644)


def configure_git(target: Path, username: str, uid: int, gid: int):
    for home in ("/root", f"/home/{username}"):
        chroot_run(
            target,
            [
                "env",
                "-i",
                f"HOME={home}",
                "PATH=/usr/bin:/bin",
                "git",
                "config",
                "--global",
                "init.defaultBranch",
                "main",
            ],
        )
    os.chown(target / "home" / username / ".gitconfig", uid, gid)


def configure_font_substitutions(target: Path, distro_type: str, font_policy: str):
    if distro_type == "fedora" and font_policy == FONT_POLICY_MICROSOFT:
        return

    cambria_substitute = "Noto Serif" if distro_type == "alpine" else "Caladea"
    config_dir = target / "etc" / "fonts" / "conf.d"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "99-multidistro-office-fonts.conf").write_text(
        '<?xml version="1.0"?>\n'
        '<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n'
        "<fontconfig>\n"
        "  <alias>\n"
        "    <family>Calibri</family>\n"
        "    <prefer><family>Carlito</family></prefer>\n"
        "  </alias>\n"
        "  <alias>\n"
        "    <family>Cambria</family>\n"
        f"    <prefer><family>{cambria_substitute}</family></prefer>\n"
        "  </alias>\n"
        "</fontconfig>\n",
        encoding="utf-8",
    )


def configure_etckeeper(target: Path, distro_type: str):
    chroot_run(target, ["etckeeper", "init"])
    configure_etckeeper_secret_excludes(target)
    chroot_run(target, ["git", "-C", "/etc", "branch", "-M", "main"])
    chroot_run(target, ["etckeeper", "commit", "Initial system configuration"])

    if distro_type in ("debian", "fedora"):
        chroot_run(target, ["systemctl", "enable", "etckeeper.timer"])
    elif distro_type == "alpine":
        chroot_run(target, ["rc-update", "add", "crond", "default"])
    else:
        raise ValueError(f"Unsupported distribution type for etckeeper: {distro_type}")


def configure_etckeeper_secret_excludes(target: Path) -> None:
    etc_dir = target / "etc"
    if etc_dir.is_symlink():
        raise RuntimeError(f"Refusing to configure etckeeper through a symlink: {etc_dir}")
    if not etc_dir.is_dir():
        return

    git_dir = etc_dir / ".git"
    if git_dir.is_symlink():
        raise RuntimeError(f"Refusing to configure etckeeper through a symlink: {git_dir}")

    ignore_file = etc_dir / ".gitignore"
    if ignore_file.is_symlink() or (ignore_file.exists() and not ignore_file.is_file()):
        raise RuntimeError(f"Refusing to update an invalid etckeeper ignore file: {ignore_file}")
    lines = ignore_file.read_text(encoding="utf-8").splitlines() if ignore_file.is_file() else []
    for private_key_path in ETCKEEPER_PRIVATE_KEY_PATHS:
        pattern = f"/{private_key_path}"
        if pattern not in lines:
            lines.append(pattern)
    ignore_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    if git_dir.exists():
        result = subprocess.run(
            [
                "git",
                "-C",
                str(etc_dir),
                "rm",
                "--cached",
                "--force",
                "--ignore-unmatch",
                "--",
                *ETCKEEPER_PRIVATE_KEY_PATHS,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"Unable to remove private signing keys from etckeeper's index: "
                f"{result.stderr.strip() or result.returncode}"
            )


def configure_default_locale(target: Path, distro_type: str) -> None:
    if distro_type == "fedora":
        config_path = target / "etc" / "locale.conf"
        locale_line = "LANG=C.UTF-8"
    elif distro_type == "debian":
        config_path = target / "etc" / "default" / "locale"
        locale_line = "LANG=C.UTF-8"
    elif distro_type == "alpine":
        config_path = target / "etc" / "profile.d" / "locale.sh"
        locale_line = "export LANG=C.UTF-8"
    else:
        raise ValueError(f"Unsupported distribution type for locale configuration: {distro_type}")

    if config_path.is_symlink():
        raise RuntimeError(f"Refusing to replace symlinked locale configuration: {config_path}")
    lines = config_path.read_text(encoding="utf-8").splitlines() if config_path.is_file() else []
    lines = [line for line in lines if not re.match(r"^\s*(?:export\s+)?LANG\s*=", line)]
    lines.append(locale_line)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def ensure_debian_grub_config(target: Path) -> bool:
    result = chroot_run(
        target,
        ["grub-mkconfig", "-o", "/boot/grub/grub.cfg"],
        check=False,
    )
    config_path = target / "boot" / "grub" / "grub.cfg"
    if result.returncode != 0 or not config_path.is_file() or config_path.stat().st_size == 0:
        print(
            "[WARN] Debian GRUB configuration could not be generated; "
            "the installer uses its separate rEFInd boot entries."
        )
        return False

    check = chroot_run(target, ["grub-script-check", "/boot/grub/grub.cfg"], check=False)
    if check.returncode != 0:
        print(
            "[WARN] Debian GRUB configuration failed syntax validation; "
            "the installer uses its separate rEFInd boot entries."
        )
        return False
    return True


def configure_chrony(target: Path, distro_type: str):
    if distro_type == "fedora":
        config_path = target / "etc" / "chrony.conf"
    elif distro_type in ("debian", "alpine"):
        config_path = target / "etc" / "chrony" / "chrony.conf"
    else:
        raise ValueError(f"Unsupported distribution type for Chrony: {distro_type}")

    lines = config_path.read_text(encoding="utf-8").splitlines()
    lines = [line for line in lines if line.strip().split(maxsplit=1)[:1] not in (["pool"], ["server"], ["peer"])]
    config_path.write_text("pool europe.pool.ntp.org iburst\n" + "\n".join(lines) + "\n", encoding="utf-8")

    if distro_type == "fedora":
        chroot_run(target, ["systemctl", "enable", "chronyd.service"])
    elif distro_type == "debian":
        chroot_run(target, ["systemctl", "enable", "chrony.service"])
    else:
        chroot_run(target, ["rc-update", "add", "chronyd", "default"])


def configure_zram(target: Path, distro_type: str):
    if distro_type == "debian":
        config_path = target / "etc" / "default" / "zramswap"
        lines = config_path.read_text(encoding="utf-8").splitlines() if config_path.is_file() else []
        lines = [line for line in lines if line.lstrip().startswith("#") or line.partition("=")[0].strip() != "PERCENT"]
        lines.append("PERCENT=50")
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        chroot_run(target, ["systemctl", "enable", "zramswap.service"])
    elif distro_type == "alpine":
        config_path = target / "etc" / "conf.d" / "zram-init"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(
            "load_on_start=yes\n"
            "unload_on_stop=yes\n"
            "num_devices=1\n"
            "type0=swap\n"
            "size0=$(awk '/^MemTotal:/ {print int($2 / 2048)}' /proc/meminfo)\n"
            "algo0=zstd\n"
            "labl0=zram_swap\n",
            encoding="utf-8",
        )
        chroot_run(target, ["rc-update", "add", "zram-init", "boot"])
    elif distro_type == "fedora":
        config_path = target / "etc" / "systemd" / "zram-generator.conf.d" / "99-multiboot.conf"
        if config_path.is_symlink():
            raise RuntimeError(f"Refusing to replace symlinked Fedora zram config: {config_path}")
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text("[zram0]\nzram-size = ram / 2\n", encoding="utf-8")
    else:
        raise ValueError(f"Unsupported distribution type for zram: {distro_type}")


def configure_gpu_group_access(target: Path, username: str):
    for group in ("video", "render"):
        chroot_run(target, ["groupadd", "-f", group])
    chroot_run(target, ["usermod", "-aG", "video,render", username])


def ensure_initial_user_uid_database(
    target: Path,
    username: str,
    uid: int,
    gid: int,
) -> None:
    passwd_path = target / "etc" / "passwd"
    group_path = target / "etc" / "group"

    passwd_lines = passwd_path.read_text(encoding="utf-8").splitlines() if passwd_path.is_file() else []
    updated_passwd: list[str] = []
    found_user = False
    for line in passwd_lines:
        fields = line.split(":")
        if fields and fields[0] == username:
            fields = [
                username,
                "x",
                str(uid),
                str(gid),
                "",
                f"/home/{username}",
                "/bin/bash",
            ]
            found_user = True
        updated_passwd.append(":".join(fields))
    if not found_user:
        updated_passwd.append(f"{username}:x:{uid}:{gid}::/home/{username}:/bin/bash")
    passwd_path.write_text("\n".join(updated_passwd).rstrip() + "\n", encoding="utf-8")
    (target / "home" / username).mkdir(parents=True, exist_ok=True)

    group_lines = group_path.read_text(encoding="utf-8").splitlines() if group_path.is_file() else []
    updated_group: list[str] = []
    found_group = False
    for line in group_lines:
        fields = line.split(":")
        if fields and fields[0] == username:
            fields = [username, "x", str(gid), ""]
            found_group = True
        updated_group.append(":".join(fields))
    if not found_group:
        updated_group.append(f"{username}:x:{gid}:")
    group_path.write_text("\n".join(updated_group).rstrip() + "\n", encoding="utf-8")


def configure_libvirt_images_access(target: Path, username: str) -> None:
    images_dir = target / "var" / "lib" / "libvirt" / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    chroot_run(target, ["chown", "root:libvirt", "/var/lib/libvirt/images"], check=False)
    chroot_run(target, ["chmod", "2775", "/var/lib/libvirt/images"], check=False)
    chroot_run(target, ["usermod", "-aG", "libvirt", username], check=False)


def configure_alpine_amdgpu(target: Path):
    modules_load_dir = target / "etc" / "modules-load.d"
    modules_load_dir.mkdir(parents=True, exist_ok=True)
    (modules_load_dir / "amdgpu.conf").write_text("amdgpu\n", encoding="utf-8")
    chroot_run(target, ["rc-update", "add", "modules", "boot"])


def configure_amdgpu_support(target: Path, distro_type: str) -> None:
    modules_load_dir = target / "etc" / "modules-load.d"
    modprobe_dir = target / "etc" / "modprobe.d"
    modules_load_dir.mkdir(parents=True, exist_ok=True)
    modprobe_dir.mkdir(parents=True, exist_ok=True)
    (modules_load_dir / "amdgpu.conf").write_text("amdgpu\n", encoding="utf-8")
    (modprobe_dir / "amdgpu.conf").write_text("options amdgpu modeset=1\n", encoding="utf-8")

    if distro_type == "fedora":
        chroot_run(target, ["dracut", "--regenerate-all", "--force"], check=False)
    elif distro_type == "debian":
        chroot_run(target, ["update-initramfs", "-u", "-k", "all"], check=False)
    elif distro_type == "alpine":
        chroot_run(target, ["rc-update", "add", "modules", "boot"], check=False)
        chroot_run(
            target,
            [
                "sh",
                "-c",
                'set -e; kver="$(ls -1 /lib/modules 2>/dev/null | sort -V | tail -n 1)"; '
                'test -n "$kver"; mkinitfs -o /boot/initramfs-lts "$kver"',
            ],
            check=False,
        )


def configure_virgl_support(target: Path) -> None:
    modprobe_dir = target / "etc" / "modprobe.d"
    modprobe_dir.mkdir(parents=True, exist_ok=True)
    (modprobe_dir / "virtio-gpu.conf").write_text(
        "options virtio-gpu modeset=1\n",
        encoding="utf-8",
    )


def configure_hyperv_support(target: Path, distro_type: str) -> None:
    modules_load_dir = target / "etc" / "modules-load.d"
    modules_load_dir.mkdir(parents=True, exist_ok=True)
    (modules_load_dir / "hyperv-graphics.conf").write_text(
        "hv_vmbus\nhv_balloon\nhv_utils\nhv_netvsc\nhv_storvsc\nhid_hyperv\nhyperv_drm\n",
        encoding="utf-8",
    )

    if distro_type == "fedora":
        chroot_run(target, ["dracut", "--regenerate-all", "--force"], check=False)
        service_units = ("hypervkvpd.service", "hypervvssd.service", "hypervfcopyd.service")
    elif distro_type == "debian":
        chroot_run(target, ["update-initramfs", "-u", "-k", "all"], check=False)
        service_units = ("hv-kvp-daemon.service", "hv-vss-daemon.service", "hv-fcopy-daemon.service")
    elif distro_type == "alpine":
        chroot_run(target, ["rc-update", "add", "modules", "boot"], check=False)
        chroot_run(
            target,
            [
                "sh",
                "-c",
                'set -e; kver="$(ls -1 /lib/modules 2>/dev/null | sort -V | tail -n 1)"; '
                'test -n "$kver"; mkinitfs -o /boot/initramfs-lts "$kver"',
            ],
            check=False,
        )
        service_units = ()
    else:
        raise ValueError(f"Unsupported distribution type for Hyper-V support: {distro_type}")

    for service_unit in service_units:
        result = chroot_run(target, ["systemctl", "enable", service_unit], check=False)
        if result.returncode != 0:
            print(f"[WARN] Could not enable optional Hyper-V service {service_unit}.")


def configure_nouveau_support(target: Path, distro_type: str) -> None:
    modules_load_dir = target / "etc" / "modules-load.d"
    modprobe_dir = target / "etc" / "modprobe.d"
    modules_load_dir.mkdir(parents=True, exist_ok=True)
    modprobe_dir.mkdir(parents=True, exist_ok=True)
    (modules_load_dir / "nouveau.conf").write_text("nouveau\n", encoding="utf-8")
    (modprobe_dir / "nouveau.conf").write_text("options nouveau modeset=1\n", encoding="utf-8")

    if distro_type == "fedora":
        chroot_run(target, ["dracut", "--regenerate-all", "--force"], check=False)
    elif distro_type == "debian":
        chroot_run(target, ["update-initramfs", "-u", "-k", "all"], check=False)
    elif distro_type == "alpine":
        chroot_run(
            target,
            [
                "sh",
                "-c",
                'set -e; kver="$(ls -1 /lib/modules 2>/dev/null | sort -V | tail -n 1)"; '
                'test -n "$kver"; mkinitfs -o /boot/initramfs-lts "$kver"',
            ],
            check=False,
        )


def configure_amd64_multiarch(target: Path, distro_type: str, host_arch: str) -> bool:
    if host_arch != "amd64":
        return False
    if distro_type == "debian":
        chroot_run(target, ["dpkg", "--add-architecture", "i386"])
        chroot_run(target, ["apt-get", "update"])
        result = chroot_run(
            target,
            ["dpkg-query", "-W", "-f=${db:Status-Abbrev} ${Package}:${Architecture}\\n"],
            capture_output=True,
        )
        installed_packages = {
            fields[1]
            for line in (result.stdout or "").splitlines()
            if len(fields := line.split(maxsplit=1)) == 2 and len(fields[0]) > 1 and fields[0][1] == "i"
        }
        compatible_packages = [
            package
            for package in DEBIAN_I386_COMPAT_PACKAGES
            if f"{package.removesuffix(':i386')}:amd64" in installed_packages
        ]
        if compatible_packages:
            chroot_run(
                target,
                [
                    "env",
                    "DEBIAN_FRONTEND=noninteractive",
                    "apt-get",
                    "install",
                    "-y",
                    *compatible_packages,
                ],
            )
    elif distro_type == "fedora":
        result = chroot_run(target, ["rpm", "-qa", "--qf", "%{NAME}.%{ARCH}\\n"], capture_output=True)
        installed_packages = set((result.stdout or "").splitlines())
        compatible_packages = [
            package
            for package in FEDORA_I686_COMPAT_PACKAGES
            if f"{package.removesuffix('.i686')}.x86_64" in installed_packages
        ]
        if compatible_packages:
            chroot_run(target, ["dnf", "-y", "install", *compatible_packages])
    elif distro_type == "alpine":
        return False
    else:
        raise ValueError(f"Unsupported distribution type for amd64 multiarch: {distro_type}")
    return True


def _installed_debian_arch_packages(target: Path) -> set[str]:
    result = chroot_run(
        target,
        ["dpkg-query", "-W", "-f=${db:Status-Abbrev} ${Package}:${Architecture}\\n"],
        capture_output=True,
    )
    return {
        fields[1]
        for line in (result.stdout or "").splitlines()
        if len(fields := line.split(maxsplit=1)) == 2 and len(fields[0]) > 1 and fields[0][1] == "i"
    }


def _available_debian_arch_packages(target: Path, packages: list[str]) -> set[str]:
    result = chroot_run(target, ["apt-cache", "show", *packages], capture_output=True)
    available = set()
    package_name = None
    package_arch = None
    for line in [*(result.stdout or "").splitlines(), ""]:
        if not line:
            if package_name and package_arch:
                available.add(f"{package_name}:{package_arch}")
            package_name = None
            package_arch = None
        elif line.startswith("Package: "):
            package_name = line.removeprefix("Package: ").strip()
        elif line.startswith("Architecture: "):
            package_arch = line.removeprefix("Architecture: ").strip()
    return available


def _available_fedora_arch_packages(target: Path, arch: str, packages: list[str]) -> set[str]:
    if not packages:
        return set()
    result = chroot_run(
        target,
        ["dnf", "repoquery", "--available", "--arch", arch, "--qf", "%{name}.%{arch}", *packages],
        capture_output=True,
    )
    return set((result.stdout or "").splitlines())


def _build_box64_from_source(target: Path):
    chroot_run(
        target,
        [
            "sh",
            "-c",
            "set -eu; "
            'src="$(mktemp -d /var/tmp/box64.XXXXXX)"; '
            "trap 'rm -rf \"$src\"' EXIT; "
            f'git clone --depth 1 --branch {BOX64_RELEASE} https://github.com/ptitSeb/box64.git "$src/source"; '
            "find \"$src/source/src\" -type f -name '*.c' "
            "-exec sed -i 's/isnanf(/isnan(/g' {} +; "
            "if find \"$src/source/src\" -type f -name '*.c' "
            "-exec grep -l 'isnanf(' {} + | grep -q .; then "
            "echo 'Unsupported isnanf() calls remain in Box64 sources' >&2; exit 1; fi; "
            "python3 - \"$src/source/src/include/debug.h\" <<'PY'\n"
            "import sys\n"
            "from pathlib import Path\n"
            "source_path = Path(sys.argv[1])\n"
            "source = source_path.read_text()\n"
            "original = (\n"
            "    '#if defined(ANDROID) || defined(STATICBUILD)\\n'\n"
            "    '#define box_malloc      malloc\\n'\n"
            "    '#define box_realloc     realloc\\n'\n"
            "    '#define box_calloc      calloc\\n'\n"
            "    '#define box_free        free\\n'\n"
            "    '#define box_memalign    memalign\\n'\n"
            "    '#define box_strdup      strdup\\n'\n"
            "    '#define box_realpath    realpath\\n'\n"
            "    '#else\\n'\n"
            "    'extern size_t (*box_malloc_usable_size)(void*);\\n'\n"
            "    'extern void* __libc_malloc(size_t);\\n'\n"
            "    'extern void* __libc_realloc(void*, size_t);\\n'\n"
            "    'extern void* __libc_calloc(size_t, size_t);\\n'\n"
            "    'extern void  __libc_free(void*);\\n'\n"
            "    'extern void* __libc_memalign(size_t, size_t);\\n'\n"
            "    '#define box_malloc      __libc_malloc\\n'\n"
            "    '#define box_realloc     __libc_realloc\\n'\n"
            "    '#define box_calloc      __libc_calloc\\n'\n"
            "    '#define box_free        __libc_free\\n'\n"
            "    '#define box_memalign    __libc_memalign\\n'\n"
            "    'extern char* box_strdup(const char* s);\\n'\n"
            "    'extern char* box_realpath(const char* path, char* ret);\\n'\n"
            "    '#endif\\n'\n"
            ")\n"
            "replacement = (\n"
            "    '#if defined(ANDROID) || defined(STATICBUILD)\\n'\n"
            "    '#define box_malloc      malloc\\n'\n"
            "    '#define box_realloc     realloc\\n'\n"
            "    '#define box_calloc      calloc\\n'\n"
            "    '#define box_free        free\\n'\n"
            "    '#define box_memalign    memalign\\n'\n"
            "    '#define box_strdup      strdup\\n'\n"
            "    '#define box_realpath    realpath\\n'\n"
            "    '#elif defined(__GLIBC__)\\n'\n"
            "    'extern size_t (*box_malloc_usable_size)(void*);\\n'\n"
            "    'extern void* __libc_malloc(size_t);\\n'\n"
            "    'extern void* __libc_realloc(void*, size_t);\\n'\n"
            "    'extern void* __libc_calloc(size_t, size_t);\\n'\n"
            "    'extern void  __libc_free(void*);\\n'\n"
            "    'extern void* __libc_memalign(size_t, size_t);\\n'\n"
            "    '#define box_malloc      __libc_malloc\\n'\n"
            "    '#define box_realloc     __libc_realloc\\n'\n"
            "    '#define box_calloc      __libc_calloc\\n'\n"
            "    '#define box_free        __libc_free\\n'\n"
            "    '#define box_memalign    __libc_memalign\\n'\n"
            "    'extern char* box_strdup(const char* s);\\n'\n"
            "    'extern char* box_realpath(const char* path, char* ret);\\n'\n"
            "    '#else\\n'\n"
            "    'extern size_t (*box_malloc_usable_size)(void*);\\n'\n"
            "    '#define box_malloc      malloc\\n'\n"
            "    '#define box_realloc     realloc\\n'\n"
            "    '#define box_calloc      calloc\\n'\n"
            "    '#define box_free        free\\n'\n"
            "    '#define box_memalign    memalign\\n'\n"
            "    'extern char* box_strdup(const char* s);\\n'\n"
            "    'extern char* box_realpath(const char* path, char* ret);\\n'\n"
            "    '#endif\\n'\n"
            ")\n"
            "if replacement not in source:\n"
            "    if source.count(original) != 1:\n"
            "        raise SystemExit('Could not find Box64 allocator macros for the musl workaround')\n"
            "    source_path.write_text(source.replace(original, replacement, 1))\n"
            "PY\n"
            "python3 - \"$src/source/src/libtools/threads32.c\" <<'PY'\n"
            "import sys\n"
            "from pathlib import Path\n"
            "source_path = Path(sys.argv[1])\n"
            "source = source_path.read_text()\n"
            "marker = '#include <pthread.h>\\n'\n"
            "compat = (\n"
            "    '#if !defined(__GLIBC__)\\n'\n"
            "    '#ifndef PTHREAD_RWLOCK_DEFAULT_NP\\n'\n"
            "    '#define PTHREAD_RWLOCK_DEFAULT_NP 0\\n'\n"
            "    '#endif\\n'\n"
            "    'static inline int pthread_rwlockattr_getkind_np(const void *attr, int *kind) {\\n'\n"
            "    '    (void)attr;\\n'\n"
            "    '    *kind = PTHREAD_RWLOCK_DEFAULT_NP;\\n'\n"
            "    '    return 0;\\n'\n"
            "    '}\\n'\n"
            "    '#endif\\n'\n"
            ")\n"
            "if marker not in source:\n"
            "    raise SystemExit('Could not find the Box64 pthread header for the musl rwlock workaround')\n"
            "if 'static inline int pthread_rwlockattr_getkind_np' not in source:\n"
            "    source_path.write_text(source.replace(marker, marker + compat, 1))\n"
            "PY\n"
            "python3 - \"$src/source/src/libtools/libc_net32.c\" <<'PY'\n"
            "import sys\n"
            "from pathlib import Path\n"
            "source_path = Path(sys.argv[1])\n"
            "source = source_path.read_text()\n"
            "reserved_copy = '    memcpy(dst->_u._ext.__glibc_reserved, src->_u._ext.__glibc_reserved, sizeof(dst->_u._ext.__glibc_reserved));\\n'\n"
            "if source.count(reserved_copy) != 2:\n"
            "    raise SystemExit('Could not find both Box64 glibc resolver reserved-field copies')\n"
            "source = source.replace(reserved_copy, '#if defined(__GLIBC__)\\n' + reserved_copy + '#endif\\n')\n"
            "replacements = (\n"
            "    (\n"
            "        '    int ret = res_ninit(st);\\n'\n"
            "        '    convert_res_state_to_32(statp, st);\\n',\n"
            "        '#if defined(__GLIBC__)\\n'\n"
            "        '    int ret = res_ninit(st);\\n'\n"
            "        '    convert_res_state_to_32(statp, st);\\n'\n"
            "        '#else\\n'\n"
            "        '    int ret = res_init();\\n'\n"
            "        '    convert_res_state_to_32(statp, __res_state());\\n'\n"
            "        '#endif\\n',\n"
            "    ),\n"
            "    (\n"
            "        '    res_nclose(st);\\n'\n"
            "        '    convert_res_state_to_32(statp, st);\\n',\n"
            "        '#if defined(__GLIBC__)\\n'\n"
            "        '    res_nclose(st);\\n'\n"
            "        '    convert_res_state_to_32(statp, st);\\n'\n"
            "        '#else\\n'\n"
            "        '    (void)emu; (void)statp;\\n'\n"
            "        '#endif\\n',\n"
            "    ),\n"
            "    (\n"
            "        '    __res_iclose(st, free_addr);\\n'\n"
            "        '    convert_res_state_to_32(statp, st);\\n',\n"
            "        '#if defined(__GLIBC__)\\n'\n"
            "        '    __res_iclose(st, free_addr);\\n'\n"
            "        '    convert_res_state_to_32(statp, st);\\n'\n"
            "        '#else\\n'\n"
            "        '    (void)emu; (void)statp; (void)free_addr;\\n'\n"
            "        '#endif\\n',\n"
            "    ),\n"
            "    (\n"
            "        '    int ret = res_nquery(st, dname, class, type, answer, anslen);\\n'\n"
            "        '    convert_res_state_to_32(statp, st);\\n'\n"
            "        '    emu->libc_herr = h_errno;\\n'\n"
            "        '    return ret;\\n',\n"
            "        '#if defined(__GLIBC__)\\n'\n"
            "        '    int ret = res_nquery(st, dname, class, type, answer, anslen);\\n'\n"
            "        '    convert_res_state_to_32(statp, st);\\n'\n"
            "        '#else\\n'\n"
            "        '    int ret = res_query(dname, class, type, answer, anslen);\\n'\n"
            "        '#endif\\n'\n"
            "        '    emu->libc_herr = h_errno;\\n'\n"
            "        '    return ret;\\n',\n"
            "    ),\n"
            "    (\n"
            "        '    int ret = res_nsearch(st, dname, class, type, answer, anslen);\\n'\n"
            "        '    convert_res_state_to_32(statp, st);\\n'\n"
            "        '    emu->libc_herr = h_errno;\\n'\n"
            "        '    return ret;\\n',\n"
            "        '#if defined(__GLIBC__)\\n'\n"
            "        '    int ret = res_nsearch(st, dname, class, type, answer, anslen);\\n'\n"
            "        '    convert_res_state_to_32(statp, st);\\n'\n"
            "        '#else\\n'\n"
            "        '    int ret = res_search(dname, class, type, answer, anslen);\\n'\n"
            "        '#endif\\n'\n"
            "        '    emu->libc_herr = h_errno;\\n'\n"
            "        '    return ret;\\n',\n"
            "    ),\n"
            ")\n"
            "for old, new in replacements:\n"
            "    if source.count(old) != 1:\n"
            "        raise SystemExit('Could not find an expected Box64 resolver API call for the musl workaround')\n"
            "    source = source.replace(old, new, 1)\n"
            "source_path.write_text(source)\n"
            "PY\n"
            "python3 - \"$src/source/src/wrapped/wrappedlibc.c\" <<'PY'\n"
            "import sys\n"
            "from pathlib import Path\n"
            "source_path = Path(sys.argv[1])\n"
            "source = source_path.read_text()\n"
            "function_start = 'EXPORT int my_getaddrinfo_a(x64emu_t* emu, int mode, void* list, int nitems, struct sigevent* sevp)\\n{\\n'\n"
            "function_end = '    return getaddrinfo_a(mode, list, nitems, sevp ? &sevent : NULL);\\n}\\n#endif\\n'\n"
            "if source.count(function_start) != 1 or source.count(function_end) != 1:\n"
            "    raise SystemExit('Could not find Box64 getaddrinfo_a wrapper for the musl workaround')\n"
            "source = source.replace(function_start, function_start + '#if defined(__GLIBC__)\\n', 1)\n"
            "source = source.replace(\n"
            "    function_end,\n"
            "    '    return getaddrinfo_a(mode, list, nitems, sevp ? &sevent : NULL);\\n'\n"
            "    '#else\\n'\n"
            "    '    (void)emu; (void)mode; (void)list; (void)nitems; (void)sevp;\\n'\n"
            "    '    errno = ENOSYS;\\n'\n"
            "    '    return EAI_SYSTEM;\\n'\n"
            "    '#endif\\n}\\n#endif\\n',\n"
            "    1,\n"
            ")\n"
            "source_path.write_text(source)\n"
            "PY\n"
            "python3 - \"$src/source/src/wrapped32/wrappedlibc.c\" <<'PY'\n"
            "import sys\n"
            "from pathlib import Path\n"
            "source_path = Path(sys.argv[1])\n"
            "source = source_path.read_text()\n"
            "original = '    return strfroml(s, n, fmt, f);\\n'\n"
            "replacement = (\n"
            "    '#if defined(__GLIBC__)\\n'\n"
            "    + original\n"
            "    + '#else\\n'\n"
            "    + '    return snprintf(s, n, fmt, f);\\n'\n"
            "    + '#endif\\n'\n"
            ")\n"
            "if replacement not in source:\n"
            "    if source.count(original) != 1:\n"
            "        raise SystemExit('Could not find Box64 strfroml wrapper for the musl workaround')\n"
            "    source_path.write_text(source.replace(original, replacement, 1))\n"
            "PY\n"
            'cmake -S "$src/source" -B "$src/build" -DARM_DYNAREC=ON -DBOX32=ON -DBOX32_BINFMT=ON '
            "-DCMAKE_BUILD_TYPE=RelWithDebInfo; "
            'cmake --build "$src/build" --parallel 2; '
            'cmake --install "$src/build"',
        ],
    )


def _build_box86_from_source(target: Path):
    chroot_run(
        target,
        [
            "sh",
            "-c",
            "set -eu; "
            'src="$(mktemp -d /var/tmp/box86.XXXXXX)"; '
            "trap 'rm -rf \"$src\"' EXIT; "
            'git init "$src/source"; '
            f'git -C "$src/source" fetch --depth 1 https://github.com/ptitSeb/box86.git {BOX86_COMMIT}; '
            'git -C "$src/source" checkout --detach FETCH_HEAD; '
            'cmake -S "$src/source" -B "$src/build" -DARM64=1 -DNO_CONF_INSTALL=ON '
            "-DCMAKE_BUILD_TYPE=RelWithDebInfo; "
            'cmake --build "$src/build" --parallel 2; '
            'cmake --install "$src/build"',
        ],
    )


# Minimal static ELFs exercise both handlers without requiring x86 userspace libraries.
def _box64_binfmt_smoke_elf64() -> bytes:
    code = b"\xb8\x3c\x00\x00\x00\x31\xff\x0f\x05"
    entry = 0x400000 + 64 + 56
    elf_header = struct.pack(
        "<16sHHIQQQIHHHHHH",
        b"\x7fELF\x02\x01\x01" + b"\x00" * 9,
        2,
        62,
        1,
        entry,
        64,
        0,
        0,
        64,
        56,
        1,
        0,
        0,
        0,
    )
    program_header = struct.pack(
        "<IIQQQQQQ",
        1,
        5,
        0,
        0x400000,
        0x400000,
        len(elf_header) + 56 + len(code),
        len(elf_header) + 56 + len(code),
        0x1000,
    )
    return elf_header + program_header + code


def _box64_binfmt_smoke_elf32() -> bytes:
    code = b"\xb8\x01\x00\x00\x00\x31\xdb\xcd\x80"
    entry = 0x08048000 + 52 + 32
    elf_header = struct.pack(
        "<16sHHIIIIIHHHHHH",
        b"\x7fELF\x01\x01\x01" + b"\x00" * 9,
        2,
        3,
        1,
        entry,
        52,
        0,
        0,
        52,
        32,
        1,
        0,
        0,
        0,
    )
    program_header = struct.pack(
        "<IIIIIIII",
        1,
        0,
        0x08048000,
        0x08048000,
        len(elf_header) + 32 + len(code),
        len(elf_header) + 32 + len(code),
        5,
        0x1000,
    )
    return elf_header + program_header + code


def configure_box64_binfmt(target: Path, distro_type: str):
    box64_path = next(
        (
            path
            for path in (target / "usr" / "bin" / "box64", target / "usr" / "local" / "bin" / "box64")
            if chroot_run(
                target,
                ["test", "-x", f"/{path.relative_to(target).as_posix()}"],
                check=False,
            ).returncode
            == 0
        ),
        None,
    )
    if box64_path is None:
        raise FileNotFoundError(f"Box64 executable not found in target root: {target}")
    box64_runtime_path = f"/{box64_path.relative_to(target).as_posix()}"

    smoke_dir = target / "usr" / "libexec"
    smoke_dir.mkdir(parents=True, exist_ok=True)
    smoke_64 = smoke_dir / "multiboot-box64-smoke-x86_64"
    smoke_32 = smoke_dir / "multiboot-box64-smoke-i386"
    smoke_check = smoke_dir / "multiboot-box64-binfmt-check"
    smoke_64_runtime_path = f"/{smoke_64.relative_to(target).as_posix()}"
    smoke_32_runtime_path = f"/{smoke_32.relative_to(target).as_posix()}"
    smoke_check_runtime_path = f"/{smoke_check.relative_to(target).as_posix()}"
    smoke_64.write_bytes(_box64_binfmt_smoke_elf64())
    smoke_32.write_bytes(_box64_binfmt_smoke_elf32())
    smoke_check.write_text(
        "#!/bin/sh\n"
        "set -eu\n"
        'echo "Checking Box64 x86_64 binfmt execution"\n'
        f'"{smoke_64_runtime_path}"\n'
        'echo "Checking Box64 32-bit x86 binfmt execution"\n'
        f'"{smoke_32_runtime_path}"\n',
        encoding="utf-8",
    )
    for path in (smoke_64, smoke_32, smoke_check):
        path.chmod(0o755)

    binfmt_dir = target / "etc" / "binfmt.d"
    binfmt_dir.mkdir(parents=True, exist_ok=True)
    (binfmt_dir / "box64.conf").write_text(
        ":box64:M::\\x7fELF\\x02\\x01\\x01\\x00\\x00\\x00\\x00\\x00\\x00\\x00\\x00\\x00\\x02\\x00\\x3e\\x00:"
        "\\xff\\xff\\xff\\xff\\xff\\xff\\xff\\x00\\x00\\x00\\x00\\xff\\xff\\xff\\xff\\xff\\xfe\\xff\\xff\\xff:"
        f"{box64_runtime_path}:\n",
        encoding="utf-8",
    )
    (binfmt_dir / "box32.conf").write_text(
        ":box32:M::\\x7fELF\\x01\\x01\\x01\\x00\\x00\\x00\\x00\\x00\\x00\\x00\\x00\\x00\\x02\\x00\\x03\\x00:"
        "\\xff\\xff\\xff\\xff\\xff\\xff\\xff\\x00\\xff\\xff\\xff\\xff\\xff\\xff\\xff\\xff\\xfe\\xff\\xff\\xff:"
        f"{box64_runtime_path}:\n",
        encoding="utf-8",
    )

    if distro_type in ("debian", "fedora"):
        unit = target / "etc" / "systemd" / "system" / "box64-binfmt-check.service"
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(
            "[Unit]\n"
            "Description=Verify Box64 binfmt handlers\n"
            "Requires=systemd-binfmt.service\n"
            "After=systemd-binfmt.service\n"
            "\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"ExecStart={smoke_check_runtime_path}\n"
            "RemainAfterExit=yes\n"
            "\n"
            "[Install]\n"
            "WantedBy=multi-user.target\n",
            encoding="utf-8",
        )
        chroot_run(
            target,
            ["systemctl", "enable", "box64-binfmt-check.service"],
        )
    elif distro_type == "alpine":
        local_dir = target / "etc" / "local.d"
        local_dir.mkdir(parents=True, exist_ok=True)
        local_script = local_dir / "box64-binfmt.start"
        local_script.write_text(
            "#!/bin/sh\n"
            "set -eu\n"
            "binfmt=/proc/sys/fs/binfmt_misc\n"
            'if [ ! -e "$binfmt/register" ]; then mount -t binfmt_misc binfmt_misc "$binfmt"; fi\n'
            'if [ -e "$binfmt/box64" ]; then echo -1 > "$binfmt/box64"; fi\n'
            'if [ -e "$binfmt/box32" ]; then echo -1 > "$binfmt/box32"; fi\n'
            'cat /etc/binfmt.d/box64.conf > "$binfmt/register"\n'
            'cat /etc/binfmt.d/box32.conf > "$binfmt/register"\n'
            f'"{smoke_check_runtime_path}"\n',
            encoding="utf-8",
        )
        local_script.chmod(0o755)
        chroot_run(target, ["rc-update", "add", "local", "default"])
    else:
        raise ValueError(f"Unsupported distribution type for Box64 binfmt: {distro_type}")


def configure_arm64_multiarch(target: Path, distro_type: str) -> bool:
    if distro_type == "debian":
        chroot_run(target, ["dpkg", "--add-architecture", "amd64"])
        chroot_run(target, ["dpkg", "--add-architecture", "i386"])
        chroot_run(target, ["dpkg", "--add-architecture", "armhf"])
        chroot_run(target, ["apt-get", "update"])

        box64_available = "box64:arm64" in _available_debian_arch_packages(target, ["box64"])
        available_compat_packages = _available_debian_arch_packages(
            target,
            [
                *DEBIAN_I386_COMPAT_PACKAGES,
                *[package.replace(":i386", ":amd64") for package in DEBIAN_I386_COMPAT_PACKAGES],
                *DEBIAN_ARMHF_COMPAT_PACKAGES,
            ],
        )
        installed_packages = _installed_debian_arch_packages(target)
        compat_packages = []
        for package in DEBIAN_I386_COMPAT_PACKAGES:
            base_package = package.removesuffix(":i386")
            for arch in ("amd64", "i386"):
                arch_package = f"{base_package}:{arch}"
                if f"{base_package}:arm64" in installed_packages and arch_package in available_compat_packages:
                    compat_packages.append(arch_package)
        armhf_packages = [
            package
            for package in DEBIAN_ARMHF_COMPAT_PACKAGES
            if f"{package.removesuffix(':armhf')}:arm64" in installed_packages and package in available_compat_packages
        ]
        install_packages = [
            "git",
            "cmake",
            "build-essential",
            "gcc-arm-linux-gnueabihf",
            "libc6-dev-armhf-cross",
            *compat_packages,
            *armhf_packages,
        ]
        if box64_available:
            install_packages.append("box64")
        else:
            print("Box64 is unavailable for Debian arm64 in configured APT repositories; building upstream v0.4.6.")
        chroot_run(target, ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", *dict.fromkeys(install_packages)])
        if not box64_available:
            _build_box64_from_source(target)
        _build_box86_from_source(target)
    elif distro_type == "fedora":
        box64_available = "box64.aarch64" in _available_fedora_arch_packages(target, "aarch64", ["box64"])
        if box64_available:
            chroot_run(target, ["dnf", "-y", "install", "box64.aarch64"])
        else:
            print("Box64 is unavailable for Fedora aarch64 in configured DNF repositories; building upstream v0.4.6.")
            chroot_run(target, ["dnf", "-y", "install", "cmake", "gcc", "gcc-c++", "git", "make"])
            _build_box64_from_source(target)

        result = chroot_run(target, ["rpm", "-qa", "--qf", "%{NAME}.%{ARCH}\\n"], capture_output=True)
        installed_packages = set((result.stdout or "").splitlines())
        compat_packages = []
        for arch, package_list in (("x86_64", FEDORA_I686_COMPAT_PACKAGES), ("i686", FEDORA_I686_COMPAT_PACKAGES)):
            package_names = [package.removesuffix(".i686") for package in package_list]
            available_packages = _available_fedora_arch_packages(target, arch, package_names)
            for package in package_list:
                base_package = package.removesuffix(".i686")
                if f"{base_package}.aarch64" in installed_packages and f"{base_package}.{arch}" in available_packages:
                    compat_packages.append(f"{base_package}.{arch}")
        if compat_packages:
            chroot_run(target, ["dnf", "-y", "install", *dict.fromkeys(compat_packages)])
    elif distro_type == "alpine":
        if _alpine_package_available(target, "box64"):
            chroot_run(target, ["/sbin/apk", "add", "box64"])
        else:
            print("Box64 is unavailable for Alpine aarch64 in configured APK repositories; building upstream v0.4.6.")
            chroot_run(
                target,
                [
                    "/sbin/apk",
                    "add",
                    "git",
                    "cmake",
                    "build-base",
                    "linux-headers",
                    "argp-standalone",
                    "musl-obstack-dev",
                    "musl-fts-dev",
                    "libucontext-dev",
                    "musl-legacy-error",
                ],
            )
            _build_box64_from_source(target)
        print("APK is single-architecture; foreign x86 compatibility libraries are not installed on Alpine.")
    else:
        raise ValueError(f"Unsupported distribution type for arm64 multiarch: {distro_type}")
    configure_box64_binfmt(target, distro_type)
    return True


def sign_alpine_kernel(kernel: Path, key: Path, cert: Path):
    signed_kernel = kernel.with_name(f"{kernel.name}.signed")
    try:
        run(
            [
                "sbsign",
                "--key",
                str(key),
                "--cert",
                str(cert),
                "--output",
                str(signed_kernel),
                str(kernel),
            ]
        )
        verification = subprocess.run(
            ["sbverify", "--cert", str(cert), str(signed_kernel)],
            capture_output=True,
            text=True,
        )
        if verification.returncode != 0:
            detail = verification.stderr.strip() or verification.stdout.strip()
            raise RuntimeError(f"Alpine kernel signature verification failed for {kernel}: {detail}")
        shutil.copystat(kernel, signed_kernel)
        signed_kernel.replace(kernel)
    finally:
        signed_kernel.unlink(missing_ok=True)


def write_alpine_kernel_hook(target: Path):
    hook_script = target / "etc" / "kernel-hooks.d" / "50-sign-kernel-mok.hook"
    hook_script.parent.mkdir(parents=True, exist_ok=True)
    hook_script.write_text(
        "#!/bin/sh\n"
        "set -eu\n"
        '[ "$#" -ge 2 ] && [ "$1" = "lts" ] && [ -n "$2" ] || exit 0\n'
        'kernel="/boot/vmlinuz-lts"\n'
        '[ -f "$kernel" ] || exit 0\n'
        'if sbverify --cert /etc/secureboot-mok/MOK.crt "$kernel" >/dev/null 2>&1; then exit 0; fi\n'
        'tmp="$kernel.signed.$$"\n'
        "trap 'rm -f \"$tmp\"' EXIT HUP INT TERM\n"
        "sbsign --key /etc/secureboot-mok/MOK.key --cert /etc/secureboot-mok/MOK.crt "
        '--output "$tmp" "$kernel"\n'
        'mv -f "$tmp" "$kernel"\n'
    )
    hook_script.chmod(0o755)


def write_alpine_akms_signing_support(target: Path):
    signer = target / "usr" / "local" / "sbin" / "akms-mok-sign"
    signer.parent.mkdir(parents=True, exist_ok=True)
    signer.write_text(
        "#!/bin/sh\n"
        "set -eu\n"
        'kernelver="${1:-}"\n'
        'if [ "$kernelver" = all ]; then\n'
        "    for release_file in /usr/share/kernel/*/kernel.release; do\n"
        '        [ -r "$release_file" ] || continue\n'
        '        "$0" "$(cat "$release_file")"\n'
        "    done\n"
        "    exit 0\n"
        "fi\n"
        '[ "$kernelver" ] || { echo "Usage: akms-mok-sign <kernel-release|all>" >&2; exit 2; }\n'
        'modules_dir="/lib/modules/$kernelver/kernel/extra/akms"\n'
        'state_dir="/var/lib/akms/$kernelver"\n'
        'sign_file="/lib/modules/$kernelver/build/scripts/sign-file"\n'
        'key="/etc/secureboot-mok/MOK.key"\n'
        'cert="/etc/secureboot-mok/MOK.der"\n'
        '[ -d "$modules_dir" ] || exit 0\n'
        '[ -x "$sign_file" ] || { echo "Missing AKMS sign-file tool: $sign_file" >&2; exit 1; }\n'
        '[ -r "$key" ] && [ -r "$cert" ] || { echo "Missing AKMS MOK signing credentials" >&2; exit 1; }\n'
        "raw_tmp=\n"
        "signed_tmp=\n"
        "cleanup() {\n"
        '    [ -z "$raw_tmp" ] || rm -f "$raw_tmp"\n'
        '    [ -z "$signed_tmp" ] || rm -f "$signed_tmp"\n'
        "}\n"
        "trap cleanup EXIT\n"
        "trap 'exit 1' HUP INT TERM\n"
        "sign_module() {\n"
        '    module="$1"\n'
        '    signer="$(modinfo -F signer "$module")"\n'
        '    [ -z "$signer" ] || return 0\n'
        '    raw_tmp="$(mktemp)"\n'
        '    signed_tmp="$(mktemp "$module.signed.XXXXXX")"\n'
        '    case "$module" in\n'
        '        *.ko) compression=none; cp "$module" "$raw_tmp" ;;\n'
        '        *.ko.gz) compression=gzip; gzip -dc "$module" > "$raw_tmp" ;;\n'
        '        *.ko.xz) compression=xz; xz -dc "$module" > "$raw_tmp" ;;\n'
        '        *.ko.zst) compression=zstd; zstd -q -dc "$module" > "$raw_tmp" ;;\n'
        '        *) echo "Unsupported AKMS module format: $module" >&2; return 1 ;;\n'
        "    esac\n"
        '    "$sign_file" sha256 "$key" "$cert" "$raw_tmp"\n'
        '    case "$compression" in\n'
        '        none) cp "$raw_tmp" "$signed_tmp" ;;\n'
        '        gzip) gzip -c "$raw_tmp" > "$signed_tmp" ;;\n'
        '        xz) xz -c "$raw_tmp" > "$signed_tmp" ;;\n'
        '        zstd) zstd -q -c "$raw_tmp" > "$signed_tmp" ;;\n'
        "    esac\n"
        '    chmod 0644 "$signed_tmp"\n'
        '    mv -f "$signed_tmp" "$module"\n'
        "    signed_tmp=\n"
        '    rm -f "$raw_tmp"\n'
        "    raw_tmp=\n"
        "}\n"
        'for installed in "$state_dir"/*/installed; do\n'
        '    [ -e "$installed" ] || continue\n'
        '    module_state="$(readlink -f "$installed")/modules"\n'
        '    [ -d "$module_state" ] || continue\n'
        '    for module in "$module_state"/*.ko "$module_state"/*.ko.gz "$module_state"/*.ko.xz "$module_state"/*.ko.zst; do\n'
        '        [ -f "$module" ] || continue\n'
        '        sign_module "$module"\n'
        '        installed_module="$modules_dir/${module##*/}"\n'
        '        [ -f "$installed_module" ] || { echo "Missing installed AKMS module: $installed_module" >&2; exit 1; }\n'
        '        cp "$module" "$installed_module"\n'
        "    done\n"
        "done\n"
        'for module in "$modules_dir"/*.ko "$modules_dir"/*.ko.gz "$modules_dir"/*.ko.xz "$modules_dir"/*.ko.zst; do\n'
        '    [ -f "$module" ] || continue\n'
        '    sign_module "$module"\n'
        "done\n"
    )
    signer.chmod(0o755)

    akms_conf = target / "etc" / "akms.conf"
    akms_conf.parent.mkdir(parents=True, exist_ok=True)
    akms_conf.write_text(
        'disable_trigger="no"\nuse_overlayfs="yes"\nmodules_dest_path="/kernel/extra/akms"\nmakedepends="build-base"\n'
    )

    hook = target / "etc" / "kernel-hooks.d" / "30-sign-akms-modules.hook"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(
        "#!/bin/sh\n"
        "set -eu\n"
        '[ "$#" -ge 2 ] || { echo "Usage: $0 <flavor> <new-version> [<old-version>]" >&2; exit 1; }\n'
        'flavor="$1"\n'
        'new_version="$2"\n'
        '[ "$new_version" ] || exit 0\n'
        'exec /usr/local/sbin/akms-mok-sign "$new_version-$flavor"\n'
    )
    hook.chmod(0o755)

    service = target / "etc" / "init.d" / "akms-mok-signing"
    service.parent.mkdir(parents=True, exist_ok=True)
    service.write_text(
        "#!/sbin/openrc-run\n"
        'description="Sign AKMS kernel modules with the enrolled MOK"\n'
        "depend() {\n"
        "    before modules\n"
        "}\n"
        "start() {\n"
        '    ebegin "Signing AKMS modules"\n'
        "    if /usr/local/sbin/akms-mok-sign all; then result=0; else result=$?; fi\n"
        '    eend "$result"\n'
        '    return "$result"\n'
        "}\n"
    )
    service.chmod(0o755)


def configure_secure_boot_module_signing(target: Path, distro: DistroConfig, mok: dict[str, Path]):
    dtype = distro["type"]
    print(f"--- Configuring Secure Boot Module & Kernel Signing for {distro['name']} ---")
    sys_mok_dir = target / "etc" / "secureboot-mok"
    sys_mok_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(mok["key"], sys_mok_dir / "MOK.key")
    shutil.copy2(mok["crt"], sys_mok_dir / "MOK.crt")
    shutil.copy2(mok["der"], sys_mok_dir / "MOK.der")
    (sys_mok_dir / "MOK.key").chmod(0o600)

    if dtype == "fedora":
        akmods_priv = target / "etc" / "pki" / "akmods" / "private"
        akmods_cert = target / "etc" / "pki" / "akmods" / "certs"
        akmods_priv.mkdir(parents=True, exist_ok=True)
        akmods_cert.mkdir(parents=True, exist_ok=True)
        shutil.copy2(mok["key"], akmods_priv / "private_key.priv")
        shutil.copy2(mok["der"], akmods_cert / "public_key.der")
        (akmods_priv / "private_key.priv").chmod(0o600)
        chroot_run(target, ["systemctl", "enable", "akmods.service"])
        for vmlinuz in sorted((target / "boot").glob("vmlinuz-*")):
            tmp_output = vmlinuz.with_suffix(vmlinuz.suffix + ".signed")
            run(
                [
                    "sbsign",
                    "--key",
                    str(mok["key"]),
                    "--cert",
                    str(mok["crt"]),
                    "--output",
                    str(tmp_output),
                    str(vmlinuz),
                ]
            )
            shutil.move(tmp_output, vmlinuz)
        install_dir = target / "etc" / "kernel" / "install.d"
        install_dir.mkdir(parents=True, exist_ok=True)
        hook = install_dir / "50-multiboot-sbsign.install"
        hook.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "add" ] && [ -n "$2" ] && [ -f "$3" ]; then\n'
            "  sbsign --key /etc/secureboot-mok/MOK.key --cert /etc/secureboot-mok/MOK.crt "
            '--output "$3.signed" "$3" && mv -f "$3.signed" "$3"\n'
            "fi\n"
        )
        hook.chmod(0o755)
    elif dtype == "debian":
        dkms_mok_dir = target / "var" / "lib" / "shim-signed" / "mok"
        dkms_mok_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(mok["key"], dkms_mok_dir / "MOK.priv")
        shutil.copy2(mok["der"], dkms_mok_dir / "MOK.der")
        (dkms_mok_dir / "MOK.priv").chmod(0o600)
        dkms_conf = target / "etc" / "dkms" / "framework.conf.d" / "secureboot.conf"
        dkms_conf.parent.mkdir(parents=True, exist_ok=True)
        dkms_conf.write_text(
            'mok_signing_key="/var/lib/shim-signed/mok/MOK.priv"\n'
            'mok_certificate="/var/lib/shim-signed/mok/MOK.der"\n'
            'autoinstall_all_kernels="yes"\n'
        )
        for vmlinuz in sorted((target / "boot").glob("vmlinuz-*")):
            tmp_output = vmlinuz.with_suffix(vmlinuz.suffix + ".signed")
            run(
                [
                    "sbsign",
                    "--key",
                    str(mok["key"]),
                    "--cert",
                    str(mok["crt"]),
                    "--output",
                    str(tmp_output),
                    str(vmlinuz),
                ]
            )
            shutil.move(tmp_output, vmlinuz)
        hook_dir = target / "etc" / "kernel" / "postinst.d"
        hook_dir.mkdir(parents=True, exist_ok=True)
        hook = hook_dir / "zz-multiboot-sbsign"
        hook.write_text(
            "#!/bin/sh\n"
            "set -e\n"
            'version="$1"\n'
            '[ -n "$version" ] || exit 0\n'
            'kernel="/boot/vmlinuz-$version"\n'
            '[ -f "$kernel" ] || exit 0\n'
            'tmp="$kernel.signed"\n'
            "sbsign --key /etc/secureboot-mok/MOK.key --cert /etc/secureboot-mok/MOK.crt "
            '--output "$tmp" "$kernel"\n'
            'mv -f "$tmp" "$kernel"\n'
        )
        hook.chmod(0o755)
    elif dtype == "alpine":
        vmlinuz = target / "boot" / "vmlinuz-lts"
        if vmlinuz.exists():
            sign_alpine_kernel(vmlinuz, mok["key"], mok["crt"])
        write_alpine_kernel_hook(target)
        write_alpine_akms_signing_support(target)
        chroot_run(target, ["rc-update", "add", "akms-mok-signing", "boot"])
        chroot_run(target, ["/usr/local/sbin/akms-mok-sign", "all"])


def configure_alpine_openrc_services(target: Path, distro: DistroConfig, username: str):
    chroot_run(target, ["rc-update", "add", "networking", "boot"])

    syslog_service = target / "etc" / "init.d" / "syslog"
    if not syslog_service.is_file():
        chroot_run(target, ["/sbin/apk", "add", "busybox-openrc"])
    if not syslog_service.is_file():
        raise FileNotFoundError(f"Alpine syslog OpenRC service is missing: {syslog_service}")
    chroot_run(target, ["rc-update", "add", "syslog", "boot"])

    loadkeys_conf = target / "etc" / "conf.d" / "loadkeys"
    loadkeys_conf.parent.mkdir(parents=True, exist_ok=True)
    loadkeys_conf.write_text('keymap="us"\nunicode="YES"\n')
    chroot_run(target, ["rc-update", "del", "loadkmap", "boot"], check=False)
    chroot_run(target, ["rc-update", "add", "loadkeys", "boot"])

    consolefont_conf = target / "etc" / "conf.d" / "consolefont"
    consolefont_conf.write_text('consolefont="ter-v16n.psf.gz"\n')
    consolefont_service = target / "etc" / "init.d" / "consolefont"
    consolefont_service.write_text(
        "#!/sbin/openrc-run\n"
        'description="Load the configured virtual console font"\n'
        "depend() { need localmount keymaps; }\n"
        "start() {\n"
        '    ebegin "Loading console font"\n'
        '    /usr/sbin/setfont "/usr/share/consolefonts/${consolefont}"\n'
        "    eend $?\n"
        "}\n"
    )
    consolefont_service.chmod(0o755)
    chroot_run(target, ["rc-update", "add", "consolefont", "boot"])

    chroot_run(target, ["rc-update", "add", "udev", "boot"], check=False)
    chroot_run(target, ["rc-update", "add", "udev-trigger", "boot"], check=False)
    if distro["id"] == "alpine_xfce":
        chroot_run(target, ["rc-update", "add", "dbus", "default"], check=False)
        chroot_run(target, ["rc-update", "add", "elogind", "default"], check=False)
        chroot_run(target, ["rc-update", "add", "lightdm", "default"], check=False)
    if distro["id"] == "alpine_sway":
        chroot_run(target, ["usermod", "-aG", "seat", username], check=False)
        chroot_run(target, ["rc-update", "add", "elogind", "default"])
        chroot_run(target, ["rc-update", "add", "seatd", "default"])
        chroot_run(target, ["rc-update", "add", "dbus", "default"], check=False)
    if (target / "etc" / "init.d" / "open-vm-tools").is_file():
        chroot_run(target, ["rc-update", "add", "open-vm-tools", "default"])


def configure_alpine_xfce_boot(target: Path) -> None:
    """Normalize Alpine XFCE initramfs and OpenRC display-manager startup."""
    mkinitfs_dir = target / "etc" / "mkinitfs"
    mkinitfs_dir.mkdir(parents=True, exist_ok=True)
    mkinitfs_conf = mkinitfs_dir / "mkinitfs.conf"
    required_features = ("btrfs", "kms", "nvme", "usb")
    if mkinitfs_conf.is_file():
        text = mkinitfs_conf.read_text()
    else:
        text = ""

    feature_match = re.search(r'^features="([^"]*)"', text, re.MULTILINE)
    if feature_match:
        features = feature_match.group(1).split()
        for feature in required_features:
            if feature not in features:
                features.append(feature)
        replacement = f'features="{" ".join(features)}"'
        text = re.sub(r'^features="[^"]*"', replacement, text, count=1, flags=re.MULTILINE)
    else:
        text = text.rstrip()
        text += (("\n" if text else "") + f'features="{" ".join(required_features)}"') + "\n"
    mkinitfs_conf.write_text(text)

    modules_load_dir = target / "etc" / "modules-load.d"
    modules_load_dir.mkdir(parents=True, exist_ok=True)
    graphics_modules = modules_load_dir / "multiboot-graphics.conf"
    graphics_modules.write_text(
        "btrfs\nnvme\nvirtio_pci\nvirtio_blk\nvirtio_gpu\nbochs\nhyperv_drm\ni915\namdgpu\nnouveau\n",
        encoding="utf-8",
    )

    conf_dir = target / "etc" / "conf.d"
    conf_dir.mkdir(parents=True, exist_ok=True)
    (conf_dir / "xdm").write_text('DISPLAYMANAGER="lightdm"\n', encoding="utf-8")

    chroot_run(target, ["rc-update", "add", "udev", "boot"], check=False)
    chroot_run(target, ["rc-update", "add", "udev-trigger", "boot"], check=False)
    chroot_run(target, ["rc-update", "add", "modules", "boot"], check=False)
    chroot_run(target, ["rc-update", "add", "dbus", "default"], check=False)
    chroot_run(target, ["rc-update", "add", "elogind", "default"], check=False)
    chroot_run(target, ["rc-update", "add", "lightdm", "default"], check=False)
    chroot_run(
        target,
        [
            "sh",
            "-c",
            'set -e; kver="$(ls -1 /lib/modules 2>/dev/null | sort -V | tail -n 1)"; '
            'test -n "$kver"; mkinitfs -o /boot/initramfs-lts "$kver"',
        ],
        check=False,
    )


def configure_alpine_sway_autologin(target: Path, distro: DistroConfig, username: str) -> None:
    if distro["id"] != "alpine_sway":
        return

    autologin = target / "usr" / "local" / "sbin" / "alpine-sway-autologin"
    autologin.parent.mkdir(parents=True, exist_ok=True)
    autologin.write_text(f"#!/bin/sh\nexec /bin/login -f {username}\n")
    autologin.chmod(0o755)

    inittab = target / "etc" / "inittab"
    if inittab.exists():
        lines = inittab.read_text().splitlines()
        lines = [
            "tty1::respawn:/sbin/getty -n -l /usr/local/sbin/alpine-sway-autologin 38400 tty1"
            if line.strip().startswith("tty1:")
            else line
            for line in lines
        ]
        if not any(line.strip().startswith("tty1:") for line in lines):
            lines.append(
                "tty1::respawn:/sbin/getty -n -l /usr/local/sbin/alpine-sway-autologin 38400 tty1"
            )
        inittab.write_text("\n".join(lines).rstrip() + "\n")

    profile = target / "home" / username / ".zprofile"
    profile.parent.mkdir(parents=True, exist_ok=True)
    existing = profile.read_text() if profile.exists() else ""
    marker = "# multi-distro-installer: start sway on tty1"
    if marker not in existing:
        startup = (
            f"\n{marker}\n"
            'if [ "$(tty)" = "/dev/tty1" ] && [ -z "${WAYLAND_DISPLAY:-}" ] '
            '&& [ -n "${XDG_RUNTIME_DIR:-}" ] && command -v sway >/dev/null 2>&1; then\n'
            "    exec dbus-run-session sway\n"
            "fi\n"
        )
        profile.write_text(existing.rstrip() + startup)


def configure_alpine_xfce_session(target: Path, distro: DistroConfig, username: str) -> None:
    if distro["id"] != "alpine_xfce":
        return

    lightdm_dir = target / "etc" / "lightdm"
    lightdm_dir.mkdir(parents=True, exist_ok=True)
    conf_dir = lightdm_dir / "lightdm.conf.d"
    conf_dir.mkdir(parents=True, exist_ok=True)
    (conf_dir / "10-multiboot.conf").write_text(
        "[Seat:*]\n"
        "autologin-user=\n"
        "user-session=xfce\n"
        "greeter-hide-users=false\n"
    )

    dmrc = target / "home" / username / ".dmrc"
    dmrc.parent.mkdir(parents=True, exist_ok=True)
    dmrc.write_text("[Desktop]\nSession=xfce\n")


def configure_desktop_pinned_terminal(target: Path, distro: DistroConfig, username: str) -> None:
    did = distro["id"]
    home = target / "home" / username

    if did in ("fedora_gnome", "debian_gnome"):
        removed_customization = False
        pin_db = target / "etc" / "dconf" / "db" / "local.d" / "00-multiboot-desktop-pins"
        if pin_db.exists():
            pin_db.unlink()
            removed_customization = True

        profile = target / "etc" / "dconf" / "profile" / "user"
        if profile.exists() and profile.read_text() == "user-db:user\nsystem-db:local\n":
            profile.unlink()
            removed_customization = True

        if removed_customization:
            chroot_run(target, ["dconf", "update"], check=False)
        return

    if did in ("fedora_kde", "debian_kde"):
        config_dir = home / ".config"
        config_dir.mkdir(parents=True, exist_ok=True)
        applet_config = config_dir / "plasma-org.kde.plasma.desktop-appletsrc"
        text = applet_config.read_text() if applet_config.exists() else ""

        lines = text.splitlines()
        launcher_line = "launchers=applications:org.kde.konsole.desktop"
        found_taskmanager = False
        in_general = False
        updated_lines: list[str] = []

        for line in lines:
            stripped = line.strip()
            if stripped == "plugin=org.kde.plasma.taskmanager":
                found_taskmanager = True
            elif found_taskmanager and stripped.startswith("[") and "[Configuration][General]" in stripped:
                in_general = True
            elif stripped.startswith("[") and stripped != "[Containments]":
                if in_general:
                    in_general = False

            if in_general and stripped.startswith("launchers="):
                updated_lines.append(launcher_line)
                in_general = False
            else:
                updated_lines.append(line)

        if found_taskmanager and launcher_line not in updated_lines:
            for index, line in enumerate(updated_lines):
                if "[Configuration][General]" in line:
                    updated_lines.insert(index + 1, launcher_line)
                    break

        if not found_taskmanager:
            updated_lines.append("[Containments][1][Applets][99]")
            updated_lines.append("plugin=org.kde.plasma.taskmanager")
            updated_lines.append("[Containments][1][Applets][99][Configuration][General]")
            updated_lines.append(launcher_line)

        applet_config.write_text("\n".join(updated_lines).rstrip() + "\n")

        autostart_dir = config_dir / "autostart"
        autostart_dir.mkdir(parents=True, exist_ok=True)
        pin_script = autostart_dir / "multiboot-pin-konsole.sh"
        pin_script.write_text(
            "#!/bin/sh\n"
            'qdbus_bin="$(command -v qdbus6 || command -v qdbus || true)"\n'
            '[ -n "$qdbus_bin" ] || exit 0\n'
            "attempt=0\n"
            "while [ \"$attempt\" -lt 20 ]; do\n"
            "  script='var panels=panels(); for (var i=0;i<panels.length;i++){var t=panels[i].widgets(\"org.kde.plasma.taskmanager\"); for (var j=0;j<t.length;j++){t[j].currentConfigGroup=[\"General\"]; t[j].writeConfig(\"launchers\", \"applications:org.kde.konsole.desktop\")}}'\n"
            '  "$qdbus_bin" org.kde.plasmashell /PlasmaShell org.kde.PlasmaShell.evaluateScript "$script" >/dev/null 2>&1 && exit 0\n'
            "  sleep 1\n"
            "  attempt=$((attempt + 1))\n"
            "done\n"
        )
        pin_script.chmod(0o755)
        desktop_file = autostart_dir / "multiboot-pin-konsole.desktop"
        desktop_file.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Pin Konsole\n"
            f"Exec={pin_script}\n"
            "X-KDE-AutostartScript=true\n"
            "OnlyShowIn=KDE;\n"
        )


def display_manager_is_preset(target: Path) -> bool:
    display_manager_link = target / "etc" / "systemd" / "system" / "display-manager.service"
    if not display_manager_link.is_symlink():
        return False
    unit_name = Path(os.readlink(display_manager_link)).name
    return unit_name.endswith(".service") and (target / "usr" / "lib" / "systemd" / "system" / unit_name).is_file()


def configure_target_hostname(target: Path, hostname: str) -> None:
    etc_dir = target / "etc"
    etc_dir.mkdir(parents=True, exist_ok=True)
    (etc_dir / "hostname").write_text(f"{hostname}\n")

    hosts_file = etc_dir / "hosts"
    lines = hosts_file.read_text().splitlines() if hosts_file.is_file() else []
    for line in lines:
        fields = line.partition("#")[0].split()
        if len(fields) > 1 and hostname in fields[1:]:
            return

    for index, line in enumerate(lines):
        content, marker, comment = line.partition("#")
        fields = content.split()
        if fields and fields[0] == "127.0.1.1":
            fields.append(hostname)
            lines[index] = " ".join(fields) + (f" #{comment}" if marker else "")
            break
    else:
        lines.append(f"127.0.1.1 {hostname}")

    hosts_file.write_text("\n".join(lines).rstrip() + "\n")


def configure_post_chroot(
    target: Path,
    p_btrfs: str,
    distro: DistroConfig,
    user_cfg: dict,
    mok: dict[str, Path],
):
    did = distro["id"]
    dtype = distro["type"]
    uname = user_cfg["username"]
    passwd = user_cfg["password"]
    uid = str(user_cfg["uid"])
    gid = str(user_cfg["gid"])
    hostname = f"dev-{did.replace('_', '-')}"
    print(f"\n--- Configuring Post-Chroot User, KVM/Libvirt & Services for {distro['name']} ---")
    configure_target_hostname(target, hostname)
    (target / "etc" / "timezone").write_text("UTC\n")
    localtime = target / "etc" / "localtime"
    if localtime.is_symlink() or localtime.is_file():
        localtime.unlink()
    os.symlink("/usr/share/zoneinfo/UTC", localtime)
    if dtype == "alpine":
        alpine_clock_dir = target / "etc" / "conf.d"
        alpine_clock_dir.mkdir(parents=True, exist_ok=True)
        (alpine_clock_dir / "clock").write_text('clock="UTC"\n')

    extra_binds: list[tuple[Path, Path]] = []
    if dtype == "alpine":
        alpine_apk_cache = (
            target
            / "var"
            / "lib"
            / "libvirt"
            / "images"
            / ".multiboot_installer_cache"
            / f"alpine_{get_arch_spec()['alpine_arch']}"
            / "apk"
        )
        alpine_apk_cache.mkdir(parents=True, exist_ok=True)
        extra_binds.append((alpine_apk_cache, target / "var" / "cache" / "apk"))

    with chroot_env(target, extra_binds):
        if dtype in ("fedora", "debian"):
            admin_group = "wheel" if dtype == "fedora" else "sudo"
            chroot_run(target, ["groupadd", "-f", "-g", gid, uname])
            chroot_run(target, ["groupadd", "-f", "libvirt"], check=False)
            chroot_run(target, ["groupadd", "-f", "kvm"], check=False)
            chroot_run(
                target,
                ["useradd", "-m", "-u", uid, "-g", gid, "-G", f"{admin_group},libvirt,kvm", "-s", "/bin/bash", uname],
                check=False,
            )
            ensure_initial_user_uid_database(target, uname, int(uid), int(gid))
            configure_gpu_group_access(target, uname)
            set_target_passwords(target, uname, passwd, user_cfg.get("root_password"))
            configure_desktop_pinned_terminal(target, distro, uname)
            sudoers_dropin = target / "etc" / "sudoers.d" / f"10-{admin_group}"
            sudoers_dropin.parent.mkdir(parents=True, exist_ok=True)
            sudoers_dropin.write_text(f"%{admin_group} ALL=(ALL:ALL) ALL\n")
            sudoers_dropin.chmod(0o440)
            # Debian's gdm3 package selects display-manager.service via debconf; its unit is static.
            if (
                distro["dm"]
                and not (dtype == "debian" and distro["dm"] == "gdm3")
                and not display_manager_is_preset(target)
            ):
                chroot_run(target, ["systemctl", "enable", distro["dm"]], check=False)
            chroot_run(target, ["systemctl", "enable", "libvirtd"], check=False)
            if dtype == "fedora":
                (target / ".autorelabel").touch()

        elif dtype == "alpine":
            chroot_run(
                target,
                [
                    "/sbin/apk",
                    "add",
                    "shadow",
                    "sudo",
                    "doas",
                    "bash",
                    "sbsigntool",
                ],
            )
            network_interfaces = target / "etc" / "network" / "interfaces"
            network_interfaces.parent.mkdir(parents=True, exist_ok=True)
            network_interfaces.write_text("auto lo\niface lo inet loopback\n\nauto eth0\niface eth0 inet dhcp\n")
            chroot_run(target, ["groupadd", "-f", "-g", gid, uname])
            chroot_run(target, ["groupadd", "-f", "libvirt"], check=False)
            chroot_run(target, ["groupadd", "-f", "kvm"], check=False)
            chroot_run(
                target,
                [
                    "useradd",
                    "-m",
                    "-u",
                    uid,
                    "-g",
                    gid,
                    "-G",
                    "wheel,video,input,audio,libvirt,kvm",
                    "-s",
                    "/bin/bash",
                    uname,
                ],
            )
            configure_gpu_group_access(target, uname)
            set_target_passwords(target, uname, passwd, user_cfg.get("root_password"))
            configure_libvirt_images_access(target, uname)
            configure_alpine_openrc_services(target, distro, uname)
            sudoers_dropin = target / "etc" / "sudoers.d" / "10-wheel"
            sudoers_dropin.parent.mkdir(parents=True, exist_ok=True)
            sudoers_dropin.write_text("%wheel ALL=(ALL:ALL) ALL\n")
            sudoers_dropin.chmod(0o440)
            doas_conf = target / "etc" / "doas.d" / "doas.conf"
            doas_conf.parent.mkdir(parents=True, exist_ok=True)
            doas_conf.write_text("permit persist :wheel\n")
            modules_file = target / "etc" / "modules"
            existing_mods = modules_file.read_text() if modules_file.exists() else ""
            module_names = [
                "tun",
                "i8042",
                "serio",
                "serio_raw",
                "usbhid",
                "hid_generic",
                "hv_vmbus",
                "hid_hyperv",
                "hv_balloon",
                "hv_utils",
                "hv_netvsc",
                "hv_storvsc",
                "hid_hyperv",
                "hyperv_drm",
            ]
            module_lines = existing_mods.splitlines()
            for module_name in module_names:
                if module_name not in module_lines:
                    module_lines.append(module_name)
            modules_file.write_text("\n".join(module_lines) + "\n")

            modules_load_dir = target / "etc" / "modules-load.d"
            modules_load_dir.mkdir(parents=True, exist_ok=True)
            (modules_load_dir / "hyperv-keyboard.conf").write_text(
                "i8042\nserio\nserio_raw\nusbhid\nhid_generic\nhv_vmbus\nhid_hyperv\n"
            )
            configure_alpine_amdgpu(target)
            configure_alpine_sway_autologin(target, distro, uname)
            configure_alpine_xfce_session(target, distro, uname)
            if distro["id"] == "alpine_xfce":
                configure_alpine_xfce_boot(target)

            xorg_dir = target / "etc" / "X11" / "xorg.conf.d"
            xorg_dir.mkdir(parents=True, exist_ok=True)
            (xorg_dir / "00-hyperv-keyboard.conf").write_text(
                'Section "InputClass"\n'
                '    Identifier "Hyper-V keyboard"\n'
                '    MatchIsKeyboard "on"\n'
                '    Option "XkbLayout" "us"\n'
                "EndSection\n"
            )
            sway_dir = target / "etc" / "sway" / "config.d"
            sway_dir.mkdir(parents=True, exist_ok=True)
            (sway_dir / "10-hyperv-keyboard.conf").write_text("input type:keyboard {\n    xkb_layout us\n}\n")

            inittab = target / "etc" / "inittab"
            if inittab.exists():
                inittab_text = inittab.read_text()
                gettys = [
                    "tty1::respawn:/sbin/getty 38400 tty1",
                    "ttyS0::respawn:/sbin/getty -L 115200 ttyS0 vt100",
                    "hvc0::respawn:/sbin/getty -L 115200 hvc0 vt100",
                ]
                for getty in gettys:
                    console_name = getty.split(":", 1)[0]
                    if not any(line.strip().startswith(f"{console_name}:") for line in inittab_text.splitlines()):
                        inittab_text = inittab_text.rstrip() + "\n" + getty + "\n"
                inittab.write_text(inittab_text)
            if distro["dm"]:
                if distro["dm"] == "lightdm":
                    chroot_run(target, ["rc-update", "add", "dbus", "default"])
                    chroot_run(target, ["rc-update", "add", "elogind", "default"])
                chroot_run(target, ["rc-update", "add", distro["dm"], "default"], check=False)
                chroot_run(target, ["rc-update", "add", "libvirtd", "default"], check=False)
        configure_rootless_podman_subids(target, uname)
        configure_zram(target, dtype)
        configure_chrony(target, dtype)
        if get_arch_spec()["family"] == "amd64":
            configure_amd64_multiarch(target, dtype, "amd64")
        else:
            configure_arm64_multiarch(target, dtype)
        configure_user_zsh(target, uname, int(uid), int(gid))
        configure_git(target, uname, int(uid), int(gid))
        configure_default_locale(target, dtype)
        configure_etckeeper(target, dtype)

    projects_dir = target / "srv" / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    os.chown(projects_dir, int(uid), int(gid))
    libvirt_dir = target / "var" / "lib" / "libvirt" / "images"
    libvirt_dir.mkdir(parents=True, exist_ok=True)
    libvirt_dir.chmod(0o2775)
    user_proj_link = target / "home" / uname / "Projects"
    if not user_proj_link.exists():
        os.symlink("/srv/projects", user_proj_link)
    os.lchown(user_proj_link, int(uid), int(gid))

    configure_snapper_baseline(target, p_btrfs, distro, user_cfg)
    configure_secure_boot_module_signing(target, distro, mok)


def apply_debian_overlay(target: Path):
    overlay = Path(__file__).resolve().parent / "overlay" / "debian"
    if not overlay.is_dir():
        raise FileNotFoundError(f"Debian configuration overlay not found: {overlay}")

    shutil.copytree(overlay, target, dirs_exist_ok=True)
    legacy_sources = target / "etc" / "apt" / "sources.list"
    if legacy_sources.exists() or legacy_sources.is_symlink():
        legacy_sources.unlink()


def configure_flathub(target: Path):
    with chroot_env(target, mount_run=False, mount_efivars=False):
        result = chroot_run(
            target,
            [
                FLATPAK_PACKAGE,
                "remote-add",
                "--system",
                "--if-not-exists",
                FLATHUB_REMOTE_NAME,
                FLATHUB_REMOTE_URL,
            ],
            check=False,
        )
    if result.returncode != 0:
        print(
            "[WARN] Could not add the Flathub remote; continuing without it. "
            "Restore network access and add it later with "
            "`flatpak remote-add --system flathub https://dl.flathub.org/repo/flathub.flatpakrepo`."
        )


def configure_snapd(target: Path):
    snap_mount = target / SNAP_CLASSIC_PATH.lstrip("/")
    if snap_mount.is_symlink():
        raise RuntimeError(f"Refusing to use a symlink as the Snap mount directory: {snap_mount}")
    snap_mount.mkdir(parents=True, exist_ok=True)

    with chroot_env(target, mount_run=False, mount_efivars=False):
        chroot_run(target, ["systemctl", "enable", SNAPD_SOCKET])

    snap_link = target / "snap"
    if snap_link.is_symlink():
        if os.readlink(snap_link) != SNAP_CLASSIC_PATH:
            raise RuntimeError(f"Unexpected Snap classic path link: {snap_link}")
    elif snap_link.is_dir() and not any(snap_link.iterdir()):
        snap_link.rmdir()
        snap_link.symlink_to(SNAP_CLASSIC_PATH)
    elif snap_link.exists():
        raise FileExistsError(f"Cannot create Snap classic path; {snap_link} already exists.")
    else:
        snap_link.symlink_to(SNAP_CLASSIC_PATH)


def enable_debian_mozilla_repository(target: Path):
    chroot_run(target, ["apt-get", "update"])
    chroot_run(
        target,
        ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", EXTREPO_PACKAGE],
    )
    configure_extrepo_policies(target)
    chroot_run(target, ["extrepo", "enable", "mozilla"])
    chroot_run(target, ["apt-get", "update"])


def enable_fedora_firefox_h264(target: Path):
    ffmpeg_installed = chroot_run(target, ["rpm", "-q", "ffmpeg"], check=False)
    if ffmpeg_installed.returncode == 0:
        return

    ffmpeg_free_installed = chroot_run(target, ["rpm", "-q", "ffmpeg-free"], check=False)
    if ffmpeg_free_installed.returncode == 0:
        command = ["dnf", "-y", "--setopt=retries=1", "swap", "ffmpeg-free", "ffmpeg", "--allowerasing"]
    else:
        command = ["dnf", "-y", "--setopt=retries=1", "install", "ffmpeg", "--allowerasing"]
    result = chroot_run(target, command, check=False)
    if result.returncode != 0:
        print(
            "[WARN] Could not install RPM Fusion ffmpeg; continuing without full Fedora H.264 support. "
            "Check network access and retry with maintenance action 13."
        )


def enable_debian_firefox_h264(target: Path):
    chroot_run(target, ["apt-get", "update"])
    chroot_run(
        target,
        ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", "ffmpeg"],
    )


def configure_extrepo_policies(target: Path):
    config_path = target / "etc" / "extrepo" / "config.yaml"
    if not config_path.is_file():
        raise FileNotFoundError(f"ExtRepo configuration not found: {config_path}")

    lines = config_path.read_text(encoding="utf-8").splitlines()
    policy_index = next(
        (index for index, line in enumerate(lines) if line.strip() == "enabled_policies:"),
        None,
    )
    if policy_index is None:
        lines.extend(["", "enabled_policies:"])
        policy_index = len(lines) - 1

    end_index = policy_index + 1
    while end_index < len(lines):
        line = lines[end_index]
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or line.lstrip().startswith("- "):
            end_index += 1
        else:
            break
    lines[policy_index + 1 : end_index] = ["- main", "- contrib", "- non-free"]
    config_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def replace_debian_firefox_esr(target: Path):
    chroot_run(
        target,
        ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", "firefox", "ffmpeg"],
    )
    chroot_run(
        target,
        ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "purge", "-y", "firefox-esr"],
    )


def mounted_targets_under(target_root: Path) -> list[Path]:
    root = target_root.resolve()
    mounted_targets = []
    with Path("/proc/self/mounts").open() as mounts_file:
        for line in mounts_file:
            fields = line.split()
            if len(fields) < 2:
                continue
            mountpoint = Path(fields[1]).resolve()
            if mountpoint == root or root in mountpoint.parents:
                mounted_targets.append(mountpoint)
    return mounted_targets


def unmount_target_mounts(target_root: Path):
    if target_root.is_symlink():
        raise RuntimeError(f"Refusing to clean mounts under symlinked target path {target_root}.")
    if not mounted_targets_under(target_root):
        return
    print(f"[CLEANUP] Unmounting stale target mounts under {target_root}.")
    run(["umount", "-R", str(target_root)])
    remaining = mounted_targets_under(target_root)
    if remaining:
        raise RuntimeError(f"Target mounts remain after cleanup under {target_root}: {remaining}")


def get_distro_boot_entry(target: Path, distro: DistroConfig) -> dict:
    did = distro["id"]
    boot_dir = target / "boot"
    kernel_file = ""
    initrd_file = ""
    if distro["type"] == "fedora":
        kernels = sorted(boot_dir.glob("vmlinuz-*"))
        initrds = sorted(boot_dir.glob("initramfs-*.img"))
        if kernels and initrds:
            kernel = kernels[-1]
            kernel_suffix = kernel.name.removeprefix("vmlinuz-")
            initrd = next(
                (item for item in reversed(initrds) if item.name == f"initramfs-{kernel_suffix}.img"),
                None,
            )
            if initrd:
                kernel_file = f"/{kernel.name}"
                initrd_file = f"/{initrd.name}"
    elif distro["type"] == "debian":
        kernels = sorted(boot_dir.glob("vmlinuz-*"))
        initrds = sorted(boot_dir.glob("initrd.img-*"))
        if kernels:
            kernel_file = f"/{did}/@/boot/{kernels[-1].name}"
        if initrds:
            initrd_file = f"/{did}/@/boot/{initrds[-1].name}"
    elif distro["type"] == "alpine":
        kernels = sorted(boot_dir.glob("vmlinuz-lts*"))
        initrds = sorted(boot_dir.glob("initramfs-lts*"))
        if kernels:
            kernel_file = f"/{did}/@/boot/{kernels[-1].name}"
        if initrds:
            initrd_file = f"/{did}/@/boot/{initrds[-1].name}"
    return {
        "distro": distro,
        "kernel": kernel_file,
        "initrd": initrd_file,
    }


def _bootstrap_distro(
    p_efi: str,
    p_boot: str,
    p_btrfs: str,
    distro: DistroConfig,
    user_cfg: dict,
    mok: dict[str, Path],
    font_policy: str,
    install_rocm: bool,
    install_rocm_dev: bool,
    swap_budget: SwapBudget | None = None,
    swap_distro_count: int = 1,
) -> dict:
    arch = get_arch_spec()
    sfx = arch["efi_suffix"]
    did = distro["id"]
    target = MOUNT_ROOT / did
    target.mkdir(parents=True, exist_ok=True)
    run(["mount", "-o", f"subvol={did}/@,{BTRFS_OPTS}", p_btrfs, str(target)])
    if is_incomplete_distrobox_setup(target, did):
        stored_username = (target / "etc" / "multiboot" / "initial-user").read_text(encoding="utf-8").strip()
        if stored_username != user_cfg["username"]:
            raise RuntimeError(
                f"Resume this interrupted {distro['name']} setup with its original user '{stored_username}'."
            )
        if distro["type"] == "fedora":
            (target / "boot").mkdir(parents=True, exist_ok=True)
            run(["mount", p_boot, str(target / "boot")])
        print(f"[RESUME] Completing Distrobox setup and boot entry for {distro['name']}.")
        configure_distrobox(target, distro, p_btrfs, stored_username)
        boot_entry = get_distro_boot_entry(target, distro)
        run(["umount", "-R", str(target)])
        return boot_entry

    for mnt, sv_path, opts in [
        ("home", f"{did}/@home", BTRFS_OPTS),
        (".snapshots", f"{did}/@snapshots", BTRFS_OPTS),
        ("var/log", f"{did}/@var_log", BTRFS_OPTS),
        ("var/cache", f"{did}/@var_cache", BTRFS_OPTS),
        ("var/tmp", f"{did}/@var_tmp", BTRFS_OPTS),
        ("srv/projects", "shared/@projects", BTRFS_OPTS),
        ("var/lib/containers", "shared/@containers", BTRFS_OPTS),
        ("var/lib/libvirt/images", "shared/@libvirt", BTRFS_NOCOW_OPTS),
        ("swap", "shared/@swap", BTRFS_NOCOW_OPTS),
    ]:
        (target / mnt).mkdir(parents=True, exist_ok=True)
        run(["mount", "-o", f"subvol={sv_path},{opts}", p_btrfs, str(target / mnt)])

    swap_file = target / "swap" / f"swapfile_{did}"
    if swap_file.is_symlink() or (swap_file.exists() and not swap_file.is_file()):
        raise RuntimeError(f"Refusing to replace an unexpected swapfile path: {swap_file}")
    if swap_file.exists():
        print(f"[INFO] Removing the incomplete install's swapfile before package installation: {swap_file}")
        swap_file.unlink()

    package_cache_root = prepare_target_package_cache(target)
    dm_config = get_dm_subvolume_config(distro)
    if dm_config:
        dm_subvol, dm_mount = dm_config
        dm_path = target / dm_mount.lstrip("/")
        dm_path.mkdir(parents=True, exist_ok=True)
        run(["mount", "-o", f"subvol={did}/{dm_subvol},{BTRFS_OPTS}", p_btrfs, str(dm_path)])

    if distro["type"] == "fedora":
        (target / "boot").mkdir(parents=True, exist_ok=True)
        run(["mount", p_boot, str(target / "boot")])
        (target / "boot" / "efi").mkdir(parents=True, exist_ok=True)
        run(["mount", p_efi, str(target / "boot" / "efi")])

    print(f"\n=== Bootstrapping {distro['name']} ({arch['family']} + KVM/UEFI/swtpm) ===")

    if distro["type"] == "fedora":
        prepare_fedora_installroot(target)
        fedora_cache = package_cache_root / f"fedora_{arch['fedora_arch']}"
        fedora_cache.mkdir(parents=True, exist_ok=True)
        cache_arg = [
            "--setopt=max_parallel_downloads=10",
            "--setopt=keepcache=True",
            f"--setopt=cachedir={fedora_cache}",
        ]
        rpmfusion_release_packages = get_rpmfusion_release_packages()
        rpmfusion_release = rpmfusion_release_packages[0].rsplit("release-", 1)[-1].removesuffix(".noarch.rpm")
        if not rpmfusion_release.isdigit():
            raise RuntimeError(
                f"Unable to determine Fedora release version from RPM Fusion package URL: {rpmfusion_release!r}"
            )
        font_rpm_cache_path = None
        if font_policy == FONT_POLICY_MICROSOFT:
            font_rpm_cache_path = CACHE_DIR / MSTTCORE_FONTS_RPM_NAME
            download_verified_file(
                MSTTCORE_FONTS_RPM_URL,
                font_rpm_cache_path,
                MSTTCORE_FONTS_RPM_SHA256,
            )
        cmd = (
            [
                "dnf",
                "-y",
                "--use-host-config",
                f"--installroot={target.as_posix()}",
                f"--forcearch={arch['fedora_arch']}",
                "install",
                "@core",
                "@virtualization",
                arch["fedora_efi_pkg"],
                "swtpm",
                "swtpm-tools",
                FLATPAK_PACKAGE,
                SNAPD_PACKAGE,
                "kernel",
                "btrfs-progs",
                "snapper",
                "libdnf5-plugin-actions",
                "sudo",
                "akmods",
                "kmodtool",
                "openssl",
                "mokutil",
                "podman",
                "distrobox",
                "fuse-overlayfs",
                "zsh",
                "git",
                "etckeeper",
                "curl",
                "distribution-gpg-keys",
                "util-linux-user",
                "chrony",
                "bash-completion",
                "PackageKit-command-not-found",
                "polkit",
                "polkit-pkla-compat",
                "fontconfig",
                "google-carlito-fonts",
                "google-crosextra-caladea-fonts",
                f"shim-{sfx}",
                f"grub2-efi-{sfx}",
                distro["desktop"],
                *distro.get("software_center_packages", []),
            ]
            + distro.get("initial_packages", [])
            + cache_arg
        )
        with chroot_env(target, mount_run=False, mount_efivars=False):
            run(cmd)
            configure_fedora_dnf(target)
            install_fedora_rpmfusion_repositories(target, arch["fedora_arch"], rpmfusion_release_packages)
            ensure_fedora_rpmfusion_gpg_keys(target, rpmfusion_release)
            install_fedora_starship(target, arch["fedora_arch"])
            ensure_fedora_zram(target, arch, cache_arg)
            install_fedora_amd_gpu_support(target, arch, cache_arg, install_rocm, install_rocm_dev)
            configure_amdgpu_support(target, "fedora")
            configure_nouveau_support(target, "fedora")
            configure_virgl_support(target)
            configure_hyperv_support(target, "fedora")
            install_rpmfusion_appstream_data(target, arch["fedora_arch"], rpmfusion_release, cache_arg)
            enable_fedora_firefox_h264(target)
            if font_rpm_cache_path is not None:
                install_fedora_microsoft_fonts(target, font_rpm_cache_path)
    elif distro["type"] == "debian":
        deb_cache = package_cache_root / f"debian_{arch['debian_arch']}"
        deb_cache.mkdir(parents=True, exist_ok=True)
        run(
            [
                "debootstrap",
                f"--arch={arch['debian_arch']}",
                f"--cache-dir={deb_cache}",
                "trixie",
                str(target),
                "https://deb.debian.org/debian",
            ]
        )
        apply_debian_overlay(target)
        (target / "boot" / "grub").mkdir(parents=True, exist_ok=True)
        apt_cache = deb_cache / "apt"
        apt_archives = apt_cache / "archives"
        apt_lists = apt_cache / "lists"
        for apt_dir in (apt_archives / "partial", apt_lists / "partial"):
            apt_dir.mkdir(parents=True, exist_ok=True)
        debian_font_packages = [
            "fontconfig",
            "fonts-crosextra-caladea",
            "fonts-crosextra-carlito",
        ]
        if font_policy != FONT_POLICY_ALTERNATIVES:
            debian_font_packages.append("ttf-mscorefonts-installer")
        with chroot_env(
            target,
            [
                (apt_archives, target / "var" / "cache" / "apt" / "archives"),
                (apt_lists, target / "var" / "lib" / "apt" / "lists"),
            ],
        ):
            enable_debian_mozilla_repository(target)
            debian_amd_gpu_packages = available_debian_packages(target, DEBIAN_AMD_GPU_PACKAGES)
            debian_amd_gpu_packages.extend(
                available_debian_packages(target, DEBIAN_NOUVEAU_GPU_PACKAGES)
            )
            debian_amd_gpu_packages.extend(
                available_debian_packages(target, DEBIAN_VIRGL_PACKAGES)
            )
            debian_amd_gpu_packages.extend(
                available_debian_packages(target, DEBIAN_HYPERV_GPU_PACKAGES)
            )
            debian_vmware_tools_packages = available_debian_packages(
                target, DEBIAN_VMWARE_TOOLS_PACKAGES
            )
            if install_rocm:
                debian_rocm_packages: tuple[str, ...] = DEBIAN_ROCM_PACKAGES
                if install_rocm_dev:
                    debian_rocm_packages += DEBIAN_ROCM_DEV_PACKAGES
                debian_amd_gpu_packages.extend(available_debian_packages(target, debian_rocm_packages))
            if font_policy != FONT_POLICY_ALTERNATIVES:
                chroot_run(
                    target,
                    ["debconf-set-selections"],
                    input_text=("ttf-mscorefonts-installer msttcorefonts/accepted-mscorefonts-eula select true\n"),
                )
            chroot_run(
                target,
                [
                    "env",
                    "DEBIAN_FRONTEND=noninteractive",
                    "LANG=C.UTF-8",
                    "LC_ALL=C.UTF-8",
                    "apt-get",
                    "install",
                    "-y",
                    f"linux-image-{arch['debian_arch']}",
                    "btrfs-progs",
                    "snapper",
                    SNAPD_PACKAGE,
                    "sudo",
                    arch["debian_qemu_pkg"],
                    "libvirt-daemon-system",
                    "libvirt-clients",
                    arch["debian_efi_pkg"],
                    "swtpm",
                    "swtpm-tools",
                    "virt-manager",
                    FLATPAK_PACKAGE,
                    "dkms",
                    "build-essential",
                    f"linux-headers-{arch['debian_arch']}",
                    "shim-signed",
                    f"grub-efi-{arch['debian_arch']}-signed",
                    "mokutil",
                    "sbsigntool",
                    "podman",
                    "distrobox",
                    "uidmap",
                    "fuse-overlayfs",
                    "zsh",
                    "git",
                    "etckeeper",
                    "curl",
                    "starship",
                    "chrony",
                    "zram-tools",
                    "bash-completion",
                    "command-not-found",
                    *debian_font_packages,
                    *debian_amd_gpu_packages,
                    *debian_vmware_tools_packages,
                    "firefox",
                    distro["desktop"],
                    *distro.get("software_center_packages", []),
                    *distro.get("initial_packages", []),
                ],
            )
            ensure_debian_grub_config(target)
            configure_amdgpu_support(target, "debian")
            configure_nouveau_support(target, "debian")
            configure_virgl_support(target)
            configure_hyperv_support(target, "debian")
            replace_debian_firefox_esr(target)
    elif distro["type"] == "alpine":
        a_arch = arch["alpine_arch"]
        alpine_cache = package_cache_root / f"alpine_{a_arch}"
        alpine_tar = alpine_cache / f"alpine-minirootfs-{a_arch}.tar.gz"
        url = (
            f"https://dl-cdn.alpinelinux.org/alpine/{ALPINE_BRANCH}/releases/{a_arch}/"
            f"alpine-minirootfs-{ALPINE_VERSION}-{a_arch}.tar.gz"
        )
        download_cached_file(url, alpine_tar)
        run(["tar", "-xzf", str(alpine_tar), "-C", str(target)])
        shutil.copy("/etc/resolv.conf", target / "etc" / "resolv.conf")
        enable_alpine_community_repositories(target)
        alpine_apk_cache = package_cache_root / f"alpine_{a_arch}" / "apk"
        prepare_alpine_cache(target, alpine_apk_cache)
        with chroot_env(target, [(alpine_apk_cache, target / "var" / "cache" / "apk")]):
            chroot_run(target, ["env", "TMPDIR=/var/tmp", "/sbin/apk", "update"])
            alpine_amd_gpu_packages = available_alpine_packages(target, ALPINE_AMD_GPU_PACKAGES)
            alpine_amd_gpu_packages.extend(
                available_alpine_packages(target, ALPINE_NOUVEAU_GPU_PACKAGES)
            )
            alpine_amd_gpu_packages.extend(
                available_alpine_packages(target, ALPINE_VIRGL_PACKAGES)
            )
            alpine_amd_gpu_packages.extend(
                available_alpine_packages(target, ALPINE_HYPERV_GPU_PACKAGES)
            )
            alpine_vmware_tools_packages = available_alpine_packages(
                target, ALPINE_VMWARE_TOOLS_PACKAGES
            )
            if install_rocm:
                alpine_rocm_packages: tuple[str, ...] = ALPINE_ROCM_PACKAGES
                if install_rocm_dev:
                    alpine_rocm_packages += ALPINE_ROCM_DEV_PACKAGES
                alpine_amd_gpu_packages.extend(available_alpine_packages(target, alpine_rocm_packages))
            chroot_run(
                target,
                [
                    "env",
                    "TMPDIR=/var/tmp",
                    "/sbin/apk",
                    "add",
                    "alpine-base",
                    "linux-lts",
                    "kernel-hooks",
                    "btrfs-progs",
                    "openrc",
                    "busybox-openrc",
                    "akms",
                    "linux-lts-dev",
                    "xz",
                    arch["qemu_system"],
                    "qemu-img",
                    "libvirt-daemon",
                    "libvirt-client",
                    arch["alpine_efi_pkg"],
                    "swtpm",
                    "virt-install",
                    "podman",
                    "distrobox",
                    "fuse-overlayfs",
                    "kbd",
                    "kbd-bkeymaps",
                    "eudev",
                    "libinput",
                    "xf86-input-libinput",
                    "zsh",
                    "git",
                    "etckeeper",
                    "curl",
                    "ncurses",
                    "starship",
                    "chrony",
                    "chrony-openrc",
                    FLATPAK_PACKAGE,
                    "zram-init",
                    "zram-init-openrc",
                    "bash-completion",
                    "command-not-found",
                    "fontconfig",
                    "font-carlito",
                    "font-croscore",
                    "font-noto",
                    *alpine_amd_gpu_packages,
                    *alpine_vmware_tools_packages,
                    *distro.get("initial_packages", []),
                    *distro["desktop"].split(),
                ],
            )
            configure_amdgpu_support(target, "alpine")
            configure_nouveau_support(target, "alpine")
            configure_virgl_support(target)
            configure_hyperv_support(target, "alpine")
            mkinitfs_conf = target / "etc" / "mkinitfs" / "mkinitfs.conf"
            if mkinitfs_conf.is_file():
                conf_text = mkinitfs_conf.read_text()
                if "features=" in conf_text:
                    lines = conf_text.splitlines()
                    for index, line in enumerate(lines):
                        if line.startswith("features=") and "btrfs" not in line:
                            lines[index] = line.rstrip()[:-1] + ' btrfs"'
                            break
                    mkinitfs_conf.write_text("\n".join(lines) + "\n")
                elif "btrfs" not in conf_text:
                    mkinitfs_conf.write_text(conf_text.rstrip() + '\nfeatures="btrfs"\n')
            chroot_run(
                target,
                [
                    "sh",
                    "-c",
                    'set -e; kver="$(ls -1 /lib/modules 2>/dev/null | sort -V | tail -n 1)"; '
                    'test -n "$kver"; mkinitfs -o /boot/initramfs-lts "$kver"',
                ],
            )

    if distro["type"] in ("fedora", "debian"):
        configure_snapd(target)
    configure_flathub(target)
    configure_font_substitutions(target, distro["type"], font_policy)
    chroot_run(target, ["fc-cache", "-f"])
    configure_post_chroot(target, p_btrfs, distro, user_cfg, mok)
    create_distro_swapfile(
        target,
        did,
        distro["swap_gb"],
        swap_budget=swap_budget,
        swap_distro_count=swap_distro_count,
    )
    generate_fstab(target, p_efi, p_boot, p_btrfs, distro)
    configure_distrobox(target, distro, p_btrfs, user_cfg["username"])

    boot_entry = get_distro_boot_entry(target, distro)
    run(["umount", "-R", str(target)])
    return boot_entry


def bootstrap_distro(
    p_efi: str,
    p_boot: str,
    p_btrfs: str,
    distro: DistroConfig,
    user_cfg: dict,
    mok: dict[str, Path],
    font_policy: str,
    install_rocm: bool,
    install_rocm_dev: bool,
    *,
    swap_budget: SwapBudget | None = None,
    swap_distro_count: int = 1,
) -> dict:
    target = MOUNT_ROOT / distro["id"]
    unmount_target_mounts(target)
    try:
        return _bootstrap_distro(
            p_efi,
            p_boot,
            p_btrfs,
            distro,
            user_cfg,
            mok,
            font_policy,
            install_rocm,
            install_rocm_dev,
            swap_budget,
            swap_distro_count,
        )
    finally:
        unmount_target_mounts(target)


def copy_efi_file(source: Path, destination: Path):
    """Copy a file to the EFI partition with a clear capacity error."""
    source_size = source.stat().st_size
    filesystem = os.statvfs(destination.parent)
    available = filesystem.f_bavail * filesystem.f_frsize
    if source_size > available:
        available_mib = available // (1024 * 1024)
        sys.exit(
            f"Error: EFI partition ran out of space copying {source.name}; "
            f"{source_size // (1024 * 1024)} MiB is needed, but only {available_mib} MiB is available."
        )
    try:
        shutil.copy2(source, destination)
    except OSError as exc:
        if destination.is_file():
            destination.unlink()
        if exc.errno == errno.ENOSPC:
            sys.exit(
                f"Error: EFI partition ran out of space copying {source.name}. "
                "The EFI partition may need to be larger or unused EFI files may need cleanup."
            )
        raise


def refind_has_matching_mok(refind_dir: Path, mok_der: Path) -> bool:
    installed_mok = refind_dir / "MOK.der"
    return installed_mok.is_file() and mok_der.is_file() and installed_mok.read_bytes() == mok_der.read_bytes()


def installed_pool_mok_mismatches(p_btrfs: str, mok_der: Path) -> list[str]:
    top_mnt = MOUNT_ROOT / "mok_probe"
    if top_mnt.is_symlink():
        raise RuntimeError(f"Refusing to inspect installed MOKs through a symlink: {top_mnt}")
    top_mnt.mkdir(parents=True, exist_ok=True)
    if os.path.ismount(top_mnt):
        raise RuntimeError(f"Refusing to inspect installed MOKs because {top_mnt} is already mounted.")
    mismatches: list[str] = []
    mounted = False
    try:
        run(["mount", "-o", "ro,subvolid=5", p_btrfs, str(top_mnt)])
        mounted = True
        installed_roots = [(os_id, top_mnt / os_id / "@") for os_id in installed_distro_ids(top_mnt)]
        fedora_root = top_mnt / "root"
        fedora_passwd = fedora_root / "etc" / "passwd"
        if (
            not fedora_root.is_symlink()
            and (fedora_root / "etc" / "fedora-release").is_file()
            and fedora_passwd.is_file()
            and any(
                len(fields := line.split(":")) > 2 and fields[2] == "1000"
                for line in fedora_passwd.read_text(encoding="utf-8").splitlines()
            )
        ):
            installed_roots.append(("root", fedora_root))
        for os_id, root in installed_roots:
            installed_mok_dir = root / "etc" / "secureboot-mok"
            installed_der = installed_mok_dir / "MOK.der"
            if not installed_mok_dir.exists() and not installed_mok_dir.is_symlink():
                continue
            if installed_mok_dir.is_symlink() or installed_der.is_symlink() or not installed_der.is_file():
                mismatches.append(os_id)
                continue
            if installed_der.read_bytes() != mok_der.read_bytes():
                mismatches.append(os_id)
    finally:
        if mounted and os.path.ismount(top_mnt):
            run(["umount", str(top_mnt)])
    return mismatches


def find_matching_efi_boot_entry(output: str, efi_partuuid: str, loader: str) -> str | None:
    partuuid_pattern = re.compile(rf"GPT,{re.escape(efi_partuuid)}(?:,|\))", re.IGNORECASE)
    normalized_loader = loader.replace("/", "\\").casefold()
    for line in output.splitlines():
        match = re.match(r"^Boot([0-9A-Fa-f]{4})\*\s", line)
        normalized_line = line.replace("/", "\\").casefold()
        if match and partuuid_pattern.search(line) and normalized_loader in normalized_line:
            return match.group(1).upper()
    return None


def ensure_refind_efi_boot_entry(disk: str, p_efi: str, shim_name: str, label: str) -> None:
    loader = f"\\EFI\\refind\\{shim_name}"
    efi_partuuid = subprocess.check_output(
        ["blkid", "-s", "PARTUUID", "-o", "value", p_efi],
        text=True,
    ).strip()
    entries = subprocess.run(["efibootmgr", "-v"], capture_output=True, text=True, check=False)
    if entries.returncode == 0:
        existing_entry = find_matching_efi_boot_entry(entries.stdout, efi_partuuid, loader)
        if existing_entry:
            print(f"[INFO] Reusing existing UEFI boot entry Boot{existing_entry} for {loader}.")
            return
    else:
        print("[WARN] Could not inspect UEFI boot entries; attempting to create a new rEFInd entry.")

    efi_part_number = subprocess.check_output(["lsblk", "-no", "PARTN", p_efi], text=True).strip()
    result = run(
        [
            "efibootmgr",
            "--create",
            "--disk",
            disk,
            "--part",
            efi_part_number,
            "--label",
            label,
            "--loader",
            loader,
        ],
        check=False,
    )
    if result.returncode != 0:
        print(f"[WARN] Could not create UEFI boot entry for {loader}.")


def setup_refind_and_shim(
    disk: str,
    p_efi: str,
    p_boot: str,
    p_btrfs: str,
    boot_entries: list[dict],
    mok: dict[str, Path],
    user_cfg: dict,
    *,
    additive: bool = False,
):
    arch = get_arch_spec()
    sfx = arch["efi_suffix"]
    print(f"\n=== Installing Official {arch['family']} Shim + MOK-Signed rEFInd Bootloader ===")
    installed_mismatches = installed_pool_mok_mismatches(p_btrfs, mok["der"]) if additive else []
    efi_mnt = MOUNT_ROOT / "efi_setup"
    efi_mnt.mkdir(parents=True, exist_ok=True)
    run(["mount", p_efi, str(efi_mnt)])
    uuid_btrfs = subprocess.check_output(["blkid", "-s", "UUID", "-o", "value", p_btrfs], text=True).strip()
    partuuid_btrfs = subprocess.check_output(["blkid", "-s", "PARTUUID", "-o", "value", p_btrfs], text=True).strip()
    subprocess.check_output(["blkid", "-s", "PARTUUID", "-o", "value", p_boot], text=True).strip()
    shim_name = f"shim{sfx}.efi"
    mm_name = f"mm{sfx}.efi"
    grub_name = f"grub{sfx}.efi"
    boot_fallback_name = f"boot{sfx}.efi"
    shim_src: Path | None = None
    mm_src: Path | None = None

    for candidate_dir in [
        efi_mnt / "EFI" / "fedora",
        efi_mnt / "EFI" / "debian",
        efi_mnt / "EFI" / "ubuntu",
        Path("/boot/efi/EFI/fedora"),
        Path("/usr/share/shim"),
    ]:
        if (candidate_dir / shim_name).exists():
            shim_src = candidate_dir / shim_name
            mm_src = candidate_dir / mm_name
            break

    if not shim_src:
        run(["umount", str(efi_mnt)])
        sys.exit(f"Error: Official Microsoft-CA signed {shim_name} not found on EFI partition.")

    refind_dir = efi_mnt / "EFI" / "refind"
    boot_fallback_dir = efi_mnt / "EFI" / "BOOT"
    existing_refind_conf = refind_dir / "refind.conf"
    existing_refind_text = existing_refind_conf.read_text() if additive and existing_refind_conf.is_file() else ""
    if additive and existing_refind_text and not any(
        marker in existing_refind_text
        for marker in ("# Generated by Multi-Distro", "# Synced by Multi-Distro")
    ):
        run(["umount", str(efi_mnt)])
        sys.exit(
            "Error: EFI/ refind.conf is managed by another installation. "
            "It was left untouched; configure the new system's boot entry separately."
        )
    if (
        additive
        and refind_dir.exists()
        and not existing_refind_text
        and any(refind_dir.iterdir())
        and not refind_has_matching_mok(refind_dir, mok["der"])
    ):
        run(["umount", str(efi_mnt)])
        sys.exit("Error: EFI/refind contains files but no installer-owned refind.conf; refusing to overwrite it.")

    existing_shared_assets = refind_dir.is_dir() and any(refind_dir.iterdir())
    preserve_shared_signed_assets = additive and existing_shared_assets and (
        bool(installed_mismatches) or not refind_has_matching_mok(refind_dir, mok["der"])
    )
    if preserve_shared_signed_assets:
        signed_refind = refind_dir / grub_name
        if not signed_refind.is_file():
            run(["umount", str(efi_mnt)])
            raise RuntimeError(
                "The existing rEFInd installation uses a different or unknown MOK, and its signed loader "
                "is missing; refusing to replace shared Secure Boot assets."
            )
        if installed_mismatches:
            print(
                "[INFO] Existing distro MOKs differ from the selected key "
                f"({', '.join(installed_mismatches)}); preserving shared signed EFI assets."
            )
        else:
            print("[INFO] Existing shared EFI assets use a different or unknown MOK; preserving them.")

    refind_dir.mkdir(parents=True, exist_ok=True)
    if not additive:
        boot_fallback_dir.mkdir(parents=True, exist_ok=True)

    fedora_efi_dir = refind_dir / "fedora"
    fedora_efi_dir.mkdir(parents=True, exist_ok=True)
    boot_mnt = MOUNT_ROOT / "boot_setup"
    boot_mnt.mkdir(parents=True, exist_ok=True)
    run(["mount", p_boot, str(boot_mnt)])
    fedora_files: set[tuple[str, Path]] = set()
    for entry in boot_entries:
        if entry["distro"]["type"] != "fedora":
            continue
        for image in (entry["kernel"], entry["initrd"]):
            if image:
                source = boot_mnt / Path(image).name
                if source.is_file():
                    fedora_files.add((entry["distro"]["id"], source))
    for distro_id, source in sorted(fedora_files):
        target_dir = fedora_efi_dir / distro_id if additive else fedora_efi_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        copy_efi_file(source, target_dir / source.name)

    refind_bin, btrfs_drv_src = locate_refind_assets()
    if not refind_bin:
        sys.exit(f"Error: refind_{sfx}.efi binary not found.")
    src_refind_dir = refind_bin.parent
    if (src_refind_dir / "icons").is_dir() and not (refind_dir / "icons").exists():
        shutil.copytree(src_refind_dir / "icons", refind_dir / "icons")
    ensure_refind_distro_icons(refind_dir, src_refind_dir / "icons")

    drivers_dst = refind_dir / f"drivers_{sfx}"
    drivers_dst.mkdir(parents=True, exist_ok=True)
    if not preserve_shared_signed_assets and btrfs_drv_src and btrfs_drv_src.exists():
        copy_efi_file(btrfs_drv_src, drivers_dst / f"btrfs_{sfx}.efi")

    signed_refind = refind_dir / grub_name
    if not preserve_shared_signed_assets:
        run(
            [
                "sbsign",
                "--key",
                str(mok["key"]),
                "--cert",
                str(mok["crt"]),
                "--output",
                str(signed_refind),
                str(refind_bin),
            ]
        )
    refind_shim = refind_dir / shim_name
    if not preserve_shared_signed_assets or not refind_shim.is_file():
        copy_efi_file(shim_src, refind_shim)
    if not additive:
        copy_efi_file(shim_src, boot_fallback_dir / boot_fallback_name)
        copy_efi_file(signed_refind, boot_fallback_dir / grub_name)
    if mm_src and mm_src.exists():
        refind_mm = refind_dir / mm_name
        if not preserve_shared_signed_assets or not refind_mm.is_file():
            copy_efi_file(mm_src, refind_mm)
        if not additive:
            copy_efi_file(mm_src, boot_fallback_dir / mm_name)
    if not preserve_shared_signed_assets:
        copy_efi_file(mok["der"], refind_dir / "MOK.der" if additive else efi_mnt / "MOK.der")

    btrfs_drv = drivers_dst / f"btrfs_{sfx}.efi"
    if btrfs_drv.exists() and not preserve_shared_signed_assets:
        run(
            [
                "sbsign",
                "--key",
                str(mok["key"]),
                "--cert",
                str(mok["crt"]),
                "--output",
                str(btrfs_drv),
                str(btrfs_drv),
            ]
        )

    stanzas = [
        f"# Generated by Multi-Distro {arch['family']} Secure Boot Installer",
        "timeout 10",
        "use_nvram false",
        "scanfor manual,external",
        "",
    ]

    for entry in boot_entries:
        d = entry["distro"]
        did = d["id"]
        dtype = d["type"]
        kernel = entry["kernel"]
        initrd = entry["initrd"]
        if not kernel or not initrd:
            print(f"Warning: No kernel/initrd pair found for {d['name']}; skipping rEFInd stanza.")
            continue
        if dtype == "fedora":
            volume_id = subprocess.check_output(["blkid", "-s", "PARTUUID", "-o", "value", p_efi], text=True).strip()
            options = (
                f"root=UUID={uuid_btrfs} rootflags=subvol={did}/@ nvme_core.default_ps_max_latency_us=0 rw quiet rhgb"
            )
            kernel_name = Path(kernel).name
            initrd_name = Path(initrd).name
            kernel_directory = f"/EFI/refind/fedora/{did}" if additive else "/EFI/refind/fedora"
            kernel = f"{kernel_directory}/{kernel_name}"
            initrd = f"{kernel_directory}/{initrd_name}"
        elif dtype == "debian":
            volume_id = partuuid_btrfs
            options = (
                f"root=UUID={uuid_btrfs} rootflags=subvol={did}/@ "
                f"rootfstype=btrfs nvme_core.default_ps_max_latency_us=0 rw quiet"
            )
        else:
            volume_id = partuuid_btrfs
            options = (
                f"root=UUID={uuid_btrfs} rootflags=subvol={did}/@ "
                f"modules=sd-mod,usb-storage,btrfs rootfstype=btrfs "
                f"console=tty1 console=ttyS0,115200n8 rw"
            )
        if dtype != "debian":
            iommu_options = get_iommu_kernel_options()
            if iommu_options:
                options = f"{options} {iommu_options}"
        stanza = [f'menuentry "{d["name"]} (Secure Boot)" {{']
        if icon_name := d.get("refind_icon"):
            stanza.append(f"    icon /EFI/refind/icons/{icon_name}")
        stanza.extend(
            [
                f"    volume {volume_id}",
                f"    loader {kernel}",
                f"    initrd {initrd}",
                f'    options "{options}"',
                "}",
                "",
            ]
        )
        stanzas.extend(stanza)

    if additive:
        existing_entries = re.findall(r"(?ms)^menuentry\b[^\n]*\n.*?^\}", existing_refind_text)
        stanzas.extend(line for entry in existing_entries for line in (entry, ""))
        fedora_shim = efi_mnt / "EFI" / "fedora" / shim_name
        existing_fedora_entry = any(
            f"/EFI/fedora/{shim_name}".lower() in entry.lower() for entry in existing_entries
        )
        if fedora_shim.is_file() and not existing_fedora_entry:
            efi_partuuid = subprocess.check_output(
                ["blkid", "-s", "PARTUUID", "-o", "value", p_efi], text=True
            ).strip()
            stanzas.extend(
                [
                    'menuentry "Existing Fedora (Secure Boot)" {',
                    "    icon /EFI/refind/icons/os_fedora.png",
                    f"    volume {efi_partuuid}",
                    f"    loader /EFI/fedora/{shim_name}",
                    "}",
                    "",
                ]
            )

    (refind_dir / "refind.conf").write_text("\n".join(stanzas))

    if Path("/sys/firmware/efi/efivars").is_dir():
        pw = user_cfg.get("mok_password") or user_cfg.get("password", "")
        queue_mok_enrollment_if_needed(mok, pw)
        ensure_refind_efi_boot_entry(
            disk,
            p_efi,
            shim_name,
            (
                f"Multi-Distro Secure Boot ({arch['family']})"
                if additive
                else f"rEFInd Secure Boot ({arch['family']})"
            ),
        )

    if os.path.ismount(boot_mnt):
        run(["umount", str(boot_mnt)])
    run(["umount", str(efi_mnt)])

    # Keep rEFInd complete for fresh and additive installs, including Windows
    # installations that already existed on the same or another disk.
    import multiboot_maint as maintenance

    if additive and installed_mismatches:
        print("[INFO] Skipping automatic existing-system sync to leave systems using other MOKs untouched.")
    else:
        try:
            maintenance.sync_existing_systems_for_installer(p_efi, p_boot, p_btrfs)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"Warning: Existing OS rEFInd sync failed: {exc}")


def install_selected_android(
    p_efi: str,
    p_btrfs: str,
    request: AndroidInstallRequest,
    mok: dict[str, Path],
) -> None:
    import multiboot_maint as maintenance

    maintenance.POOL_MNT = MOUNT_ROOT / "btrfs_top"
    try:
        maintenance.mount_pool(p_btrfs)
        maintenance.install_or_reinstall_android(
            p_efi,
            p_btrfs,
            request=request,
            mok=mok,
            mok_import_queued=True,
        )
    finally:
        maintenance.unmount_all()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Install Fedora, Debian, Alpine, and Android")
    parser.add_argument("--config-json", type=Path, help="Non-interactive installation configuration")
    parser.add_argument("--gui", action="store_true", help="Install GUI dependencies when needed and launch the GUI")
    parser.add_argument(
        "--add-to-existing",
        action="store_true",
        help="Add systems to an existing Fedora or Multi-Distro Installer Btrfs pool without wiping partitions",
    )
    parser.add_argument(
        "--mok-import-dir",
        type=Path,
        help="Import a validated MOK.key/MOK.crt/MOK.der key set from this directory",
    )
    parser.add_argument(
        "--mok-backup-dir",
        type=Path,
        help="Save the selected MOK key set in this existing directory without overwriting prior backups",
    )
    return parser.parse_args(argv)


def install_gui_dependencies() -> None:
    if shutil.which("dnf"):
        run(["dnf", "-y", "install", "python3-pyqt6"])
    elif shutil.which("apt-get"):
        run(["apt-get", "update"])
        run(["apt-get", "install", "-y", "python3-pyqt6"])
    else:
        sys.exit(
            "Cannot automatically install PyQt6: supported package managers are dnf and apt-get. "
            "Install PyQt6 for the system Python, then rerun with --gui."
        )


def launch_gui() -> int:
    try:
        import PyQt6  # noqa: F401
    except ImportError:
        print("Missing required GUI dependency: PyQt6")
        answer = input("Install the GUI dependencies automatically now? [Y/n]: ").strip().lower()
        if answer not in ("", "y", "yes"):
            sys.exit("Aborted due to missing GUI dependencies.")
        install_gui_dependencies()

    from gui.app import main as gui_main

    return gui_main()


def main(argv: list[str] | None = None):
    if get_effective_uid() != 0:
        sys.exit("Run this installer as root.")
    args = parse_args(argv)
    if args.gui:
        if args.mok_import_dir is not None or args.mok_backup_dir is not None:
            sys.exit("Select MOK import and backup folders in the GUI instead of passing CLI path options.")
        print("[STEP 1/3] Preparing installer prerequisites")
        prepare_installer_cache()
        preflight_check()
        import multiboot_maint as maintenance

        print("[STEP 2/3] Synchronizing existing OS entries")
        maintenance.sync_existing_systems_on_gui_startup()
        print("[STEP 3/3] Starting GUI")
        raise SystemExit(launch_gui())

    print("[STEP 1/5] Running preflight checks")
    prepare_installer_cache()
    preflight_check()
    config_path = args.config_json
    config: dict | None = None
    existing_install_disks: list[str] = []
    try:
        if config_path is not None:
            config = load_install_config(config_path)
            if args.add_to_existing:
                config["install_mode"] = "add"
            if args.mok_import_dir is not None:
                config["mok_import_dir"] = str(args.mok_import_dir)
            if args.mok_backup_dir is not None:
                config["mok_backup_dir"] = str(args.mok_backup_dir)
            disk, selected_distros, user_cfg, font_policy, install_rocm, install_rocm_dev = validate_install_config(
                config
            )
        else:
            try:
                existing_install_disks = discover_existing_installation_disks()
            except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
                print(f"Warning: Could not detect existing Btrfs installations: {exc}")
            disk = prompt_target_block_device(existing_install_disks)
            selected_distros = select_distros(single_mode=False)
            font_policy = ""
            install_rocm = False
            install_rocm_dev = False
            user_cfg = {}
    finally:
        if config_path is not None:
            config_path.unlink(missing_ok=True)

    install_mode = config.get("install_mode", "wipe") if config else ("add" if args.add_to_existing else "wipe")
    if config is None and not args.add_to_existing:
        install_mode = prompt_install_mode(disk, existing_install_disks)
    if install_mode == "add":
        validate_add_targets(selected_distros)
        if config is None:
            confirmation = input(
                f"\nThe existing Btrfs installation on {disk} will be preserved; "
                "new systems will be added to its pool. "
                f"Type 'ADD {disk}' to continue: "
            )
            if confirmation.strip() != f"ADD {disk}":
                sys.exit("Additive installation cancelled.")

    linux_distros = [distro for distro in selected_distros if distro["type"] != "android"]
    android_request: AndroidInstallRequest | None = None
    if any(distro["type"] == "android" for distro in selected_distros):
        from multiboot_maint import prepare_android_installation

        android_source = config.get("android_source") if config else None
        android_userdata_mib = config.get("android_userdata_gib") if config else None
        android_request = prepare_android_installation(
            source_path=Path(android_source).expanduser() if android_source else None,
            userdata_mib=(int(android_userdata_mib) * 1024 if android_userdata_mib else None),
        )
        if android_request is None:
            sys.exit("Android preflight failed. The target disk has not been modified.")

    mok_import_dir = Path(user_cfg["mok_import_dir"]).expanduser() if user_cfg.get("mok_import_dir") else None
    mok_backup_dir = Path(user_cfg["mok_backup_dir"]).expanduser() if user_cfg.get("mok_backup_dir") else None
    if config is None:
        mok_import_dir = args.mok_import_dir
        mok_backup_dir = args.mok_backup_dir
        if mok_import_dir is None or mok_backup_dir is None:
            mok_import_dir, mok_backup_dir = prompt_mok_key_paths(mok_import_dir, mok_backup_dir)
    mok = generate_local_mok(mok_import_dir, mok_backup_dir)
    needs_mok_password = not mok_certificate_is_enrolled(mok["der"])

    if linux_distros:
        if config is None:
            font_policy = select_font_policy()
            install_rocm, install_rocm_dev = select_rocm_options()
            user_cfg = prompt_user_config(include_mok_note=needs_mok_password)
            user_cfg["mok_password"] = (
                prompt_mok_enrollment_password() if needs_mok_password else ""
            )
        elif needs_mok_password and not user_cfg.get("mok_password"):
            raise ValueError("A MOK enrollment password is required for an unenrolled certificate")
    else:
        if config is None:
            font_policy = FONT_POLICY_ALTERNATIVES
            install_rocm, install_rocm_dev = False, False
            if needs_mok_password:
                user_cfg = {"password": prompt_mok_enrollment_password()}
            else:
                print("[INFO] Selected MOK is already enrolled; no enrollment password is needed.")
                user_cfg = {"password": ""}
        elif needs_mok_password and not user_cfg.get("mok_password"):
            raise ValueError("A MOK enrollment password is required for an unenrolled certificate")

    if install_mode == "add":
        print("[STEP 2/5] Inspecting existing Btrfs pool partitions")
        p_efi, p_boot, p_btrfs, disk_info = existing_fedora_partitions(disk)
        validate_existing_installation_pool(p_btrfs, selected_distros)
        grow_btrfs_partition_if_safe(disk, p_btrfs, disk_info)
        print("[STEP 3/5] Preparing the existing Btrfs pool without formatting partitions")
    else:
        print("[STEP 2/5] Preparing target disk")
        check_and_wipe_disk(disk, confirmed=config is not None)
        print("[STEP 3/5] Creating GPT partitions and Btrfs pool")
        p_efi, p_boot, p_btrfs = create_partitions(disk)

    swap_budget = create_btrfs_subvolumes(
        p_btrfs,
        selected_distros,
        additive=install_mode == "add",
        grow_filesystem=install_mode == "add",
    )
    boot_entries = []

    print("[STEP 4/5] Bootstrapping selected Linux distributions")
    for distro in linux_distros:
        entry = bootstrap_distro(
            p_efi,
            p_boot,
            p_btrfs,
            distro,
            user_cfg,
            mok,
            font_policy,
            install_rocm,
            install_rocm_dev,
            swap_budget=swap_budget,
        )
        boot_entries.append(entry)

    print("[STEP 5/5] Installing Secure Boot entries")
    setup_refind_and_shim(
        disk,
        p_efi,
        p_boot,
        p_btrfs,
        boot_entries,
        mok,
        user_cfg,
        additive=install_mode == "add",
    )
    if android_request is not None:
        install_selected_android(p_efi, p_btrfs, android_request, mok)
    print("\n=== Installation Complete ===")
    print("Btrfs hierarchy ready: shared/@projects, shared/@containers, shared/@libvirt (nodatacow), shared/@swap")


if __name__ == "__main__":
    main()
