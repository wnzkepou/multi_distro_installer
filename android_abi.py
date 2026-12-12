"""Android ABI inspection, archive peeking, and native-bridge injection.

The bare-metal provisioner and the WSA packager share this module so that
``build.prop`` parsing, cross-architecture warnings, and ``libndk_translation``
injection behave identically on both platforms.

Patterns used here:

* **Value object** - :class:`AbiReport` is an immutable, derived-value carrier.
* **Strategy + Factory** - archive readers (:class:`PropSource`) and filesystem
  patchers (:class:`SystemImagePatcher`) are interchangeable implementations
  selected by :func:`prop_source_for` and :func:`patcher_for_image`.
* **Facade** - :func:`preflight_android_abi` and
  :func:`finalize_staged_system_tree` hide the multi-step validation pipeline.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tarfile
import zipfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

from android_image import detect_image_fs, ensure_tools

X86_ARCHES: Final[frozenset[str]] = frozenset({"x86_64", "amd64"})
ARM_ARCHES: Final[frozenset[str]] = frozenset({"arm64", "aarch64"})
BRIDGE_LIBRARIES: Final[tuple[str, ...]] = ("libndk_translation.so", "libhoudini.so")

PROP_CANDIDATES: Final[tuple[str, ...]] = (
    "system/build.prop",
    "system_ext/etc/build.prop",
    "vendor/build.prop",
    "product/etc/build.prop",
    "build.prop",
    "etc/build.prop",
)

BRIDGE_PROPS_X86_64: Final[Mapping[str, str]] = {
    "ro.product.cpu.abilist": "x86_64,x86,arm64-v8a,armeabi-v7a,armeabi",
    "ro.product.cpu.abilist32": "x86,armeabi-v7a,armeabi",
    "ro.product.cpu.abilist64": "x86_64,arm64-v8a",
    "ro.dalvik.vm.native.bridge": "libndk_translation.so",
}

EXTRA_BRIDGE_CONTEXTS: Final[str] = """
# Appended by multi_distro_installer for native bridge SELinux labeling
/system/lib/libndk_translation.*      u:object_r:system_lib_file:s0
/system/lib64/libndk_translation.*    u:object_r:system_lib_file:s0
/system/lib/libhoudini.*              u:object_r:system_lib_file:s0
/system/lib64/libhoudini.*            u:object_r:system_lib_file:s0
/system/etc/binfmt_misc(/.*)?         u:object_r:system_file:s0
""".strip()


@dataclass(frozen=True)
class AbiReport:
    """Immutable result of inspecting an Android root or archive."""

    target_arch: str
    abilist: tuple[str, ...] = ()
    abilist32: tuple[str, ...] = ()
    abilist64: tuple[str, ...] = ()
    native_bridge: str = ""
    bridge_lib_present: bool = False
    warnings: tuple[str, ...] = ()

    @property
    def supports_cross_arch(self) -> bool:
        if not self.bridge_lib_present or not self.abilist:
            return False
        target = self.target_arch.lower()
        if target in X86_ARCHES:
            return "arm64-v8a" in self.abilist
        if target in ARM_ARCHES:
            return "x86" in self.abilist
        return False


def is_x86_arch(arch: str) -> bool:
    return arch.lower() in X86_ARCHES


def _split_csv(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in value.split(",") if item.strip())


def parse_build_prop(prop_path: Path) -> dict[str, str]:
    properties: dict[str, str] = {}
    text = prop_path.read_text(encoding="utf-8", errors="replace")
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        properties[key.strip()] = value.strip()
    return properties


def merge_build_props(system_root: Path) -> dict[str, str]:
    merged: dict[str, str] = {}
    for relative in PROP_CANDIDATES:
        candidate = system_root / relative
        if candidate.is_file():
            merged.update(parse_build_prop(candidate))
    return merged


def _warning_for_missing_abi(target_arch: str, abilist: tuple[str, ...]) -> str | None:
    if is_x86_arch(target_arch) and "arm64-v8a" not in abilist:
        return "x86_64 image lacks arm64-v8a in abilist; ARM APKs will fail to install."
    if target_arch.lower() in ARM_ARCHES and "x86" not in abilist:
        return "arm64 image lacks x86 translation; x86-only APKs will fail ABI checks."
    return None


def inspect_android_root(system_root: Path, target_arch: str) -> AbiReport:
    if not system_root.is_dir():
        raise FileNotFoundError(f"Android root directory not found: {system_root}")

    merged = merge_build_props(system_root)
    abilist = _split_csv(merged.get("ro.product.cpu.abilist", ""))
    abilist32 = _split_csv(merged.get("ro.product.cpu.abilist32", ""))
    abilist64 = _split_csv(merged.get("ro.product.cpu.abilist64", ""))
    bridge = merged.get("ro.dalvik.vm.native.bridge", "")

    sys_dir = system_root / "system" if (system_root / "system" / "build.prop").is_file() else system_root
    bridge_lib_present = False
    if bridge and bridge != "0":
        bridge_lib_present = (sys_dir / "lib64" / bridge).is_file() or (sys_dir / "lib" / bridge).is_file()

    warnings: list[str] = []
    if not abilist:
        warnings.append("Missing ro.product.cpu.abilist in build.prop.")
    missing_abi = _warning_for_missing_abi(target_arch, abilist)
    if missing_abi:
        warnings.append(missing_abi)
    if bridge and bridge != "0" and not bridge_lib_present:
        warnings.append(f"Native bridge '{bridge}' declared in build.prop but missing from lib/lib64.")

    return AbiReport(
        target_arch=target_arch,
        abilist=abilist,
        abilist32=abilist32,
        abilist64=abilist64,
        native_bridge=bridge,
        bridge_lib_present=bridge_lib_present,
        warnings=tuple(warnings),
    )


def _report_from_entries(
    merged_props: Mapping[str, str],
    member_names: frozenset[str],
    target_arch: str,
) -> AbiReport:
    if not merged_props:
        return AbiReport(
            target_arch=target_arch,
            warnings=("build.prop is inside packed .img/payload.bin; ABI will be checked during staging.",),
        )

    abilist = _split_csv(merged_props.get("ro.product.cpu.abilist", ""))
    abilist32 = _split_csv(merged_props.get("ro.product.cpu.abilist32", ""))
    abilist64 = _split_csv(merged_props.get("ro.product.cpu.abilist64", ""))
    bridge = merged_props.get("ro.dalvik.vm.native.bridge", "")

    bridge_lib_present = False
    if bridge and bridge != "0":
        bridge_lib_present = any(
            name.endswith(f"/lib64/{bridge}") or name.endswith(f"/lib/{bridge}") for name in member_names
        )

    warnings: list[str] = []
    missing_abi = _warning_for_missing_abi(target_arch, abilist)
    if missing_abi:
        warnings.append(missing_abi)
    if bridge and bridge != "0" and not bridge_lib_present:
        warnings.append(f"Native bridge '{bridge}' declared in build.prop but not found in archive tree.")

    return AbiReport(
        target_arch=target_arch,
        abilist=abilist,
        abilist32=abilist32,
        abilist64=abilist64,
        native_bridge=bridge,
        bridge_lib_present=bridge_lib_present,
        warnings=tuple(warnings),
    )


class PropSource(Protocol):
    """Strategy that reads ``build.prop`` entries without extracting whole images."""

    def read(self) -> tuple[dict[str, str], frozenset[str]]: ...


@dataclass(frozen=True)
class ZipPropSource:
    path: Path

    def read(self) -> tuple[dict[str, str], frozenset[str]]:
        props: dict[str, str] = {}
        names: set[str] = set()
        with zipfile.ZipFile(self.path) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                normalized = info.filename.replace("\\", "/").lstrip("./")
                names.add(normalized)
                if _is_prop_member(normalized):
                    props.update(parse_prop_text(archive.read(info).decode("utf-8", errors="replace")))
        return props, frozenset(names)


@dataclass(frozen=True)
class TarPropSource:
    path: Path

    def read(self) -> tuple[dict[str, str], frozenset[str]]:
        props: dict[str, str] = {}
        names: set[str] = set()
        with tarfile.open(self.path, "r:*") as archive:
            for member in archive.getmembers():
                if not member.isfile():
                    continue
                normalized = member.name.replace("\\", "/").lstrip("./")
                names.add(normalized)
                if not _is_prop_member(normalized):
                    continue
                extracted = archive.extractfile(member)
                if extracted is not None:
                    props.update(parse_prop_text(extracted.read().decode("utf-8", errors="replace")))
        return props, frozenset(names)


def parse_prop_text(text: str) -> dict[str, str]:
    properties: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        properties[key.strip()] = value.strip()
    return properties


def _is_prop_member(normalized: str) -> bool:
    return any(normalized == suffix or normalized.endswith(f"/{suffix}") for suffix in PROP_CANDIDATES)


def prop_source_for(source_path: Path) -> PropSource | None:
    """Factory returning the archive strategy that can read ``build.prop`` entries."""
    if zipfile.is_zipfile(source_path):
        return ZipPropSource(source_path)
    if tarfile.is_tarfile(source_path):
        return TarPropSource(source_path)
    return None


def inspect_android_source(source_path: Path, target_arch: str) -> AbiReport:
    """Inspect an unpacked directory, ZIP, or tar archive without full extraction."""
    if source_path.is_dir():
        candidate = source_path / "IMAGES" if (source_path / "IMAGES").is_dir() else source_path
        return inspect_android_root(candidate, target_arch)
    if not source_path.is_file():
        raise FileNotFoundError(f"Android source not found: {source_path}")

    prop_source = prop_source_for(source_path)
    if prop_source is None:
        return _report_from_entries({}, frozenset(), target_arch)
    props, names = prop_source.read()
    return _report_from_entries(props, names, target_arch)


def validate_bridge_bundle(bundle_dir: Path, target_arch: str) -> str:
    if not is_x86_arch(target_arch):
        raise ValueError(f"Automated native bridge injection is only supported on x86_64 (got {target_arch}).")
    if not bundle_dir.is_dir():
        raise FileNotFoundError(f"Native bridge bundle directory not found: {bundle_dir}")

    for bridge_name in BRIDGE_LIBRARIES:
        has_64 = (bundle_dir / "lib64" / bridge_name).is_file() or (
            bundle_dir / "system" / "lib64" / bridge_name
        ).is_file()
        if has_64:
            return bridge_name

    raise ValueError(f"No {' or '.join(BRIDGE_LIBRARIES)} found under {bundle_dir}/lib64.")


def rewrite_build_prop(prop_path: Path, updates: Mapping[str, str]) -> None:
    lines = prop_path.read_text(encoding="utf-8").splitlines() if prop_path.is_file() else []
    remaining = dict(updates)
    new_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in remaining:
                new_lines.append(f"{key}={remaining.pop(key)}")
                continue
        new_lines.append(line)

    if remaining:
        new_lines.append("# Injected by multi_distro_installer native bridge support")
        for key, value in remaining.items():
            new_lines.append(f"{key}={value}")

    prop_path.parent.mkdir(parents=True, exist_ok=True)
    prop_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def _apply_selinux_xattr(target: Path, context: str) -> None:
    if hasattr(os, "setxattr"):
        try:
            os.setxattr(target, b"security.selinux", context.encode("utf-8") + b"\x00")
        except OSError:
            pass


def inject_native_bridge(
    system_root: Path,
    bundle_dir: Path,
    target_arch: str,
    *,
    apply_selinux: bool = True,
) -> AbiReport:
    bridge_name = validate_bridge_bundle(bundle_dir, target_arch)
    sys_dir = system_root / "system" if (system_root / "system" / "build.prop").is_file() else system_root
    src_root = bundle_dir / "system" if (bundle_dir / "system").is_dir() else bundle_dir

    for rel_sub, se_context in (
        ("lib", "u:object_r:system_lib_file:s0"),
        ("lib64", "u:object_r:system_lib_file:s0"),
        ("etc/binfmt_misc", "u:object_r:system_file:s0"),
        ("etc/init", "u:object_r:system_file:s0"),
    ):
        src_sub = src_root / rel_sub
        if not src_sub.is_dir():
            continue
        dst_sub = sys_dir / rel_sub
        dst_sub.mkdir(parents=True, exist_ok=True)
        for item in src_sub.iterdir():
            if not item.is_file():
                continue
            dst_file = dst_sub / item.name
            shutil.copy2(item, dst_file)
            os.chmod(dst_file, 0o644)
            if apply_selinux:
                _apply_selinux_xattr(dst_file, se_context)

    props = dict(BRIDGE_PROPS_X86_64)
    props["ro.dalvik.vm.native.bridge"] = bridge_name
    rewrite_build_prop(sys_dir / "build.prop", props)

    return inspect_android_root(system_root, target_arch)


def detect_erofs_mount_point(extracted_root: Path) -> str:
    """Return ``/`` for system-as-root layouts, or ``/system`` for flat images."""
    if (extracted_root / "system" / "build.prop").is_file():
        return "/"
    return "/system"


def prepare_erofs_file_contexts(
    extracted_root: Path,
    output_contexts: Path,
    *,
    extra_roots: Iterable[Path] = (),
) -> Path | None:
    candidates = (
        extracted_root / "system" / "etc" / "selinux" / "plat_file_contexts",
        extracted_root / "etc" / "selinux" / "plat_file_contexts",
    )
    plat_contexts = next((candidate for candidate in candidates if candidate.is_file()), None)
    if plat_contexts is None:
        return None

    chunks = [plat_contexts.read_text(encoding="utf-8", errors="replace")]
    for extra_root in extra_roots:
        for relative in (
            "etc/selinux/system_ext_file_contexts",
            "etc/selinux/product_file_contexts",
            "etc/selinux/vendor_file_contexts",
        ):
            extra_contexts = extra_root / relative
            if extra_contexts.is_file():
                chunks.append(extra_contexts.read_text(encoding="utf-8", errors="replace"))
    chunks.append(EXTRA_BRIDGE_CONTEXTS)

    output_contexts.parent.mkdir(parents=True, exist_ok=True)
    output_contexts.write_text("\n\n".join(chunks) + "\n", encoding="utf-8")
    return output_contexts


RunCommand = Callable[[Sequence[str]], None]


def _run_command(command: Sequence[str]) -> None:
    subprocess.run(list(command), check=True)


@dataclass(frozen=True)
class PatchRequest:
    image: Path
    work_dir: Path
    bridge_dir: Path
    target_arch: str


class SystemImagePatcher(Protocol):
    """Strategy that injects a native bridge into one partition image."""

    def file_system(self) -> str: ...

    def required_tools(self) -> tuple[str, ...]: ...

    def patch(self, request: PatchRequest, run: RunCommand = _run_command) -> AbiReport: ...


@dataclass(frozen=True)
class Ext4ImagePatcher:
    def file_system(self) -> str:
        return "ext4"

    def required_tools(self) -> tuple[str, ...]:
        return ("e2fsck", "resize2fs", "mount", "umount")

    def patch(self, request: PatchRequest, run: RunCommand = _run_command) -> AbiReport:
        ensure_tools(self.required_tools(), context="ext4 bridge patching")
        mount_root = request.work_dir / "system_mount"
        mount_root.mkdir(parents=True, exist_ok=True)

        run(["e2fsck", "-f", "-y", str(request.image)])
        run(["resize2fs", str(request.image), "+128M"])
        run(["mount", "-o", "loop,rw", str(request.image), str(mount_root)])
        try:
            return inject_native_bridge(mount_root, request.bridge_dir, request.target_arch)
        finally:
            run(["umount", str(mount_root)])
            run(["resize2fs", "-M", str(request.image)])


@dataclass(frozen=True)
class ErofsImagePatcher:
    def file_system(self) -> str:
        return "erofs"

    def required_tools(self) -> tuple[str, ...]:
        return ("fsck.erofs", "mkfs.erofs")

    def patch(self, request: PatchRequest, run: RunCommand = _run_command) -> AbiReport:
        ensure_tools(self.required_tools(), context="erofs bridge patching")
        extracted_root = request.work_dir / "erofs_root"
        shutil.rmtree(extracted_root, ignore_errors=True)
        extracted_root.mkdir(parents=True, exist_ok=True)

        run(["fsck.erofs", f"--extract={extracted_root}", str(request.image)])
        report = inject_native_bridge(
            extracted_root,
            request.bridge_dir,
            request.target_arch,
            apply_selinux=False,
        )

        contexts = prepare_erofs_file_contexts(extracted_root, request.work_dir / "merged_file_contexts")
        command = [
            "mkfs.erofs",
            "-zlz4hc",
            f"--mount-point={detect_erofs_mount_point(extracted_root)}",
        ]
        if contexts is not None:
            command.extend(["--file-contexts", str(contexts)])
        command.extend([str(request.image), str(extracted_root)])
        run(command)
        return report


def patcher_for_image(image: Path) -> SystemImagePatcher:
    """Factory selecting the injection strategy for the image's filesystem."""
    filesystem = detect_image_fs(image)
    if filesystem == "ext4":
        return Ext4ImagePatcher()
    if filesystem == "erofs":
        return ErofsImagePatcher()
    if filesystem == "android_sparse":
        raise ValueError(f"Decode sparse images before native bridge injection: {image}")
    raise ValueError(f"Unsupported filesystem for native bridge injection: {filesystem} ({image})")


def preflight_android_abi(
    source_path: Path,
    target_arch: str,
    native_bridge: Path | None = None,
    *,
    strict_abi: bool = False,
) -> AbiReport:
    """Facade used by provisioners to validate the source before touching disks."""
    if native_bridge is not None:
        validate_bridge_bundle(native_bridge, target_arch)

    report = inspect_android_source(source_path, target_arch)
    if strict_abi and report.abilist and not report.supports_cross_arch:
        raise ValueError(
            f"Strict ABI check failed for {target_arch}: "
            f"abilist={list(report.abilist)}, bridge={report.native_bridge or 'none'}"
        )
    return report


def finalize_staged_system_tree(
    system_root: Path,
    target_arch: str,
    native_bridge: Path | None = None,
) -> AbiReport:
    """Facade that injects the bridge (when requested) and returns the final report."""
    if native_bridge is not None:
        return inject_native_bridge(system_root, native_bridge, target_arch)
    return inspect_android_root(system_root, target_arch)


def format_abi_manifest_section(report: AbiReport) -> dict[str, object]:
    return {
        "target_arch": report.target_arch,
        "abilist": list(report.abilist),
        "abilist32": list(report.abilist32),
        "abilist64": list(report.abilist64),
        "native_bridge": report.native_bridge,
        "bridge_lib_present": report.bridge_lib_present,
        "supports_cross_arch": report.supports_cross_arch,
        "warnings": list(report.warnings),
    }
