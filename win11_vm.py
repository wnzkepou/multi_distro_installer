#!/usr/bin/env python3
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from multiboot_common import VIRTIO_WIN_URL
from multiboot_common import get_effective_uid
from multiboot_common import get_vm_arch_spec as _get_vm_arch_spec
from multiboot_common import run_command as run

LIBVIRT_IMAGES = Path("/var/lib/libvirt/images")
VIRTIO_ISO = LIBVIRT_IMAGES / "virtio-win.iso"
WINDOWS_MOUNT = Path("/mnt/multiboot_windows")
WINDOWS_VERSIONS = {
    "10": {"driver_dir": "w10", "osinfo": "win10"},
    "11": {"driver_dir": "w11", "osinfo": "win11"},
}


def get_vm_arch_spec() -> dict[str, str]:
    try:
        return _get_vm_arch_spec()
    except ValueError as exc:
        sys.exit(f"Error: Unsupported host CPU architecture '{exc}'.")


def build_autounattend_xml(win_arch: str, driver_arch: str, windows_version: str = "11") -> str:
    if windows_version not in WINDOWS_VERSIONS:
        raise ValueError(f"Unsupported Windows version '{windows_version}'")

    driver_dir = WINDOWS_VERSIONS[windows_version]["driver_dir"]
    bypass_checks = ""
    if windows_version == "11":
        bypass_checks = """
      <RunSynchronous>
        <RunSynchronousCommand wcm:action="add">
          <Order>1</Order>
          <Path>reg add HKLM\\SYSTEM\\Setup\\LabConfig /v BypassTPMCheck /t REG_DWORD /d 1 /f</Path>
        </RunSynchronousCommand>
        <RunSynchronousCommand wcm:action="add">
          <Order>2</Order>
          <Path>reg add HKLM\\SYSTEM\\Setup\\LabConfig /v BypassSecureBootCheck /t REG_DWORD /d 1 /f</Path>
        </RunSynchronousCommand>
        <RunSynchronousCommand wcm:action="add">
          <Order>3</Order>
          <Path>reg add HKLM\\SYSTEM\\Setup\\LabConfig /v BypassRAMCheck /t REG_DWORD /d 1 /f</Path>
        </RunSynchronousCommand>
      </RunSynchronous>"""

    return f"""<?xml version="1.0" encoding="utf-8"?>
<unattend xmlns="urn:schemas-microsoft-com:unattend" xmlns:wcm="http://microsoft.com">
  <settings pass="windowsPE">
    <component name="Microsoft-Windows-PnpCustomizationsWinPE" processorArchitecture="{win_arch}" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS">
      <DriverPaths>
        <PathAndCredentials wcm:action="add" wcm:keyValue="1">
          <Path>D:\\vioscsi\\{driver_dir}\\{driver_arch}</Path>
        </PathAndCredentials>
        <PathAndCredentials wcm:action="add" wcm:keyValue="2">
          <Path>E:\\vioscsi\\{driver_dir}\\{driver_arch}</Path>
        </PathAndCredentials>
        <PathAndCredentials wcm:action="add" wcm:keyValue="3">
          <Path>D:\\NetKVM\\{driver_dir}\\{driver_arch}</Path>
        </PathAndCredentials>
        <PathAndCredentials wcm:action="add" wcm:keyValue="4">
          <Path>E:\\NetKVM\\{driver_dir}\\{driver_arch}</Path>
        </PathAndCredentials>
      </DriverPaths>
    </component>
    <component name="Microsoft-Windows-Setup" processorArchitecture="{win_arch}" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS">
{bypass_checks}
      <UserData>
        <AcceptEula>true</AcceptEula>
      </UserData>
    </component>
  </settings>
  <settings pass="oobeSystem">
    <component name="Microsoft-Windows-Shell-Setup" processorArchitecture="{win_arch}" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS">
      <OOBE>
        <HideEULAPage>true</HideEULAPage>
        <HideOnlineAccountScreens>true</HideOnlineAccountScreens>
        <ProtectYourPC>3</ProtectYourPC>
      </OOBE>
    </component>
  </settings>
</unattend>
"""


def locate_uefi_firmware(family: str) -> tuple[Path, Path]:
    """Finds UEFI Secure Boot CODE and VARS templates for arm64 (AAVMF) or amd64 (OVMF)."""
    if family == "arm64":
        candidates = [
            (
                Path("/usr/share/edk2/aarch64/QEMU_EFI-silent-pflash.qcow2"),
                Path("/usr/share/edk2/aarch64/vars-template-pflash.qcow2"),
            ),
            (
                Path("/usr/share/edk2/aarch64/QEMU_EFI-pflash.raw"),
                Path("/usr/share/edk2/aarch64/vars-template-pflash.raw"),
            ),
            (
                Path("/usr/share/AAVMF/AAVMF_CODE.ms.fd"),
                Path("/usr/share/AAVMF/AAVMF_VARS.ms.fd"),
            ),
            (
                Path("/usr/share/AAVMF/AAVMF_CODE.fd"),
                Path("/usr/share/AAVMF/AAVMF_VARS.fd"),
            ),
            (
                Path("/usr/share/edk2/aarch64/QEMU_EFI-pflash.raw"),
                Path("/usr/share/edk2/aarch64/QEMU_VARS-pflash.raw"),
            ),
        ]
    else:
        candidates = [
            (
                Path("/usr/share/edk2/ovmf/OVMF_CODE.secboot.fd"),
                Path("/usr/share/edk2/ovmf/OVMF_VARS.secboot.fd"),
            ),
            (
                Path("/usr/share/edk2/ovmf/OVMF_CODE_4M.secboot.qcow2"),
                Path("/usr/share/edk2/ovmf/OVMF_VARS_4M.secboot.qcow2"),
            ),
            (
                Path("/usr/share/OVMF/OVMF_CODE_4M.ms.fd"),
                Path("/usr/share/OVMF/OVMF_VARS_4M.ms.fd"),
            ),
            (
                Path("/usr/share/OVMF/OVMF_CODE.secboot.fd"),
                Path("/usr/share/OVMF/OVMF_VARS.secboot.fd"),
            ),
            (
                Path("/usr/share/edk2/x64/OVMF_CODE.secboot.4m.fd"),
                Path("/usr/share/edk2/x64/OVMF_VARS.4m.fd"),
            ),
        ]

    for code, vars_tmpl in candidates:
        if code.exists() and vars_tmpl.exists():
            return code, vars_tmpl
    sys.exit(f"Error: UEFI Secure Boot firmware for {family} not found on host.")


def ensure_libvirt_ready():
    if not LIBVIRT_IMAGES.is_dir():
        sys.exit(f"Error: {LIBVIRT_IMAGES} does not exist. Ensure shared/@libvirt is mounted.")

    if shutil.which("systemctl"):
        run(["systemctl", "enable", "--now", "libvirtd"], check=False)
    elif shutil.which("rc-service"):
        run(["rc-service", "libvirtd", "start"], check=False)

    net_info = subprocess.run(["virsh", "net-info", "default"], capture_output=True, text=True)
    if net_info.returncode == 0:
        if "Active:         no" in net_info.stdout:
            run(["virsh", "net-start", "default"], check=False)
        run(["virsh", "net-autostart", "default"], check=False)


def ensure_virtio_win_iso() -> None:
    if VIRTIO_ISO.is_file() and VIRTIO_ISO.stat().st_size > 0:
        return
    if VIRTIO_ISO.exists() and not VIRTIO_ISO.is_file():
        sys.exit(f"Error: Expected a file at the VirtIO ISO path: {VIRTIO_ISO}")

    print("--- Downloading virtio-win.iso into shared/@libvirt ---")
    partial_iso = VIRTIO_ISO.with_name(f"{VIRTIO_ISO.name}.part")
    if partial_iso.is_symlink():
        sys.exit(f"Error: VirtIO partial ISO path must not be a symlink: {partial_iso}")
    run(["curl", "-L", "--fail", "--continue-at", "-", "-o", str(partial_iso), VIRTIO_WIN_URL])
    if not partial_iso.is_file() or partial_iso.stat().st_size == 0:
        raise RuntimeError(f"Download did not produce a non-empty ISO: {VIRTIO_ISO}")
    partial_iso.replace(VIRTIO_ISO)


def build_autounattend_iso(vm_name: str, win_arch: str, driver_arch: str, windows_version: str) -> Path | None:
    iso_tool = shutil.which("xorrisofs") or shutil.which("genisoimage") or shutil.which("mkisofs")
    if not iso_tool:
        print("[WARN] Neither xorrisofs, genisoimage, nor mkisofs found. Skipping autounattend.iso generation.")
        return None

    staging = Path(f"/tmp/{vm_name}_unattend")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    xml_content = build_autounattend_xml(win_arch, driver_arch, windows_version)
    (staging / "autounattend.xml").write_text(xml_content, encoding="utf-8")

    out_iso = LIBVIRT_IMAGES / f"{vm_name}-unattend.iso"
    run([iso_tool, "-J", "-r", "-V", "UNATTEND", "-o", str(out_iso), str(staging)])
    shutil.rmtree(staging, ignore_errors=True)
    return out_iso


def register_existing_vm(vm_name: str):
    xml_backup = LIBVIRT_IMAGES / f"{vm_name}.xml"
    if not xml_backup.exists():
        sys.exit(f"Error: Portable VM definition {xml_backup} not found.")

    ensure_libvirt_ready()

    shared_vars = LIBVIRT_IMAGES / f"{vm_name}_VARS.fd"
    local_nvram_dir = Path("/var/lib/libvirt/qemu/nvram")
    local_nvram_dir.mkdir(parents=True, exist_ok=True)
    local_vars = local_nvram_dir / f"{vm_name}_VARS.fd"
    if shared_vars.exists() and not local_vars.exists():
        shutil.copy2(shared_vars, local_vars)

    run(["virsh", "define", str(xml_backup)])
    print(f"[OK] Registered '{vm_name}' into current host libvirtd from {xml_backup}.")


def _disk_for_partition(device: str) -> str:
    parent = subprocess.check_output(["lsblk", "-no", "PKNAME", device], text=True).strip()
    if not parent:
        raise RuntimeError(f"Unable to resolve the disk containing {device}")
    return f"/dev/{parent}"


def _device_mountpoints(device: str) -> list[str]:
    output = subprocess.check_output(
        ["lsblk", "-J", "-o", "PATH,MOUNTPOINTS", device],
        text=True,
    )
    data = json.loads(output)
    mountpoints: list[str] = []

    def collect(rows: list[dict]) -> None:
        for row in rows:
            mountpoints.extend(mountpoint for mountpoint in row.get("mountpoints") or [] if mountpoint)
            collect(row.get("children") or [])

    collect(data.get("blockdevices", []))
    return mountpoints


def validate_pci_hostdev_addresses(addresses: list[str] | tuple[str, ...] | None) -> list[str]:
    """Validate PCI BDF values and return libvirt-compatible addresses."""
    normalized: list[str] = []
    pattern = re.compile(r"^(?:0000:)?([0-9a-fA-F]{2}):([0-9a-fA-F]{2})\.([0-7])$")
    for address in addresses or []:
        match = pattern.fullmatch(address.strip())
        if not match:
            raise ValueError(
                f"Invalid PCI address '{address}'. Use a BDF such as 0000:03:00.0."
            )
        bus, slot, function = match.groups()
        normalized_address = f"0000:{bus.lower()}:{slot.lower()}.{function}"
        if normalized_address not in normalized:
            normalized.append(normalized_address)
    return normalized


def resolve_windows_block_device(device: str) -> dict[str, str]:
    output = subprocess.check_output(
        ["lsblk", "-J", "-b", "-o", "PATH,TYPE,FSTYPE,PKNAME,SIZE,PTTYPE,MOUNTPOINTS", device],
        text=True,
    )
    rows = json.loads(output).get("blockdevices", [])
    devices: list[dict] = []

    def collect(rows: list[dict]) -> None:
        for row in rows:
            devices.append(row)
            collect(row.get("children") or [])

    collect(rows)
    matching = [
        row
        for row in devices
        if os.path.realpath(str(row.get("path", ""))) == os.path.realpath(device)
    ]
    if len(matching) != 1:
        raise RuntimeError(f"Unable to inspect Windows block device {device}")

    root = matching[0]
    root_type = str(root.get("type", ""))
    if root_type != "disk":
        raise RuntimeError(f"Windows device must be a whole block device, not a partition: {device}")
    if str(root.get("pttype", "")).lower() != "gpt":
        raise RuntimeError(f"Windows block device must use GPT partitioning: {device}")

    disk = str(root.get("path") or device)
    partitions: dict[str, dict] = {}

    def collect_partitions(rows: list[dict]) -> None:
        for row in rows:
            if row.get("type") == "part":
                partitions[str(row.get("path", ""))] = row
            collect_partitions(row.get("children") or [])

    collect_partitions(root.get("children") or [])
    disk_name = Path(disk).name
    for row in devices:
        if (
            row.get("type") == "part"
            and Path(str(row.get("pkname") or "")).name == disk_name
        ):
            partitions[str(row.get("path", ""))] = row

    ntfs_partitions = [
        partition
        for partition in partitions.values()
        if str(partition.get("fstype", "")).lower() in {"ntfs", "ntfs3"}
    ]
    if not ntfs_partitions:
        raise RuntimeError(f"No NTFS Windows partition found on {disk}")
    windows_partition = str(max(ntfs_partitions, key=lambda child: int(child.get("size") or 0)).get("path", ""))

    efi_partitions = [
        partition
        for partition in partitions.values()
        if str(partition.get("fstype", "")).lower() in {"vfat", "fat32"}
    ]
    if not efi_partitions:
        raise RuntimeError(f"No EFI System Partition found on {disk}")
    efi_partition = str(efi_partitions[0].get("path", ""))
    if not efi_partition:
        raise RuntimeError(f"Unable to resolve EFI System Partition on {disk}")

    return {
        "device": windows_partition,
        "disk": disk,
        "efi": efi_partition,
    }


def provision_windows_device_vm(
    vm_name: str,
    windows_device: Path,
    windows_version: str,
    pci_hostdevs: list[str] | tuple[str, ...] | None = None,
) -> bool:
    if windows_version not in WINDOWS_VERSIONS:
        raise ValueError(f"Unsupported Windows version '{windows_version}'")

    device = windows_device.as_posix()
    if not device.startswith("/dev/"):
        raise ValueError(f"Windows block device required, got '{device}'")

    resolved = resolve_windows_block_device(device)
    disk = resolved["disk"]
    mounted = _device_mountpoints(disk)
    if mounted:
        raise RuntimeError(f"Refusing to attach mounted block device {disk}: {', '.join(mounted)}")

    if not shutil.which("virt-install"):
        sys.exit("Error: 'virt-install' not found. Install virt-install / virtinst on this host.")

    existing = subprocess.run(
        ["virsh", "dominfo", vm_name],
        capture_output=True,
        text=True,
        check=False,
    )
    if existing.returncode == 0:
        print(f"[OK] Windows KVM guest '{vm_name}' is already registered.")
        return False

    ensure_libvirt_ready()
    arch = get_vm_arch_spec()
    pci_hostdevs = validate_pci_hostdev_addresses(pci_hostdevs)
    code_fw, vars_tmpl = locate_uefi_firmware(arch["family"])
    shared_vars = LIBVIRT_IMAGES / f"{vm_name}_VARS.fd"
    if shared_vars.exists():
        sys.exit(f"Error: NVRAM file {shared_vars} already exists. Choose a new VM name.")

    shutil.copy2(vars_tmpl, shared_vars)
    boot_arg = f"uefi,loader={code_fw},loader.readonly=yes,loader.type=pflash,nvram={shared_vars}"
    cmd = [
        "virt-install",
        "--name",
        vm_name,
        "--arch",
        arch["libvirt_arch"],
        "--machine",
        arch["machine"],
        "--virt-type",
        "kvm",
        "--cpu",
        "host-passthrough",
        "--vcpus",
        "4",
        "--memory",
        "8192",
        "--boot",
        boot_arg,
        "--tpm",
        f"backend.type=emulator,backend.version=2.0,model={arch['tpm_model']}",
        "--controller",
        "type=scsi,model=virtio-scsi",
        "--disk",
        f"path={disk},format=raw,bus=scsi,cache=none,io=native",
        "--network",
        "network=default,model=virtio",
        "--graphics",
        "spice,listen=127.0.0.1",
        "--video",
        "virtio,accel3d=yes",
        "--channel",
        "spicevmc",
        "--input",
        "type=tablet,bus=usb",
        "--input",
        "type=keyboard,bus=usb",
        "--metadata",
        f"title=Windows {windows_version} ({'NVMe' if disk.startswith('/dev/nvme') else 'block device'})",
        "--osinfo",
        WINDOWS_VERSIONS[windows_version]["osinfo"],
        "--import",
        "--noautoconsole",
    ]
    for pci_address in pci_hostdevs:
        cmd.extend(["--host-device", pci_address])

    print(f"\n=== Importing Windows {windows_version} from {disk} as KVM Guest '{vm_name}' ===")
    try:
        run(cmd)
        xml_dump = subprocess.check_output(["virsh", "dumpxml", vm_name], text=True)
        (LIBVIRT_IMAGES / f"{vm_name}.xml").write_text(xml_dump, encoding="utf-8")
    except Exception:
        shared_vars.unlink(missing_ok=True)
        raise

    print(f"\n=== Windows {windows_version} VM Created ===")
    print(f"  Block Device : {disk} (raw passthrough)")
    print(f"  UEFI NVRAM : {shared_vars}")
    print(f"\nConnect console via: virt-viewer {vm_name}  (or open virt-manager)")
    return True


def provision_windows_vm(
    vm_name: str,
    windows_iso: Path,
    disk_gb: int,
    ram_mb: int,
    vcpus: int,
    windows_version: str = "11",
    pci_hostdevs: list[str] | tuple[str, ...] | None = None,
):
    if windows_version not in WINDOWS_VERSIONS:
        raise ValueError(f"Unsupported Windows version '{windows_version}'")

    arch = get_vm_arch_spec()
    pci_hostdevs = validate_pci_hostdev_addresses(pci_hostdevs)
    if not windows_iso.exists():
        sys.exit(f"Error: Windows {windows_version} ({arch['family']}) ISO not found at {windows_iso}")

    if not shutil.which("virt-install"):
        sys.exit("Error: 'virt-install' not found. Install virt-install / virtinst on this host.")

    ensure_libvirt_ready()

    ensure_virtio_win_iso()

    code_fw, vars_tmpl = locate_uefi_firmware(arch["family"])

    disk_path = LIBVIRT_IMAGES / f"{vm_name}.qcow2"
    shared_vars = LIBVIRT_IMAGES / f"{vm_name}_VARS.fd"

    if disk_path.exists():
        sys.exit(f"Error: Disk image {disk_path} already exists. Use --register-only or choose a new name.")

    shutil.copy2(vars_tmpl, shared_vars)

    print(f"--- Creating {disk_gb}GiB NVMe-tuned qcow2 disk on shared/@libvirt (nodatacow) ---")
    run(
        [
            "qemu-img",
            "create",
            "-f",
            "qcow2",
            "-o",
            "preallocation=metadata,lazy_refcounts=on",
            str(disk_path),
            f"{disk_gb}G",
        ]
    )

    unattend_iso = build_autounattend_iso(vm_name, arch["win_arch"], arch["driver_arch"], windows_version)
    boot_arg = f"uefi,loader={code_fw},loader.readonly=yes,loader.type=pflash,nvram={shared_vars}"

    cmd = [
        "virt-install",
        "--name",
        vm_name,
        "--arch",
        arch["libvirt_arch"],
        "--machine",
        arch["machine"],
        "--virt-type",
        "kvm",
        "--cpu",
        "host-passthrough",
        "--vcpus",
        str(vcpus),
        "--memory",
        str(ram_mb),
        "--boot",
        boot_arg,
        "--tpm",
        f"backend.type=emulator,backend.version=2.0,model={arch['tpm_model']}",
        "--controller",
        "type=scsi,model=virtio-scsi",
        "--disk",
        f"path={disk_path},format=qcow2,bus=scsi,cache=none,io=native,discard=unmap",
        "--disk",
        f"path={windows_iso},device=cdrom,bus=scsi",
        "--disk",
        f"path={VIRTIO_ISO},device=cdrom,bus=scsi",
        "--network",
        "network=default,model=virtio",
        "--graphics",
        "spice,listen=127.0.0.1",
        "--video",
        "virtio,accel3d=yes",
        "--channel",
        "spicevmc",
        "--input",
        "type=tablet,bus=usb",
        "--input",
        "type=keyboard,bus=usb",
        "--metadata",
        f"title=Windows {windows_version}",
        "--osinfo",
        WINDOWS_VERSIONS[windows_version]["osinfo"],
        "--noautoconsole",
    ]
    if unattend_iso and unattend_iso.exists():
        cmd.extend(["--disk", f"path={unattend_iso},device=cdrom,bus=scsi"])
    for pci_address in pci_hostdevs:
        cmd.extend(["--host-device", pci_address])

    print(f"\n=== Provisioning Windows {windows_version} ({arch['family']}) KVM Guest '{vm_name}' ===")
    run(cmd)

    xml_backup = LIBVIRT_IMAGES / f"{vm_name}.xml"
    xml_dump = subprocess.check_output(["virsh", "dumpxml", vm_name], text=True)
    xml_backup.write_text(xml_dump, encoding="utf-8")

    print(f"\n=== Windows {windows_version} ({arch['family']}) VM Created ===")
    print(f"  Disk Image : {disk_path} (shared/@libvirt, nodatacow, discard=unmap)")
    print(f"  UEFI NVRAM : {shared_vars}")
    print(f"  Domain XML : {xml_backup}")
    print(f"\nConnect console via: virt-viewer {vm_name}  (or open virt-manager)")
    print(f"When hopping to another distro, run: sudo ./win11_vm.py --name {vm_name} --register-only")


def main():
    if get_effective_uid() != 0:
        sys.exit("Run this script as root.")

    arch = get_vm_arch_spec()
    parser = argparse.ArgumentParser(
        description="Provision or register a Windows 10/11 (arm64/amd64) KVM guest on shared/@libvirt"
    )
    parser.add_argument(
        "--windows-version",
        choices=tuple(WINDOWS_VERSIONS),
        default="11",
        help="Windows release to provision (default: 11)",
    )
    parser.add_argument("--name", help="VM domain name (default: win<version>-<architecture>)")
    parser.add_argument("--iso", type=Path, help=f"Path to the Windows {arch['family']} installation ISO")
    parser.add_argument(
        "--windows-device",
        type=Path,
        help="Import an existing Windows installation from a whole GPT block device",
    )
    parser.add_argument(
        "--pci-hostdev",
        action="append",
        default=[],
        metavar="0000:03:00.0",
        help="Attach a PCI/PCIe function for managed VFIO passthrough (repeatable)",
    )
    parser.add_argument("--disk-gb", type=int, default=80, help="Virtual NVMe disk size in GiB (default: 80)")
    parser.add_argument("--ram-mb", type=int, default=8192, help="Guest RAM in MiB (default: 8192)")
    parser.add_argument("--vcpus", type=int, default=4, help="Number of host-passthrough vCPUs (default: 4)")
    parser.add_argument(
        "--register-only",
        action="store_true",
        help="Register an existing VM from /var/lib/libvirt/images/.xml into the current host OS",
    )
    args = parser.parse_args()
    if args.name is None:
        args.name = f"win{args.windows_version}-{arch['family']}"

    if args.register_only:
        register_existing_vm(args.name)
    elif args.windows_device:
        provision_windows_device_vm(
            args.name,
            args.windows_device,
            args.windows_version,
            args.pci_hostdev,
        )
    else:
        if not args.iso:
            iso_input = input(f"Enter full path to Windows {args.windows_version} ({arch['family']}) ISO: ").strip()
            args.iso = Path(iso_input)
        provision_windows_vm(
            args.name,
            args.iso,
            args.disk_gb,
            args.ram_mb,
            args.vcpus,
            args.windows_version,
            args.pci_hostdev,
        )


if __name__ == "__main__":
    main()
