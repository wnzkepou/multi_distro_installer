#!/usr/bin/env python3
"""Package AOSP partitions as dynamic VHDX artifacts for WSA-Next."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

REQUIRED_PARTITIONS: Final[tuple[str, ...]] = ("system", "system_ext", "product")
OPTIONAL_COMPONENTS: Final[tuple[str, ...]] = ("kernel", "initrd")
SPARSE_IMAGE_MAGIC: Final[bytes] = b"\x3a\xff\x26\xed"


@dataclass(frozen=True)
class ComponentArtifact:
    name: str
    unpacked_filename: str
    packed_filename: str
    unpacked_size: int
    unpacked_sha256: str
    packed_size: int
    packed_sha256: str


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_tools(tools: list[str]) -> None:
    missing = [tool for tool in tools if shutil.which(tool) is None]
    if missing:
        raise RuntimeError(f"Missing required WSL2 packaging tools: {', '.join(missing)}")


def is_sparse_image(image: Path) -> bool:
    with image.open("rb") as handle:
        return handle.read(4) == SPARSE_IMAGE_MAGIC


def extract_super_image(super_img: Path, work_dir: Path) -> dict[str, Path]:
    ensure_tools(["lpunpack"])
    work_dir.mkdir(parents=True, exist_ok=True)
    raw_super = super_img
    if is_sparse_image(super_img):
        ensure_tools(["simg2img"])
        raw_super = work_dir / "super.raw.img"
        subprocess.run(["simg2img", str(super_img), str(raw_super)], check=True)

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


def package_wsa_release(
    source_dir: Path,
    output_dir: Path,
    cache_dir: Path,
    arch: str = "x86_64",
    version: str | None = None,
    zstd_level: int = 19,
) -> Path:
    if arch not in {"x86_64", "arm64"}:
        raise ValueError(f"Unsupported WSA architecture: {arch}")
    output_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    release_version = version or datetime.now(UTC).strftime("15.0.%Y%m%d.%H%M")
    partition_images: dict[str, Path] = {}
    super_img = source_dir / "super.img"
    if super_img.is_file():
        partition_images.update(extract_super_image(super_img, output_dir / ".work"))
    else:
        for part_name in REQUIRED_PARTITIONS:
            candidate = source_dir / f"{part_name}.img"
            if not candidate.is_file():
                raise FileNotFoundError(f"Missing {candidate} and no super.img provided")
            if is_sparse_image(candidate):
                ensure_tools(["simg2img"])
                raw_part = output_dir / ".work" / f"{part_name}.raw.img"
                raw_part.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(["simg2img", str(candidate), str(raw_part)], check=True)
                partition_images[part_name] = raw_part
            else:
                partition_images[part_name] = candidate

    vendor_img = source_dir / "vendor.img"
    if vendor_img.is_file():
        raw_vendor = vendor_img
        if is_sparse_image(vendor_img):
            ensure_tools(["simg2img"])
            raw_vendor = output_dir / ".work" / "vendor.raw.img"
            raw_vendor.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["simg2img", str(vendor_img), str(raw_vendor)], check=True)
        partition_images["vendor"] = clean_vendor_image(raw_vendor, output_dir / ".work")

    artifacts: list[ComponentArtifact] = []
    for name, raw_image in partition_images.items():
        unpacked_name = f"{name}.vhdx"
        vhdx_path = output_dir / ".work" / unpacked_name
        vhdx_path.parent.mkdir(parents=True, exist_ok=True)
        convert_to_dynamic_vhdx(raw_image, vhdx_path, cache_dir)

        unpacked_hash = sha256_file(vhdx_path)
        packed_name = f"{name}-{unpacked_hash[:12]}.vhdx.zst"
        packed_path = output_dir / packed_name
        if not packed_path.is_file():
            compress_zstd_long(vhdx_path, packed_path, zstd_level)

        artifacts.append(
            ComponentArtifact(
                name=name,
                unpacked_filename=unpacked_name,
                packed_filename=packed_name,
                unpacked_size=vhdx_path.stat().st_size,
                unpacked_sha256=unpacked_hash,
                packed_size=packed_path.stat().st_size,
                packed_sha256=sha256_file(packed_path),
            )
        )

    for component_name in OPTIONAL_COMPONENTS:
        source = source_dir / component_name
        if not source.is_file():
            continue
        unpacked_hash = sha256_file(source)
        packed_name = f"{component_name}-{unpacked_hash[:12]}.zst"
        packed_path = output_dir / packed_name
        if not packed_path.is_file():
            compress_zstd_long(source, packed_path, zstd_level)
        artifacts.append(
            ComponentArtifact(
                name=component_name,
                unpacked_filename=component_name,
                packed_filename=packed_name,
                unpacked_size=source.stat().st_size,
                unpacked_sha256=unpacked_hash,
                packed_size=packed_path.stat().st_size,
                packed_sha256=sha256_file(packed_path),
            )
        )

    manifest = {
        "version": release_version,
        "arch": arch,
        "generated_at": datetime.now(UTC).isoformat(),
        "components": {
            artifact.name: {
                "file": artifact.unpacked_filename,
                "size": artifact.unpacked_size,
                "sha256": artifact.unpacked_sha256,
                "archive": artifact.packed_filename,
                "archive_size": artifact.packed_size,
                "archive_sha256": artifact.packed_sha256,
            }
            for artifact in artifacts
        },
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
    )
    print(f"Generated WSA release manifest: {manifest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
