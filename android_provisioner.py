# Add the Android partition layout, host CLI dependencies (simg2img, mkfs.f2fs), and architecture-specific boot parameters:
# python

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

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

# Kodo uporabljajte previdno.
# 2. Dynamic GPT Allocator & Provisioner (android_provisioner.py)
# This standalone module can be imported by both multi_distro_installer.py (during fresh installs) and multiboot_maint.py (when adding or wiping Android later):
# python

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from multiboot_common import (
    ANDROID_DATA_LABEL,
    ANDROID_GPT_SPECS,
    ANDROID_MIN_DATA_MIB,
    get_android_arch_config,
)


def run_cmd(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=check, text=True, capture_output=True)


def resolve_android_boot_device(disk: Path) -> str:
    """Resolve sysfs controller path for androidboot.boot_devices."""
    disk_name = disk.name
    sys_dev = Path(f"/sys/class/block/{disk_name}/device").resolve()
    # Extract PCI/platform bus address (e.g., 0000:01:00.0 -> pci0000:00/0000:01:00.0)
    parts = [p for p in sys_dev.parts if re.match(r"^[0-9a-f]{4}:[0-9a-f]{2}:", p)]
    if parts:
        return "/".join(parts)
    return sys_dev.name


def get_btrfs_part_number(disk: Path) -> int:
    """Find the GPT partition number labeled MULTIBOOT_POOL."""
    res = run_cmd(["sgdisk", "-p", str(disk)])
    for line in res.stdout.splitlines():
        if "MULTIBOOT_POOL" in line:
            return int(line.strip().split()[0])
    raise RuntimeError(f"MULTIBOOT_POOL partition not found on {disk}")


def shrink_btrfs_pool_for_android(
    disk: Path,
    btrfs_mount: Path,
    total_android_mib: int,
) -> None:
    """Shrinks MULTIBOOT_POOL filesystem and GPT boundary to free tail sectors."""
    part_num = get_btrfs_part_number(disk)
    btrfs_part = Path(f"{disk}p{part_num}" if disk.name[-1].isdigit() else f"{disk}{part_num}")

    # 1. Shrink Btrfs filesystem online with a 512 MiB safety margin
    shrink_fs_mib = total_android_mib + 512
    run_cmd(["btrfs", "filesystem", "resize", f"-{shrink_fs_mib}M", str(btrfs_mount)])

    # 2. Query current partition start sector and resize GPT boundary
    info = run_cmd(["sgdisk", "-i", str(part_num), str(disk)]).stdout
    start_match = re.search(r"First sector:\s+(\d+)", info)
    end_match = re.search(r"Last sector:\s+(\d+)", info)
    if not start_match or not end_match:
        raise RuntimeError("Failed to parse MULTIBOOT_POOL sector boundaries")

    first_sector = int(start_match.group(1))
    last_sector = int(end_match.group(1))
    sectors_to_free = (total_android_mib * 1024 * 1024) // 512
    new_last_sector = last_sector - sectors_to_free

    # Recreate partition entry with identical start sector & PARTUUID, smaller end sector
    guid_match = re.search(r"Partition unique GUID:\s+([0-9A-Fa-f-]+)", info)
    part_guid = guid_match.group(1) if guid_match else ""

    run_cmd(["sgdisk", f"--delete={part_num}", str(disk)])
    sgdisk_cmd = [
        "sgdisk",
        f"--new={part_num}:{first_sector}:{new_last_sector}",
        f"--change-name={part_num}:MULTIBOOT_POOL",
        f"--typecode={part_num}:8300",
    ]
    if part_guid:
        sgdisk_cmd.append(f"--partition-guid={part_num}:{part_guid}")
    sgdisk_cmd.append(str(disk))
    run_cmd(sgdisk_cmd)

    run_cmd(["partprobe", str(disk)])
    run_cmd(["udevadm", "settle"])
    # Expand filesystem back up to exact new GPT boundary
    run_cmd(["btrfs", "filesystem", "resize", "max", str(btrfs_mount)])
    _ = btrfs_part


def allocate_android_gpt_partitions(disk: Path, userdata_mib: int) -> None:
    """Creates misc, metadata, super, and userdata GPT slices in free tail space."""
    if userdata_mib < ANDROID_MIN_DATA_MIB:
        raise ValueError(f"userdata must be at least {ANDROID_MIN_DATA_MIB} MiB")

    for label, size_mib in ANDROID_GPT_SPECS:
        run_cmd([
            "sgdisk",
            f"--new=0:0:+{size_mib}M",
            "--change-name=0:" + label,
            "--typecode=0:8300",
            str(disk),
        ])

    run_cmd([
        "sgdisk",
        f"--new=0:0:+{userdata_mib}M",
        f"--change-name=0:{ANDROID_DATA_LABEL}",
        "--typecode=0:8300",
        str(disk),
    ])

    run_cmd(["partprobe", str(disk)])
    run_cmd(["udevadm", "settle"])
    time.sleep(1.0)


def format_and_flash_android_partitions(super_img: Path) -> None:
    """Flashes sparse super.img and formats metadata, misc, and userdata."""
    by_label = Path("/dev/disk/by-partlabel")
    misc_dev = by_label / "misc"
    meta_dev = by_label / "metadata"
    super_dev = by_label / "super"
    data_dev = by_label / ANDROID_DATA_LABEL

    for dev in (misc_dev, meta_dev, super_dev, data_dev):
        if not dev.exists():
            raise FileNotFoundError(f"Expected Android partition symlink missing: {dev}")

    # 1. Zero misc (BCB)
    run_cmd(["dd", "if=/dev/zero", f"of={misc_dev}", "bs=1M", "count=4", "conv=fsync"])

    # 2. Format metadata as ext4
    run_cmd(["mkfs.ext4", "-F", "-L", "metadata", str(meta_dev)])

    # 3. Flash sparse or raw super.img
    magic = super_img.read_bytes()[:4]
    if magic == b"\x3a\xff\x26\xed":  # Android sparse image magic
        run_cmd(["simg2img", str(super_img), str(super_dev)])
    else:
        run_cmd(["dd", f"if={super_img}", f"of={super_dev}", "bs=4M", "conv=fsync"])

    # 4. Format userdata with F2FS Android feature flags (fallback to ext4)
    f2fs_res = run_cmd(
        [
            "mkfs.f2fs",
            "-f",
            "-l",
            "userdata",
            "-O",
            "extra_attr,inode_checksum,sb_checksum,compression,casefold,encrypt",
            str(data_dev),
        ],
        check=False,
    )
    if f2fs_res.returncode != 0:
        run_cmd(["mkfs.ext4", "-F", "-L", "userdata", str(data_dev)])


def stage_signed_android_boot(
    efi_mount: Path,
    kernel_src: Path,
    initrd_src: Path,
    mok_priv: Path,
    mok_crt: Path,
    disk: Path,
    arch: str,
) -> str:
    """Signs Android kernel with MOK, copies to \\EFI\\android, and returns rEFInd stanza."""
    cfg = get_android_arch_config(arch)
    android_efi_dir = efi_mount / "EFI" / "android"
    android_efi_dir.mkdir(parents=True, exist_ok=True)

    signed_kernel = android_efi_dir / cfg.kernel_name
    staged_initrd = android_efi_dir / "initrd.img"

    run_cmd([
        "sbsign",
        "--key",
        str(mok_priv),
        "--cert",
        str(mok_crt),
        "--output",
        str(signed_kernel),
        str(kernel_src),
    ])
    shutil.copy2(initrd_src, staged_initrd)

    boot_dev = resolve_android_boot_device(disk)
    options = (
        f"root=/dev/ram0 androidboot.hardware={cfg.boot_hardware} "
        f"androidboot.boot_devices={boot_dev} {cfg.extra_cmdline} quiet"
    )

    return (
        'menuentry "Android (AOSP)" {\n'
        "    icon     /EFI/refind/icons/os_android.png\n"
        "    volume   EFI\n"
        f"    loader   /EFI/android/{cfg.kernel_name}\n"
        "    initrd   /EFI/android/initrd.img\n"
        f'    options  "{options}"\n'
        "}\n"
    )


def wipe_android_install(disk: Path, btrfs_mount: Path, efi_mount: Path) -> None:
    """Deletes Android GPT partitions, removes /EFI/android, and reclaims Btrfs space."""
    target_labels = {label for label, _ in ANDROID_GPT_SPECS} | {ANDROID_DATA_LABEL}
    res = run_cmd(["sgdisk", "-p", str(disk)])

    part_nums_to_delete: list[int] = []
    for line in res.stdout.splitlines():
        tokens = line.strip().split()
        if len(tokens) >= 7 and tokens[0].isdigit():
            label = tokens[-1]
            if label in target_labels:
                part_nums_to_delete.append(int(tokens[0]))

    for pnum in sorted(part_nums_to_delete, reverse=True):
        run_cmd(["sgdisk", f"--delete={pnum}", str(disk)])

    # Expand MULTIBOOT_POOL back to end of disk
    btrfs_num = get_btrfs_part_number(disk)
    info = run_cmd(["sgdisk", "-i", str(btrfs_num), str(disk)]).stdout
    start_match = re.search(r"First sector:\s+(\d+)", info)
    guid_match = re.search(r"Partition unique GUID:\s+([0-9A-Fa-f-]+)", info)
    if start_match:
        first_sector = int(start_match.group(1))
        run_cmd(["sgdisk", f"--delete={btrfs_num}", str(disk)])
        cmd = [
            "sgdisk",
            f"--new={btrfs_num}:{first_sector}:0",
            f"--change-name={btrfs_num}:MULTIBOOT_POOL",
            f"--typecode={btrfs_num}:8300",
        ]
        if guid_match:
            cmd.append(f"--partition-guid={btrfs_num}:{guid_match.group(1)}")
        cmd.append(str(disk))
        run_cmd(cmd)

    run_cmd(["partprobe", str(disk)])
    run_cmd(["udevadm", "settle"])
    run_cmd(["btrfs", "filesystem", "resize", "max", str(btrfs_mount)])

    android_efi_dir = efi_mount / "EFI" / "android"
    if android_efi_dir.exists():
        shutil.rmtree(android_efi_dir)