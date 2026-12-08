from __future__ import annotations

import os
import re
import gzip
import lzma
import shutil
import struct
import subprocess
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

DYNAMIC_PARTITIONS: Final[tuple[str, ...]] = ("system", "vendor", "product", "odm", "system_ext")

@dataclass(frozen=True)
class ExtractedAndroidArtifacts:
    kernel: Path
    initrd: Path
    super_img: Path
    dtb: Path | None = None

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

        dtb_line = ""
    if artifacts.dtb is not None:
        shutil.copy2(artifacts.dtb, android_efi_dir / "android.dtb")
        dtb_line = "    devicetree /EFI/android/android.dtb\n"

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
        
def _align(offset: int, page_size: int) -> int:
    return (offset + page_size - 1) & ~(page_size - 1)


def unpack_android_boot_img(boot_img: Path, out_dir: Path) -> tuple[Path, Path, Path | None]:
    """Unpacks Android boot.img (v0-v4) into kernel, initrd.img, and optional dtb."""
    out_dir.mkdir(parents=True, exist_ok=True)
    data = boot_img.read_bytes()

    if data[:8] != b"ANDROID!":
        raise ValueError(f"Invalid Android boot image magic in {boot_img}")

    # Header version sits at offset 40 (uint32) across v0-v4
    header_version = struct.unpack_from("<I", data, 40)[0]

    if header_version in (3, 4):
        # Boot header v3/v4: fixed 4096-byte page size; kernel + ramdisk only
        kernel_size, ramdisk_size = struct.unpack_from("<II", data, 8)
        page_size = 4096
        k_off = page_size
        r_off = _align(k_off + kernel_size, page_size)

        kernel_path = out_dir / "kernel"
        initrd_path = out_dir / "initrd.img"
        kernel_path.write_bytes(data[k_off : k_off + kernel_size])
        initrd_path.write_bytes(data[r_off : r_off + ramdisk_size])
        return kernel_path, initrd_path, None

    # Boot header v0/v1/v2
    kernel_size, _, ramdisk_size, _, second_size, _, _, page_size = struct.unpack_from(
        "<IIIIIIII", data, 8
    )
    k_off = page_size
    r_off = _align(k_off + kernel_size, page_size)
    s_off = _align(r_off + ramdisk_size, page_size)

    kernel_path = out_dir / "kernel"
    initrd_path = out_dir / "initrd.img"
    kernel_path.write_bytes(data[k_off : k_off + kernel_size])
    initrd_path.write_bytes(data[r_off : r_off + ramdisk_size])

    dtb_path: Path | None = None
    if header_version >= 2:
        # v2 adds recovery_dtbo_size (uint32 at 1632) and dtb_size (uint32 at 1644)
        dtbo_size = struct.unpack_from("<I", data, 1632)[0]
        dtb_size = struct.unpack_from("<I", data, 1644)[0]
        if dtb_size > 0:
            d_off = _align(_align(s_off + second_size, page_size) + dtbo_size, page_size)
            dtb_path = out_dir / "android.dtb"
            dtb_path.write_bytes(data[d_off : d_off + dtb_size])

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

    header_version, page_size, _, _, vendor_ramdisk_size = struct.unpack_from(
        "<IIIII", data, 8
    )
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