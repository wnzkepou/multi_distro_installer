"""Shared Android image helpers used by bare-metal and WSA packaging flows.

Keeping magic-byte detection, sparse decoding, hashing, and ``lpmake`` command
construction in one place prevents the provisioner and the WSA packager from
drifting apart (DRY) while giving both callers a small, testable seam.
"""

from __future__ import annotations

import hashlib
import math
import shutil
import struct
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, Protocol

SPARSE_MAGIC: Final[bytes] = b"\x3a\xff\x26\xed"
EROFS_MAGIC: Final[bytes] = b"\xe2\xe1\xf5\xe0"
EXT_MAGIC: Final[bytes] = b"\x53\xef"
SPARSE_HEADER_SIZE: Final[int] = 28
BLOCK_SIZE: Final[int] = 4096
ALIGNMENT: Final[int] = 1024 * 1024
METADATA_OVERHEAD: Final[int] = 2 * 1024 * 1024

FsType = Literal["ext4", "erofs", "android_sparse", "unknown"]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_tools(tools: Sequence[str], *, context: str = "WSL2 packaging") -> None:
    missing = [tool for tool in tools if shutil.which(tool) is None]
    if missing:
        raise RuntimeError(f"Missing required {context} tools: {', '.join(missing)}")


def detect_image_fs(image_path: Path) -> FsType:
    """Classify an Android image by superblock magic bytes without external tools."""
    if not image_path.is_file():
        raise FileNotFoundError(f"Partition image not found: {image_path}")

    with image_path.open("rb") as handle:
        header = handle.read(1100)

    if len(header) >= 4 and header[0:4] == SPARSE_MAGIC:
        return "android_sparse"
    if len(header) >= 1028 and header[1024:1028] == EROFS_MAGIC:
        return "erofs"
    if len(header) >= 1082 and header[1080:1082] == EXT_MAGIC:
        return "ext4"
    return "unknown"


def is_sparse_image(image_path: Path) -> bool:
    with image_path.open("rb") as handle:
        return handle.read(4) == SPARSE_MAGIC


def image_expanded_size(image_path: Path) -> int:
    """Return the on-disk size an Android image occupies once sparse holes are expanded."""
    with image_path.open("rb") as handle:
        header = handle.read(SPARSE_HEADER_SIZE)
    if len(header) < 4:
        raise ValueError(f"Truncated Android super image: {image_path}")
    if header[:4] != SPARSE_MAGIC:
        image_size = image_path.stat().st_size
        if image_size == 0:
            raise ValueError(f"Android super image is empty: {image_path}")
        return image_size
    if len(header) < SPARSE_HEADER_SIZE:
        raise ValueError(f"Truncated Android sparse image: {image_path}")
    block_size = struct.unpack_from("<I", header, 12)[0]
    total_blocks = struct.unpack_from("<I", header, 16)[0]
    if block_size == 0 or total_blocks == 0:
        raise ValueError(f"Invalid Android sparse image dimensions: {image_path}")
    return block_size * total_blocks


def align_up(value: int, alignment: int = ALIGNMENT) -> int:
    if alignment <= 0:
        raise ValueError("alignment must be positive")
    return math.ceil(value / alignment) * alignment


class ImageDecoder(Protocol):
    """Strategy for turning an input image into a raw image usable by tooling."""

    def decode(self, image: Path, work_dir: Path) -> Path: ...


@dataclass(frozen=True)
class RawImageDecoder:
    def decode(self, image: Path, work_dir: Path) -> Path:
        return image


@dataclass(frozen=True)
class SparseImageDecoder:
    def decode(self, image: Path, work_dir: Path) -> Path:
        ensure_tools(["simg2img"])
        work_dir.mkdir(parents=True, exist_ok=True)
        raw_image = work_dir / f"{image.stem}.raw.img"
        subprocess.run(["simg2img", str(image), str(raw_image)], check=True)
        return raw_image


def decoder_for(image: Path) -> ImageDecoder:
    """Factory selecting the decode strategy that matches the image header."""
    return SparseImageDecoder() if is_sparse_image(image) else RawImageDecoder()


@dataclass(frozen=True)
class LogicalPartition:
    name: str
    group: str
    image_path: Path
    readonly: bool = True


def build_lpmake_command(
    partitions: Sequence[LogicalPartition],
    output_super: Path,
    *,
    metadata_slots: int = 2,
    sparse: bool = False,
) -> list[str]:
    if not partitions:
        raise ValueError("At least one logical partition is required")
    if metadata_slots < 1:
        raise ValueError("metadata_slots must be at least 1")

    group_totals: dict[str, int] = {}
    partition_args: list[str] = []
    for partition in partitions:
        aligned_size = align_up(partition.image_path.stat().st_size, BLOCK_SIZE)
        group_totals[partition.group] = group_totals.get(partition.group, 0) + aligned_size
        attributes = "readonly" if partition.readonly else "none"
        partition_args.extend(
            [
                "--partition",
                f"{partition.name}:{attributes}:{aligned_size}:{partition.group}",
                "--image",
                f"{partition.name}={partition.image_path}",
            ]
        )

    group_args: list[str] = []
    total_device_size = METADATA_OVERHEAD
    for group_name, raw_size in group_totals.items():
        aligned_group = align_up(raw_size, ALIGNMENT)
        total_device_size += aligned_group
        group_args.extend(["--group", f"{group_name}:{aligned_group}"])

    command = [
        "lpmake",
        "--metadata-size",
        "65536",
        "--super-name",
        "super",
        "--metadata-slots",
        str(metadata_slots),
        "--device",
        f"super:{align_up(total_device_size, ALIGNMENT)}",
        *group_args,
        *partition_args,
        "--output",
        str(output_super),
    ]
    if sparse:
        command.append("--sparse")
    return command
