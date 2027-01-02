#!/usr/bin/env python3
import argparse
import getpass
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import multi_distro_installer as installer
from android_provisioner import (
    AndroidInstallRequest,
    allocate_android_gpt_partitions,
    android_partition_labels,
    android_source_contains_payload,
    extract_aosp_release_archive,
    format_and_flash_android_partitions,
    resolve_android_boot_device,
    shrink_btrfs_pool_for_android,
    stage_signed_android_boot,
    super_image_expanded_size,
    validate_android_efi_kernel,
    wipe_android_install,
)
from multiboot_common import (
    ANDROID_GPT_SPECS,
    ANDROID_MIN_DATA_MIB,
    CACHE_DIR,
    android_super_partition_mib,
    ensure_payload_dumper_go,
    get_iommu_kernel_options,
    get_android_arch_config,
    get_effective_uid,
    remove_android_refind_stanza,
    upsert_android_refind_stanza,
)
from multiboot_common import (
    run_command as run,
)
from win11_vm import WINDOWS_MOUNT, WINDOWS_VERSIONS, _disk_for_partition, register_existing_vm

POOL_MNT = Path("/mnt/multiboot_maint_pool")
EFI_MNT = Path("/mnt/multiboot_maint_efi")
BOOT_MNT = Path("/mnt/multiboot_maint_boot")
EXTERNAL_OS_MOUNT = Path("/mnt/multiboot_external_os")
PROC_SWAPS = Path("/proc/swaps")


def find_partitions():
    def by_label(label):
        res = subprocess.run(["blkid", "-L", label], capture_output=True, text=True)
        return res.stdout.strip() or None

    p_btrfs = by_label("MULTIBOOT_POOL")
    if not p_btrfs:
        p_btrfs = input(
            "Could not auto-detect MULTIBOOT_POOL. Enter the Fedora Btrfs partition or its disk "
            "(e.g., /dev/nvme0n1p3 or /dev/nvme0n1): "
        ).strip()
    if not p_btrfs:
        sys.exit("Error: A Btrfs partition or disk is required.")

    parent = subprocess.check_output(["lsblk", "-dn", "-o", "PKNAME", p_btrfs], text=True).strip()
    disk = f"/dev/{parent}" if parent else p_btrfs
    p_efi, p_boot, detected_btrfs, _ = installer.existing_fedora_partitions(disk)
    if parent and os.path.realpath(detected_btrfs) != os.path.realpath(p_btrfs):
        sys.exit(f"Error: {p_btrfs} does not match the detected Fedora Btrfs partition.")
    return p_efi, p_boot, p_btrfs if parent else detected_btrfs


def mount_pool(p_btrfs: str):
    POOL_MNT.mkdir(parents=True, exist_ok=True)
    if not os.path.ismount(POOL_MNT):
        run(["mount", "-o", "subvolid=5", p_btrfs, str(POOL_MNT)])


def unmount_all():
    for m in (POOL_MNT, EFI_MNT, BOOT_MNT):
        if os.path.ismount(m):
            run(["umount", str(m)], check=False)


def list_installed_os_folders() -> list:
    if not POOL_MNT.exists():
        return []
    folders = []
    for item in sorted(POOL_MNT.iterdir()):
        if item.is_dir() and item.name != "shared" and (item / "@").exists():
            folders.append(item.name)
    return folders


def discover_windows_kvm_guests() -> list[dict[str, str]]:
    from win11_vm import LIBVIRT_IMAGES

    if not LIBVIRT_IMAGES.is_dir():
        return []

    guests: list[dict[str, str]] = []
    for xml_path in sorted(LIBVIRT_IMAGES.glob("*.xml")):
        try:
            root = ET.parse(xml_path).getroot()
        except ET.ParseError as exc:
            raise RuntimeError(f"Unable to parse portable VM definition {xml_path}: {exc}") from exc

        name = root.findtext("name", default=xml_path.stem).strip()
        xml_text = " ".join(
            [*root.itertext(), *(value for element in root.iter() for value in element.attrib.values())]
        ).lower()
        version = next(
            (
                candidate
                for candidate in WINDOWS_VERSIONS
                if re.search(rf"(?<![a-z0-9])(?:windows\s*{candidate}|win{candidate})(?![a-z0-9])", xml_text)
            ),
            None,
        )
        if version:
            guests.append({"name": name, "version": version, "xml": str(xml_path)})
    guests.sort(key=lambda guest: (guest["version"], guest["name"]))
    return guests


def _lsblk_block_devices() -> list[dict]:
    output = subprocess.check_output(
        [
            "lsblk",
            "-J",
            "-o",
            "PATH,TYPE,FSTYPE,LABEL,PARTLABEL,PARTUUID,PKNAME,PTTYPE,MOUNTPOINTS",
        ],
        text=True,
    )
    return json.loads(output).get("blockdevices", [])


def _flatten_block_devices(rows: list[dict]) -> list[dict]:
    devices: list[dict] = []

    def collect(rows: list[dict]) -> None:
        for device in rows:
            devices.append(device)
            collect(device.get("children") or [])

    collect(rows)
    return devices


def _lsblk_windows_partitions() -> list[dict]:
    return [
        device
        for device in _flatten_block_devices(_lsblk_block_devices())
        if device.get("type") == "part" and str(device.get("path", "")).startswith("/dev/")
    ]


def _mount_read_only(device: str, mount_point: Path) -> bool:
    mounted_here = False
    mount_point.mkdir(parents=True, exist_ok=True)
    if not os.path.ismount(mount_point):
        run(["mount", "-o", "ro", device, str(mount_point)])
        mounted_here = True
    return mounted_here


def _windows_version_from_ntoskrnl(root: Path) -> str:
    ntoskrnl = root / "Windows" / "System32" / "ntoskrnl.exe"
    if not ntoskrnl.is_file() or shutil.which("strings") is None:
        return "unknown"
    result = subprocess.run(
        ["strings", "-el", str(ntoskrnl)],
        capture_output=True,
        text=True,
        check=False,
    )
    match = re.search(r"\b10\.0\.(\d{5})\b", result.stdout)
    if not match:
        return "unknown"
    return "11" if int(match.group(1)) >= 22000 else "10"


def discover_windows_installations(excluded_disk: str | None = None) -> list[dict[str, str]]:
    partitions = _lsblk_windows_partitions()
    efi_candidates = [
        partition for partition in partitions if str(partition.get("fstype", "")).lower() in {"vfat", "fat32"}
    ]
    windows_candidates = [
        partition for partition in partitions if str(partition.get("fstype", "")).lower() in {"ntfs", "ntfs3"}
    ]
    if not windows_candidates:
        return []

    windows: list[dict[str, str]] = []
    for partition in windows_candidates:
        device = str(partition["path"])
        parent = partition.get("pkname")
        disk = f"/dev/{parent}" if parent else _disk_for_partition(device)
        if disk == excluded_disk:
            continue
        mountpoints = partition.get("mountpoints") or []
        root_mount = next((Path(path) for path in mountpoints if path), None)
        mounted_here = False
        try:
            if root_mount is None:
                root_mount = WINDOWS_MOUNT
                mounted_here = _mount_read_only(device, root_mount)
            if not (root_mount / "Windows" / "System32" / "config" / "SYSTEM").is_file():
                continue

            efi_device = ""
            for efi in efi_candidates:
                efi_parent = efi.get("pkname")
                efi_disk = f"/dev/{efi_parent}" if efi_parent else _disk_for_partition(str(efi["path"]))
                if efi_disk != disk:
                    continue
                efi_mountpoints = efi.get("mountpoints") or []
                efi_mount = next((Path(path) for path in efi_mountpoints if path), None)
                efi_mounted_here = False
                try:
                    if efi_mount is None:
                        efi_mount = WINDOWS_MOUNT.with_name(f"{WINDOWS_MOUNT.name}_efi")
                        efi_mounted_here = _mount_read_only(str(efi["path"]), efi_mount)
                    if (efi_mount / "EFI" / "Microsoft" / "Boot" / "bootmgfw.efi").is_file():
                        efi_device = str(efi["path"])
                        break
                finally:
                    if efi_mounted_here and efi_mount is not None and os.path.ismount(efi_mount):
                        run(["umount", str(efi_mount)])

            if not efi_device:
                continue

            windows.append(
                {
                    "device": device,
                    "disk": disk,
                    "efi": efi_device,
                    "version": _windows_version_from_ntoskrnl(root_mount),
                }
            )
        finally:
            if mounted_here and root_mount is not None and os.path.ismount(root_mount):
                run(["umount", str(root_mount)])
    return windows


def _efi_target_label(loader: str) -> str:
    parts = Path(loader).parts
    efi_index = parts.index("EFI") if "EFI" in parts else -1
    if efi_index >= 0 and len(parts) > efi_index + 2:
        vendor = parts[efi_index + 1]
        if vendor.lower() == "microsoft":
            return "Windows"
        if vendor.lower() == "android":
            return "Android"
        names = {
            "ubuntu": "Ubuntu",
            "debian": "Debian",
            "fedora": "Fedora",
            "opensuse": "openSUSE",
            "opensuse-leap": "openSUSE Leap",
            "opensuse-tumbleweed": "openSUSE Tumbleweed",
            "suse": "SUSE",
            "arch": "Arch Linux",
            "arch_grub": "Arch Linux",
            "manjaro": "Manjaro",
            "linuxmint": "Linux Mint",
            "pop": "Pop!_OS",
            "elementary": "Elementary OS",
            "endeavouros": "EndeavourOS",
            "nixos": "NixOS",
            "garuda": "Garuda Linux",
            "kali": "Kali Linux",
            "zorin": "Zorin OS",
            "void": "Void Linux",
            "rocky": "Rocky Linux",
            "almalinux": "AlmaLinux",
            "centos": "CentOS",
            "mageia": "Mageia",
            "rhel": "Red Hat Enterprise Linux",
        }
        key = vendor.lower()
        return names.get(key, f"{vendor.replace('_', ' ').replace('-', ' ').title()} Linux")
    return "External OS"


def discover_external_refind_targets(p_btrfs: str) -> list[dict[str, str]]:
    if not p_btrfs:
        return []

    targets: list[dict[str, str]] = []
    for disk in _lsblk_block_devices():
        disk_device = str(disk.get("path", ""))
        if disk.get("type") != "disk" or str(disk.get("pttype", "")).lower() != "gpt":
            continue

        efi_partitions = [
            child
            for child in disk.get("children", [])
            if child.get("type") == "part" and str(child.get("fstype", "")).lower() in {"vfat", "fat32"}
        ]
        for efi in efi_partitions:
            efi_device = str(efi["path"])
            mountpoints = efi.get("mountpoints") or []
            efi_mount = next((Path(path) for path in mountpoints if path), None)
            mounted_here = False
            try:
                if efi_mount is None:
                    efi_mount = EXTERNAL_OS_MOUNT
                    mounted_here = _mount_read_only(efi_device, efi_mount)

                for loader_path in sorted((efi_mount / "EFI").rglob("*.efi")):
                    relative = loader_path.relative_to(efi_mount).as_posix()
                    parts = Path(relative).parts
                    if len(parts) < 3 or parts[1].lower() in {"refind", "boot"}:
                        continue
                    partuuid = str(efi.get("partuuid") or "")
                    if not partuuid:
                        partuuid = subprocess.check_output(
                            ["blkid", "-s", "PARTUUID", "-o", "value", efi_device],
                            text=True,
                        ).strip()
                    if not partuuid:
                        continue
                    targets.append(
                        {
                            "disk": disk_device,
                            "efi": efi_device,
                            "loader": f"/{relative}",
                            "partuuid": partuuid,
                            "label": _efi_target_label(relative),
                            "windows": "true" if parts[1].lower() == "microsoft" else "false",
                        }
                    )
            finally:
                if mounted_here and efi_mount is not None and os.path.ismount(efi_mount):
                    run(["umount", str(efi_mount)])

    targets.sort(key=lambda target: (target["disk"], target["loader"]))
    return targets


def build_external_refind_stanzas(targets: list[dict[str, str]]) -> list[str]:
    stanzas = []
    seen: set[tuple[str, str]] = set()
    for target in targets:
        key = (target["partuuid"], target["loader"])
        if key in seen:
            continue
        seen.add(key)
        stanzas.extend(
            [
                f'menuentry "{target["label"]} ({target["disk"]})" {{',
                f"    volume {target['partuuid']}",
                f"    loader {target['loader']}",
                "}",
                "",
            ]
        )
    return stanzas


def discover_existing_systems(p_btrfs: str) -> dict[str, list]:
    systems: dict[str, list] = {
        "linux": list_installed_os_folders(),
        "windows": discover_windows_kvm_guests(),
        "windows_devices": discover_windows_installations(),
        "external_refind": discover_external_refind_targets(p_btrfs),
        "android": [],
    }
    if p_btrfs:
        android_disk = _android_disk_from_pool_partition(p_btrfs)
        if _android_partitions_exist(android_disk):
            systems["android"].append(str(android_disk))
    return systems


def register_discovered_windows_guests(guests: list[dict[str, str]]) -> int:
    registered = 0
    for guest in guests:
        register_existing_vm(guest["name"])
        registered += 1
    return registered


def register_discovered_windows_installations(
    windows: list[dict[str, str]],
    external_refind: list[dict[str, str]] | None = None,
) -> int:
    from win11_vm import provision_windows_device_vm

    registered = 0
    candidates = [
        {
            "disk": system["disk"],
            "version": system["version"],
        }
        for system in windows
    ]
    for target in external_refind or []:
        if target.get("windows") != "true":
            continue
        candidates.append({"disk": target["disk"], "version": "unknown"})

    registered_disks: set[str] = set()
    for candidate in candidates:
        disk = candidate["disk"]
        if disk in registered_disks:
            continue
        registered_disks.add(disk)
        version = candidate["version"]
        if version not in WINDOWS_VERSIONS:
            version = "11"
            print(f"Warning: Could not identify Windows release on {disk}; using the Windows 11 KVM profile.")
        name = f"win{version}-{Path(disk).name}"
        if provision_windows_device_vm(name, Path(disk), version):
            registered += 1
    return registered


def build_existing_android_refind_stanza(p_btrfs: str) -> str:
    if not p_btrfs:
        return ""

    disk = _android_disk_from_pool_partition(p_btrfs)
    if not _android_partitions_exist(disk):
        return ""

    arch = installer.get_arch_spec()["family"]
    config = get_android_arch_config(arch)
    android_efi_dir = EFI_MNT / "EFI" / "android"
    kernel = android_efi_dir / config.kernel_name
    initrd = android_efi_dir / "initrd.img"
    if not kernel.is_file() or not initrd.is_file():
        print(f"Warning: Existing Android boot files are incomplete in {android_efi_dir}; skipping rEFInd entry.")
        return ""

    boot_device = resolve_android_boot_device(disk)
    options = (
        f"root=/dev/ram0 androidboot.hardware={config.boot_hardware} "
        f"androidboot.boot_devices={boot_device} {config.extra_cmdline} quiet"
    )
    dtb = android_efi_dir / "android.dtb"
    dtb_line = "    devicetree /EFI/android/android.dtb\n" if dtb.is_file() else ""
    return (
        'menuentry "Android (LineageOS / AOSP)" {\n'
        "    icon     /EFI/refind/icons/os_android.png\n"
        "    volume   EFI\n"
        f"    loader   /EFI/android/{config.kernel_name}\n"
        "    initrd   /EFI/android/initrd.img\n"
        f"{dtb_line}"
        f'    options  "{options}"\n'
        "}\n"
    )


def build_windows_refind_stanzas(
    windows: list[dict[str, str]],
    external_refind: list[dict[str, str]] | None = None,
) -> list[str]:
    stanzas = []
    external_windows_disks = {target["disk"] for target in external_refind or [] if target.get("windows") == "true"}
    for system in windows:
        if system["disk"] in external_windows_disks:
            continue
        partuuid = subprocess.check_output(
            ["blkid", "-s", "PARTUUID", "-o", "value", system["efi"]],
            text=True,
        ).strip()
        if not partuuid:
            continue
        version = system["version"]
        label = f"Windows {version}" if version in WINDOWS_VERSIONS else "Windows"
        stanzas.extend(
            [
                f'menuentry "{label} ({system["disk"]})" {{',
                f"    volume {partuuid}",
                "    loader /EFI/Microsoft/Boot/bootmgfw.efi",
                "}",
                "",
            ]
        )
    return stanzas


def discover_and_register_existing_systems(
    p_efi: str,
    p_boot: str,
    p_btrfs: str,
    mok_import_dir: Path | None = None,
    mok_backup_dir: Path | None = None,
) -> None:
    if mok_backup_dir is not None and mok_import_dir is None:
        raise ValueError("A MOK import directory is required when backing up a key during action 4.")
    systems = discover_existing_systems(p_btrfs)
    linux_count = len(systems["linux"])
    android_count = len(systems["android"])
    windows_guests = systems["windows"]
    windows_devices = systems["windows_devices"]
    external_refind = systems["external_refind"]
    mok = None
    if mok_import_dir is not None:
        mok = installer.generate_local_mok(mok_import_dir, mok_backup_dir)
        if not installer.mok_certificate_is_enrolled(mok["der"]):
            password = installer.prompt_mok_enrollment_password()
            installer.queue_mok_enrollment_if_needed(mok, password)

    print(
        "Detected existing systems: "
        f"{linux_count} Linux, {android_count} Android, "
        f"{len(windows_guests)} Windows 10/11 KVM guest(s), "
        f"{len(windows_devices)} Windows installation(s) on block devices, "
        f"{len(external_refind)} external EFI target(s)."
    )
    registered = register_discovered_windows_guests(windows_guests)
    if registered:
        print(f"Registered {registered} Windows 10/11 KVM guest(s) with libvirt.")

    devices_registered = register_discovered_windows_installations(windows_devices, external_refind)
    if devices_registered:
        print(f"Imported {devices_registered} Windows block-device installation(s) as KVM guests.")

    sync_refind_kernels(p_efi, p_boot, p_btrfs, windows_devices, external_refind, mok=mok)


def sync_existing_systems_for_installer(p_efi: str, p_boot: str, p_btrfs: str) -> None:
    """Synchronize existing Linux, Android, and Windows boot entries after an install."""
    try:
        mount_pool(p_btrfs)
        discover_and_register_existing_systems(p_efi, p_boot, p_btrfs)
    finally:
        unmount_all()


def sync_existing_systems_on_gui_startup() -> None:
    """Add existing-system entries when launching the GUI over an installed multiboot pool."""
    pool_probe = subprocess.run(
        ["blkid", "-L", "MULTIBOOT_POOL"],
        capture_output=True,
        text=True,
        check=False,
    )
    p_btrfs = pool_probe.stdout.strip()
    if not p_btrfs:
        return

    try:
        p_efi, p_boot, detected_btrfs = find_partitions()
    except (OSError, subprocess.SubprocessError, RuntimeError, SystemExit) as exc:
        print(f"Warning: Could not detect existing multiboot partitions for rEFInd sync: {exc}")
        return

    if detected_btrfs != p_btrfs:
        p_btrfs = detected_btrfs
    sync_existing_systems_for_installer(p_efi, p_boot, p_btrfs)


def is_os_currently_booted(os_id: str) -> bool:
    mounts = Path("/proc/mounts").read_text()
    return f"subvol=/{os_id}/@" in mounts or f"subvol={os_id}/@" in mounts


def inspect_layout():
    print("\n=== Btrfs Pool Hierarchy (subvolid=5) ===")
    shared_dir = POOL_MNT / "shared"
    if shared_dir.exists():
        print("[shared/]")
        for sub in sorted(shared_dir.iterdir()):
            nocow_tag = " (nodatacow)" if sub.name in ("@swap", "@libvirt") else ""
            print(f"  ├── {sub.name}{nocow_tag}")

    for os_id in list_installed_os_folders():
        os_dir = POOL_MNT / os_id
        active_tag = "  <-- (CURRENTLY BOOTED)" if is_os_currently_booted(os_id) else ""
        print(f"\n[{os_id}/]{active_tag}")
        for sub in sorted(os_dir.iterdir()):
            print(f"  ├── {sub.name}")
        snap_dir = os_dir / "@snapshots"
        if snap_dir.exists():
            snaps = sorted([s.name for s in snap_dir.iterdir() if s.name.isdigit()], key=int)
            print(f"  └── Available Snapper Snapshot IDs: {', '.join(snaps) if snaps else 'None'}")


def rollback_os():
    os_folders = list_installed_os_folders()
    if not os_folders:
        print("No installed OS folders found.")
        return

    print("\nSelect OS folder to roll back:")
    for idx, name in enumerate(os_folders, 1):
        print(f"  [{idx}] {name}")
    choice = input("Choice: ").strip()
    if not choice.isdigit() or not (1 <= int(choice) <= len(os_folders)):
        print("Invalid selection.")
        return

    os_id = os_folders[int(choice) - 1]
    os_dir = POOL_MNT / os_id
    snap_root = os_dir / "@snapshots"

    snaps = sorted([s.name for s in snap_root.iterdir() if s.name.isdigit()], key=int)
    if not snaps:
        print(f"No Snapper snapshots found in {os_id}/@snapshots.")
        return

    print(f"\nAvailable snapshots for '{os_id}':")
    for sid in snaps:
        info_xml = snap_root / sid / "info.xml"
        desc = ""
        if info_xml.exists():
            m = re.search(r"<description>(.*?)</description>", info_xml.read_text())
            if m:
                desc = m.group(1)
        print(f"  ID {sid}: {desc}")

    target_id = input("\nEnter Snapshot ID to restore as active '@': ").strip()
    snap_subvol = snap_root / target_id / "snapshot"
    if not snap_subvol.exists():
        print(f"Snapshot {target_id} does not exist.")
        return

    confirm = input(f"Confirm atomic rollback of '{os_id}/@' to Snapshot #{target_id}? [y/N]: ").strip().lower()
    if confirm != "y":
        print("Rollback cancelled.")
        return

    ts = time.strftime("%Y%m%d_%H%M%S")
    active_root = os_dir / "@"
    backup_root = os_dir / f"@_pre_rollback_{ts}"

    active_root.rename(backup_root)
    run(["btrfs", "subvolume", "snapshot", str(snap_subvol), str(active_root)])

    print(f"\nSuccess! '{os_id}/@' rolled back to Snapshot #{target_id}.")
    print(f"Previous root preserved at '{os_id}/@_pre_rollback_{ts}'.")


def wipe_single_os(p_efi: str, p_btrfs: str):
    os_folders = list_installed_os_folders()
    android_disk = _android_disk_from_pool_partition(p_btrfs) if p_btrfs else None
    has_android = bool(android_disk and _android_partitions_exist(android_disk))
    if not os_folders and not has_android:
        print("No installed OS folders found.")
        return

    print("\nSelect OS target to WIPE (shared/@projects, shared/@containers, shared/@libvirt remain untouched):")
    for idx, name in enumerate(os_folders, 1):
        print(f"  [{idx}] {name}")
    if has_android:
        print(f"  [{len(os_folders) + 1}] Android (GPT partitions)")
    choice = input("Choice: ").strip()
    max_choice = len(os_folders) + int(has_android)
    if not choice.isdigit() or not (1 <= int(choice) <= max_choice):
        print("Invalid selection.")
        return

    if has_android and int(choice) == len(os_folders) + 1:
        wipe_android(p_efi, p_btrfs)
        return

    os_id = os_folders[int(choice) - 1]
    if is_os_currently_booted(os_id):
        print(f"Error: '{os_id}' is currently booted! Boot into another OS or Live USB to wipe it.")
        return

    confirm = input(f"Type 'DELETE {os_id}' to permanently wipe this OS and its swapfile: ").strip()
    if confirm != f"DELETE {os_id}":
        print("Aborted.")
        return

    installer.wipe_os_folder_subvolumes(POOL_MNT, os_id)

    if p_efi:
        EFI_MNT.mkdir(parents=True, exist_ok=True)
        run(["mount", p_efi, str(EFI_MNT)])
        refind_conf = EFI_MNT / "EFI" / "refind" / "refind.conf"
        if refind_conf.exists():
            text = refind_conf.read_text()
            cleaned = re.sub(
                rf'menuentry ".*?" \{{\s*[^}}]*?subvol={re.escape(os_id)}/@[^}}]*?\}}\s*',
                "",
                text,
                flags=re.DOTALL,
            )
            refind_conf.write_text(cleaned)
            print(f"Removed '{os_id}' boot entry from refind.conf.")
        run(["umount", str(EFI_MNT)])

    print(f"\n'{os_id}' has been completely removed.")


def add_or_reinstall_single_os(
    p_efi: str,
    p_boot: str,
    p_btrfs: str,
    mok_import_dir: Path | None = None,
    mok_backup_dir: Path | None = None,
):
    if not (p_efi and p_boot and p_btrfs):
        print("Error: Missing EFI, FEDORA_BOOT, or MULTIBOOT_POOL partition.")
        return

    installer.prepare_installer_cache()
    distro = installer.select_distros(single_mode=True)[0]
    if distro["type"] == "android":
        if mok_import_dir is None and mok_backup_dir is None:
            install_or_reinstall_android(p_efi, p_btrfs)
        else:
            install_or_reinstall_android(
                p_efi,
                p_btrfs,
                mok_import_dir=mok_import_dir,
                mok_backup_dir=mok_backup_dir,
            )
        return
    os_id = distro["id"]

    if is_os_currently_booted(os_id):
        print(f"Error: '{os_id}' is currently booted! Boot into another OS or Live USB to reinstall it.")
        return

    reinstall = (POOL_MNT / os_id).exists()
    if reinstall:
        ans = input(f"\n'{os_id}/' already exists. Type 'REINSTALL {os_id}' to wipe & replace it: ").strip()
        if ans != f"REINSTALL {os_id}":
            print("Reinstall cancelled.")
            return

    if mok_import_dir is None and mok_backup_dir is None:
        mok_import_dir, mok_backup_dir = installer.prompt_mok_key_paths()
    swap_distro_count = len(installer.installed_distro_ids(POOL_MNT) | {os_id})
    mok = installer.generate_local_mok(mok_import_dir, mok_backup_dir)
    needs_mok_password = not installer.mok_certificate_is_enrolled(mok["der"])
    user_cfg = installer.prompt_user_config(include_mok_note=needs_mok_password)
    mok_password = installer.prompt_mok_enrollment_password() if needs_mok_password else ""
    user_cfg["mok_password"] = mok_password
    installer.queue_mok_enrollment_if_needed(mok, mok_password)
    font_policy = installer.select_font_policy()
    install_rocm, install_rocm_dev = installer.select_rocm_options()

    if reinstall:
        installer.wipe_os_folder_subvolumes(POOL_MNT, os_id)
    installer.ensure_shared_subvolumes(POOL_MNT)
    installer.create_single_os_subvolumes(POOL_MNT, distro)

    installer.bootstrap_distro(
        p_efi,
        p_boot,
        p_btrfs,
        distro,
        user_cfg,
        mok,
        font_policy,
        install_rocm,
        install_rocm_dev,
        swap_distro_count=swap_distro_count,
    )

    sync_refind_kernels(p_efi, p_boot, p_btrfs)
    print(f"\n=== {distro['name']} ({os_id}/) successfully installed with KVM/libvirt & added to rEFInd! ===")


def _android_disk_from_pool_partition(p_btrfs: str) -> Path:
    parent = subprocess.check_output(["lsblk", "-no", "PKNAME", p_btrfs], text=True).strip()
    if not parent:
        raise RuntimeError(f"Unable to resolve parent disk for {p_btrfs}")
    return Path("/dev") / parent


def _android_partitions_exist(disk: Path) -> bool:
    output = subprocess.check_output(
        ["lsblk", "--noheadings", "--output", "PARTLABEL", str(disk)],
        text=True,
    )
    labels = {line.strip() for line in output.splitlines()}
    return bool(labels & android_partition_labels())


def _validate_android_partition_set(disk: Path) -> None:
    output = subprocess.check_output(
        ["lsblk", "--noheadings", "--output", "PARTLABEL", str(disk)],
        text=True,
    )
    labels = {line.strip() for line in output.splitlines()} & android_partition_labels()
    if labels and labels != android_partition_labels():
        missing = android_partition_labels() - labels
        raise RuntimeError(f"Incomplete Android partition set on {disk}; missing: {', '.join(sorted(missing))}")


def _require_android_tools(requires_payload: bool, is_sparse_super: bool) -> bool:
    required = {
        "mkfs.f2fs",
        "blockdev",
        "btrfs",
        "dd",
        "lsblk",
        "mkfs.ext4",
        "mokutil",
        "mount",
        "openssl",
        "partprobe",
        "sgdisk",
        "sbverify",
        "sbsign",
        "udevadm",
        "umount",
    }
    if requires_payload:
        required.add("lpmake")
    if is_sparse_super:
        required.add("simg2img")
    missing = [tool for tool in required if shutil.which(tool) is None]
    if missing:
        print(f"Android provisioning requires these host tools: {', '.join(missing)}")
        return False
    return True


def _mount_android_efi(p_efi: str) -> bool:
    if not p_efi:
        raise RuntimeError("EFI partition not found; cannot manage Android Secure Boot files")
    EFI_MNT.mkdir(parents=True, exist_ok=True)
    mounted_here = not os.path.ismount(EFI_MNT)
    if mounted_here:
        run(["mount", p_efi, str(EFI_MNT)])
    return mounted_here


def _ensure_android_mok_enrollment(mok: dict[str, Path]) -> bool:
    check = subprocess.run(
        ["mokutil", "--test-key", str(mok["der"])],
        capture_output=True,
        text=True,
        check=False,
    )
    if check.returncode == 0:
        return False

    while True:
        password = getpass.getpass("Set a temporary MOK enrollment password: ")
        confirmation = getpass.getpass("Confirm the MOK enrollment password: ")
        if password and password == confirmation:
            break
        print("Passwords did not match or were empty.")
    run(["mokutil", "--import", str(mok["der"])], input_text=f"{password}\n{password}\n")
    return True


def prepare_android_installation(
    source_path: Path | None = None,
    userdata_mib: int | None = None,
) -> AndroidInstallRequest | None:
    if source_path is None:
        source_text = input("Path to Android image directory, fastboot ZIP, OTA ZIP, or tar archive: ").strip()
        source_path = Path(source_text).expanduser()
    if not source_path.exists():
        print(f"Android source does not exist: {source_path}")
        return None

    if userdata_mib is None:
        while True:
            data_text = input(f"Userdata size in MiB (minimum {ANDROID_MIN_DATA_MIB}, default 32768): ").strip()
            if not data_text:
                userdata_mib = 32768
                break
            if data_text.isdigit() and int(data_text) >= ANDROID_MIN_DATA_MIB:
                userdata_mib = int(data_text)
                break
            print(f"Enter a whole number of MiB, at least {ANDROID_MIN_DATA_MIB}.")
    if userdata_mib < ANDROID_MIN_DATA_MIB:
        raise ValueError(f"Android userdata must be at least {ANDROID_MIN_DATA_MIB} MiB")

    arch = installer.get_arch_spec()["family"]
    installer.prepare_installer_cache()
    staging_dir = CACHE_DIR / "android"
    has_payload = android_source_contains_payload(source_path)
    if has_payload and shutil.which("lpmake") is None:
        print("Android payload provisioning requires the lpmake host tool.")
        return None
    payload_dumper = None
    if has_payload:
        persistent_cache_dir = (
            POOL_MNT / "shared" / "@libvirt" / ".multiboot_installer_cache" if os.path.ismount(POOL_MNT) else None
        )
        payload_dumper = ensure_payload_dumper_go(
            arch,
            persistent_cache_dir=persistent_cache_dir,
        )
    artifacts = extract_aosp_release_archive(source_path, staging_dir, payload_dumper_bin=payload_dumper)
    validate_android_efi_kernel(artifacts.kernel, arch)
    with artifacts.super_img.open("rb") as super_file:
        is_sparse_super = super_file.read(4) == b"\x3a\xff\x26\xed"
    if not _require_android_tools(has_payload, is_sparse_super):
        return None

    return AndroidInstallRequest(artifacts=artifacts, userdata_mib=userdata_mib)


def install_or_reinstall_android(
    p_efi: str,
    p_btrfs: str,
    request: AndroidInstallRequest | None = None,
    mok: dict[str, Path] | None = None,
    mok_import_queued: bool | None = None,
    mok_import_dir: Path | None = None,
    mok_backup_dir: Path | None = None,
) -> None:
    if not p_efi or not p_btrfs:
        print("Error: Missing EFI or MULTIBOOT_POOL partition.")
        return

    request = request or prepare_android_installation()
    if request is None:
        return

    disk = _android_disk_from_pool_partition(p_btrfs)
    arch = installer.get_arch_spec()["family"]
    artifacts = request.artifacts
    userdata_mib = request.userdata_mib

    super_mib = android_super_partition_mib(super_image_expanded_size(artifacts.super_img))
    total_android_mib = sum(size for _, size in ANDROID_GPT_SPECS) + super_mib + userdata_mib + 64

    _validate_android_partition_set(disk)
    if _android_partitions_exist(disk):
        confirmation = input("Android partitions already exist. Type 'REINSTALL ANDROID' to replace them: ").strip()
        if confirmation != "REINSTALL ANDROID":
            print("Android reinstall cancelled.")
            return

    if mok is None:
        if mok_import_dir is None and mok_backup_dir is None:
            mok_import_dir, mok_backup_dir = installer.prompt_mok_key_paths()
        mok = installer.generate_local_mok(mok_import_dir, mok_backup_dir)
    if mok_import_queued is None:
        mok_import_queued = _ensure_android_mok_enrollment(mok)
    mounted_here = _mount_android_efi(p_efi)
    partition_change_attempted = False
    try:
        if _android_partitions_exist(disk):
            partition_change_attempted = True
            wipe_android_install(disk, POOL_MNT, EFI_MNT)
            remove_android_refind_stanza(EFI_MNT / "EFI" / "refind" / "refind.conf")

        partition_change_attempted = True
        shrink_btrfs_pool_for_android(disk, POOL_MNT, total_android_mib)
        allocate_android_gpt_partitions(disk, userdata_mib, super_mib)
        format_and_flash_android_partitions(artifacts.super_img, disk)

        stanza = stage_signed_android_boot(
            efi_mount=EFI_MNT,
            kernel_src=artifacts.kernel,
            initrd_src=artifacts.initrd,
            mok_priv=mok["key"],
            mok_crt=mok["crt"],
            disk=disk,
            arch=arch,
            dtb_src=artifacts.dtb,
        )
        upsert_android_refind_stanza(EFI_MNT / "EFI" / "refind" / "refind.conf", stanza)
        run(["sync"])
        if mok_import_queued:
            print("Android installed. Enroll the queued MOK in MokManager on the next reboot.")
        else:
            print("Android installed and added to rEFInd.")
    except Exception as install_error:
        if partition_change_attempted:
            try:
                wipe_android_install(
                    disk,
                    POOL_MNT,
                    EFI_MNT,
                    require_android_partitions=False,
                )
                remove_android_refind_stanza(EFI_MNT / "EFI" / "refind" / "refind.conf")
            except Exception as cleanup_error:
                raise RuntimeError(
                    f"Android provisioning failed ({install_error}); automatic disk cleanup also failed "
                    f"({cleanup_error})"
                ) from cleanup_error
        raise
    finally:
        if mounted_here:
            run(["umount", str(EFI_MNT)])


def wipe_android(p_efi: str, p_btrfs: str) -> None:
    if not p_efi or not p_btrfs:
        print("Error: Missing EFI or MULTIBOOT_POOL partition.")
        return
    disk = _android_disk_from_pool_partition(p_btrfs)
    _validate_android_partition_set(disk)
    if not _android_partitions_exist(disk):
        print("No Android partitions found.")
        return
    confirmation = input("Type 'WIPE ANDROID' to delete Android and reclaim its space: ").strip()
    if confirmation != "WIPE ANDROID":
        print("Android wipe cancelled.")
        return

    mounted_here = _mount_android_efi(p_efi)
    try:
        wipe_android_install(disk, POOL_MNT, EFI_MNT)
        remove_android_refind_stanza(EFI_MNT / "EFI" / "refind" / "refind.conf")
        run(["sync"])
        print("Android partitions removed and MULTIBOOT_POOL expanded.")
    finally:
        if mounted_here:
            run(["umount", str(EFI_MNT)])


def sync_refind_kernels(
    p_efi: str,
    p_boot: str,
    p_btrfs: str,
    windows_devices: list[dict[str, str]] | None = None,
    external_refind: list[dict[str, str]] | None = None,
    *,
    mok: dict[str, Path] | None = None,
):
    if not p_efi:
        print("EFI partition not found.")
        return

    uuid_btrfs = subprocess.check_output(["blkid", "-s", "UUID", "-o", "value", p_btrfs], text=True).strip()
    partuuid_btrfs = subprocess.check_output(["blkid", "-s", "PARTUUID", "-o", "value", p_btrfs], text=True).strip()
    partuuid_efi = (
        subprocess.check_output(["blkid", "-s", "PARTUUID", "-o", "value", p_efi], text=True).strip() if p_efi else ""
    )

    EFI_MNT.mkdir(parents=True, exist_ok=True)
    run(["mount", p_efi, str(EFI_MNT)])

    refind_conf = EFI_MNT / "EFI" / "refind" / "refind.conf"
    installer.ensure_refind_distro_icons(refind_conf.parent)
    existing_android_stanza = ""
    if refind_conf.exists():
        match = re.search(
            r'(?ms)^menuentry "Android \(LineageOS / AOSP\)" \{\n.*?^\}\s*',
            refind_conf.read_text(),
        )
        if match:
            existing_android_stanza = match.group(0).rstrip()

    fedora_kernel_pair = None
    if p_boot:
        BOOT_MNT.mkdir(parents=True, exist_ok=True)
        run(["mount", p_boot, str(BOOT_MNT)])
        kernels = sorted(
            kernel for kernel in BOOT_MNT.glob("vmlinuz-*") if not kernel.name.startswith("vmlinuz-0-rescue-")
        )
        initrds = {initrd.name for initrd in BOOT_MNT.glob("initramfs-*.img")}
        for kernel in reversed(kernels):
            suffix = kernel.name.removeprefix("vmlinuz-")
            initrd = BOOT_MNT / f"initramfs-{suffix}.img"
            if initrd.name in initrds and not suffix.startswith("0-rescue-"):
                fedora_kernel_pair = kernel, initrd
                break

        if fedora_kernel_pair:
            fedora_efi_dir = EFI_MNT / "EFI" / "refind" / "fedora"
            fedora_efi_dir.mkdir(parents=True, exist_ok=True)
            kernel, initrd = fedora_kernel_pair
            required_names = {kernel.name, initrd.name}
            existing_images = list(fedora_efi_dir.glob("vmlinuz-*")) + list(
                fedora_efi_dir.glob("initramfs-*.img")
            )
            for existing in existing_images:
                if existing.name not in required_names and (existing.is_file() or existing.is_symlink()):
                    existing.unlink()
            shutil.copy2(kernel, fedora_efi_dir / kernel.name)
            shutil.copy2(initrd, fedora_efi_dir / initrd.name)

    stanzas = [
        "# Synced by Multi-Distro Maintenance Helper",
        "timeout 10",
        "use_nvram false",
        "scanfor manual,external",
        "",
    ]
    distro_names = {distro["id"]: distro["name"] for distro in installer.DISTROS.values()}
    distro_icons = {distro["id"]: distro.get("refind_icon") for distro in installer.DISTROS.values()}

    for os_id in list_installed_os_folders():
        root_dir = POOL_MNT / os_id / "@"
        if (root_dir / "etc" / ".git").exists():
            installer.configure_etckeeper_secret_excludes(root_dir)
        pretty_name = distro_names.get(os_id, os_id.replace("_", " ").title())
        icon_name = distro_icons.get(os_id)
        icon_lines = [f"    icon /EFI/refind/icons/{icon_name}"] if icon_name else []

        if os_id.startswith("fedora") and p_boot:
            if fedora_kernel_pair:
                kernel, initrd = fedora_kernel_pair
                iommu_options = get_iommu_kernel_options()
                linux_options = f"root=UUID={uuid_btrfs} rootflags=subvol={os_id}/@ rw quiet rhgb"
                if iommu_options:
                    linux_options = f"{linux_options} {iommu_options}"
                stanzas.extend(
                    [
                        f'menuentry "{pretty_name} (Secure Boot)" {{',
                        *icon_lines,
                        f"    volume {partuuid_efi}",
                        f"    loader /EFI/refind/fedora/{kernel.name}",
                        f"    initrd /EFI/refind/fedora/{initrd.name}",
                        f'    options "{linux_options}"',
                        "}",
                        "",
                    ]
                )
        elif os_id.startswith("debian"):
            boot_dir = root_dir / "boot"
            kernels = sorted(boot_dir.glob("vmlinuz-*"))
            initrds = sorted(boot_dir.glob("initrd.img-*"))
            if kernels and initrds:
                linux_options = f"root=UUID={uuid_btrfs} rootflags=subvol={os_id}/@ rootfstype=btrfs rw quiet"
                iommu_options = get_iommu_kernel_options()
                if iommu_options:
                    linux_options = f"{linux_options} {iommu_options}"
                stanzas.extend(
                    [
                        f'menuentry "{pretty_name} (Secure Boot)" {{',
                        *icon_lines,
                        f"    volume {partuuid_btrfs}",
                        f"    loader /{os_id}/@/boot/{kernels[-1].name}",
                        f"    initrd /{os_id}/@/boot/{initrds[-1].name}",
                        f'    options "{linux_options}"',
                        "}",
                        "",
                    ]
                )
        elif os_id.startswith("alpine"):
            boot_dir = root_dir / "boot"
            kernels = sorted(boot_dir.glob("vmlinuz-lts*"))
            initrds = sorted(boot_dir.glob("initramfs-lts*"))
            if kernels and initrds:
                with installer.chroot_env(root_dir):
                    if os_id == "alpine_sway":
                        installer.chroot_run(root_dir, ["/sbin/apk", "add", "shadow-login"])
                    elif os_id == "alpine_xfce":
                        installer.configure_alpine_xfce_boot(root_dir)
                if not ensure_alpine_kernel_signed(root_dir, kernels[-1], mok):
                    continue
                ensure_alpine_kernel_update_hook(root_dir)
                linux_options = (
                    f"root=UUID={uuid_btrfs} rootflags=subvol={os_id}/@ "
                    "modules=sd-mod,usb-storage,btrfs rootfstype=btrfs "
                    "console=tty1 console=ttyS0,115200n8 rw"
                )
                iommu_options = get_iommu_kernel_options()
                if iommu_options:
                    linux_options = f"{linux_options} {iommu_options}"
                stanzas.extend(
                    [
                        f'menuentry "{pretty_name} (Secure Boot)" {{',
                        *icon_lines,
                        f"    volume {partuuid_btrfs}",
                        f"    loader /{os_id}/@/boot/{kernels[-1].name}",
                        f"    initrd /{os_id}/@/boot/{initrds[-1].name}",
                        f'    options "{linux_options}"',
                        "}",
                        "",
                    ]
                )

    if existing_android_stanza:
        stanzas.extend([existing_android_stanza, ""])
    else:
        android_stanza = build_existing_android_refind_stanza(p_btrfs)
        if android_stanza:
            stanzas.extend([android_stanza.rstrip(), ""])

    if windows_devices is None:
        windows_devices = discover_windows_installations(_disk_for_partition(p_btrfs))
    if external_refind is None:
        external_refind = discover_external_refind_targets(p_btrfs)
    stanzas.extend(build_windows_refind_stanzas(windows_devices, external_refind))
    stanzas.extend(build_external_refind_stanzas(external_refind))

    refind_conf.parent.mkdir(parents=True, exist_ok=True)
    refind_conf.write_text("\n".join(stanzas))
    print("Updated refind.conf with latest kernel & initrd versions.")

    if p_boot and os.path.ismount(BOOT_MNT):
        run(["umount", str(BOOT_MNT)])
    run(["umount", str(EFI_MNT)])


def _recover_alpine_mok(root_dir: Path, kernel: Path, mok_dir: Path) -> bool:
    candidates = [Path("/etc/secureboot-mok"), installer.MOK_DIR]
    pool_root = root_dir.parent.parent
    if pool_root.is_dir():
        candidates.extend(
            os_root / "@" / "etc" / "secureboot-mok"
            for os_root in pool_root.iterdir()
            if os_root != root_dir.parent and os_root.is_dir() and not os_root.is_symlink()
        )

    for candidate in candidates:
        if candidate == mok_dir or candidate.is_symlink() or not candidate.is_dir():
            continue
        files = {name: candidate / name for name in ("MOK.key", "MOK.crt", "MOK.der")}
        if any(path.is_symlink() or not path.is_file() for path in files.values()):
            continue
        if shutil.which("sbverify") is None:
            raise FileNotFoundError("sbverify is required; install the sbsigntools package on this system")
        verification = subprocess.run(
            ["sbverify", "--cert", str(files["MOK.crt"]), str(kernel)],
            capture_output=True,
            text=True,
        )
        if verification.returncode != 0:
            if shutil.which("mokutil") is None or shutil.which("openssl") is None:
                continue
            certificate_der = subprocess.run(
                ["openssl", "x509", "-in", str(files["MOK.crt"]), "-outform", "DER"],
                capture_output=True,
                check=False,
            )
            if certificate_der.returncode != 0 or certificate_der.stdout != files["MOK.der"].read_bytes():
                continue
            enrollment = subprocess.run(
                ["mokutil", "--test-key", str(files["MOK.der"])],
                capture_output=True,
                text=True,
                check=False,
            )
            if enrollment.returncode != 0:
                continue
            print(f"Restored enrolled Alpine MOK credentials from {candidate}; the kernel will be signed.")
        else:
            print(f"Restored Alpine MOK credentials from {candidate}")

        mok_dir.mkdir(parents=True, exist_ok=True)
        for name, source in files.items():
            shutil.copy2(source, mok_dir / name)
        (mok_dir / "MOK.key").chmod(0o600)
        return True
    return False


def ensure_alpine_kernel_signed(root_dir: Path, kernel: Path, mok: dict[str, Path] | None = None) -> bool:
    mok_dir = root_dir / "etc" / "secureboot-mok"
    key = mok_dir / "MOK.key"
    cert = mok_dir / "MOK.crt"
    if mok is None and (not key.is_file() or not cert.is_file()):
        if not _recover_alpine_mok(root_dir, kernel, mok_dir):
            print(f"[WARN] Cannot verify Alpine's MOK; skipping its Secure Boot entry: {mok_dir}")
            return False
    if shutil.which("sbverify") is None:
        raise FileNotFoundError("sbverify is required; install the sbsigntools package on this system")
    if mok is not None:
        if mok_dir.is_symlink():
            raise RuntimeError(f"Refusing to replace an unsafe Alpine MOK directory: {mok_dir}")
        mok_dir.mkdir(parents=True, exist_ok=True)
        for name, source in (("MOK.key", mok["key"]), ("MOK.crt", mok["crt"]), ("MOK.der", mok["der"])):
            destination = mok_dir / name
            if destination.is_symlink():
                raise RuntimeError(f"Refusing to replace an unsafe Alpine MOK file: {destination}")
            shutil.copy2(source, destination)
        key.chmod(0o600)
    verification = subprocess.run(
        ["sbverify", "--cert", str(cert), str(kernel)],
        capture_output=True,
        text=True,
    )
    if verification.returncode == 0:
        print(f"Alpine kernel already has a valid MOK signature: {kernel}")
        return True

    print(f"Signing Alpine kernel with its enrolled MOK: {kernel}")
    installer.sign_alpine_kernel(kernel, key, cert)
    verification = subprocess.run(
        ["sbverify", "--cert", str(cert), str(kernel)],
        capture_output=True,
        text=True,
    )
    if verification.returncode != 0:
        detail = verification.stderr.strip() or verification.stdout.strip()
        raise RuntimeError(f"Alpine kernel signature verification failed for {kernel}: {detail}")
    return True


def ensure_alpine_kernel_update_hook(root_dir: Path):
    with installer.chroot_env(root_dir, mount_efivars=False):
        result = installer.chroot_run(
            root_dir,
            ["/sbin/apk", "add", "kernel-hooks", "sbsigntool"],
            check=False,
        )
    if result.returncode != 0:
        print(
            "WARNING: Could not install Alpine kernel-hooks/sbsigntool; "
            "the current kernel is signed, but future kernel updates may not be."
        )
        return
    installer.write_alpine_kernel_hook(root_dir)


def enable_alpine_community_repositories():
    alpine_roots = [POOL_MNT / os_id / "@" for os_id in list_installed_os_folders() if os_id.startswith("alpine")]
    if not alpine_roots:
        print("No installed Alpine systems found.")
        return

    for root_dir in alpine_roots:
        installer.enable_alpine_community_repositories(root_dir)
        with installer.chroot_env(root_dir, mount_efivars=False):
            installer.chroot_run(root_dir, ["/sbin/apk", "update"])
        print(f"Enabled Alpine Community repositories for {root_dir.parent.name}.")


def install_snapd_for_fedora_debian():
    distro_by_id = {distro["id"]: distro for distro in installer.DISTROS.values()}
    os_roots = []
    for os_id in list_installed_os_folders():
        distro = distro_by_id.get(os_id)
        if distro and distro["type"] in ("fedora", "debian"):
            os_roots.append((os_id, POOL_MNT / os_id / "@", distro["type"]))

    if not os_roots:
        print("No installed Fedora or Debian systems found.")
        return

    for os_id, root_dir, distro_type in os_roots:
        print(f"Installing and enabling Snap for {os_id}...")
        with installer.chroot_env(root_dir, mount_run=False, mount_efivars=False):
            if distro_type == "fedora":
                installer.chroot_run(root_dir, ["dnf", "-y", "install", installer.SNAPD_PACKAGE])
            else:
                installer.chroot_run(root_dir, ["apt-get", "update"])
                installer.chroot_run(
                    root_dir,
                    [
                        "env",
                        "DEBIAN_FRONTEND=noninteractive",
                        "apt-get",
                        "install",
                        "-y",
                        installer.SNAPD_PACKAGE,
                    ],
                )
        installer.configure_snapd(root_dir)
        print(f"Snap enabled for {os_id}; the snapd socket will start on its next boot.")


def install_desktop_store_integrations():
    distro_by_id = {distro["id"]: distro for distro in installer.DISTROS.values()}
    os_roots = []
    for os_id in list_installed_os_folders():
        distro = distro_by_id.get(os_id)
        if distro and distro["type"] in ("fedora", "debian"):
            packages = distro.get("software_center_packages", [])
            os_roots.append((os_id, POOL_MNT / os_id / "@", distro, packages))

    if not os_roots:
        print("No installed Fedora or Debian systems found.")
        return

    for os_id, root_dir, distro, packages in os_roots:
        print(f"Installing desktop store integrations and repository AppStream data for {os_id}...")
        with installer.chroot_env(root_dir, mount_run=False, mount_efivars=False):
            if distro["type"] == "fedora":
                installer.chroot_run(
                    root_dir,
                    [
                        "dnf",
                        "-y",
                        "install",
                        installer.FLATPAK_PACKAGE,
                        installer.SNAPD_PACKAGE,
                        *packages,
                        *installer.RPMFUSION_APPSTREAM_PACKAGES,
                    ],
                )
            else:
                installer.chroot_run(root_dir, ["apt-get", "update"])
                installer.chroot_run(
                    root_dir,
                    [
                        "env",
                        "DEBIAN_FRONTEND=noninteractive",
                        "apt-get",
                        "install",
                        "-y",
                        installer.FLATPAK_PACKAGE,
                        installer.SNAPD_PACKAGE,
                        *packages,
                    ],
                )
        installer.configure_snapd(root_dir)
        installer.configure_flathub(root_dir)
        print(f"Desktop stores configured for {os_id}.")


def install_firefox_from_extrepo_for_debian():
    distro_by_id = {distro["id"]: distro for distro in installer.DISTROS.values()}
    debian_roots = [
        (os_id, POOL_MNT / os_id / "@")
        for os_id in list_installed_os_folders()
        if os_id in distro_by_id and distro_by_id[os_id]["type"] == "debian"
    ]
    if not debian_roots:
        print("No installed Debian systems found.")
        return

    for os_id, root_dir in debian_roots:
        print(f"Replacing Firefox ESR with ExtRepo Firefox for {os_id}...")
        with installer.chroot_env(root_dir, mount_run=False, mount_efivars=False):
            installer.enable_debian_mozilla_repository(root_dir)
            installer.replace_debian_firefox_esr(root_dir)
        print(f"ExtRepo Firefox configured for {os_id}.")


def enable_firefox_h264():
    distro_by_id = {distro["id"]: distro for distro in installer.DISTROS.values()}
    targets = [
        (os_id, POOL_MNT / os_id / "@", distro_by_id[os_id]["type"])
        for os_id in list_installed_os_folders()
        if os_id in distro_by_id and distro_by_id[os_id]["type"] in ("fedora", "debian")
    ]
    if not targets:
        print("No installed Fedora or Debian systems found.")
        return

    for os_id, root_dir, distro_type in targets:
        print(f"Enabling Firefox H.264 playback for {os_id}...")
        with installer.chroot_env(root_dir, mount_run=False, mount_efivars=False):
            if distro_type == "fedora":
                installer.enable_fedora_firefox_h264(root_dir)
            else:
                installer.enable_debian_firefox_h264(root_dir)
        print(f"Firefox H.264 codec support configured for {os_id}.")


def install_amdgpu_support():
    distro_by_id = {distro["id"]: distro for distro in installer.DISTROS.values()}
    targets = [
        (os_id, POOL_MNT / os_id / "@", distro_by_id[os_id]["type"])
        for os_id in list_installed_os_folders()
        if os_id in distro_by_id
        and distro_by_id[os_id]["type"] in ("fedora", "debian", "alpine")
    ]
    if not targets:
        print("No supported installed Linux systems found.")
        return

    for os_id, root_dir, distro_type in targets:
        print(f"Installing or repairing AMDGPU display support for {os_id}...")
        with installer.chroot_env(root_dir, mount_run=False, mount_efivars=False):
            if distro_type == "fedora":
                installer.chroot_run(
                    root_dir,
                    [
                        "dnf",
                        "-y",
                        "--skip-broken",
                        "install",
                        *installer.FEDORA_AMD_GPU_PACKAGES,
                    ],
                )
            elif distro_type == "debian":
                installer.chroot_run(root_dir, ["apt-get", "update"])
                packages = installer.available_debian_packages(
                    root_dir,
                    installer.DEBIAN_AMD_GPU_PACKAGES,
                )
                if packages:
                    installer.chroot_run(
                        root_dir,
                        [
                            "env",
                            "DEBIAN_FRONTEND=noninteractive",
                            "apt-get",
                            "install",
                            "-y",
                            *packages,
                        ],
                    )
            else:
                installer.enable_alpine_community_repositories(root_dir)
                installer.chroot_run(root_dir, ["apk", "update"])
                packages = installer.available_alpine_packages(
                    root_dir,
                    installer.ALPINE_AMD_GPU_PACKAGES,
                )
                if packages:
                    installer.chroot_run(root_dir, ["/sbin/apk", "add", *packages])
            installer.configure_amdgpu_support(root_dir, distro_type)
        print(f"AMDGPU display support configured for {os_id}.")


def install_hyperv_support():
    distro_by_id = {distro["id"]: distro for distro in installer.DISTROS.values()}
    targets = [
        (os_id, POOL_MNT / os_id / "@", distro_by_id[os_id]["type"])
        for os_id in list_installed_os_folders()
        if os_id in distro_by_id
        and distro_by_id[os_id]["type"] in ("fedora", "debian", "alpine")
    ]
    if not targets:
        print("No supported installed Linux systems found.")
        return

    for os_id, root_dir, distro_type in targets:
        print(f"Installing or repairing Hyper-V graphics support for {os_id}...")
        with installer.chroot_env(root_dir, mount_run=False, mount_efivars=False):
            if distro_type == "fedora":
                installer.chroot_run(
                    root_dir,
                    [
                        "dnf",
                        "-y",
                        "--skip-broken",
                        "install",
                        *installer.FEDORA_HYPERV_GPU_PACKAGES,
                    ],
                )
            elif distro_type == "debian":
                installer.chroot_run(root_dir, ["apt-get", "update"])
                packages = installer.available_debian_packages(
                    root_dir,
                    installer.DEBIAN_HYPERV_GPU_PACKAGES,
                )
                if packages:
                    installer.chroot_run(
                        root_dir,
                        [
                            "env",
                            "DEBIAN_FRONTEND=noninteractive",
                            "apt-get",
                            "install",
                            "-y",
                            *packages,
                        ],
                    )
            else:
                installer.enable_alpine_community_repositories(root_dir)
                installer.chroot_run(root_dir, ["apk", "update"])
                packages = installer.available_alpine_packages(
                    root_dir,
                    installer.ALPINE_HYPERV_GPU_PACKAGES,
                )
                if packages:
                    installer.chroot_run(root_dir, ["/sbin/apk", "add", *packages])
            installer.configure_hyperv_support(root_dir, distro_type)
        print(f"Hyper-V graphics support configured for {os_id}.")


def install_virgl_support():
    distro_by_id = {distro["id"]: distro for distro in installer.DISTROS.values()}
    targets = [
        (os_id, POOL_MNT / os_id / "@", distro_by_id[os_id]["type"])
        for os_id in list_installed_os_folders()
        if os_id in distro_by_id
        and distro_by_id[os_id]["type"] in ("fedora", "debian", "alpine")
    ]
    if not targets:
        print("No supported installed Linux systems found.")
        return

    for os_id, root_dir, distro_type in targets:
        print(f"Installing or repairing Virgl support for {os_id}...")
        with installer.chroot_env(root_dir, mount_run=False, mount_efivars=False):
            if distro_type == "fedora":
                installer.chroot_run(
                    root_dir,
                    [
                        "dnf",
                        "-y",
                        "--skip-broken",
                        "install",
                        *installer.FEDORA_VIRGL_PACKAGES,
                    ],
                )
            elif distro_type == "debian":
                installer.chroot_run(root_dir, ["apt-get", "update"])
                packages = installer.available_debian_packages(
                    root_dir,
                    installer.DEBIAN_VIRGL_PACKAGES,
                )
                if packages:
                    installer.chroot_run(
                        root_dir,
                        [
                            "env",
                            "DEBIAN_FRONTEND=noninteractive",
                            "apt-get",
                            "install",
                            "-y",
                            *packages,
                        ],
                    )
            else:
                installer.enable_alpine_community_repositories(root_dir)
                installer.chroot_run(root_dir, ["apk", "update"])
                packages = installer.available_alpine_packages(
                    root_dir,
                    installer.ALPINE_VIRGL_PACKAGES,
                )
                if packages:
                    installer.chroot_run(root_dir, ["/sbin/apk", "add", *packages])
            installer.configure_virgl_support(root_dir)
        print(f"Virgl support configured for {os_id}.")


def install_nouveau_support():
    distro_by_id = {distro["id"]: distro for distro in installer.DISTROS.values()}
    targets = [
        (os_id, POOL_MNT / os_id / "@", distro_by_id[os_id]["type"])
        for os_id in list_installed_os_folders()
        if os_id in distro_by_id
        and distro_by_id[os_id]["type"] in ("fedora", "debian", "alpine")
    ]
    if not targets:
        print("No supported installed Linux systems found.")
        return

    for os_id, root_dir, distro_type in targets:
        print(f"Installing or repairing Nouveau display support for {os_id}...")
        with installer.chroot_env(root_dir, mount_run=False, mount_efivars=False):
            if distro_type == "fedora":
                installer.chroot_run(
                    root_dir,
                    [
                        "dnf",
                        "-y",
                        "--skip-broken",
                        "install",
                        *installer.FEDORA_NOUVEAU_GPU_PACKAGES,
                    ],
                )
            elif distro_type == "debian":
                installer.chroot_run(root_dir, ["apt-get", "update"])
                packages = installer.available_debian_packages(
                    root_dir,
                    installer.DEBIAN_NOUVEAU_GPU_PACKAGES,
                )
                if packages:
                    installer.chroot_run(
                        root_dir,
                        [
                            "env",
                            "DEBIAN_FRONTEND=noninteractive",
                            "apt-get",
                            "install",
                            "-y",
                            *packages,
                        ],
                    )
            else:
                installer.enable_alpine_community_repositories(root_dir)
                installer.chroot_run(root_dir, ["apk", "update"])
                packages = installer.available_alpine_packages(
                    root_dir,
                    installer.ALPINE_NOUVEAU_GPU_PACKAGES,
                )
                if packages:
                    installer.chroot_run(root_dir, ["/sbin/apk", "add", *packages])
            installer.configure_nouveau_support(root_dir, distro_type)
        print(f"Nouveau display support configured for {os_id}.")


def setup_distrobox_for_installed_os(p_btrfs: str):
    distro_by_id = {distro["id"]: distro for distro in installer.DISTROS.values()}
    targets = [
        (os_id, POOL_MNT / os_id / "@", distro_by_id[os_id])
        for os_id in list_installed_os_folders()
        if os_id in distro_by_id
    ]
    if not targets:
        print("No supported installed systems found.")
        return

    for os_id, root_dir, distro in targets:
        print(f"Installing Distrobox support for {os_id}...")
        with installer.chroot_env(root_dir, mount_run=False, mount_efivars=False):
            installer.install_distrobox_packages(root_dir, distro["type"])
        username = installer.initial_username_from_target(root_dir)
        installer.configure_rootless_podman_subids(root_dir, username)
        installer.configure_distrobox(root_dir, distro, p_btrfs, username)
        print(f"Distrobox is configured for {os_id}.")


def configure_europe_ntp():
    distro_by_id = {distro["id"]: distro for distro in installer.DISTROS.values()}
    targets = [
        (os_id, POOL_MNT / os_id / "@", distro_by_id[os_id]["type"])
        for os_id in list_installed_os_folders()
        if os_id in distro_by_id
    ]
    if not targets:
        print("No supported installed systems found.")
        return

    for os_id, root_dir, distro_type in targets:
        print(f"Configuring europe.pool.ntp.org for {os_id}...")
        with installer.chroot_env(root_dir, mount_run=False, mount_efivars=False):
            if distro_type == "fedora":
                installer.chroot_run(root_dir, ["dnf", "-y", "install", "chrony"])
            elif distro_type == "debian":
                installer.chroot_run(root_dir, ["apt-get", "update"])
                installer.chroot_run(
                    root_dir,
                    ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", "chrony"],
                )
            elif distro_type == "alpine":
                installer.chroot_run(root_dir, ["apk", "add", "chrony", "chrony-openrc"])
            installer.configure_chrony(root_dir, distro_type)
        print(f"Time synchronization configured for {os_id}.")


def configure_x86_multiarch():
    host_arch = installer.get_arch_spec()["family"]
    distro_by_id = {distro["id"]: distro for distro in installer.DISTROS.values()}
    targets = [
        (os_id, POOL_MNT / os_id / "@", distro_by_id[os_id]["type"])
        for os_id in list_installed_os_folders()
        if os_id in distro_by_id
    ]
    if not targets:
        print("No supported installed systems found.")
        return

    for os_id, root_dir, distro_type in targets:
        print(f"Configuring {host_arch} x86 compatibility for {os_id}...")
        with installer.chroot_env(root_dir, mount_run=False, mount_efivars=False):
            if host_arch == "amd64":
                configured = installer.configure_amd64_multiarch(root_dir, distro_type, "amd64")
            else:
                configured = installer.configure_arm64_multiarch(root_dir, distro_type)
        if configured:
            print(f"x86 compatibility setup complete for {os_id}.")
        else:
            print(f"Skipped x86 compatibility setup for {os_id}.")


def verify_box64_binfmt():
    if installer.get_arch_spec()["family"] != "arm64":
        print("Box64 binfmt smoke tests require an arm64 system.")
        return

    smoke_check = Path("/usr/libexec/multiboot-box64-binfmt-check")
    if not smoke_check.is_file():
        print("Box64 binfmt checks are not installed; run action 11 and reboot first.")
        return
    run([str(smoke_check)])
    print("Box64 x86_64 and 32-bit x86 binfmt smoke tests passed.")


def _active_swap_path(swap_file: Path) -> str | None:
    if not swap_file.is_file():
        return None
    for line in PROC_SWAPS.read_text(encoding="utf-8").splitlines()[1:]:
        fields = line.split()
        if not fields:
            continue
        active_path = Path(fields[0].replace(r"\040", " "))
        try:
            if os.path.samefile(active_path, swap_file):
                return str(active_path)
        except FileNotFoundError:
            continue
    return None


def _write_text_atomic(path: Path, content: str) -> None:
    metadata = path.stat()
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(content)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        os.chown(temporary_path, metadata.st_uid, metadata.st_gid)
        os.chmod(temporary_path, stat.S_IMODE(metadata.st_mode))
        os.replace(temporary_path, path)
    finally:
        if temporary_path and temporary_path.exists():
            temporary_path.unlink()


def _write_swap_fstab(fstab_path: Path, os_id: str, enabled: bool) -> None:
    swap_source = f"/swap/swapfile_{os_id}"
    lines = [
        line
        for line in fstab_path.read_text(encoding="utf-8").splitlines()
        if not line.split() or line.split()[0] != swap_source
    ]
    if enabled:
        lines.append(f"{swap_source}  none  swap  defaults,pri=10  0 0")
    _write_text_atomic(fstab_path, "\n".join(lines) + "\n")


def _resize_one_swapfile(os_id: str, swap_root: Path, fstab_path: Path, size_gib: int) -> None:
    swap_file = swap_root / f"swapfile_{os_id}"
    if swap_file.is_symlink() or (swap_file.exists() and not swap_file.is_file()):
        raise RuntimeError(f"Refusing to modify an unexpected swapfile path: {swap_file}")
    if fstab_path.is_symlink() or not fstab_path.is_file():
        raise RuntimeError(f"Refusing to modify missing or unsafe fstab: {fstab_path}")

    old_active_path = _active_swap_path(swap_file)
    old_size = swap_file.stat().st_size if swap_file.is_file() else None
    if size_gib > 0 and old_size == size_gib * 1024**3:
        _write_swap_fstab(fstab_path, os_id, enabled=True)
        print(f"{os_id}: swapfile is already {size_gib} GiB.")
        return
    if size_gib == 0 and old_size is None:
        _write_swap_fstab(fstab_path, os_id, enabled=False)
        print(f"{os_id}: no swapfile to remove.")
        return

    staged_file = swap_root / f".{swap_file.name}.new.{uuid.uuid4().hex}"
    backup_file = swap_root / f".{swap_file.name}.old.{uuid.uuid4().hex}"
    original_fstab = fstab_path.read_text(encoding="utf-8")
    if size_gib > 0:
        try:
            run(["btrfs", "filesystem", "mkswapfile", "--size", f"{size_gib}g", str(staged_file)])
        except (OSError, subprocess.CalledProcessError):
            staged_file.unlink(missing_ok=True)
            raise

    old_moved = False
    new_moved = False
    old_disabled = False
    new_enabled = False
    try:
        if old_active_path:
            run(["swapoff", old_active_path])
            old_disabled = True
        if swap_file.exists():
            os.replace(swap_file, backup_file)
            old_moved = True
        if size_gib > 0:
            os.replace(staged_file, swap_file)
            new_moved = True
            if old_active_path:
                run(["swapon", old_active_path])
                new_enabled = True
        _write_swap_fstab(fstab_path, os_id, enabled=size_gib > 0)
    except (OSError, subprocess.CalledProcessError) as exc:
        try:
            if new_enabled and old_active_path:
                run(["swapoff", old_active_path])
            if new_moved:
                swap_file.unlink()
            if old_moved:
                os.replace(backup_file, swap_file)
            if old_disabled and old_active_path:
                run(["swapon", old_active_path])
            if fstab_path.read_text(encoding="utf-8") != original_fstab:
                _write_text_atomic(fstab_path, original_fstab)
        except (OSError, subprocess.CalledProcessError) as rollback_exc:
            raise RuntimeError(
                f"Could not resize {os_id}'s swapfile and rollback failed; inspect {swap_root} and {fstab_path}."
            ) from rollback_exc
        raise RuntimeError(f"Could not resize {os_id}'s swapfile; the previous state was restored.") from exc
    finally:
        staged_file.unlink(missing_ok=True)

    if old_moved:
        backup_file.unlink()
    if size_gib:
        print(f"{os_id}: swapfile resized to {size_gib} GiB.")
    else:
        print(f"{os_id}: swapfile removed; zram settings were not changed.")


def resize_swapfiles(size_gib: int | None = None) -> None:
    if size_gib is None:
        response = input("New swapfile size for all installed distros in GiB (0 disables swapfiles): ").strip()
        if not response.isdecimal():
            print("Invalid size; enter a whole number of GiB.")
            return
        size_gib = int(response)
    if size_gib < 0:
        print("Invalid size; enter 0 or a positive whole number of GiB.")
        return

    distro_by_id = {
        distro["id"]: distro for distro in installer.DISTROS.values() if distro["type"] != "android"
    }
    release_markers = {
        "fedora": "etc/fedora-release",
        "debian": "etc/debian_version",
        "alpine": "etc/alpine-release",
    }
    targets = []
    for os_id in list_installed_os_folders():
        distro = distro_by_id.get(os_id)
        root = POOL_MNT / os_id / "@"
        if distro is None or not (root / release_markers[distro["type"]]).is_file():
            continue
        targets.append((os_id, root / "etc" / "fstab"))
    if not targets:
        print("No installed supported Linux distros found.")
        return

    swap_root = POOL_MNT / "shared" / "@swap"
    if swap_root.is_symlink() or not swap_root.is_dir():
        raise RuntimeError(f"Shared Btrfs swap subvolume is missing or unsafe: {swap_root}")

    failures = []
    for os_id, fstab_path in targets:
        try:
            _resize_one_swapfile(os_id, swap_root, fstab_path, size_gib)
        except (OSError, subprocess.CalledProcessError, RuntimeError) as exc:
            print(f"[ERROR] {os_id}: {exc}")
            failures.append(os_id)
    if failures:
        raise RuntimeError(f"Swapfile resize failed for: {', '.join(failures)}")


def main():
    if get_effective_uid() != 0:
        sys.exit("Run this maintenance helper as root.")

    p_efi, p_boot, p_btrfs = find_partitions()
    try:
        args = parse_args()
        mount_pool(p_btrfs)
        if args.action:
            run_maintenance_action(
                args.action,
                p_efi,
                p_boot,
                p_btrfs,
                args.swap_size_gib,
                args.mok_import_dir,
                args.mok_backup_dir,
            )
            return
        while True:
            print("\n=== Multi-Distro Btrfs Rollback & Maintenance Helper ===")
            print("  [1] Inspect Btrfs pool & Snapper snapshots")
            print("  [2] Atomic Snapper rollback (<os_folder>/@)")
            print("  [3] Wipe a single OS (including Android GPT partitions)")
            print("  [4] Detect existing systems, sync rEFInd & register Windows KVM guests")
            print("  [5] Add / Reinstall a single OS into existing pool")
            print("  [6] Enable Alpine Community repositories")
            print("  [7] Install / Enable Snap on Fedora and Debian")
            print("  [8] Install desktop store integrations & RPM Fusion AppStream data")
            print("  [9] Replace Firefox ESR with ExtRepo Firefox on Debian")
            print("  [10] Configure Europe NTP server on installed systems")
            print("  [11] Configure x86 compatibility for this architecture")
            print("  [12] Verify Box64 binfmt support on this system")
            print("  [13] Enable Firefox H.264 playback on Fedora and Debian")
            print("  [14] Set up Distrobox across installed systems")
            print("  [15] Install / Reinstall Android from an image or OTA ZIP")
            print("  [16] Wipe Android and reclaim its disk space")
            print("  [17] Install / repair Nouveau display support")
            print("  [18] Install / repair AMDGPU display support")
            print("  [19] Install / repair Virgl support")
            print("  [20] Install / repair Hyper-V graphics support")
            print("  [21] Resize swapfiles for all installed distros")
            print("  [22] Exit")

            choice = input("Select action: ").strip()
            if choice == "22":
                break
            if not run_maintenance_action(choice, p_efi, p_boot, p_btrfs):
                print("Invalid choice.")
    finally:
        unmount_all()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Manage an existing multi-distro installation")
    parser.add_argument("--action", choices=[str(number) for number in range(1, 22)])
    parser.add_argument("--swap-size-gib", type=non_negative_int, help="Size for action 21; use 0 to disable swapfiles")
    parser.add_argument(
        "--mok-import-dir",
        type=Path,
        help="Import MOK.key/MOK.crt/MOK.der for maintenance actions 4, 5, or 15",
    )
    parser.add_argument(
        "--mok-backup-dir",
        type=Path,
        help="Back up the selected MOK key set for actions 4 (with import), 5, or 15",
    )
    args = parser.parse_args(argv)
    if args.swap_size_gib is not None and args.action != "21":
        parser.error("--swap-size-gib can only be used with --action 21")
    if (args.mok_import_dir is not None or args.mok_backup_dir is not None) and args.action not in ("4", "5", "15"):
        parser.error("MOK options can only be used with maintenance actions 4, 5, or 15")
    if args.mok_backup_dir is not None and args.action == "4" and args.mok_import_dir is None:
        parser.error("--mok-backup-dir with action 4 requires --mok-import-dir")
    return args


def non_negative_int(value: str) -> int:
    try:
        result = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a whole number of GiB") from exc
    if result < 0:
        raise argparse.ArgumentTypeError("must be 0 or a positive number of GiB")
    return result


def run_maintenance_action(
    choice: str,
    p_efi: str,
    p_boot: str,
    p_btrfs: str,
    swap_size_gib: int | None = None,
    mok_import_dir: Path | None = None,
    mok_backup_dir: Path | None = None,
) -> bool:
    if (mok_import_dir is not None or mok_backup_dir is not None) and choice not in ("4", "5", "15"):
        raise ValueError("MOK options can only be used with maintenance actions 4, 5, or 15.")
    if choice == "4" and mok_backup_dir is not None and mok_import_dir is None:
        raise ValueError("A MOK import directory is required when backing up a key during action 4.")
    actions = {
        "1": inspect_layout,
        "2": rollback_os,
        "3": lambda: wipe_single_os(p_efi, p_btrfs),
        "4": lambda: discover_and_register_existing_systems(
            p_efi,
            p_boot,
            p_btrfs,
            mok_import_dir,
            mok_backup_dir,
        ),
        "5": lambda: add_or_reinstall_single_os(p_efi, p_boot, p_btrfs, mok_import_dir, mok_backup_dir),
        "6": enable_alpine_community_repositories,
        "7": install_snapd_for_fedora_debian,
        "8": install_desktop_store_integrations,
        "9": install_firefox_from_extrepo_for_debian,
        "10": configure_europe_ntp,
        "11": configure_x86_multiarch,
        "12": verify_box64_binfmt,
        "13": enable_firefox_h264,
        "14": lambda: setup_distrobox_for_installed_os(p_btrfs),
        "15": lambda: install_or_reinstall_android(
            p_efi,
            p_btrfs,
            mok_import_dir=mok_import_dir,
            mok_backup_dir=mok_backup_dir,
        ),
        "16": lambda: wipe_android(p_efi, p_btrfs),
        "17": install_nouveau_support,
        "18": install_amdgpu_support,
        "19": install_virgl_support,
        "20": install_hyperv_support,
        "21": lambda: resize_swapfiles(swap_size_gib),
    }
    action = actions.get(choice)
    if action is None:
        return False
    action()
    return True


if __name__ == "__main__":
    main()
