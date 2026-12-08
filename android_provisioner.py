from __future__ import annotations

import gzip
import lzma
import re
import shutil
import struct
import subprocess
import tarfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from multiboot_common import (
    ANDROID_DATA_LABEL,
    ANDROID_GPT_SPECS,
    ANDROID_MIN_DATA_MIB,
    ANDROID_SUPER_MIN_MIB,
    get_android_arch_config,
)

DYNAMIC_PARTITIONS: Final[tuple[str, ...]] = ("system", "vendor", "product", "odm", "system_ext")


@dataclass(frozen=True)
class ExtractedAndroidArtifacts:
    kernel: Path
    initrd: Path
    super_img: Path
    dtb: Path | None = None


@dataclass(frozen=True)
class AndroidInstallRequest:
    artifacts: ExtractedAndroidArtifacts
    userdata_mib: int


ANDROID_SOURCE_FILES: Final[frozenset[str]] = frozenset(
    {"boot.img", "vendor_boot.img", "super.img", "super.img.xz", "super.img.gz", "payload.bin"}
)


def run_cmd(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(cmd, check=False, text=True, capture_output=True)
    if check and result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(
            f"Command failed with exit code {result.returncode}: {' '.join(cmd)}" + (f"\n{detail}" if detail else "")
        )
    return result


def resolve_android_boot_device(disk: Path) -> str:
    """Resolve sysfs controller path for androidboot.boot_devices."""
    disk_name = disk.name
    sys_dev = Path(f"/sys/class/block/{disk_name}/device").resolve(strict=True)
    sys_devices = Path("/sys/devices").resolve()
    try:
        return sys_dev.relative_to(sys_devices).as_posix()
    except ValueError as exc:
        raise RuntimeError(f"Block device sysfs path is outside {sys_devices}: {sys_dev}") from exc


def get_btrfs_part_number(disk: Path) -> int:
    """Find the GPT partition number labeled MULTIBOOT_POOL."""
    res = run_cmd(["sgdisk", "-p", str(disk)])
    for part_num, _, _, label in _parse_partition_table(res.stdout):
        if label == "MULTIBOOT_POOL":
            return part_num
    raise RuntimeError(f"MULTIBOOT_POOL partition not found on {disk}")


def _parse_partition_table(output: str) -> list[tuple[int, int, int, str]]:
    partitions: list[tuple[int, int, int, str]] = []
    for line in output.splitlines():
        fields = line.split()
        if len(fields) >= 6 and fields[0].isdigit() and fields[1].isdigit() and fields[2].isdigit():
            partitions.append((int(fields[0]), int(fields[1]), int(fields[2]), " ".join(fields[6:])))
    return partitions


def android_partition_labels() -> frozenset[str]:
    return frozenset({label for label, _ in ANDROID_GPT_SPECS} | {"super", ANDROID_DATA_LABEL})


def _partition_device_by_label(disk: Path, label: str) -> Path:
    result = run_cmd(["lsblk", "--noheadings", "--paths", "--output", "NAME,PARTLABEL", str(disk)])
    devices = [
        fields[0]
        for line in result.stdout.splitlines()
        if len(fields := line.split(maxsplit=1)) == 2 and fields[1] == label
    ]
    if len(devices) != 1:
        raise RuntimeError(f"Expected exactly one {label!r} partition on {disk}, found {len(devices)}")
    return Path(devices[0])


def super_image_expanded_size(super_img: Path) -> int:
    with super_img.open("rb") as image_file:
        header = image_file.read(28)
    if len(header) < 4:
        raise ValueError(f"Truncated Android super image: {super_img}")
    if header[:4] != b"\x3a\xff\x26\xed":
        image_size = super_img.stat().st_size
        if image_size == 0:
            raise ValueError(f"Android super image is empty: {super_img}")
        return image_size
    if len(header) < 28:
        raise ValueError(f"Truncated Android sparse image: {super_img}")
    block_size = struct.unpack_from("<I", header, 12)[0]
    total_blocks = struct.unpack_from("<I", header, 16)[0]
    if block_size == 0 or total_blocks == 0:
        raise ValueError(f"Invalid Android sparse image dimensions: {super_img}")
    return block_size * total_blocks


def shrink_btrfs_pool_for_android(
    disk: Path,
    btrfs_mount: Path,
    total_android_mib: int,
) -> None:
    """Shrinks MULTIBOOT_POOL filesystem and GPT boundary to free tail sectors."""
    if total_android_mib <= 0:
        raise ValueError("Android partition space must be greater than zero")
    part_num = get_btrfs_part_number(disk)
    partitions = _parse_partition_table(run_cmd(["sgdisk", "-p", str(disk)]).stdout)
    pool_end = next(end for number, _, end, _ in partitions if number == part_num)
    if any(start > pool_end for _, start, _, _ in partitions):
        raise RuntimeError("MULTIBOOT_POOL must be the last partition on disk to allocate Android space")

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
    if new_last_sector <= first_sector:
        raise RuntimeError("Not enough space remains for the MULTIBOOT_POOL partition")

    # Recreate partition entry with identical start sector & PARTUUID, smaller end sector
    guid_match = re.search(r"Partition unique GUID:\s+([0-9A-Fa-f-]+)", info)
    part_guid = guid_match.group(1) if guid_match else ""

    sgdisk_cmd = [
        "sgdisk",
        f"--delete={part_num}",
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


def allocate_android_gpt_partitions(disk: Path, userdata_mib: int, super_mib: int) -> None:
    """Creates misc, metadata, super, and userdata GPT slices in free tail space."""
    if userdata_mib < ANDROID_MIN_DATA_MIB:
        raise ValueError(f"userdata must be at least {ANDROID_MIN_DATA_MIB} MiB")
    if super_mib < ANDROID_SUPER_MIN_MIB:
        raise ValueError(f"super partition must be at least {ANDROID_SUPER_MIN_MIB} MiB")

    existing = {label for _, _, _, label in _parse_partition_table(run_cmd(["sgdisk", "-p", str(disk)]).stdout)}
    target_labels = {label for label, _ in ANDROID_GPT_SPECS} | {"super", ANDROID_DATA_LABEL}
    collisions = existing & target_labels
    if collisions:
        raise RuntimeError(f"Android partition labels already exist on {disk}: {', '.join(sorted(collisions))}")

    for label, size_mib in (*ANDROID_GPT_SPECS, ("super", super_mib)):
        run_cmd(
            [
                "sgdisk",
                f"--new=0:0:+{size_mib}M",
                "--change-name=0:" + label,
                "--typecode=0:8300",
                str(disk),
            ]
        )

    run_cmd(
        [
            "sgdisk",
            f"--new=0:0:+{userdata_mib}M",
            f"--change-name=0:{ANDROID_DATA_LABEL}",
            "--typecode=0:8300",
            str(disk),
        ]
    )

    run_cmd(["partprobe", str(disk)])
    run_cmd(["udevadm", "settle"])
    time.sleep(1.0)


def format_and_flash_android_partitions(super_img: Path, disk: Path) -> None:
    """Flashes sparse super.img and formats metadata, misc, and userdata on disk."""
    misc_dev = _partition_device_by_label(disk, "misc")
    meta_dev = _partition_device_by_label(disk, "metadata")
    super_dev = _partition_device_by_label(disk, "super")
    data_dev = _partition_device_by_label(disk, ANDROID_DATA_LABEL)

    for dev in (misc_dev, meta_dev, super_dev, data_dev):
        if not dev.exists():
            raise FileNotFoundError(f"Expected Android partition symlink missing: {dev}")

    with super_img.open("rb") as image_file:
        magic = image_file.read(4)
    expanded_size = super_image_expanded_size(super_img)
    device_size = int(run_cmd(["blockdev", "--getsize64", str(super_dev)]).stdout.strip())
    if expanded_size > device_size:
        raise ValueError(
            f"super image requires {expanded_size} bytes, but partition {super_dev} has {device_size} bytes"
        )

    # 1. Zero misc (BCB)
    run_cmd(["dd", "if=/dev/zero", f"of={misc_dev}", "bs=1M", "count=4", "conv=fsync"])

    # 2. Format metadata as ext4
    run_cmd(["mkfs.ext4", "-F", "-L", "metadata", str(meta_dev)])

    # 3. Flash sparse or raw super.img
    if magic == b"\x3a\xff\x26\xed":  # Android sparse image magic
        run_cmd(["simg2img", str(super_img), str(super_dev)])
    else:
        run_cmd(["dd", f"if={super_img}", f"of={super_dev}", "bs=4M", "conv=fsync"])

    # 4. Format userdata with Android's required F2FS feature flags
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
        error = (f2fs_res.stderr or "").strip()
        raise RuntimeError(f"Failed to format userdata as F2FS: {error or f'f2fs-tools exit {f2fs_res.returncode}'}")


def stage_signed_android_boot(
    efi_mount: Path,
    kernel_src: Path,
    initrd_src: Path,
    mok_priv: Path,
    mok_crt: Path,
    disk: Path,
    arch: str,
    dtb_src: Path | None = None,
) -> str:
    """Signs Android kernel with MOK, copies to \\EFI\\android, and returns rEFInd stanza."""
    cfg = get_android_arch_config(arch)
    android_efi_dir = efi_mount / "EFI" / "android"
    android_efi_dir.mkdir(parents=True, exist_ok=True)

    signed_kernel = android_efi_dir / cfg.kernel_name
    staged_initrd = android_efi_dir / "initrd.img"

    run_cmd(
        [
            "sbsign",
            "--key",
            str(mok_priv),
            "--cert",
            str(mok_crt),
            "--output",
            str(signed_kernel),
            str(kernel_src),
        ]
    )
    run_cmd(["sbverify", "--cert", str(mok_crt), str(signed_kernel)])
    shutil.copy2(initrd_src, staged_initrd)

    boot_dev = resolve_android_boot_device(disk)
    options = (
        f"root=/dev/ram0 androidboot.hardware={cfg.boot_hardware} "
        f"androidboot.boot_devices={boot_dev} {cfg.extra_cmdline} quiet"
    )

    dtb_line = ""
    if dtb_src is not None:
        shutil.copy2(dtb_src, android_efi_dir / "android.dtb")
        dtb_line = "    devicetree /EFI/android/android.dtb\n"
    else:
        (android_efi_dir / "android.dtb").unlink(missing_ok=True)

    return (
        'menuentry "Android (LineageOS / AOSP)" {\n'
        "    icon     /EFI/refind/icons/os_android.png\n"
        "    volume   EFI\n"
        f"    loader   /EFI/android/{cfg.kernel_name}\n"
        "    initrd   /EFI/android/initrd.img\n"
        f"{dtb_line}"
        f'    options  "{options}"\n'
        "}\n"
    )


def wipe_android_install(
    disk: Path,
    btrfs_mount: Path,
    efi_mount: Path,
    require_android_partitions: bool = True,
) -> None:
    """Deletes Android GPT partitions, removes /EFI/android, and reclaims Btrfs space."""
    target_labels = android_partition_labels()
    res = run_cmd(["sgdisk", "-p", str(disk)])
    partitions = _parse_partition_table(res.stdout)
    part_nums_to_delete = [part_num for part_num, _, _, label in partitions if label in target_labels]
    if not part_nums_to_delete and require_android_partitions:
        raise RuntimeError(f"No Android partitions found on {disk}")
    found_labels = {label for _, _, _, label in partitions} & target_labels
    if require_android_partitions and found_labels != target_labels:
        missing_labels = target_labels - found_labels
        raise RuntimeError(
            f"Android partition set on {disk} is incomplete; missing: {', '.join(sorted(missing_labels))}"
        )
    if len(part_nums_to_delete) != len(found_labels):
        raise RuntimeError(f"Android partition labels are duplicated on {disk}")

    btrfs_num = get_btrfs_part_number(disk)
    pool_end = next(end for number, _, end, _ in partitions if number == btrfs_num)
    if any(start <= pool_end for _, start, _, label in partitions if label in target_labels):
        raise RuntimeError("Refusing to delete Android-labeled partitions that are not after MULTIBOOT_POOL")
    if any(start > pool_end and label not in target_labels for _, start, _, label in partitions):
        raise RuntimeError("Refusing to expand MULTIBOOT_POOL over non-Android partitions")

    # Expand MULTIBOOT_POOL back to end of disk without an intermediate deletion.
    info = run_cmd(["sgdisk", "-i", str(btrfs_num), str(disk)]).stdout
    start_match = re.search(r"First sector:\s+(\d+)", info)
    guid_match = re.search(r"Partition unique GUID:\s+([0-9A-Fa-f-]+)", info)
    if not start_match or not guid_match:
        raise RuntimeError("Failed to parse MULTIBOOT_POOL partition identity")
    first_sector = int(start_match.group(1))
    cmd = [
        "sgdisk",
        *[f"--delete={pnum}" for pnum in sorted(part_nums_to_delete, reverse=True)],
        f"--delete={btrfs_num}",
        f"--new={btrfs_num}:{first_sector}:0",
        f"--change-name={btrfs_num}:MULTIBOOT_POOL",
        f"--typecode={btrfs_num}:8300",
        f"--partition-guid={btrfs_num}:{guid_match.group(1)}",
        str(disk),
    ]
    run_cmd(cmd)

    run_cmd(["partprobe", str(disk)])
    run_cmd(["udevadm", "settle"])
    run_cmd(["btrfs", "filesystem", "resize", "max", str(btrfs_mount)])

    android_efi_dir = efi_mount / "EFI" / "android"
    if android_efi_dir.exists():
        shutil.rmtree(android_efi_dir)


def _align(offset: int, page_size: int) -> int:
    if page_size <= 0 or page_size & (page_size - 1):
        raise ValueError(f"Invalid Android boot image page size: {page_size}")
    return (offset + page_size - 1) & ~(page_size - 1)


def _image_component(data: bytes, offset: int, size: int, name: str) -> bytes:
    if offset < 0 or size < 0 or offset + size > len(data):
        raise ValueError(f"Truncated Android boot image while reading {name}")
    return data[offset : offset + size]


def validate_android_efi_kernel(kernel: Path, arch: str) -> None:
    """Reject kernels that cannot be loaded as Secure Boot PE/COFF images."""
    machine_by_arch = {"arm64": 0xAA64, "amd64": 0x8664}
    normalized_arch = get_android_arch_config(arch).arch
    expected_machine = machine_by_arch[normalized_arch]
    with kernel.open("rb") as kernel_file:
        header = kernel_file.read(4096)
        if len(header) < 64:
            raise ValueError(f"Android kernel is not an EFI-stub PE/COFF image: {kernel}")
        pe_offset = struct.unpack_from("<I", header, 0x3C)[0]
        if normalized_arch == "amd64" and header[:2] != b"MZ":
            raise ValueError(f"Android kernel is not an EFI-stub PE/COFF image: {kernel}")
        if normalized_arch == "arm64" and header[0x38:0x3C] != b"ARM\x64":
            raise ValueError(f"Android kernel has no arm64 EFI image signature: {kernel}")
        if pe_offset + 6 > len(header) or header[pe_offset : pe_offset + 4] != b"PE\0\0":
            raise ValueError(f"Android kernel has no valid PE signature: {kernel}")
        machine = struct.unpack_from("<H", header, pe_offset + 4)[0]
    if machine != expected_machine:
        raise ValueError(
            f"Android kernel architecture mismatch for {arch}: "
            f"expected PE machine 0x{expected_machine:04x}, got 0x{machine:04x}"
        )


def unpack_android_boot_img(boot_img: Path, out_dir: Path) -> tuple[Path, Path, Path | None]:
    """Unpacks Android boot.img (v0-v4) into kernel, initrd.img, and optional dtb."""
    out_dir.mkdir(parents=True, exist_ok=True)
    data = boot_img.read_bytes()

    if len(data) < 44 or data[:8] != b"ANDROID!":
        raise ValueError(f"Invalid Android boot image magic in {boot_img}")

    header_version = struct.unpack_from("<I", data, 40)[0]
    if header_version not in range(5):
        raise ValueError(f"Unsupported Android boot image header version {header_version}")

    if header_version in (3, 4):
        kernel_size, ramdisk_size = struct.unpack_from("<II", data, 8)
        page_size = 4096
        k_off = page_size
        r_off = _align(k_off + kernel_size, page_size)
        dtb_data = b""
    else:
        if len(data) < 1632:
            raise ValueError(f"Truncated Android boot image header: {boot_img}")
        kernel_size, _, ramdisk_size, _, second_size, _, _, page_size = struct.unpack_from("<IIIIIIII", data, 8)
        _align(0, page_size)
        k_off = page_size
        r_off = _align(k_off + kernel_size, page_size)
        s_off = _align(r_off + ramdisk_size, page_size)
        dtb_data = b""
        if header_version == 2:
            if len(data) < 1652:
                raise ValueError(f"Truncated Android boot image v2 header: {boot_img}")
            dtbo_size = struct.unpack_from("<I", data, 1632)[0]
            dtbo_offset = struct.unpack_from("<Q", data, 1636)[0]
            dtb_size = struct.unpack_from("<I", data, 1648)[0]
            if dtb_size:
                dtbo_end = dtbo_offset + dtbo_size if dtbo_size else s_off + second_size
                dtb_offset = _align(dtbo_end, page_size)
                dtb_data = _image_component(data, dtb_offset, dtb_size, "DTB")

    kernel_path = out_dir / "kernel"
    initrd_path = out_dir / "initrd.img"
    kernel_path.write_bytes(_image_component(data, k_off, kernel_size, "kernel"))
    initrd_path.write_bytes(_image_component(data, r_off, ramdisk_size, "ramdisk"))

    dtb_path: Path | None = None
    if dtb_data:
        dtb_path = out_dir / "android.dtb"
        dtb_path.write_bytes(dtb_data)

    return kernel_path, initrd_path, dtb_path


def merge_vendor_boot_ramdisk(
    vendor_boot_img: Path,
    base_initrd: Path,
    out_dir: Path,
) -> tuple[Path, Path | None]:
    """Appends vendor_boot.img ramdisk (and extracts DTB) for GKI v3/v4 images."""
    data = vendor_boot_img.read_bytes()
    if data[:8] != b"VNDRBOOT":
        raise ValueError(f"Invalid vendor_boot magic in {vendor_boot_img}")

    header_version, page_size, _, _, vendor_ramdisk_size = struct.unpack_from("<IIIII", data, 8)
    # Header size is 2112 bytes for v3, 2128 bytes for v4
    hdr_size = 2128 if header_version >= 4 else 2112
    vr_off = _align(hdr_size, page_size)
    vendor_ramdisk = data[vr_off : vr_off + vendor_ramdisk_size]

    # Concatenate GKI generic ramdisk + vendor ramdisk (Linux initramfs supports concatenated cpio)
    merged_initrd = out_dir / "initrd_merged.img"
    with merged_initrd.open("wb") as out_f:
        out_f.write(vendor_ramdisk)
        out_f.write(base_initrd.read_bytes())

    # Extract DTB if present (offset 2100 in vendor_boot v3/v4 header)
    dtb_size = struct.unpack_from("<I", data, 2100)[0]
    dtb_path: Path | None = None
    if dtb_size > 0:
        dtb_off = _align(vr_off + vendor_ramdisk_size, page_size)
        dtb_path = out_dir / "android.dtb"
        dtb_path.write_bytes(data[dtb_off : dtb_off + dtb_size])

    return merged_initrd, dtb_path


def extract_and_build_super_from_payload(
    payload_bin: Path,
    staging_dir: Path,
    payload_dumper_bin: Path,
) -> tuple[Path, Path | None, Path]:
    """Extracts OTA payload.bin and builds a dynamic super.img via lpmake."""
    ota_out = staging_dir / "ota_extracted"
    if ota_out.is_symlink():
        raise RuntimeError(f"Refusing to use symlinked Android extraction directory: {ota_out}")
    if ota_out.exists():
        shutil.rmtree(ota_out)
    ota_out.mkdir(parents=True, exist_ok=True)

    # 1. Extract all partitions from payload.bin
    run_cmd(
        [
            str(payload_dumper_bin),
            "-o",
            str(ota_out),
            str(payload_bin),
        ]
    )

    boot_img = ota_out / "boot.img"
    if not boot_img.exists():
        raise FileNotFoundError("boot.img missing after payload.bin extraction")

    vendor_boot_img = ota_out / "vendor_boot.img"
    resolved_vendor_boot = vendor_boot_img if vendor_boot_img.exists() else None

    # 2. Collect present dynamic logical partitions and calculate total size
    found_parts: list[tuple[str, Path, int]] = []
    for part_name in DYNAMIC_PARTITIONS:
        part_img = ota_out / f"{part_name}.img"
        if part_img.exists() and part_img.stat().st_size > 0:
            size = part_img.stat().st_size
            found_parts.append((part_name, part_img, size))

    if not found_parts:
        raise FileNotFoundError("No dynamic logical partitions (system/vendor) found in payload.bin")

    # 3. Assemble raw super.img (add 64 MiB metadata/alignment headroom, rounded to 4 MiB)
    super_img = staging_dir / "super.img"
    super_img.unlink(missing_ok=True)
    alignment = 1024 * 1024
    group_size = sum((size + alignment - 1) // alignment * alignment for _, _, size in found_parts)
    total_logical_bytes = sum(size for _, _, size in found_parts)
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
        f"main:{group_size}",
        "--alignment",
        str(alignment),
    ]

    for part_name, part_img, size in found_parts:
        lpmake_cmd.extend(
            [
                "--partition",
                f"{part_name}:readonly:{size}:main",
                "--image",
                f"{part_name}={part_img}",
            ]
        )

    lpmake_cmd.extend(["--output", str(super_img)])
    run_cmd(lpmake_cmd)

    # Clean up intermediate extracted images to save /var/tmp space
    for _, part_img, _ in found_parts:
        part_img.unlink(missing_ok=True)

    return boot_img, resolved_vendor_boot, super_img


def extract_aosp_release_archive(
    source_path: Path,
    staging_dir: Path,
    payload_dumper_bin: Path | None = None,
) -> ExtractedAndroidArtifacts:
    """Extracts Android artifacts from an image directory, ZIP, or tar archive."""
    staging_dir.mkdir(parents=True, exist_ok=True)

    members = _extract_android_source_files(source_path, staging_dir)
    boot_img: Path
    vendor_boot_img: Path | None
    super_img: Path
    if "payload.bin" in members:
        if payload_dumper_bin is None or not payload_dumper_bin.exists():
            raise RuntimeError("Android source contains payload.bin, but payload-dumper-go binary was not provided")
        payload_path = members["payload.bin"]
        boot_img, vendor_boot_img, super_img = extract_and_build_super_from_payload(
            payload_path, staging_dir, payload_dumper_bin
        )
        if source_path.is_file() and payload_path == staging_dir / "payload.bin":
            payload_path.unlink(missing_ok=True)
    else:
        boot_candidate = members.get("boot.img")
        if boot_candidate is None:
            raise FileNotFoundError(f"Neither payload.bin nor boot.img found in {source_path}")
        boot_img = boot_candidate
        vendor_boot_img = members.get("vendor_boot.img")

        super_key = next((name for name in ("super.img", "super.img.xz", "super.img.gz") if name in members), None)
        if super_key is None:
            raise FileNotFoundError(f"super.img(.xz/.gz) not found in {source_path}")

        extracted_super = members[super_key]
        super_img = staging_dir / "super.img"
        if extracted_super != super_img:
            if extracted_super.suffix == ".xz":
                with lzma.open(extracted_super, "rb") as lzma_source, super_img.open("wb") as dst:
                    shutil.copyfileobj(lzma_source, dst)
            elif extracted_super.suffix == ".gz":
                with gzip.open(extracted_super, "rb") as gzip_source, super_img.open("wb") as dst:
                    shutil.copyfileobj(gzip_source, dst)
            else:
                shutil.copy2(extracted_super, super_img)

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


def android_source_contains_payload(source_path: Path) -> bool:
    """Return whether an image directory or supported archive contains payload.bin."""
    if source_path.is_dir():
        return any((root / "payload.bin").is_file() for root in _android_directory_roots(source_path))
    if not source_path.is_file():
        raise FileNotFoundError(f"Android source does not exist: {source_path}")

    if zipfile.is_zipfile(source_path):
        with zipfile.ZipFile(source_path, "r") as archive:
            return any(_android_member_basename(name) == "payload.bin" for name in archive.namelist())
    if tarfile.is_tarfile(source_path):
        with tarfile.open(source_path, "r:*") as archive:
            return any(
                member.isfile() and _android_member_basename(member.name) == "payload.bin"
                for member in archive.getmembers()
            )
    raise ValueError(f"Unsupported Android source; expected an image directory, ZIP, or tar archive: {source_path}")


def _android_directory_roots(source_path: Path) -> tuple[Path, ...]:
    roots = (source_path, source_path / "IMAGES")
    return tuple(root for root in roots if root.is_dir())


def _android_member_basename(member_name: str) -> str:
    return member_name.replace("\\", "/").rsplit("/", maxsplit=1)[-1]


def _select_android_members(member_names: list[str]) -> dict[str, str]:
    selected: dict[str, str] = {}
    for member_name in member_names:
        basename = _android_member_basename(member_name)
        if basename not in ANDROID_SOURCE_FILES:
            continue
        if basename in selected:
            raise ValueError(f"Android source contains ambiguous duplicate filename: {basename}")
        selected[basename] = member_name
    return selected


def _extract_android_source_files(source_path: Path, staging_dir: Path) -> dict[str, Path]:
    if source_path.is_dir():
        selected: dict[str, Path] = {}
        for root in _android_directory_roots(source_path):
            for path in root.iterdir():
                if not path.is_file() or path.name not in ANDROID_SOURCE_FILES:
                    continue
                if path.name in selected:
                    raise ValueError(f"Android source contains ambiguous duplicate filename: {path.name}")
                destination = staging_dir / path.name
                if path.resolve() != destination.resolve():
                    shutil.copy2(path, destination)
                selected[path.name] = destination
        return selected
    if not source_path.is_file():
        raise FileNotFoundError(f"Android source does not exist: {source_path}")

    extracted: dict[str, Path] = {}
    if zipfile.is_zipfile(source_path):
        with zipfile.ZipFile(source_path, "r") as archive:
            selected_members = _select_android_members(archive.namelist())
            for name, member_name in selected_members.items():
                destination = staging_dir / name
                with archive.open(member_name) as zip_stream, destination.open("wb") as target:
                    shutil.copyfileobj(zip_stream, target)
                extracted[name] = destination
    elif tarfile.is_tarfile(source_path):
        with tarfile.open(source_path, "r:*") as archive:
            files = [member for member in archive.getmembers() if member.isfile()]
            selected_members = _select_android_members([member.name for member in files])
            members_by_name = {_android_member_basename(member.name): member for member in files}
            for name in selected_members:
                member = members_by_name[name]
                tar_stream = archive.extractfile(member)
                if tar_stream is None:
                    raise OSError(f"Could not read Android archive member: {member.name}")
                destination = staging_dir / name
                with tar_stream, destination.open("wb") as target:
                    shutil.copyfileobj(tar_stream, target)
                extracted[name] = destination
    else:
        raise ValueError(f"Unsupported Android source; expected an image directory, ZIP, or tar archive: {source_path}")
    return extracted
