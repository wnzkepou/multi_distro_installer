
Multi-Distro Btrfs Installer & KVM Provisioner (arm64 & amd64)

An automated Python installer, maintenance, and virtualization toolkit for building a dual-architecture (arm64/aarch64 and amd64/x86_64) multi-distro system on a single Btrfs storage pool.
Designed for users who frequently switch across Linux distributions (Fedora, Debian, Alpine) and standard libraries (glibc ↔ musl) while keeping source code, OCI containers, and Windows 10/11 KVM virtual machines completely isolated from OS rollbacks and reinstalls.

## Key Features

- Dual-Architecture Support (arm64 & amd64): Automatically detects host CPU architecture (aarch64/arm64 or x86_64/amd64) and configures matching UEFI shims (`shimaa64.efi` / `shimx64.efi`), rEFInd binaries, package architectures, QEMU machine types (`virt` / `q35`), and UEFI VM firmware (`AAVMF` / `OVMF`).
- Automated Preflight & Self-Bootstrapping (`preflight_check`): Validates UEFI boot mode, verifies `btrfs-progs >= 6.1`, auto-installs missing host CLI tools (`debootstrap`, `sbsigntools`, `mokutil`, `efibootmgr`) via `dnf`/`apt-get`, and stages upstream rEFInd (0.14.2) binaries and Btrfs EFI drivers.
- AMDGPU, Nouveau & ROCm: Always installs native AMD firmware and Mesa graphics packages and uses the distro kernel's `amdgpu` driver. Debian also installs `firmware-misc-nonfree`. Nouveau display support is enabled with distro-native `xf86-video-nouveau`/`xserver-xorg-video-nouveau`/`xorg-x11-drv-nouveau` packages where available, `modeset=1`, module loading configuration, and initramfs regeneration. Proprietary NVIDIA and Nouveau drivers are not co-installed. ROCm runtime installation is optional; ROCm development support (HIP compiler and headers, plus available rocBLAS, hipBLAS, MIOpen, FFT, RCCL, and rocRAND libraries) is a suboption. Fedora filters fbdev and ROCm packages by architecture; Debian checks package availability in configured repositories. No custom AMD repository is added. Alpine enables OpenRC's `modules` service at boot and configures `amdgpu` through `/etc/modules-load.d`; Alpine 3.24 currently has no ROCm packages in its configured repositories. The initial user is added to the `video` and `render` groups for GPU device access; group membership takes effect at login.
- Folder-Isolated Btrfs Subvolume Hierarchy: Every Linux OS lives inside its own top-level directory (`<os_id>/@*`) in `subvolid=5`, eliminating cross-distro file collisions while sharing `shared/@projects`, `shared/@containers`, `shared/@libvirt`, and `shared/@swap`.
- Cross-Distro Containers: Installs Podman, Distrobox, and rootless overlay support on Fedora, Debian, and Alpine. Without `--live-root`, `multiboot-distrobox` makes fresh matching release-image containers available for all supported installed OS IDs. `--live-root` can run other installed OS roots with write-through changes, excluding the currently booted OS. Image-based Distrobox containers bind-mount shared `/srv/projects` and keep the default host-home behavior; `--installed-home` optionally uses the selected OS's `@home`.
- Dual Swap: Fresh wipe installs calculate a combined 18% Btrfs swap budget once, while the new filesystem is still empty. Each Linux distro can use up to the smaller of its equal share of that combined budget and the host's physical RAM; additive installs divide the current 18% budget across already-installed and selected Linux distros. The 2 GiB per-distro minimum is retained: if the per-distro cap, remaining aggregate budget, or free space after a 1 GiB reserve cannot fit 2 GiB, that distro proceeds without a swapfile; otherwise the largest whole-GiB size within those limits is created. Swapfiles are created after package installation to leave storage available for OS and post-install package setup, and zram is configured to half of physical `MemTotal` at boot. Interrupted installs release their previously allocated swapfile before retrying package installation. Fedora overrides zram-generator defaults with `zram-size = ram / 2`; Debian sets `PERCENT=50`; Alpine computes half of `/proc/meminfo`'s `MemTotal`.
- End-to-End UEFI Secure Boot: Chains Microsoft-CA-signed shim → locally MOK-signed rEFInd (`grub<arch>.efi`) + MOK-signed `btrfs_<arch>.efi` → signed kernels. Fedora enables akmods with the enrolled MOK key; Debian installs DKMS, build tools, and kernel headers and enables DKMS builds for all installed kernels with MOK signing. Alpine installs AKMS and LTS kernel development files, then signs AKMS modules after kernel rebuilds and before boot; it also re-signs LTS kernel updates through `kernel-hooks`.
- Fedora DNF & RPM Fusion: Configures DNF for up to 10 parallel package downloads and retains its package cache. Enables the official RPM Fusion free/nonfree repositories and installs their AppStream metadata so GNOME Software and Discover can display repository apps.
- Microsoft fonts: Before disk setup, choose to install Microsoft fonts (which requires accepting Microsoft's EULA) or use open-source alternatives only. The installer uses the appropriate installation method for each distribution without asking you to choose by distro. Caladea/Carlito substitute for Cambria/Calibri where packaged; Alpine uses Noto Serif for Cambria and Carlito for Calibri. If Fedora repositories or font-download servers are unavailable, installation continues with a warning and without Microsoft fonts.
- Automated Snapper Baseline & Rollbacks: Fedora and Debian initialize Snapper (`root` config) mapped to `<os_id>/@snapshots` and capture an immediate clean baseline; Fedora also adds DNF5 transaction hooks. Alpine 3.24 does not package Snapper, so its `@snapshots` subvolume remains empty.
- etckeeper: Installs and initializes Git-backed `/etc` history on Fedora, Debian, and Alpine. Private MOK and akmods signing keys are excluded from the current index and future etckeeper commits. Fedora's DNF5 plugin and Debian/APK package hooks track package changes; systemd's daily timer is enabled on Fedora and Debian, and Alpine's daily cron job is enabled through OpenRC.
- UTF-8 locale: Sets `C.UTF-8` as the default locale on Fedora, Debian, and Alpine; Debian package operations also use `C.UTF-8` in the chroot.
- Debian APT Sources: Enables `main`, `contrib`, `non-free`, and `non-free-firmware` for Debian package and security repositories in every install.
- Flatpak & Flathub: Installs Flatpak on Fedora, Debian, and Alpine, and enables the system-wide Flathub remote for each installation.
- Snap: Installs `snapd`, enables `snapd.socket`, and configures the `/snap` classic path on Fedora and Debian; maintenance can apply this to existing systems.
- Desktop Software Stores: Selects GNOME Software or Plasma Discover per desktop, with Flatpak/Snap backends where packaged. Fedora's GNOME Software build includes Flatpak support but does not package its Snap plugin. Chrooted commands temporarily use the host DNS resolver; if Flathub is still unreachable, the installer warns and continues without registering the remote.
- VMware Fusion guests: Debian installs `open-vm-tools` and `open-vm-tools-desktop`; Alpine installs `open-vm-tools`, its OpenRC service, and `open-vm-tools-gtk` when available. These packages provide VMware guest integration, including desktop clipboard and display support where supported by the session.
- Debian Firefox: Enables ExtRepo's `contrib` and `non-free` policies in `/etc/extrepo/config.yaml`, then enables the Mozilla repository and installs its `firefox` package on both Debian desktop variants, replacing `firefox-esr`; maintenance can apply the change to existing Debian systems.
- Firefox H.264 playback: Installs RPM Fusion's full `ffmpeg` build on Fedora (swapping `ffmpeg-free` when present) and Debian's `ffmpeg` package. If Fedora repositories are unreachable, installation continues with a warning and without full H.264 support; maintenance action 13 can retry later. Alpine does not include Firefox in this installer. Maintenance can configure existing Fedora and Debian systems.
- Alpine Network: Configures `eth0` for DHCP and enables OpenRC networking at boot so installed Alpine systems have network connectivity.
- Zsh, Zinit & Starship: Installs and configures a fast Zsh setup for the initial user on Fedora, Debian, and Alpine, with setup steps for macOS and MSYS2.
- NTP: Configures Chrony to use `europe.pool.ntp.org` on Fedora, Debian, and Alpine, and enables it at boot; maintenance can update existing systems.
- Nouveau maintenance: Maintenance action 17 installs or repairs distro-native Nouveau display support across every detected Fedora, Debian, and Alpine system.
- AMDGPU maintenance: Maintenance action 18 installs or repairs distro-native AMDGPU firmware, Mesa, module loading, and initramfs support across every detected Fedora, Debian, and Alpine system.
- Virgl maintenance: Maintenance action 19 installs or repairs distro-native Virgl renderer, VirtIO GPU, and SPICE agent support across every detected Fedora, Debian, and Alpine system. KVM Windows guests use the VirtIO video model with accelerated 3D enabled.
- Hyper-V graphics maintenance: Maintenance action 20 installs or repairs Hyper-V guest display, framebuffer, integration-daemon, and module support across every detected Fedora, Debian, and Alpine system where distro packages are available.
- x86 Compatibility on arm64: Checks the target architecture in APT/DNF/APK before installing Box64; builds upstream Box64 v0.4.6 only when the configured native repositories lack an arm64/aarch64 package. Alpine installs `linux-headers` and the `musl-obstack-dev`, `musl-fts-dev`, and `libucontext-dev` interfaces required by Box64's musl build. It supplies compatibility for Box64's glibc-only rwlock-kind and resolver-state APIs, using musl's process-global resolver where per-state resolver calls are unavailable; Box64's asynchronous `getaddrinfo_a` wrapper reports `EAI_SYSTEM`/`ENOSYS` because musl has no corresponding API. Registers Box64's x86_64 and Box32's i386 ELF handlers with systemd-binfmt on Debian/Fedora, and OpenRC on Alpine. A boot-time smoke test executes minimal x86_64 and i386 ELF programs through binfmt and reports failures in the system journal/OpenRC startup log; maintenance can rerun the test. Debian additionally enables `amd64`, `i386`, and `armhf`, installs available compatibility libraries only when their arm64 counterparts are installed, and builds Box86 from a pinned upstream revision. Fedora uses Box64's built-in Box32 for 32-bit x86; its x86_64/i686 libraries are installed only when both available for that architecture and matched by installed aarch64 packages. Alpine's APK single-architecture model prevents installing foreign x86 compatibility packages. Box86's ARMhf userspace requirement is handled on Debian; Fedora and Alpine use Box32 instead.
- amd64 Multiarch: Enables Debian's `i386` architecture and installs common C/C++, compression, terminal, X11/OpenGL, audio, and font compatibility libraries only when their amd64 counterparts are installed; Fedora applies the same check for `i686` packages. Alpine is skipped.
- Alpine Community Repository: Enables the Community repository before package installation for both Alpine variants.
- Alpine virtual consoles: Installs Terminus fonts and kbd tools, enables UTF-8 mode through kbd's OpenRC `loadkeys` service, and loads `ter-v16n.psf.gz` at boot.
- Alpine Sway: Installs PAM-enabled `shadow-login` so TTY autologin opens a PAM session through `elogind`, which sets `XDG_RUNTIME_DIR` for Sway and its Wayland clients. Maintenance rEFInd sync installs `shadow-login` on existing Alpine Sway systems.
- Alpine XFCE: Installs X.Org, LightDM's OpenRC service, `elogind`, D-Bus, libinput, Mesa Gallium/EGL/GL support, Polkit, and DejaVu fonts. It normalizes the mkinitfs Btrfs/KMS/NVMe/USB feature set, loads common GPU modules, configures LightDM as the display manager, enables all required OpenRC services, regenerates `initramfs-lts`, and re-signs the Alpine kernel. Maintenance rEFInd sync reapplies this boot/graphics fix to existing Alpine XFCE installations.
- Alpine Kernel Updates: Installs `kernel-hooks` and signs updated LTS kernels with the enrolled MOK; maintenance can recover an enrolled MOK from the installer cache or another installed distro and repair an unsigned kernel. It omits Alpine's Secure Boot menu entry rather than signing with a key that is not enrolled.
- Android as an install target: Select Android alongside Fedora, Debian, and Alpine during fresh installation. Supply a compatible LineageOS/AOSP image directory, fastboot ZIP, OTA ZIP, or tar archive before the target disk is changed. Android uses dedicated GPT partitions carved from the Btrfs pool (not a Linux subvolume); its architecture-matched UEFI-stub kernel is MOK-signed and added to rEFInd. Android can also be added, reinstalled, or wiped from maintenance. This direct EFI-kernel boot path does not provide U-Boot-managed A/B slot switching.
- Cross-Distro Windows 10/11 KVM Provisioning (`win11_vm.py`): Provisions NVMe-tuned qcow2 disks (`nodatacow`, `discard='unmap'`, `io='native'`) with UEFI Secure Boot (`AAVMF` / `OVMF`), virtual TPM 2.0 (`swtpm`), `virtio-win.iso`, and unattended `autounattend.xml` driver injection inside `shared/@libvirt`—re-attachable across any booted distro in one command.
- WSL2 Multi-Distro Storage (`wsl_multi_distro_installer.py`): Imports Fedora, Debian, and Alpine rootfs archives into separate ext4 VHDX instances, creates shared projects/containers/libvirt VHDX disks, and configures WSL startup, bind mounts, and a UID/GID 1000 user. It does not use bare-metal GPT, rEFInd, MOK, Btrfs, or kernel-signing components.
- WSA-Next Android sibling (`wsa_vhdx_packager.py` / `wsa_host_orchestrator.py`): Packages WSA-compatible AOSP partitions into cached dynamic VHDX files and zstd streams, serves them over localhost with HTTP Range support, and delegates installation/lifecycle operations to a self-built WSA-Next.exe. Android is intentionally not imported as a Linux WSL distribution.
- Android ABI & native-bridge tooling (`android_abi.py` / `android_image.py`): Inspects `build.prop` in unpacked trees, ZIPs, and tar archives without extracting images, warns when ARM APKs cannot run on x86_64 (or x86 APKs on arm64), and injects `libndk_translation`/`libhoudini` into ext4 or EROFS system images through swappable patcher strategies. Shared magic-byte detection, sparse decoding, hashing, and `lpmake` construction keep the bare-metal and WSA flows on one implementation. See [`android_wsl_refine.plan.md`](./android_wsl_refine.plan.md) for the design record.
- APK ABI sanitizer (`apk_abi_helper.py`): Classifies APK native ABIs, strips unused `lib/x86*` entries for arm64 hosts, re-aligns/re-signs with an auto-generated PKCS12 debug keystore, and optionally installs the result with `adb`. Exposed as the `apk-sanitize` subcommand.
- PyQt6 desktop GUI (`gui/`): Provides an OS-aware fresh installer, maintenance shortcuts, Windows 10/11 KVM controls, and WSL/WSA controls. It runs privileged backend scripts through `pkexec` on Linux, streams logs/progress, and writes temporary 0600 JSON specifications that the backend deletes after loading.

## Supported Target Operating Systems (arm64 & amd64)

| ID | Distribution | Desktop / Compositor | Init / libc | Display Manager Subvolume |
| :--- | :--- | :--- | :--- | :--- |
| `fedora_kde` | Fedora KDE | KDE Plasma | `systemd` / `glibc` | `fedora_kde/@sddm` |
| `fedora_gnome` | Fedora GNOME | GNOME Workstation | `systemd` / `glibc` | `fedora_gnome/@gdm` |
| `debian_gnome` | Debian GNOME | GNOME | `systemd` / `glibc` | `debian_gnome/@gdm3` |
| `debian_kde` | Debian KDE | KDE Plasma | `systemd` / `glibc` | `debian_kde/@sddm` |
| `alpine_xfce` | Alpine Linux | XFCE4 | `OpenRC` / `musl` | *(Root-contained)* |
| `alpine_sway` | Alpine Linux | Sway (Wayland + `seatd`/`elogind`) | `OpenRC` / `musl` | *(TTY / `seatd`)* |
| `android_aosp` | Android (AOSP / LineageOS) | Android UI | Android | Dedicated GPT partitions |

## Disk Partition & Btrfs Subvolume Architecture

### GPT Partition Table

| Partition | Size | Filesystem | Label | Mount Point / Purpose |
| :--- | :--- | :--- | :--- | :--- |
| Part 1 | `1024 MiB` | `FAT32` (ESP) | `EFI` | `/boot/efi` — Shared UEFI System Partition (`shim`, `rEFInd`, `MOK.der`) |
| Part 2 | `4 GiB` | `ext4` | `FEDORA_BOOT` | `/boot` — Dedicated boot partition for Fedora |
| Part 3 | `Remainder` | `Btrfs` | `MULTIBOOT_POOL` | Main Btrfs pool (`subvolid=5`) hosting `shared/` and `<os_id>/` folders |

### Btrfs Pool Layout (`subvolid=5`)

```text
MULTIBOOT_POOL (subvolid=5)
├── shared/
│   ├── @projects              -> /srv/projects (symlinked to ~/Projects, UID/GID 1000)
│   ├── @containers            -> /var/lib/containers (rootful OCI image storage)
│   ├── @libvirt               -> /var/lib/libvirt/images (nodatacow, VM disks + on-demand virtio-win.iso)
│   └── @swap                  -> /swap (nodatacow, holds per-distro swapfile_<os_id>)
├── fedora_kde/
│   ├── @                      -> /
│   ├── @home                  -> /home (isolated glibc/desktop dotfiles)
│   ├── @snapshots             -> /.snapshots
│   ├── @var_log               -> /var/log
│   ├── @var_cache             -> /var/cache
│   ├── @var_tmp               -> /var/tmp
│   └── @sddm                  -> /var/lib/sddm
├── debian_gnome/
│   └── (@, @home, @snapshots, @var_log, @var_cache, @var_tmp, @gdm3)
└── alpine_sway/
    └── (@, @home, @snapshots, @var_log, @var_cache, @var_tmp)
```

> Why isolate `@home` per distro? Sharing `/home` between `glibc` distros (Fedora, Debian) and `musl` distros (Alpine) causes compiled language caches (`~/.cargo`, `~/.npm`, Python `venv`) to fail with binary incompatibility errors. Isolating `<os_id>/@home` while mounting `shared/@projects` inside each OS gives you clean builds everywhere.

### Cross-Distro Distrobox Containers

Use the launcher from any installed OS to list and enter containers for other OS IDs in the pool:

```bash
multiboot-distrobox list
multiboot-distrobox list --live-root
multiboot-distrobox enter <any-installed-os-id>
multiboot-distrobox enter <other-installed-os-id> --live-root
multiboot-distrobox enter <any-installed-os-id> --installed-home -- sh -l
multiboot-distrobox remove debian_gnome
```

Without `--live-root`, `list` and `enter` support all installed supported OS IDs, including the currently booted OS. The launcher selects each target's matching Fedora, Debian, or Alpine release image; the container persists independently of the installed OS root. Distrobox uses its standard host-home integration; add `--installed-home` before `--` to use the selected OS's initial user's `@home` subvolume as the container home. This supports non-1000 UIDs when the target and host user UIDs match, as required for rootless write access. Shared `/srv/projects` is mounted read-write.

`list --live-root` scans and lists other installed supported roots; the currently booted OS is excluded, and `enter <current-os-id> --live-root` is rejected. `enter <other-os-id> --live-root` uses rootful Podman directly against that installed `<os_id>/@` root and mounts its separate home, snapshots, log, cache, and temporary subvolumes plus shared projects. This is not Distrobox: it runs a root shell, shares the host kernel, and file/package changes write through to the installed OS immediately. SELinux labeling is disabled for this mode to allow the installed files to be accessed. Use it only when you intend to make root-level changes to that OS, and do not run untrusted commands in it. The separate boot and EFI partitions are not mounted, so do not update kernels or bootloaders from this mode. It does not mount shared container storage, VM images, or swap. `remove <os-id>` also stops and removes any active live-root session.

## Prerequisites & Live Environment

- Recommended Live ISO: Boot from a Fedora Workstation or KDE Live ISO (aarch64 or x86_64) in UEFI mode. Fedora Live works with UEFI Secure Boot enabled out of the box and includes `dnf5` and `btrfs-progs >= 6.1`.
- Fedora bootstrap seeds root account files for RPM lookup, then uses the live host's DNF configuration and repositories so the installed Fedora release follows the live environment's configured release.
- The rEFInd archive is cached under `/var/tmp/multiboot_installer_cache` so it remains available if the install fails or the Live ISO's RAM-backed `/tmp` is full. `virtio-win.iso` is downloaded just in time when a Windows 10/11 KVM guest is provisioned, not during Linux or OS maintenance setup. Alpine's minirootfs archive and all large Fedora, Debian, and Alpine package caches are kept on target storage in `shared/@libvirt/.multiboot_installer_cache`. A full-disk install wipes that target-side cache; single-OS maintenance reinstalls can reuse it.
- Automatic Dependency Resolution: `preflight_check()` automatically detects your architecture, checks UEFI mode, installs missing host CLI tools (`debootstrap`, `sbsigntools`, `mokutil`, `efibootmgr`, `gdisk`, `parted`, `dosfstools`, `e2fsprogs`), and stages upstream rEFInd (0.14.2) before touching any disk.
- Verified Upstream Sources: The installer downloads the official direct URLs for rEFInd 0.14.2 from SourceForge and the stable `virtio-win.iso` from Fedora People, so the bootstrapper and VM helper match the actual upstream artifacts they claim to fetch.

## Usage Guide

### 1. Fresh Multi-Distro Installation

```bash
sudo ./multi_distro_installer.py
```

1. Preflight Check: Validates arm64/amd64 UEFI mode and resolves missing dependencies.
2. Target Block Device: Enter your drive (e.g., `/dev/nvme0n1`). Stale mounts under `/mnt/multiboot_target` are unmounted first; partitions mounted elsewhere or in active swap cause the installer to stop safely.
3. Target OS Selection: Enter comma-separated numbers of the systems to deploy. When Android is selected, provide its local image directory or archive and userdata size before confirming the disk wipe.
4. Downloads: Linux distro downloads reuse cached files and fetch missing files automatically.
5. Initial User: For Linux installations, enforces `UID 1000` / `GID 1000` and sets initial user, root, and (when needed) MOK enrollment passwords. The GUI also offers an MOK import directory and an optional backup directory. The CLI prompts for these paths unless supplied with `--mok-import-dir` and `--mok-backup-dir`. Android-only installs prompt for the MOK enrollment password; Android's first-run wizard handles its user setup.

### Add Systems to an Existing Fedora or Multi-Distro Btrfs Pool

Select **Add systems to existing Btrfs pool** in the GUI, or run the CLI with:

```bash
sudo ./multi_distro_installer.py --add-to-existing
```

This mode supports adding Fedora, Debian, and Alpine to a supported existing Fedora or Multi-Distro Installer Btrfs pool. It detects the EFI, `/boot`, and Btrfs partitions and adds new Btrfs subvolumes without formatting or moving existing partitions. The pool can contain a Fedora installation or an installer-managed distro root such as `debian_gnome/@` or `alpine_xfce/@`. When one existing pool is detected, the console prompts with its disk as the default and defaults the installation mode to Add; the GUI selects the same disk and mode. Multiple detected pools require an explicit disk choice. The Btrfs partition is extended only when it is unmounted and directly adjacent unallocated space follows it; otherwise the existing filesystem is used as-is. Existing data and subvolumes are preserved. Fedora targets may add or update kernel files on the shared `/boot` partition. The installer adds a rEFInd menu entry while retaining installer-managed entries. Existing installed system IDs are not overwritten; the GUI inspects the selected pool read-only and disables already-installed targets. If that inspection fails, target choices stay disabled. Recognizable incomplete installer subvolume trees can still be resumed after a failed bootstrap. Android is not available in this mode because it requires new GPT partitions.

#### MOK keys in additive installs

The installer can import a directory containing the key set `MOK.key`, `MOK.crt`, and `MOK.der`. It validates the certificate encoding and confirms the private key matches the certificate before making disk changes. The import source is left unchanged. Without an import, it prefers a complete key set in `/tmp/multiboot_installer_cache/mok`, then reuses `/etc/secureboot-mok` from the currently running OS, and generates a key only if neither source exists. It does not search existing Btrfs roots automatically.

The GUI provides Import MOK and Backup Selected MOK folder pickers. For CLI or config-driven installs, use:

```bash
sudo ./multi_distro_installer.py --add-to-existing \
  --mok-import-dir /path/to/mok-key-set \
  --mok-backup-dir /path/to/backups
```

The backup directory must already exist. A backup is saved in a new `MOK-<certificate-sha256>` subdirectory with directory mode `0700` and private-key mode `0600`; an existing backup is never overwritten. The selected key set is copied into each new Linux root with its private key restricted to `0600`.

During Add, the installer compares the selected certificate with the installed distro MOK certificates and the shared rEFInd MOK marker. If an installed distro uses a different key, it leaves installed roots and existing MOK-signed shared EFI files unchanged, and skips the automatic maintenance sync that could otherwise rewrite files or sign an existing Alpine kernel. The new distro uses the selected key. Fedora kernel/initrd copies use per-distro EFI subdirectories in Add mode to avoid replacing another install's boot files. The selected certificate is still queued for enrollment when needed, and an existing rEFInd menu is retained and extended.

Before requesting enrollment, the installer checks whether the selected certificate is already enrolled. If it is, it skips the enrollment request and the GUI disables the MOK enrollment-password field. Otherwise, enter a temporary password: MokManager asks for it on reboot to confirm enrollment. If the enrollment check cannot be completed, the GUI leaves the field enabled.

### 2. WSL2 Multi-Distro Installation

Run from an elevated Windows PowerShell or terminal with WSL2 and Hyper-V PowerShell tools enabled:

```powershell
python .\wsl_multi_distro_installer.py `
  --root D:\WSL `
  --distro fedora_kde `
  --distro debian_gnome `
  --rootfs fedora_kde=D:\rootfs\fedora.tar `
  --rootfs debian_gnome=D:\rootfs\debian.tar `
  --username dev
```

Each selected distribution is imported from a local rootfs tar into its own ext4 VHDX. Shared projects, containers, and libvirt disks are created as dynamically expanding VHDX files and bind-mounted at `/srv/projects`, `/var/lib/containers`, and `/var/lib/libvirt/images`. The installer requires a helper WSL distribution to format newly created disks and registers a highest-privilege logon task to reattach shared disks after WSL shutdown. Use `wsl_maint.py list`, `export`, `mount`, `unmount`, and `remove` for ongoing management.

To provision Android alongside Linux WSL distributions, add `--distro android_aosp`, `--helper-distro <existing-distro>`, `--android-source <AOSP-output-directory>`, and `--wsa-next-exe <self-built-WSA-Next.exe>`. The helper WSL distribution packages `system`, `system_ext`, `product`, and optional `vendor` images; the Windows host serves the resulting manifest locally and invokes WSA-Next. Custom unsigned releases require a self-built WSA-Next executable. Generic bare-metal Android images are not assumed to be WSA-compatible.

```powershell
python .\wsl_multi_distro_installer.py `
  --root D:\WSL `
  --helper-distro Debian `
  --distro fedora_kde `
  --distro android_aosp `
  --rootfs fedora_kde=D:\rootfs\fedora.tar `
  --android-source D:\aosp\out\target\product\wsa_x86_64 `
  --wsa-next-exe D:\src\wsa-next\bin\WSA-Next.exe `
  --username dev
```

Add `--native-bridge <dir>` to inject a `libndk_translation`/`libhoudini` overlay into the `system` image while packaging, and `--strict-abi` to abort when the source declares ABIs without cross-architecture translation. The generated `manifest.json` records an `abi` section (ABI list, active bridge, and warnings). The same options exist on `wsa_vhdx_packager.py` directly.

### 3. Android ABI & APK Tooling

Inspect an Android root, fastboot ZIP, or tar archive without extracting multi-gigabyte images:

```bash
python -c "from android_abi import inspect_android_source; print(inspect_android_source(__import__('pathlib').Path('lineage.zip'), 'x86_64'))"
```

Sanitize an APK that only ships `lib/x86*` libraries so it installs on arm64 hosts:

```powershell
python .\wsl_maint.py apk-sanitize .\app.apk
python .\wsl_maint.py apk-sanitize .\app.apk --strip-x86 --adb-install --adb-serial 127.0.0.1:58526
```

`--strip-x86` requires `zipalign` and `apksigner`; a PKCS12 debug keystore is generated with `keytool` on first use. EROFS image patching requires `erofs-utils` (`fsck.erofs`, `mkfs.erofs`) and is checked only when an EROFS image is actually patched.

### 4. Desktop GUI

Install the optional interface and launch it from the repository root:

```bash
python -m pip install ".[gui]"
python -m gui.app
```

The GUI uses `pkexec` for privileged Linux actions and an OS-aware navigation set: fresh or additive Fedora-Btrfs installs/maintenance/KVM on Linux, and WSL/WSA on Windows.

Launch the GUI from the installer CLI with:

```bash
sudo ./multi_distro_installer.py --gui
```

Before starting the interface, `--gui` prepares the installer cache and runs the host preflight so missing non-GUI tools and rEFInd assets are resolved first. It also synchronizes existing Linux, Android, Windows 10/11, and prominent external Linux EFI boot entries. The target block-device dropdown marks existing Fedora or Multi-Distro Btrfs pools and preselects the pool and additive mode when exactly one is available. If multiple pools are available, the disk selection is left blank to require an explicit choice. Disks that contain an installed Windows system have a red background and a `WINDOWS` or `WINDOWS 10/11` label. If PyQt6 is then missing, the command asks for confirmation before installing the system PyQt6 package (`python3-pyqt6` with `dnf` or `apt-get`). This avoids requiring `pip` in the system Python.

### Zsh, Zinit & Starship

Each installed Fedora, Debian, and Alpine system installs Zsh, Git, and curl, and sets the initial user's login shell to Zsh. Debian and Alpine install Starship from their native package repositories; Fedora x86_64 installs the pinned, SHA-256-verified upstream binary because Starship is not available in Fedora 45's repositories. On other Fedora architectures, Starship remains optional and the prompt configuration falls back to the regular shell prompt. Git's global `init.defaultBranch` is set to `main` for both root and the initial user. Debian installs `bash-completion` and `command-not-found`; Fedora installs `bash-completion` and `PackageKit-command-not-found`; Alpine installs `bash-completion` and `command-not-found`, whose hook supports BusyBox `ash`. These packages do not change the default shell; Alpine's `bash-completion` is for Bash sessions, while `ash` is provided by BusyBox. Alpine also installs `shadow` and `ncurses`; Fedora installs `util-linux-user`.

The installer copies the portable [`config/zsh/.zshrc`](./config/zsh/.zshrc) and [`config/zsh/starship.toml`](./config/zsh/starship.toml) into the initial user's home directory. Zinit manages syntax highlighting, completions, and autosuggestions; it and its plugins are downloaded the first time Zsh starts, so the first interactive shell needs network access.

For Windows MSYS2, use the UCRT64 terminal:

```bash
pacman -Syu
pacman -S --noconfirm zsh git curl mingw-w64-ucrt-x86_64-starship
cp config/zsh/.zshrc ~/.zshrc
mkdir -p ~/.config
cp config/zsh/starship.toml ~/.config/starship.toml
```

Set the MSYS2 shortcut target to end with `-shell zsh` to launch Zsh by default. Alternatively, add `exec zsh` to `~/.bashrc`.

On macOS, install the packages and copy the same portable config:

```bash
brew install zsh git starship
cp config/zsh/.zshrc ~/.zshrc
mkdir -p ~/.config
cp config/zsh/starship.toml ~/.config/starship.toml
chsh -s "$(command -v zsh)"
```

Log out and back in for the macOS login-shell change to take effect.

### 2. First-Boot Secure Boot MOK Enrollment

1. Reboot into your target drive.
2. If the selected certificate was not already enrolled, `shim<arch>.efi` launches MokManager (blue UEFI screen).
3. Select `Enroll MOK` → `Continue` → `Yes`, enter the temporary MOK enrollment password, and reboot. If no enrollment was queued because the certificate is already enrolled, continue booting without this step.
4. rEFInd will boot under full UEFI Secure Boot with menu entries for all installed systems.

### 4. Maintenance, Snapper Rollbacks & Single-OS Management

Run `multiboot_maint.py` from any booted distro or from a Live USB:

```bash
sudo ./multiboot_maint.py
```

Resize swapfiles for every installed Linux distro to the same size in GiB with `sudo ./multiboot_maint.py --action 21 --swap-size-gib 16`. Use `0` to remove swapfiles; zram settings are left unchanged. Active swap is temporarily disabled and re-enabled during replacement.

Maintenance actions that sign boot files can import the same validated key set. Action 4 uses it for Alpine kernel signing and updates the Alpine roots being signed; actions 5 and 15 use it for the selected reinstall. When paths are omitted in the interactive menu, actions 5 and 15 offer optional import/backup prompts.

```bash
sudo ./multiboot_maint.py --action 4 --mok-import-dir /path/to/mok-key-set
sudo ./multiboot_maint.py --action 4 --mok-import-dir /path/to/mok-key-set --mok-backup-dir /path/to/backups
sudo ./multiboot_maint.py --action 5 --mok-import-dir /path/to/mok-key-set --mok-backup-dir /path/to/backups
sudo ./multiboot_maint.py --action 15 --mok-import-dir /path/to/mok-key-set
```

1. Inspect Pool & Snapshots: Lists `shared/` and `<os_id>/` subvolumes, marks the currently booted OS, and shows Snapper snapshot IDs when available (Fedora and Debian).
2. Atomic Snapper Rollback: Moves `<os_id>/@` aside to `@_pre_rollback_<timestamp>` and snapshots your chosen Fedora or Debian Snapper ID into `<os_id>/@`.
3. Wipe Single OS: Deletes all snapshots, subvolumes, swapfile, and rEFInd stanza for one Linux OS, or removes Android GPT partitions and reclaims their space; shared data remains untouched.
4. Detect Existing Systems & Sync rEFInd: Discovers Linux systems in the pool, Android partitions, portable Windows 10/11 guests, and UEFI boot loaders on all GPT block devices, including the installer target disk. Prominent EFI vendors such as Ubuntu, Debian, Fedora, openSUSE, Arch, Manjaro, Linux Mint, Pop!_OS, Rocky, AlmaLinux, and NixOS receive specific menu labels. Installer-managed Fedora, Debian, and Alpine entries use distro-specific logos instead of rEFInd's generic Linux penguin. It adds Linux/Android/Windows/other-OS entries to `refind.conf`, and imports every detected Windows disk as a raw whole-disk KVM guest. Unknown Windows releases use the Windows 11 KVM profile. NVMe devices retain native-I/O optimizations; mounted disks are refused.
5. Add / Reinstall Single OS: Deploys a new Linux distro folder, or installs/reinstalls Android using the selected image source. The console prompts for optional MOK import and backup directories before replacing a Linux root. `--mok-import-dir` and `--mok-backup-dir` can provide these paths non-interactively.
6. Enable Alpine Community Repositories: Updates the repository configuration and package indexes for every installed Alpine system.
7. Install / Enable Snap: Installs `snapd` and enables `snapd.socket` for all installed Fedora and Debian systems.
8. Install Desktop Store Integrations: Installs the selected GNOME Software or Plasma Discover package and available Snap/Flatpak backends; for Fedora, also installs RPM Fusion AppStream metadata.
9. Replace Firefox ESR with ExtRepo Firefox: Enables the `contrib` and `non-free` ExtRepo policies and Mozilla source, installs `firefox`, and removes `firefox-esr` for every installed Debian system.
10. Configure Europe NTP server: Installs/enables Chrony and sets `europe.pool.ntp.org` on every installed supported system.
11. Configure x86 compatibility for this architecture: Enables Debian `i386` with native-package filtering on amd64; on arm64 it configures Box64, binfmt, Debian Box86/foreign architectures, and available matching compatibility libraries. Alpine cannot install foreign-architecture packages.
12. Verify Box64 binfmt support on this system: Executes minimal x86_64 and 32-bit x86 ELF smoke tests through the active kernel handlers; run after rebooting into a configured arm64 system.
13. Enable Firefox H.264 playback: Installs Fedora's RPM Fusion `ffmpeg` or Debian's `ffmpeg` package on existing installations. Fedora reports a warning and continues if the repositories are unreachable.
14. Set up Distrobox: Installs Podman and Distrobox and configures the cross-OS launcher for each installed Fedora, Debian, and Alpine system.
15. Install / Reinstall Android: Select a directory containing `boot.img` and `super.img` (optionally under `IMAGES/`), a fastboot ZIP, OTA ZIP, or tar archive; choose userdata size and confirm replacement if Android partitions already exist. Supply `--mok-import-dir` and optionally `--mok-backup-dir` to select/backup the key used to sign Android boot images. Android provisioning requires `mkfs.f2fs`, `mkfs.ext4`, `sgdisk`, `btrfs`, `partprobe`, `udevadm`, `lsblk`, `blockdev`, `dd`, `sbsign`, `sbverify`, `mokutil`, `openssl`, `mount`, and `umount`; sources containing `payload.bin` also require `lpmake`, while sparse `super.img` files require `simg2img`.
16. Wipe Android: Removes Android GPT partitions and expands `MULTIBOOT_POOL` to reclaim the space.
17. Install / Repair Nouveau Display Support: Installs or repairs Nouveau support on all compatible installed Linux systems.
18. Install / Repair AMDGPU Display Support: Installs or repairs AMDGPU firmware and Mesa support on all compatible installed Linux systems.
19. Install / Repair Virgl Support: Installs or repairs Virgl support on installed Linux systems.
20. Install / Repair Hyper-V Graphics Support: Installs or repairs Hyper-V display support on installed Linux systems.
21. Resize Swapfiles: Applies one size in GiB to all installed Linux distros. Enter `0` to remove their swapfiles and `fstab` entries; zram configuration is not changed. If a swapfile is active, the action temporarily disables and re-enables it.

### 5. Windows 10/11 KVM Guest Provisioning (arm64 & amd64)

Create a Windows 10 or Windows 11 VM stored inside `shared/@libvirt` (`/var/lib/libvirt/images`). Windows 11 remains the default:

```bash
sudo ./win11_vm.py --iso /srv/projects/Win11_24H2_English.iso --disk-gb 100 --ram-mb 12288 --vcpus 6
sudo ./win11_vm.py --windows-version 10 --iso /srv/projects/Win10_22H2_English.iso --disk-gb 100
sudo ./win11_vm.py --windows-version 11 --windows-device /dev/nvme0n1
sudo ./win11_vm.py --windows-version 11 --windows-device /dev/sda
```

When you hop to another host distro (for example, from Fedora KDE to Alpine Sway or Debian GNOME), register the existing VM into that host's `libvirtd` in one command:

```bash
sudo ./win11_vm.py --register-only
```

#### PCIe / NVMe passthrough guidance

- The existing `--windows-device` option is whole-disk passthrough: it attaches the selected GPT disk as a raw block device, not an NVMe controller. It does not unbind or rebind host PCIe devices.
- For a true PCIe controller/function passthrough, provide repeatable PCI BDF values. Libvirt's `managed='yes'` host-device attachment allows it to switch the device to `vfio-pci` for VM use and restore the native host driver when the guest stops:

```bash
sudo ./win11_vm.py --windows-version 11 --windows-device /dev/nvme0n1 \
  --pci-hostdev 0000:03:00.0
sudo ./win11_vm.py --iso /srv/projects/Win11.iso --pci-hostdev 0000:03:00.0
```

- Keep the native `nvme` or other host driver enabled for normal use. Avoid permanent `vfio-pci` bindings in `modprobe.d`; use a `managed='yes'` libvirt host device or `virsh nodedev-detach`/`virsh nodedev-reattach` when manual control is preferred.
- rEFInd-generated Fedora and Alpine entries include `iommu=pt` and the detected CPU vendor's `intel_iommu=on` or `amd_iommu=on` option. Debian entries omit forced IOMMU options for boot compatibility; add them manually only if needed for PCI passthrough. Re-run maintenance sync action 4 after changing host IOMMU configuration or booting to a new distro.

## CI Quality & Typecheck Matrix

GitHub Actions (`.github/workflows/ci.yml`) runs on pushes and pull requests across a 2×2 matrix (Python 3.11 & 3.12 × simulated Android `aarch64` & `x86_64`):

1. Ruff Linter & Formatter: Checks the Android provisioner, shared helpers, maintenance integration, and Android tests.
2. Mypy Static Typecheck: Checks the Android provisioner, shared helpers, installer, and maintenance integration.
3. Android Contract Tests: Exercises Android target selection, Linux Btrfs-subvolume exclusion, both architecture configurations, boot-image extraction from directories and archives, sparse-image sizing, partition allocation arguments, rEFInd idempotence, and failure handling without touching block devices.

The WSL2 and WSA modules are also covered by contract tests that verify rootfs mapping, WSL import arguments, VHDX formatting/detachment, shared-disk lifecycle, dynamic VHDX/zstd packaging, manifest hashes, HTTP Range responses, and WSA-Next CLI calls without invoking Windows or WSL.

## Repository Structure

```text
.
├── .github/workflows/ci.yml    # Android dual-arch matrix (Ruff lint/format, Mypy, contract tests)
├── .gitignore                  # Protects MOK private keys, caches, ISOs, VM images, and bytecode
├── multiboot_common.py         # Shared architecture, command, and download configuration
├── android_image.py            # Shared image magic detection, sparse decoding, hashing, and lpmake builder
├── android_abi.py              # build.prop/archive ABI inspection and ext4/erofs native-bridge injection
├── apk_abi_helper.py           # APK ABI inspection, lib/x86* stripping, re-signing, and adb install
├── android_provisioner.py      # Android image extraction, GPT provisioning, flashing, and boot signing
├── config/zsh/                 # Portable Zsh and Starship configuration
├── multi_distro_installer.py   # Preflight, GPT/Btrfs setup, chroot bootstrap, Snapper & Secure Boot
├── multiboot_maint.py          # Interactive pool inspector, Snapper rollback, rEFInd sync & single-OS add
├── multiboot_distrobox.sh      # Cross-OS Distrobox launcher
├── win11_vm.py                 # Dual-arch Windows 10/11 KVM guest provisioner & cross-distro VM registrar
├── wsl_multi_distro_installer.py # Windows-host WSL2 import, VHDX storage, and distro configuration
├── wsl_maint.py                # WSL2 export, mount, unmount, list, and removal commands
├── wsa_vhdx_packager.py        # WSA-compatible dynamic VHDX/zstd packaging and manifest generation
├── wsa_host_orchestrator.py    # Local Range server and WSA-Next.exe lifecycle bridge
├── gui/                        # Optional PyQt6 desktop interface
├── polkit/                     # Polkit authentication policy template
├── tests/test_android_provisioner.py # Android contract and failure-path tests
├── tests/test_android_image.py # Image magic, sparse sizing, and lpmake contracts
├── tests/test_android_abi.py   # ABI inspection, archive peeking, and bridge patcher contracts
├── tests/test_apk_abi_helper.py # APK ABI classification, stripping, and CLI contracts
├── tests/test_wsl.py           # WSL2 command and lifecycle contract tests
├── tests/test_wsa_vhdx_packager.py # WSA packaging contract tests
├── tests/test_wsa_host_orchestrator.py # WSA HTTP/CLI contract tests
└── README.md                   # Architecture, usage & CI documentation
```

## License

MIT License. Use at your own risk—always verify target block device paths before confirming disk wipe operations.
