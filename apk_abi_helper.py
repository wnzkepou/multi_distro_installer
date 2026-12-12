"""APK ABI inspection and x86 native-library stripping.

Android's package manager rejects an APK that ships ``lib/x86``/``lib/x86_64``
entries when the device only declares ARM ABIs, even if those libraries are
never loaded. This module classifies an APK, optionally strips the x86 entries,
re-aligns and re-signs it, and can push the result to a running device via adb.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Final

ARM_ABIS: Final[frozenset[str]] = frozenset({"arm64-v8a", "armeabi-v7a", "armeabi"})
X86_ABIS: Final[frozenset[str]] = frozenset({"x86_64", "x86"})
DEFAULT_KEYSTORE_PASS: Final[str] = "android"
DEFAULT_KEY_ALIAS: Final[str] = "androiddebugkey"
X86_LIB_PREFIXES: Final[tuple[str, ...]] = ("lib/x86/", "lib/x86_64/", "META-INF/")


@dataclass(frozen=True)
class ApkAbiInspection:
    apk_path: Path
    declared_abis: tuple[str, ...]
    x86_libraries: tuple[str, ...]
    arm_libraries: tuple[str, ...]
    has_dex: bool

    @property
    def is_x86_only(self) -> bool:
        return bool(self.x86_libraries) and not bool(self.arm_libraries)

    @property
    def can_strip_to_universal(self) -> bool:
        return self.is_x86_only and self.has_dex


def inspect_apk_abis(apk_path: Path) -> ApkAbiInspection:
    """Inspect native ``.so`` libraries and DEX presence inside an APK archive."""
    if not apk_path.is_file():
        raise FileNotFoundError(f"APK not found: {apk_path}")

    abis: set[str] = set()
    x86_libraries: list[str] = []
    arm_libraries: list[str] = []
    has_dex = False

    with zipfile.ZipFile(apk_path) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            name = info.filename.replace("\\", "/")
            if name.startswith("classes") and name.endswith(".dex"):
                has_dex = True
            if not name.startswith("lib/") or name.count("/") < 2:
                continue
            abi = name.split("/")[1]
            abis.add(abi)
            if abi in X86_ABIS:
                x86_libraries.append(name)
            elif abi in ARM_ABIS:
                arm_libraries.append(name)

    return ApkAbiInspection(
        apk_path=apk_path,
        declared_abis=tuple(sorted(abis)),
        x86_libraries=tuple(sorted(x86_libraries)),
        arm_libraries=tuple(sorted(arm_libraries)),
        has_dex=has_dex,
    )


def default_debug_keystore_path() -> Path:
    return Path.home() / ".cache" / "multi_distro_installer" / "android_debug.keystore"


def ensure_debug_keystore(
    keystore_path: Path,
    *,
    keystore_pass: str = DEFAULT_KEYSTORE_PASS,
    key_alias: str = DEFAULT_KEY_ALIAS,
) -> Path:
    """Create a local PKCS12 debug keystore via ``keytool`` when one is missing."""
    if keystore_path.is_file():
        return keystore_path

    if shutil.which("keytool") is None:
        raise FileNotFoundError(
            "Required Java tool 'keytool' not found in PATH; install OpenJDK to generate a signing keystore."
        )

    keystore_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "keytool",
            "-genkeypair",
            "-v",
            "-storetype",
            "PKCS12",
            "-keystore",
            str(keystore_path),
            "-storepass",
            keystore_pass,
            "-alias",
            key_alias,
            "-keypass",
            keystore_pass,
            "-keyalg",
            "RSA",
            "-keysize",
            "2048",
            "-validity",
            "10000",
            "-dname",
            "CN=Android Debug,O=Android,C=US",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    os.chmod(keystore_path, 0o600)
    return keystore_path


def strip_x86_libs_and_resign(
    apk_path: Path,
    output_apk: Path,
    keystore_path: Path | None = None,
    *,
    keystore_pass: str = DEFAULT_KEYSTORE_PASS,
    key_alias: str = DEFAULT_KEY_ALIAS,
) -> Path:
    """Remove ``lib/x86*`` entries, zipalign, and re-sign an APK for arm64 installation."""
    for tool in ("zipalign", "apksigner"):
        if shutil.which(tool) is None:
            raise FileNotFoundError(f"Required Android SDK tool not found in PATH: {tool}")

    resolved_keystore = ensure_debug_keystore(
        keystore_path or default_debug_keystore_path(),
        keystore_pass=keystore_pass,
        key_alias=key_alias,
    )

    with tempfile.TemporaryDirectory(prefix="apk_repack_") as temp_dir:
        temp_root = Path(temp_dir)
        stripped_zip = temp_root / "stripped.apk"
        aligned_zip = temp_root / "aligned.apk"

        with zipfile.ZipFile(apk_path) as source, zipfile.ZipFile(stripped_zip, "w") as target:
            for item in source.infolist():
                normalized = item.filename.replace("\\", "/")
                if normalized.startswith(X86_LIB_PREFIXES):
                    continue
                data = source.read(item.filename)
                # Android 11+ requires resources.arsc to stay uncompressed and aligned.
                compress_type = zipfile.ZIP_STORED if normalized == "resources.arsc" else item.compress_type
                target.writestr(item, data, compress_type=compress_type)

        subprocess.run(["zipalign", "-f", "-p", "4", str(stripped_zip), str(aligned_zip)], check=True)
        output_apk.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                "apksigner",
                "sign",
                "--ks",
                str(resolved_keystore),
                "--ks-pass",
                f"pass:{keystore_pass}",
                "--ks-key-alias",
                key_alias,
                "--out",
                str(output_apk),
                str(aligned_zip),
            ],
            check=True,
        )

    return output_apk


def install_apk_via_adb(apk_path: Path, *, serial: str | None = None) -> None:
    if shutil.which("adb") is None:
        raise FileNotFoundError("Android Platform Tool 'adb' not found in PATH.")
    if not apk_path.is_file():
        raise FileNotFoundError(f"Signed APK not found for adb install: {apk_path}")

    command = ["adb"]
    if serial:
        command.extend(["-s", serial])
    command.extend(["install", "-r", str(apk_path)])
    subprocess.run(command, check=True)


def handle_apk_subcommand(args: argparse.Namespace) -> int:
    report = inspect_apk_abis(args.apk)
    print(f"APK:           {report.apk_path}")
    print(f"Declared ABIs: {', '.join(report.declared_abis) or 'none (pure DEX)'}")
    print(f"Has DEX:       {report.has_dex}")
    print(f"x86-only:      {report.is_x86_only}")

    if not args.strip_x86:
        if report.can_strip_to_universal:
            print("Hint: Re-run with --strip-x86 to strip unused x86 libs and re-sign for arm64.")
        return 0

    if not report.has_dex:
        raise ValueError("Refusing to strip native x86 libraries from an APK with no classes.dex.")

    output_path = args.output or args.apk.with_name(f"{args.apk.stem}-arm64-signed.apk")
    signed = strip_x86_libs_and_resign(args.apk, output_path, keystore_path=args.keystore)
    print(f"Repacked APK:  {signed}")

    if args.adb_install:
        install_apk_via_adb(signed, serial=args.adb_serial)
        print(f"Installed on device{f' {args.adb_serial}' if args.adb_serial else ''}.")
    return 0


def register_apk_subcommand(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Attach the ``apk-sanitize`` subcommand to a maintenance CLI."""
    parser = subparsers.add_parser(
        "apk-sanitize",
        help="Inspect an APK's native ABIs and optionally strip lib/x86* for arm64 hosts.",
    )
    parser.add_argument("apk", type=Path, help="Path to the input .apk file")
    parser.add_argument(
        "--strip-x86",
        action="store_true",
        help="Strip lib/x86 and lib/x86_64 entries, zipalign, and re-sign the APK",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Output path for the repacked APK (defaults to <name>-arm64-signed.apk)",
    )
    parser.add_argument(
        "--keystore",
        type=Path,
        default=None,
        help="Optional PKCS12/JKS keystore path (auto-generates a debug keystore when omitted)",
    )
    parser.add_argument("--adb-install", action="store_true", help="Install the signed APK via adb")
    parser.add_argument("--adb-serial", default=None, help="adb device serial (for example 127.0.0.1:58526)")
    parser.set_defaults(handler="apk", func=handle_apk_subcommand)
