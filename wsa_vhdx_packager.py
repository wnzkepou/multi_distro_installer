#!/usr/bin/env python3
"""Package AOSP partitions as dynamic VHDX artifacts for WSA-Next."""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from android_abi import (
    AbiReport,
    PatchRequest,
    format_abi_manifest_section,
    patcher_for_image,
    preflight_android_abi,
)
from android_image import SPARSE_MAGIC, decoder_for, ensure_tools, is_sparse_image, sha256_file

REQUIRED_PARTITIONS: Final[tuple[str, ...]] = ("system", "system_ext", "product")
OPTIONAL_COMPONENTS: Final[tuple[str, ...]] = ("kernel", "initrd")
SPARSE_IMAGE_MAGIC: Final[bytes] = SPARSE_MAGIC

__all__ = [
    "ArtifactBuilder",
    "ComponentArtifact",
    "REQUIRED_PARTITIONS",
    "OPTIONAL_COMPONENTS",
    "SPARSE_IMAGE_MAGIC",
    "clean_vendor_image",
    "compress_zstd_long",
    "convert_to_dynamic_vhdx",
    "decode_image",
    "ensure_tools",
    "extract_super_image",
    "is_sparse_image",
    "package_wsa_release",
    "sha256_file",
]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ComponentArtifact:
    name: str
    unpacked_filename: str
    packed_filename: str
    unpacked_size: int
    unpacked_sha256: str
    packed_size: int
    packed_sha256: str

    def to_manifest(self) -> dict[str, object]:
        return {
            "file": self.unpacked_filename,
            "size": self.unpacked_size,
            "sha256": self.unpacked_sha256,
            "archive": self.packed_filename,
            "archive_size": self.packed_size,
            "archive_sha256": self.packed_sha256,
        }


@dataclass
class ArtifactBuilder:
    """Builder that turns partition images into hashed, compressed release artifacts."""

    output_dir: Path
    cache_dir: Path
    zstd_level: int = 19
    artifacts: list[ComponentArtifact] = field(default_factory=list)

    def add_vhdx_component(self, name: str, raw_image: Path) -> ComponentArtifact:
        vhdx_path = self.output_dir / ".work" / f"{name}.vhdx"
        vhdx_path.parent.mkdir(parents=True, exist_ok=True)
        convert_to_dynamic_vhdx(raw_image, vhdx_path, self.cache_dir)

        unpacked_hash = sha256_file(vhdx_path)
        packed_path = self.output_dir / f"{name}-{unpacked_hash[:12]}.vhdx.zst"
        if not packed_path.is_file():
            compress_zstd_long(vhdx_path, packed_path, self.zstd_level)

        artifact = ComponentArtifact(
            name=name,
            unpacked_filename=f"{name}.vhdx",
            packed_filename=packed_path.name,
            unpacked_size=vhdx_path.stat().st_size,
            unpacked_sha256=unpacked_hash,
            packed_size=packed_path.stat().st_size,
            packed_sha256=sha256_file(packed_path),
        )
        self.artifacts.append(artifact)
        return artifact

    def add_compressed_component(self, name: str, source: Path) -> ComponentArtifact:
        unpacked_hash = sha256_file(source)
        packed_path = self.output_dir / f"{name}-{unpacked_hash[:12]}.zst"
        if not packed_path.is_file():
            compress_zstd_long(source, packed_path, self.zstd_level)

        artifact = ComponentArtifact(
            name=name,
            unpacked_filename=name,
            packed_filename=packed_path.name,
            unpacked_size=source.stat().st_size,
            unpacked_sha256=unpacked_hash,
            packed_size=packed_path.stat().st_size,
            packed_sha256=sha256_file(packed_path),
        )
        self.artifacts.append(artifact)
        return artifact

    def components_manifest(self) -> dict[str, dict[str, object]]:
        return {artifact.name: artifact.to_manifest() for artifact in self.artifacts}


def decode_image(image: Path, work_dir: Path) -> Path:
    """Decode a sparse image to raw, or pass a raw image through (Strategy)."""
    return decoder_for(image).decode(image, work_dir)


def extract_super_image(super_img: Path, work_dir: Path) -> dict[str, Path]:
    ensure_tools(["lpunpack"])
    work_dir.mkdir(parents=True, exist_ok=True)
    raw_super = decode_image(super_img, work_dir)

    unpack_dir = work_dir / "super_unpacked"
    unpack_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["lpunpack", str(raw_super), str(unpack_dir)], check=True)

    extracted: dict[str, Path] = {}
    for part_name in REQUIRED_PARTITIONS:
        candidates = (unpack_dir / f"{part_name}.img", unpack_dir / f"{part_name}_a.img")
        match = next(
            (candidate for candidate in candidates if candidate.is_file() and candidate.stat().st_size > 0), None
        )
        if match is None:
            raise FileNotFoundError(f"Partition '{part_name}' not found inside {super_img.name}")
        extracted[part_name] = match
    return extracted


def clean_vendor_image(raw_vendor: Path, work_dir: Path) -> Path:
    ensure_tools(["debugfs"])
    work_dir.mkdir(parents=True, exist_ok=True)
    cleaned = work_dir / "vendor.cleaned.img"
    shutil.copy2(raw_vendor, cleaned)
    subprocess.run(
        ["debugfs", "-w", "-R", "rm init.windows_x86_64.rc.backup", str(cleaned)],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return cleaned


def convert_to_dynamic_vhdx(raw_img: Path, output_vhdx: Path, cache_dir: Path) -> Path:
    ensure_tools(["qemu-img"])
    input_hash = sha256_file(raw_img)
    cached_vhdx = cache_dir / f"{raw_img.stem}-{input_hash[:16]}.vhdx"
    if not cached_vhdx.is_file():
        temporary_vhdx = cache_dir / f"{raw_img.stem}-{input_hash[:16]}.tmp.vhdx"
        subprocess.run(
            [
                "qemu-img",
                "convert",
                "-f",
                "raw",
                "-O",
                "vhdx",
                "-o",
                "subformat=dynamic",
                str(raw_img),
                str(temporary_vhdx),
            ],
            check=True,
        )
        temporary_vhdx.replace(cached_vhdx)

    shutil.copy2(cached_vhdx, output_vhdx)
    return output_vhdx


def compress_zstd_long(source: Path, destination: Path, level: int = 19) -> None:
    if not 1 <= level <= 22:
        raise ValueError("zstd level must be between 1 and 22")
    ensure_tools(["zstd"])
    subprocess.run(
        ["zstd", f"-{level}", "--long=31", "-T0", "-f", str(source), "-o", str(destination)],
        check=True,
    )


def _prepare_partition_images(source_dir: Path, work_dir: Path) -> dict[str, Path]:
    partition_images: dict[str, Path] = {}
    super_img = source_dir / "super.img"
    if super_img.is_file():
        partition_images.update(extract_super_image(super_img, work_dir))
    else:
        for part_name in REQUIRED_PARTITIONS:
            candidate = source_dir / f"{part_name}.img"
            if not candidate.is_file():
                raise FileNotFoundError(f"Missing {candidate} and no super.img provided")
            partition_images[part_name] = decode_image(candidate, work_dir)

    vendor_img = source_dir / "vendor.img"
    if vendor_img.is_file():
        partition_images["vendor"] = clean_vendor_image(decode_image(vendor_img, work_dir), work_dir)
    return partition_images


def _inject_native_bridge(system_image: Path, native_bridge: Path, arch: str, work_dir: Path) -> AbiReport:
    patcher = patcher_for_image(system_image)
    logger.info("Injecting native bridge into %s with the %s patcher", system_image.name, patcher.file_system())
    return patcher.patch(
        PatchRequest(
            image=system_image,
            work_dir=work_dir / "bridge_patch",
            bridge_dir=native_bridge,
            target_arch=arch,
        )
    )


def package_wsa_release(
    source_dir: Path,
    output_dir: Path,
    cache_dir: Path,
    arch: str = "x86_64",
    version: str | None = None,
    zstd_level: int = 19,
    *,
    native_bridge: Path | None = None,
    strict_abi: bool = False,
) -> Path:
    if arch not in {"x86_64", "arm64"}:
        raise ValueError(f"Unsupported WSA architecture: {arch}")
    output_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    work_dir = output_dir / ".work"

    abi_report = preflight_android_abi(source_dir, arch, native_bridge, strict_abi=strict_abi)
    for warning in abi_report.warnings:
        logger.warning("ABI preflight: %s", warning)

    release_version = version or datetime.now(UTC).strftime("15.0.%Y%m%d.%H%M")
    partition_images = _prepare_partition_images(source_dir, work_dir)

    if native_bridge is not None and "system" in partition_images:
        abi_report = _inject_native_bridge(partition_images["system"], native_bridge, arch, work_dir)

    builder = ArtifactBuilder(output_dir=output_dir, cache_dir=cache_dir, zstd_level=zstd_level)
    for name, raw_image in partition_images.items():
        builder.add_vhdx_component(name, raw_image)
    for component_name in OPTIONAL_COMPONENTS:
        source = source_dir / component_name
        if source.is_file():
            builder.add_compressed_component(component_name, source)

    manifest = {
        "version": release_version,
        "arch": arch,
        "generated_at": datetime.now(UTC).isoformat(),
        "components": builder.components_manifest(),
        "abi": format_abi_manifest_section(abi_report),
    }
    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest_path


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--cache-dir", type=Path, default=Path("/var/tmp/wsa_vhdx_cache"))
    parser.add_argument("--arch", choices=("x86_64", "arm64"), default="x86_64")
    parser.add_argument("--version")
    parser.add_argument("--zstd-level", type=int, default=19)
    parser.add_argument(
        "--native-bridge",
        type=Path,
        default=None,
        help="Directory containing a libndk_translation/libhoudini overlay for x86_64 builds",
    )
    parser.add_argument(
        "--strict-abi",
        action="store_true",
        help="Abort when declared ABIs lack cross-architecture translation",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    manifest = package_wsa_release(
        source_dir=args.source_dir,
        output_dir=args.output_dir,
        cache_dir=args.cache_dir,
        arch=args.arch,
        version=args.version,
        zstd_level=args.zstd_level,
        native_bridge=args.native_bridge,
        strict_abi=args.strict_abi,
    )
    print(f"Generated WSA release manifest: {manifest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
