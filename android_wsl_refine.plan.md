# Android on WSL: Research Notes & Refinement Plan

Status: core tooling implemented. This document is the design record for adding
cross-architecture Android support (WSL 3, Waydroid, native bridges, APK ABIs)
to the multi-distro installer, plus the DRY/GoF refactor that followed.

Scope:

- ABI inspection of Android build trees and release archives (`build.prop`).
- Native bridge (`libndk_translation` / `libhoudini`) validation and injection
  for ext4 and EROFS system images.
- APK ABI analysis, `lib/x86*` stripping, re-signing, and adb install.
- Shared image primitives (magic-byte detection, sparse decoding, `lpmake`).

## Implementation map

| Plan area | Module | Notes |
| --- | --- | --- |
| Image magic, sparse decode, hashing, `lpmake` | `android_image.py` | Strategy (`ImageDecoder`) + Factory (`decoder_for`); used by the provisioner and packager |
| `build.prop` ABI inspection, archive peeking | `android_abi.py` | Value object `AbiReport`, Strategy `PropSource`, Facade `preflight_android_abi` |
| Native bridge injection | `android_abi.py` | Strategy + Factory `patcher_for_image` (`ext4`, `erofs`) |
| EROFS `file_contexts` merge | `android_abi.py` | `prepare_erofs_file_contexts` |
| APK ABI inspection / stripping | `apk_abi_helper.py` | `apk-sanitize` CLI, debug keystore, adb install |
| WSA VHDX packaging | `wsa_vhdx_packager.py` | Builder `ArtifactBuilder`; `--strict-abi`, `--native-bridge` |
| WSL CLI passthrough | `wsl_multi_distro_installer.py` | `build_wsa_packager_command`, `validate_wsl_android_abi_args` |
| APK CLI surface | `wsl_maint.py` | `apk-sanitize` subcommand |

## Contract tests

- `tests/test_android_image.py` - magic detection, sparse sizes, `lpmake` layout.
- `tests/test_android_abi.py` - ABI warnings, archive strategies, injection, patchers.
- `tests/test_apk_abi_helper.py` - APK classification, stripping, keystore, CLI.
- `tests/test_wsa_vhdx_packager.py` - artifact builder, strict ABI gating.
- `tests/test_wsl.py` - ABI flag validation and packager argv construction.

## Design principles applied

- **DRY** - one implementation of sparse decoding, hashing, tool checks, and
  `lpmake` construction serves both bare-metal and WSA flows.
- **Strategy** - archive readers and filesystem patchers are swappable.
- **Factory** - `decoder_for`, `prop_source_for`, `patcher_for_image` select
  implementations without caller branching.
- **Builder** - `ArtifactBuilder` assembles release artifacts and manifest data.
- **Facade** - `preflight_android_abi` / `finalize_staged_system_tree` hide the
  multi-step validation pipeline from callers.

## Research transcript

"WSL 3" isn't a brand-new virtualization architecture like WSL 2 was over WSL 1—it's the 3.x release series of the WSL app (starting with 3.0.1 in September 2026), which still runs on the WSL 2 VM model while jumping to a newer Linux kernel (6.18) and adding WSL containers (wslc) and faster cross-OS file access.
Hacker News +2
What Actually Changed Between WSL 2.x and WSL 3.x

    Architecture vs. App Version: WSL 2 introduced a real Linux kernel inside a lightweight virtual machine (wsl -l -v still shows version 2). WSL 3.x is the app version bump (wsl --version) that builds on that same VM foundation.
    Zenn +2
    Linux Kernel Jump: Benchmarks comparing WSL 2.6.x (kernel 6.6 LTS) to WSL 3.0.x (kernel 6.18) show a major kernel generation upgrade rather than a minor patch.
    imasters.com +1
    WSL Containers (wslc): The 3.0.x release made wslc generally available so you can create and run Linux containers directly from Windows without installing Docker Desktop (though Compose isn't supported yet). 
    File & Server Improvements: Microsoft reported up to 2x faster file read/write speeds between Linux and Windows, alongside additions like automatic vNUMA handling for large servers and experimental sparse VHD support in 3.0.2.
    Phoronix +1

Performance: Where You'll Notice It
Benchmarks by developer Tony Metzidis (analyzed on iMasters
and TonyM.us
) show gains depend heavily on what you're running:
tonym.us +1

    Memory & IPC heavy workloads: Big wins—including roughly +61% memory bandwidth and 10–11% lower context-switching latency, helping local databases like Redis or SQLite and heavy Unix domain socket traffic.
    CPU/user-space builds: Smaller wall-clock differences on compiles like Go, Rust, or TypeScript, since core count and clock speed in .wslconfig still set the ceiling. 

Developer reactions around the 3.0 release highlight that the kernel jump matters most for system calls and I/O, while trade-offs still exist.
“So when a new WSL release changes ‘performance,’ a lot of that is the Linux kernel version riding inside it, plus a few settings Microsoft passes to that kernel at boot. WSL 3 moves to Linux 6.18. That single fact explains most of what follows.”
lleg.dev · 2 months ago
“With this automatic vNUMA handling, Windows Subsystem for Linux should now work out nicely on multi-socket servers. The other notable WSL 3.0. 2 is having experimental sparse virtual hard disk (VHD) creation support where disk space is only consumed for...”
Phoronix · 2 months ago
This overview breaks down how WSL evolved from WSL 1's translation layer to WSL 2's full Linux kernel and closer Windows integration:
3m
The Hidden Evidence Inside WSL3 That Proves Microsoft Is ...
6 months ago
YouTube · Penguin AI Tech
Are you deciding whether to update an existing WSL setup or set up a new Linux/container workflow on Windows? Sharing your main workloads (like Docker/containers, local databases, or heavy builds) will help me tell you what changes you'll actually notice.
AI can make mistakes, so double-check responses
+3

    Hacker News
    WSL3 Performance is about 5-60% faster than WSL2 depending on the workload | Hacker News
    October 11, 2026 — WSL3 (WSL 3.0.1.0 / WSLc): Reported 5-60% faster than WSL2 depending on workload; synthetic benchmarks show +3.98% getppid() throu...
    imasters.com
    WSL3 vs WSL2: Benchmark Measures Real Performance Gains
    October 10, 2026 — # What Changed Under the Hood The WSL 3. x stack brought two changes that stay hidden behind the version number: the virtualizatio...
    Zenn
    "WSL3" Released? Differences Between WSL 3.0.1 and ...
    October 1, 2026 — # WSL app WSL 1 and WSL 2 differ in the mechanism itself. WSL 1 ran by translating Linux-oriented instructions into a form Windows...

So, tu summarize: same 'runtime' arch, jump to 6.18 kernel instead of 6.6 LTS, adds wsl containers support,  sparse vhd support and some minor improvements?
Yes, that summary is spot on. You have the core picture right, with two small clarifications on storage and networking/file sharing that make the upgrade slightly bigger than just "minor improvements."
What You Nailed

    Same VM architecture. Under the hood, it is still the WSL 2 lightweight virtual machine (wsl -l -v still outputs 2), and 3.x is simply the WSL app version (wsl --version).
    Kernel 6.18 jump. The built-in Linux kernel moves from the 6.6 LTS branch to 6.18, bringing the memory bandwidth and IPC latency gains.
    WSL Containers (wslc). Native Linux container support via the wslc CLI and Windows APIs is the flagship feature of the 3.0 release.
    imasters.com +3

Two Small Nuances to Keep in Mind

    Sparse VHD isn't brand new, just expanded. Basic experimental sparse VHD support for distros actually existed in earlier 2.x builds, while the 3.0.x updates added experimental sparse VHD creation for new container/VM disks alongside automatic vNUMA support for large multi-socket servers.
    Phoronix +1
    File sharing and networking got notable upgrades. Beyond minor bug fixes, WSL 3.0 switched to virtiofs by default for up to 2x faster Windows-to-Linux file access. It also added consomme networking mode to route container/Linux traffic cleanly through Windows VPNs and corporate proxies, plus Microsoft Intune enterprise controls.
    Zenn +1

If you're thinking about upgrading or trying wslc, I can walk you through updating to the latest 3.0.x release or show how wslc compares to Docker Desktop for your setup. Would either of those be useful?
AI responses may include mistakes. Learn more
+3

    imasters.com
    WSL3 vs WSL2: Benchmark Measures Real Performance Gains
    October 10, 2026 — kernel 6.6 and kernel 6.18, Linux kernel jumped from the 6.6 LTS branch to 6.18. calls and improved slab caching,
    Zenn
    "WSL3" Released? Differences Between WSL 3.0.1 and ...
    October 1, 2026 — WSL 2 runs a real Linux kernel (the core part of an OS) inside a small virtual machine (a virtual second PC created inside your PC...
    Winaero
    Microsoft has released WSL 3.0 with Linux containers on ...
    September 30, 2026 — The update gives Windows users a stronger bridge to Linux apps, and it now adds support for running Linux containers directly on W...

I am thinking to add "Android support" on my own and I have not been informed about wsl3 till now.
WSL 3.x does not add out-of-the-box Android support, so building it on top of WSL still requires a custom Linux kernel with Android Binder enabled. Even though WSL 3.0 introduces native container support (wslc), Android runtimes like Waydroid
rely on specialized kernel drivers (binder / binderfs) and a Wayland display stack rather than standard OCI Linux containers.
Why wslc Alone Won't Run Android

    Standard OCI vs. Android LXC: The new wslc tool is built for standard Linux application containers (similar to Docker) and runs inside an isolated Microsoft-managed session VM. It cannot boot a full Android OS image directly.
    Missing Kernel Drivers: Microsoft's default WSL kernel (even on the 6.18 branch in 3.x) still omits CONFIG_ANDROID_BINDER_IPC and binderfs by default, which Android's inter-process communication (IPC) requires.

How to Add Android Support Yourself on WSL 2/3
Because WSL 3 uses the exact same .wslconfig custom kernel mechanism as WSL 2, the community approach for running Android inside WSL remains the same:

    Compile or use a Binder-enabled WSL kernel: You must build the Microsoft WSL kernel source with CONFIG_ANDROID_BINDER_IPC=y and CONFIG_ANDROID_BINDERFS=y enabled, then point [wsl2] kernel=... in your .wslconfig file to that custom image.
    Use Waydroid inside your distro: Once your custom kernel exposes /dev/binderfs, you can install Waydroid inside Ubuntu or Debian and bridge its Wayland output through WSLg (often nested via Weston for window stability and audio routing).
    Alternative — Community WSA builds: Since Microsoft ended official support for Windows Subsystem for Android (WSA) in March 2025, community-maintained WSA packages on GitHub remain a popular standalone alternative if you only want to run APKs without maintaining a custom WSL kernel.

Are you trying to run everyday Android apps on Windows, or are you building a custom Android testing/development environment inside Linux? Knowing your goal and GPU setup (Intel, AMD, or NVIDIA) will help me point you to the cleanest setup path.
AI responses may include mistakes. Learn more
Sure I can just compile android kernel for wsl and go from scratch from that point?
Yes—compiling your own kernel is completely doable, as long as you start from Microsoft's WSL kernel source (linux-msft-wsl-6.18.y) rather than a vanilla AOSP kernel. A raw Android Common Kernel (ACK) lacks Microsoft's Hyper-V, virtiofs, and dxgkrnl (GPU paravirtualization) drivers, so it won't boot properly inside WSL.
GitHub +2
1. Start With the Right Kernel Base

    Clone Microsoft's 6.18 branch: Pull the linux-msft-wsl-6.18.y branch from the official microsoft/WSL2-Linux-Kernel repository
    and copy Microsoft/config-wsl as your baseline .config.
    Enable Binder support: Toggle CONFIG_ANDROID_BINDER_IPC=y, CONFIG_ANDROID_BINDERFS=y, and CONFIG_ANDROID_BINDER_DEVICES="binder,hwbinder,vndbinder". If you plan to run a full Android 15+ stack rather than standard Waydroid, community projects like wesmar/wsa-next on GitHub
    also backport specific ACK patches (such as xt_quota2, uid_sys_stats, and cgroup/netd tweaks) onto the exact 6.18 WSL kernel.
    Package kernel modules if needed: Recent WSL builds load out-of-tree modules from a separate VHDX (kernelModules= in .wslconfig), so build both bzImage and the modules VHDX if you enable drivers as =m instead of =y.
    GitHub +5

2. What "From Scratch" Looks Like After the Kernel
Once your custom 6.18 kernel boots (uname -r confirms your build), you have two main architectural paths depending on how low-level you want to go:

    LXC + Waydroid (Fastest way to a working Android UI): Install LXC and Waydroid inside Ubuntu or Debian, mount binderfs, and point Waydroid at LineageOS-based system/vendor images. You'll route graphics through WSLg (usually nested inside Weston so Android windows behave cleanly) and pipe audio via PulseAudio.
    Custom AOSP / Cuttlefish-style container (True from-scratch build): Build an x86_64 AOSP target yourself, strip out hardware HALs in favor of Mesa/VirGL (dxgkrnl passes DirectX 12 through to Mesa on Windows), and boot init inside a privileged LXC or systemd-nspawn container with /dev/binderfs mounted.
    Waydroid-Linux +1

3. Key Gotchas to Plan Around

    x86_64 vs. ARM translation: Most Android apps ship ARM64 native libraries (NDK). An x86_64 WSL Android build needs libndk_translation or houdini integrated into the Android system image if you want to run third-party APKs smoothly.
    GPU acceleration: Intel and AMD GPUs usually work cleanly with Waydroid/Mesa passthrough over WSLg, whereas NVIDIA GPUs often require forcing software rendering (ro.hardware.gralloc=default) or specific Mesa overrides to avoid black screens. 

Are you aiming to build your own AOSP system image from source, or hook up Waydroid/LineageOS once your custom 6.18 kernel is compiled? Let me know your GPU and target Android version if you want the exact .config flags and build commands.
AI responses may include mistakes. Learn more
+7

    GitHub
    A guide of How to Build Linux Kernel using android - GitHub Gist
    3 Apr 2025 — Preparing the Environment. You need to install Termux from Google Play Store. Now we will download the Kernel so we need WGET: apt...
    GitHub
    WSL2-Linux-Kernel/README.md at linux-msft-wsl-6.18.y
    The WSL2-Linux-Kernel repo contains the kernel source code and configuration files for the WSL2 kernel. Reporting Bugs. If you dis...
    GitHub
    Releases · microsoft/WSL2-Linux-Kernel · GitHub
    WSL2-Linux-Kernel releases: Latest linux-msft-wsl-6.18.64.1 re-enables Infiniband, RoCE, and arm64. Earlier 6.18 releases: 6.18.58...

x86_64 vs. ARM translation: what about box64?
Box64
translates in the opposite direction—it runs x86_64 Linux binaries on ARM64 hosts, not ARM64 Android apps on an x86_64 WSL machine.
Why Box64 Doesn't Fit Here

    Wrong translation direction: Box64
    (and its sibling Box86) is built for ARM64, RISC-V, and LoongArch devices that want to run x86_64 programs. That is why projects like Box64Droid
    exist—they run on ARM Android phones to emulate PC software, not on an Intel/AMD PC.
    Standard Linux vs. Android JNI: Even if Box64 supported the reverse direction, Android apps are not standalone Linux ELF executables. They are Java/Kotlin bytecode running inside Android Runtime (ART) that load native .so shared libraries via JNI against Android's bionic libc rather than standard Linux glibc.
    GitHub +1

What Actually Translates ARM on x86_64 Android
If your WSL host is on an Intel or AMD CPU (x86_64), Android solves this using its native bridge interface (libnb.so), which dynamically translates only the ARM .so JNI calls while keeping ART and the OS running natively on x86_64:

    libndk_translation (Google): Extracted from ChromeOS or Android Studio x86_64 system images. It is open-source-adjacent/widely packaged for Waydroid and works well on both Intel and AMD CPUs.
    libhoudini (Intel): Extracted from ChromeOS images. It often gives slightly higher game compatibility than libndk_translation, though it runs best on Intel CPUs.
    User-mode QEMU (qemu-aarch64 via binfmt_misc): Can execute standalone ARM64 Linux command-line binaries inside your WSL distro, though it will not bridge ARM64 JNI libraries inside Android's ART process.
    Bazzite Documentation +1

(Note: The only case where you wouldn't need ARM translation at all is if you are running Windows 11 on an ARM64 laptop like a Snapdragon X Elite—in that case, WSL and Waydroid run ARM64 Android images natively.)
Are you running on an Intel/AMD PC or an ARM64 Windows machine? If you're on Intel/AMD, I can show you how libndk_translation or libhoudini gets injected into a custom Android/Waydroid image.
AI responses may include mistakes. Learn more
+1

    GitHub
    GitHub - ptitSeb/box64: Box64 - Linux Userspace x86_64 Emulator with a twist, targeted at ARM64, RV64 and LoongArch Linux devices · GitHub
    Box64 enables running x86_64 Linux programs, including games, on non-x86_64 Linux systems such as Arm (64-bit little-endian host s...
    GitHub
    GitHub - Ilya114/Box64Droid: Running x86_64 applications on Android · GitHub
    A pioneer of x86_64 emulation on Android Box64Droid … became the pioneer of 64-bit PC emulation for the ARM/Android community.
    Bazzite Documentation
    Waydroid Setup Guide | Bazzite Documentation
    December 8, 2026 — On Android 11, libhoudini will run significantly slower than libndk if you have AMD CPU. Do not install both of them at the same t...

If your host machine is x86_64 (Intel or AMD), you don't need Box64 at all—an x86_64 Android build natively executes 32-bit x86 and 64-bit x86_64 APKs while using libndk_translation or libhoudini to translate arm64-v8a and armeabi-v7a code simultaneously.
How One x86_64 Android Image Runs Both
Android's OS architecture handles mixed ABIs natively through build.prop configuration and Android's Native Bridge (libnb.so):

    Native x86 & x86_64 execution: Standard x86_64 Android builds (like Waydroid's x86_64 LineageOS images or a custom sdk_phone64_x86_64 AOSP build) already include both 32-bit and 64-bit x86 Zygote processes. Any APK compiled only for x86 runs directly on the CPU with zero emulation overhead.
    Simultaneous arm64 & arm32 translation: When you add libndk_translation or libhoudini to that same x86_64 image, Android registers arm64-v8a and armeabi-v7a as secondary supported ABIs (ro.product.cpu.abilist).
    Automatic per-app routing: Android's PackageManager checks each APK at install time. It routes x86/x86_64 libraries directly to the host CPU and hands arm64/arm32 libraries off to the native bridge translator automatically.

What to Verify in Your Build (build.prop & Kernel)
If you are building or customizing the Android image yourself, make sure two pieces are in place so 32-bit x86 APKs don't crash on newer kernels:

    32-bit emulation in your 6.18 WSL kernel: Check that CONFIG_IA32_EMULATION=y is enabled in your kernel .config (it is usually enabled by default in Microsoft's config-wsl, which lets the 64-bit kernel run 32-bit x86 Android processes).
    Complete ABI list in build.prop: Ensure your Android system properties declare all four architectures in priority order (ro.product.cpu.abilist=x86_64,x86,arm64-v8a,armeabi-v7a,armeabi), along with ro.dalvik.vm.native.bridge=libndk_translation.so (or libhoudini.so).

(Note: The only scenario where x86 APKs need an emulator is if you are on a physical ARM64 Windows laptop—in that case, you'd need an x86-to-ARM translator like Tango or Box64 inside a Linux chroot, rather than standard Android Native Bridge.)
Would you like the exact .config checklist for your 6.18 WSL kernel or the build.prop and libndk_translation integration steps for your Android rootfs?
AI responses may include mistakes. Learn more
I am targeting both architectres to be able to run as host.
To support both x86_64 and arm64 Windows hosts, you need two separate builds—one native x86_64 build and one native arm64 build—because Linux kernels and Android system images cannot be compiled as a single "fat" binary. However, both architectures share the exact same Microsoft WSL 6.18 source tree and Waydroid/LXC container architecture, allowing you to use different binary translation layers depending on the host CPU.
1. Kernel Compilation Matrix (WSL 6.18)
You will cross-compile (or natively build on each architecture) two kernel images from linux-msft-wsl-6.18.y using Microsoft's respective baseline configs:
Component	On x86_64 Windows Host	On arm64 Windows Host (e.g., Snapdragon)
Base WSL Config	Microsoft/config-wsl	Microsoft/config-wsl-arm64
Build Output	arch/x86/boot/bzImage	arch/arm64/boot/Image
Required Android Flags	CONFIG_ANDROID_BINDER_IPC=y, CONFIG_ANDROID_BINDERFS=y	CONFIG_ANDROID_BINDER_IPC=y, CONFIG_ANDROID_BINDERFS=y
32-bit Legacy Flag	CONFIG_IA32_EMULATION=y (for 32-bit x86 APKs)	CONFIG_COMPAT=y (if hardware supports 32-bit ARM; note newer Snapdragon X cores are 64-bit-only)
2. Android Image & Cross-Architecture APK Translation
Once both WSL kernels are running, each host uses a matching native Android rootfs paired with a translator for the opposite architecture:

    On x86_64 Hosts (Running x86_64, x86, arm64, and arm32 APKs):
        Base Android Image: x86_64 (includes native 64-bit and 32-bit x86 Zygote).
        Opposite-Arch Translator: Inject libndk_translation or libhoudini via Android's Native Bridge (ro.dalvik.vm.native.bridge). This seamlessly translates arm64-v8a and armeabi-v7a JNI libraries on the fly.
    On arm64 Hosts (Running arm64, arm32, and legacy x86 APKs):
        Base Android Image: arm64 (runs arm64-v8a APKs natively at full speed).
        Opposite-Arch Translator (x86 on arm64): Android does not have an official, modern x86-to-arm64 Native Bridge (libhoudini only goes ARM-to-x86, and Google's older libndk_translation x86-on-ARM builds are largely deprecated).
        How to run those x86 APKs on an arm64 host: To run x86 Android code on an arm64 host, your cleanest options are either integrating a user-space binary translator like Tango (specifically designed for running 32-bit arm32/x86 workloads on modern 64-bit-only ARM cores) or running a lightweight qemu-i386 / qemu-x86_64 user-mode wrapper inside the container if the APK is a standalone native binary rather than a full GUI app. (Note: Box64/Box86 only translates standard glibc Linux binaries, so it still cannot hook directly into Android's bionic ART/JNI runtime.)

3. Packaging & Deployment Tip
If you are distributing or maintaining this setup for both architectures, keep your Windows-side setup script architecture-aware:

    Detect %PROCESSOR_ARCHITECTURE% (AMD64 vs. ARM64) in PowerShell during installation.
    Copy the matching kernel (bzImage vs. Image) to %USERPROFILE%\.wsl-android\ and write its path to %USERPROFILE%\.wslconfig.
    Pull or unpack the matching rootfs tarball (android-x86_64.tar.gz vs. android-arm64.tar.gz) into WSL.

Are you building this setup primarily for your own machines or planning to package it as an open-source tool/installer for other users? Knowing that will help me tailor the build automation and packaging steps.
AI responses may include mistakes. Learn more
I am working on https://github.com/wnzkepou/multi_distro_installer
Your repository already has a very clean separation between WSL Linux distros (wsl_multi_distro_installer.py) and Android via WSA-Next (wsa_vhdx_packager.py + wsa_host_orchestrator.py)—which aligns nicely with how WSL 3.x behaves under the hood.
Looking at how your repo is structured, your earlier questions about WSL 3, custom kernels, and dual-architecture translation connect directly to three parts of your codebase:
1. Where WSL 3.x Fits Into Your Existing WSL/WSA Pipeline

    Your wsl_multi_distro_installer.py works out of the box on WSL 3.x: Because WSL 3.x uses the exact same wsl.exe --import VHDX format and .wslconfig VM engine as WSL 2, your separate ext4 VHDX distros and shared projects/containers/libvirt disks carry over without breaking.
    Why your WSA-Next sibling design makes sense: As noted in your README, intentionally not importing Android as a standard Linux WSL distro avoids fighting WSL's init system. Whether you run Android via WSA-Next (your current wsa_vhdx_packager.py + wsa_host_orchestrator.py approach) or decide to add a Waydroid-in-WSL fallback for users who don't want to compile WSA-Next.exe, both rely on the underlying Windows VM layer (wsl2 / Hyper-V).
    One WSL 3.x bonus for your toolkit: If you target WSL 3.0.2+, its experimental sparse VHDX creation and faster virtiofs sharing complement your dynamic VHDX storage model in wsl_multi_distro_installer.py and wsa_vhdx_packager.py.

2. Dual-Architecture (arm64 & amd64) & Box64 Alignment

    Linux side (Already handled in your repo): Your multiboot_maint.py already configures Box64 + Box32/Box86 via binfmt_misc on arm64 Linux hosts (Fedora, Debian, Alpine) so arm64 Linux distros can run x86_64/i386 Linux ELF binaries.
    Android side (android_provisioner.py & wsa_vhdx_packager.py): If you want a single AOSP/LineageOS build pipeline in your repo to run x86 APKs on arm64 hosts and arm64 APKs on amd64 hosts:
        On amd64 Windows/bare-metal: Your x86_64 AOSP image handles x86 and x86_64 APKs natively, while injecting libndk_translation or libhoudini into system/vendor handles arm64-v8a and armeabi-v7a APKs.
        On arm64 Windows/bare-metal: Your arm64 AOSP image runs arm64-v8a APKs natively. For legacy x86 APKs on arm64, Box64 won't bridge Android's bionic JNI runtime directly—instead, you would need an Android-native translator (such as Tango or an x86-on-arm64 native bridge binary if available for your target Android API level).

3. Potential Next Steps for multi_distro_installer
Depending on where you want to take the WSL/Android side of your toolkit next, you could consider:

    Automated Custom WSL 6.18 Kernel Builder/Fetcher: Adding a helper flag to wsl_multi_distro_installer.py that checks .wslconfig for a custom bzImage/Image (or compiles linux-msft-wsl-6.18.y with CONFIG_ANDROID_BINDERFS=y inside your --helper-distro) if you want to support Waydroid directly inside WSL alongside or as an alternative to WSA-Next.exe.
    ABI Capability Preflight in wsa_vhdx_packager.py / android_provisioner.py: Checking ro.product.cpu.abilist inside the parsed build.prop during image packaging so the installer warns the user if an x86_64 image lacks libndk_translation/libhoudini (or if an arm64 image lacks x86 translation).

Are you looking to add a Waydroid-in-WSL option (using a custom 6.18 kernel) alongside your existing WSA-Next orchestrator, or are you focused on improving cross-architecture (x86 ↔ arm64) APK support inside your current wsa_vhdx_packager.py and android_provisioner.py pipelines?
AI responses may include mistakes. Learn more
improving cross-architecture (x86 ↔ arm64) APK support
Improving cross-architecture (x86 ↔ arm64) APK support across both android_provisioner.py (bare-metal GPT) and wsa_vhdx_packager.py (WSL/WSA-Next VHDX) works cleanest as an inspection, validation, and optional overlay-injection pipeline during image staging—before flashing partitions or sealing VHDX disks.
Here is how you can architect that cleanly in your existing codebase across both target architectures:
1. Preflight ABI Inspection (build.prop Parsing)
Both your bare-metal super.img (unpacked via lpunpack) and your WSA-Next system / vendor / system_ext images contain build.prop files. Adding a shared helper in multiboot_common.py (or a dedicated android_abi.py module) lets both android_provisioner.py and wsa_vhdx_packager.py inspect the image before deployment:

    Read target ABI properties: Parse ro.product.cpu.abilist, ro.product.cpu.abilist32, ro.product.cpu.abilist64, and ro.dalvik.vm.native.bridge across system/build.prop, system_ext/etc/build.prop, and vendor/build.prop.
    Verify Native Bridge presence:
        On x86_64 images: Check whether libndk_translation.so or libhoudini.so actually exists inside /system/lib64/ (and /system/lib/ for 32-bit armeabi-v7a) and whether binfmt_misc registration scripts exist in /system/etc/binfmt_misc/ or /vendor/etc/init/.
        On arm64 images: Check if an x86 native bridge (such as libndk_translation x86-on-arm64 or Tango binaries) is present, and warn clearly if x86/x86_64 APKs will fail with INSTALL_FAILED_NO_MATCHING_ABIS.

2. Automated Native Bridge Overlay Injection (x86_64 Host → arm64 APKs)
Because wsa_vhdx_packager.py already uses your Linux --helper-distro to mount and package system / system_ext / vendor images into VHDX files, you can add an optional --native-bridge <path-to-bundle> (or --inject-ndk-translation) flag:

    Where files go: Loop-mount system.img (or vendor.img depending on your AOSP treble layout) read-write inside the helper distro (expanding the ext4 image size slightly with resize2fs if needed, or packaging cleanly into the target VHDX).
    Required binaries & binfmt_misc:
        Copy libndk_translation.so (and its companion libndk_translation_proxy_*.so libraries) into system/lib/ and system/lib64/.
        Copy the ARM binfmt_misc magic handlers (arm_exe, arm_dyn, arm64_exe, arm64_dyn) into system/etc/binfmt_misc/ so standalone ARM ELF executables launched by apps also route through the translator.
    Property & SELinux updates:
        Append arm64-v8a,armeabi-v7a,armeabi to ro.product.cpu.abilist and set ro.dalvik.vm.native.bridge=libndk_translation.so and ro.enable.native.bridge.exec=1 in build.prop.
        Restore file_contexts SELinux labels (u:object_r:system_lib_file:s0) using setfattr so Android init and Zygote don't block the injected .so files at boot.

3. Handling x86 APKs on arm64 Hosts
Unlike arm64-on-x86_64 (which is well-supported via libndk_translation / libhoudini), running x86 APKs on an arm64 Android build requires special handling depending on what the APK contains:

    Pure Java/Kotlin APKs mislabeled or packaged for x86: Sometimes an APK only has an empty or unused lib/x86/ folder, or you want Android's PackageManager to accept it. Adding a pre-install APK repacker/stripper utility in your maintenance CLI (removing unused lib/x86 stubs or extracting/re-signing with apksigner) lets pure-DEX apps install natively on arm64 with zero emulation.
    True x86 native .so libraries on arm64:
        Option A (AOSP source level): If you are compiling your own arm64 AOSP/WSA-Next source tree, check if your Android version has Google's libndk_translation x86-to-arm64 targets available in vendor/google/ndk_translation or integrate Tango (if targeting 32-bit arm32/x86 translation on 64-bit-only ARMv9 cores like Snapdragon X Elite).
        Option B (Standalone native binaries inside the APK): Notice that your multiboot_maint.py already compiles Box64 + Box32 for arm64 Linux! While Box64 cannot intercept dlopen() inside Android's bionic Zygote process, you can use Box64/Box32 via binfmt_misc inside your arm64 Android kernel/rootfs for standalone x86/x86_64 CLI binaries bundled inside an APK's assets/ or lib/ folder (like embedded ffmpeg, aria2, or game server binaries).

4. Contract Tests to Add to Your CI Matrix
Since .github/workflows/ci.yml already tests both simulated aarch64 and x86_64 Android targets:

    Add unit tests verifying build.prop ABI parsing (x86_64 with/without libndk_translation, arm64 with/without x86 bridge).
    Test the resize2fs + overlay injection + build.prop rewrite logic against a mock directory/loopback image without requiring real proprietary binaries in the repo.

Would you like to start with the shared build.prop ABI validator + overlay injector module (so both android_provisioner.py and wsa_vhdx_packager.py can inject libndk_translation), or focus on handling x86 APKs on arm64 hosts first?
AI responses may include mistakes. Learn more
First,
Here is a clean, mypy-friendly design for a shared android_abi.py module that fits right into your existing codebase (Ruff + Mypy strictness, dataclasses, zero external dependencies) and plugs into both android_provisioner.py and wsa_vhdx_packager.py.
1. Module Architecture (android_abi.py)
Split the logic into three pure/testable stages so your CI contract tests can validate everything without needing real proprietary libndk_translation blobs or root loopback mounts:

    Stage 1 — AbiReport & inspect_build_props() (Pure Python): Parses build.prop files from extracted or mounted system, system_ext, and vendor roots, checks declared ABIs (ro.product.cpu.abilist*), and verifies whether the declared ro.dalvik.vm.native.bridge .so actually exists on disk.
    Stage 2 — validate_bridge_bundle() (Pure Python): Inspects a user-supplied --native-bridge directory (or archive) to verify it contains libndk_translation.so (or libhoudini.so), proxy libraries, and binfmt_misc configs before touching any partition or VHDX.
    Stage 3 — inject_native_bridge() (Filesystem + SELinux xattrs): Copies the validated overlay onto a mounted system root, rewrites build.prop idempotently, and applies security.selinux extended attributes (u:object_r:system_lib_file:s0 and u:object_r:system_file:s0) so Android's SELinux enforcing policy doesn't reject the injected libraries at boot.

2. Core Implementation (android_abi.py)
python

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

EXPECTED_ABIS: dict[str, tuple[str, ...]] = {
    "x86_64": ("x86_64", "x86", "arm64-v8a", "armeabi-v7a", "armeabi"),
    "amd64": ("x86_64", "x86", "arm64-v8a", "armeabi-v7a", "armeabi"),
    "arm64": ("arm64-v8a", "armeabi-v7a", "armeabi"),
    "aarch64": ("arm64-v8a", "armeabi-v7a", "armeabi"),
}

BRIDGE_PROPS_X86_64: dict[str, str] = {
    "ro.product.cpu.abilist": "x86_64,x86,arm64-v8a,armeabi-v7a,armeabi",
    "ro.product.cpu.abilist32": "x86,armeabi-v7a,armeabi",
    "ro.product.cpu.abilist64": "x86_64,arm64-v8a",
    "ro.dalvik.vm.native.bridge": "libndk_translation.so",
    "ro.enable.native.bridge.exec": "1",
    "ro.ndk_translation.version": "0.2.3",
}


@dataclass(frozen=True)
class AbiReport:
    target_arch: str
    abilist: tuple[str, ...]
    abilist32: tuple[str, ...]
    abilist64: tuple[str, ...]
    native_bridge: str
    bridge_lib_present: bool
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def supports_cross_arch(self) -> bool:
        if self.target_arch in ("x86_64", "amd64"):
            return "arm64-v8a" in self.abilist and self.bridge_lib_present
        if self.target_arch in ("arm64", "aarch64"):
            return ("x86" in self.abilist or "x86_64" in self.abilist) and self.bridge_lib_present
        return False


def parse_build_prop(prop_path: Path) -> dict[str, str]:
    props: dict[str, str] = {}
    if not prop_path.is_file():
        return props
    for raw_line in prop_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        props[key.strip()] = value.strip()
    return props


def _split_csv(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in value.split(",") if item.strip())


def inspect_android_root(system_root: Path, target_arch: str) -> AbiReport:
    merged_props: dict[str, str] = {}
    candidates = [
        system_root / "build.prop",
        system_root / "system" / "build.prop",
        system_root / "system_ext" / "etc" / "build.prop",
        system_root / "vendor" / "build.prop",
    ]
    for prop_file in candidates:
        merged_props.update(parse_build_prop(prop_file))

    abilist = _split_csv(merged_props.get("ro.product.cpu.abilist", ""))
    abilist32 = _split_csv(merged_props.get("ro.product.cpu.abilist32", ""))
    abilist64 = _split_csv(merged_props.get("ro.product.cpu.abilist64", ""))
    bridge = merged_props.get("ro.dalvik.vm.native.bridge", "")

    sys_dir = system_root / "system" if (system_root / "system" / "build.prop").is_file() else system_root
    bridge_lib_present = False
    if bridge and bridge != "0":
        lib64 = sys_dir / "lib64" / bridge
        lib32 = sys_dir / "lib" / bridge
        bridge_lib_present = lib64.is_file() or lib32.is_file()

    warnings: list[str] = []
    if not abilist:
        warnings.append("Missing ro.product.cpu.abilist in build.prop.")
    if target_arch in ("x86_64", "amd64") and "arm64-v8a" not in abilist:
        warnings.append("x86_64 image lacks arm64-v8a in abilist; ARM APKs will fail to install.")
    if bridge and bridge != "0" and not bridge_lib_present:
        warnings.append(f"Native bridge '{bridge}' declared in build.prop but missing from lib/lib64.")
    if target_arch in ("arm64", "aarch64") and "x86" not in abilist:
        warnings.append("arm64 image lacks x86 translation; x86-only APKs will fail ABI checks.")

    return AbiReport(
        target_arch=target_arch,
        abilist=abilist,
        abilist32=abilist32,
        abilist64=abilist64,
        native_bridge=bridge,
        bridge_lib_present=bridge_lib_present,
        warnings=tuple(warnings),
    )


def validate_bridge_bundle(bundle_dir: Path, target_arch: str) -> str:
    if target_arch not in ("x86_64", "amd64"):
        raise ValueError(f"Automated libndk_translation injection is only supported on x86_64 (got {target_arch}).")
    if not bundle_dir.is_dir():
        raise FileNotFoundError(f"Native bridge bundle directory not found: {bundle_dir}")

    for bridge_name in ("libndk_translation.so", "libhoudini.so"):
        has_64 = (bundle_dir / "lib64" / bridge_name).is_file() or (
            bundle_dir / "system" / "lib64" / bridge_name
        ).is_file()
        if has_64:
            return bridge_name

    raise ValueError(f"No libndk_translation.so or libhoudini.so found under {bundle_dir}/lib64.")


def rewrite_build_prop(prop_path: Path, updates: dict[str, str]) -> None:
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

    for rel_sub, se_ctx in (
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
            if item.is_file():
                dst_file = dst_sub / item.name
                shutil.copy2(item, dst_file)
                os.chmod(dst_file, 0o644)
                if apply_selinux:
                    _apply_selinux_xattr(dst_file, se_ctx)

    props = dict(BRIDGE_PROPS_X86_64)
    props["ro.dalvik.vm.native.bridge"] = bridge_name
    rewrite_build_prop(sys_dir / "build.prop", props)

    return inspect_android_root(system_root, target_arch)

Use code with caution.
3. How to Wire It Into Both Provisioners
Because both pipelines deal with raw/sparse Android images before writing them out, the hook point is identical—a read-write loop mount of system.img (after simg2img if sparse, and after lpunpack if inside super.img):

    Image Sizing Note (e2fsck + resize2fs): Stock AOSP system.img files are often shrunk to minimal block counts (ext4 with zero free blocks). Before loop-mounting system.img read-write to inject libndk_translation (~35–60 MB), expand it by +128M:
    bash

    e2fsck -f -y system.img
    resize2fs system.img +128M

    Use code with caution.
    (Then optionally run resize2fs -M system.img after unmounting if flashing to fixed-size bare-metal GPT partitions in android_provisioner.py.)
    In wsa_vhdx_packager.py: Add --native-bridge <dir> to your CLI args. When the helper WSL distro mounts system.img to copy contents into the dynamic VHDX, invoke inject_native_bridge(mount_point, bridge_dir, arch) right before unmounting and sealing the VHDX. Always run inspect_android_root() even when --native-bridge is omitted so the manifest/log reports supports_cross_arch status.
    In android_provisioner.py: Add the same optional --native-bridge <dir> parameter. If super.img is supplied and --native-bridge is set, unpack super.img via lpunpack, inject into system.img, and repack super.img with lpmake (which your README notes is already a required tool for payload.bin sources) before writing to the GPT partition.

4. CI Contract Tests (tests/test_android_abi.py)
This matches your existing .github/workflows/ci.yml style—testing both architectures (aarch64 and x86_64) using tmp_path without root privileges or external binaries:
python

from pathlib import Path
import pytest
from android_abi import (
    inject_native_bridge,
    inspect_android_root,
    validate_bridge_bundle,
)


def test_inspect_warns_when_x86_64_lacks_arm_bridge(tmp_path: Path) -> None:
    sys_dir = tmp_path / "system"
    sys_dir.mkdir()
    (sys_dir / "build.prop").write_text("ro.product.cpu.abilist=x86_64,x86\n", encoding="utf-8")

    report = inspect_android_root(tmp_path, "x86_64")
    assert not report.supports_cross_arch
    assert any("arm64-v8a" in w for w in report.warnings)


def test_inject_native_bridge_updates_props_and_libs(tmp_path: Path) -> None:
    sys_dir = tmp_path / "system"
    sys_dir.mkdir()
    (sys_dir / "build.prop").write_text(
        "ro.product.cpu.abilist=x86_64,x86\nro.product.cpu.abilist64=x86_64\n",
        encoding="utf-8",
    )

    bundle = tmp_path / "ndk_bundle"
    (bundle / "lib64").mkdir(parents=True)
    (bundle / "lib").mkdir(parents=True)
    (bundle / "etc" / "binfmt_misc").mkdir(parents=True)
    (bundle / "lib64" / "libndk_translation.so").write_bytes(b"\x7fELFdummy64")
    (bundle / "lib" / "libndk_translation.so").write_bytes(b"\x7fELFdummy32")
    (bundle / "etc" / "binfmt_misc" / "arm64_exe").write_text(":arm64_exe:M::...", encoding="utf-8")

    report = inject_native_bridge(tmp_path, bundle, "x86_64", apply_selinux=False)
    assert report.supports_cross_arch
    assert report.native_bridge == "libndk_translation.so"
    assert (sys_dir / "lib64" / "libndk_translation.so").is_file()
    assert (sys_dir / "etc" / "binfmt_misc" / "arm64_exe").is_file()


def test_validate_bridge_rejects_arm64_target(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="only supported on x86_64"):
        validate_bridge_bundle(tmp_path, "aarch64")

Use code with caution.
Would you like to look at how lpmake / lpunpack repacking fits into android_provisioner.py when modifying super.img, or move on to Part 2: handling x86 APKs on arm64 hosts?
AI responses may include mistakes. Learn more
how lpmake / lpunpack repacking fits into android_provisioner.py
Integrating lpunpack and lpmake into android_provisioner.py requires preserving the exact dynamic partition metadata from the original super.img (such as block size, metadata slots, group names, and A/B suffixing) while recalculating the group and device sizes after system.img grows.
Because your README notes that android_provisioner.py already uses simg2img and lpmake without U-Boot A/B slot switching, you can build a deterministic inspect → unpack → patch → repack pipeline using lpdump (from the same android-sdk-libsparse-utils / lpunpack suite) alongside lpunpack and lpmake.
1. Capture Original super.img Metadata (lpdump)
Before unpacking, parse lpdump --json <raw_super.img> (or lpdump <raw_super.img>) so you don't hardcode partition names or block alignments:

    Metadata slots & block size: Typically --metadata-slots 2 (or 3 for Virtual A/B) and --block-size 4096.
    Group name & partitions: E.g., group main or qti_dynamic_partitions containing system, system_ext, product, vendor, and odm (often suffixed with _a on A/B images, even when booting a single slot).
    Alignment: Super partitions align logical extents to 1 MiB (1048576 bytes). Always round new partition sizes up to a 4096-byte block boundary and group sizes up to 1 MiB.

2. Unpack, Patch, and Resize (lpunpack + resize2fs)
Once super.img is converted to a raw image via simg2img (if sparse):

    Extract all logical partitions: Run lpunpack <raw_super.img> <work_dir>/unpacked/. This yields system.img (or system_a.img), vendor.img, product.img, etc.
    Expand and patch system.img:
        Check if system.img is ext4 (not read-only erofs—see the erofs note below).
        Run e2fsck -f -y system.img and resize2fs system.img +128M.
        Loop-mount system.img onto <work_dir>/mnt_system, run inject_native_bridge(mnt_system, bundle_dir, arch), and umount.
        Shrink back to minimum safe size with resize2fs -M system.img (plus a small ~16 MiB headroom) so the repacked super.img stays compact for GPT partition sizing.

3. Recalculate Sizes and Repack (lpmake)
lpmake will fail if --device-size is smaller than the sum of all partitions plus metadata overhead (~1 MiB at the start and end of super). Compute the new sizes dynamically in Python:
python

from __future__ import annotations

import math
import subprocess
from dataclasses import dataclass
from pathlib import Path

BLOCK_SIZE = 4096
ALIGNMENT = 1024 * 1024  # 1 MiB
METADATA_OVERHEAD = 2 * 1024 * 1024  # 2 MiB safety buffer


def _align_up(value: int, alignment: int) -> int:
    return math.ceil(value / alignment) * alignment


@dataclass(frozen=True)
class LogicalPartition:
    name: str          # e.g., "system_a" or "system"
    group: str         # e.g., "main"
    image_path: Path
    readonly: bool = True


def build_lpmake_command(
    partitions: list[LogicalPartition],
    output_super: Path,
    *,
    metadata_slots: int = 2,
    sparse: bool = False,
) -> list[str]:
    group_totals: dict[str, int] = {}
    part_args: list[str] = []

    for part in partitions:
        raw_size = part.image_path.stat().st_size
        aligned_size = _align_up(raw_size, BLOCK_SIZE)
        group_totals[part.group] = group_totals.get(part.group, 0) + aligned_size

        attrs = "readonly" if part.readonly else "none"
        part_args.extend([
            "--partition", f"{part.name}:{attrs}:{aligned_size}:{part.group}",
            "--image", f"{part.name}={part.image_path}",
        ])

    total_device_size = METADATA_OVERHEAD
    group_args: list[str] = []
    for group_name, raw_group_size in group_totals.items():
        aligned_group = _align_up(raw_group_size, ALIGNMENT)
        total_device_size += aligned_group
        group_args.extend(["--group", f"{group_name}:{aligned_group}"])

    total_device_size = _align_up(total_device_size, ALIGNMENT)

    cmd = [
        "lpmake",
        "--metadata-size", "65536",
        "--super-name", "super",
        "--metadata-slots", str(metadata_slots),
        "--device", f"super:{total_device_size}",
        *group_args,
        *part_args,
        "--output", str(output_super),
    ]
    if sparse:
        cmd.append("--sparse")
    return cmd

Use code with caution.
Note on --sparse in android_provisioner.py: Keep sparse=False when writing directly to your newly carved bare-metal GPT super partition via dd (or partclone), since dd writes raw blocks and skipping sparse conversion saves a pass.
4. Two Edge Cases to Guard Against in android_provisioner.py

    EROFS system.img (Android 13+ / LineageOS 21+): Many newer AOSP/LineageOS builds format system.img as read-only EROFS rather than ext4. resize2fs and read-write mount -o loop will fail on EROFS. Check blkid -o value -s TYPE system.img:
        If ext4: resize and mount read-write directly.
        If erofs: extract with fsck.erofs --extract=<dir> system.img (from erofs-utils), inject libndk_translation into <dir>, and rebuild with mkfs.erofs -zlz4hc system.img <dir> (preserving file_contexts via --file-contexts).
    Empty _b slot placeholders on A/B images: When lpunpack extracts an A/B super.img, system_b.img and vendor_b.img are often 0-byte files. Filter out 0-byte images when passing --image to lpmake (while still declaring --partition system_b:readonly:0:<group> if metadata_slots == 3), so lpmake doesn't error trying to read an empty image file.

5. Fitting Into Your Existing CI Matrix
Because build_lpmake_command() is pure Python taking Path objects, you can add a contract test in tests/test_android_provisioner.py that creates dummy system_a.img and vendor_a.img files in tmp_path, asserts that total_device_size aligns cleanly to 1 MiB after system_a.img expands by 128 MiB, and verifies the exact lpmake CLI flags without needing lpmake installed on the GitHub Actions runner.
Ready to look at Part 2: handling x86 APKs on arm64 hosts (both for android_provisioner.py and wsa_vhdx_packager.py), or do you want to inspect how erofs vs ext4 detection should hook into your preflight_check?
AI responses may include mistakes. Learn more
erofs vs ext4 detection
Detecting erofs vs. ext4 before mounting or resizing system.img is best done via pure-Python magic-byte inspection first (so it works without root or external binaries and can be unit-tested cleanly in CI), with blkid only as a sanity fallback.
1. Magic-Byte Signatures (Zero External Dependencies)
Both filesystems have fixed superblock magic numbers at deterministic byte offsets:

    EROFS: Magic 0xE0F5E1E2 (little-endian bytes e2 e1 f5 e0) at offset 1024 (0x400).
    ext4 (and ext2/ext3): Magic 0xEF53 (little-endian bytes 53 ef) at offset 1080 (0x438) (1024 superblock offset + 56 bytes s_magic).
    Android Sparse Image (guard check): Magic 0xED26FF3A (little-endian bytes 3a ff 26 ed) at offset 0—useful to catch if someone forgot simg2img before inspecting a logical partition image.

2. Drop-In Python Detector (detect_image_fs)
You can place this in multiboot_common.py or android_abi.py so both android_provisioner.py and wsa_vhdx_packager.py share it:
python

from __future__ import annotations

from pathlib import Path
from typing import Literal

FsType = Literal["ext4", "erofs", "android_sparse", "unknown"]

SPARSE_MAGIC = b"\x3a\xff\x26\xed"   # 0xED26FF3A at offset 0
EROFS_MAGIC = b"\xe2\xe1\xf5\xe0"    # 0xE0F5E1E2 at offset 1024 (0x400)
EXT_MAGIC = b"\x53\xef"              # 0xEF53 at offset 1080 (0x438)


def detect_image_fs(image_path: Path) -> FsType:
    if not image_path.is_file():
        raise FileNotFoundError(f"Partition image not found: {image_path}")

    with image_path.open("rb") as fh:
        header = fh.read(1100)

    if len(header) >= 4 and header[0:4] == SPARSE_MAGIC:
        return "android_sparse"
    if len(header) >= 1028 and header[1024:1028] == EROFS_MAGIC:
        return "erofs"
    if len(header) >= 1082 and header[1080:1082] == EXT_MAGIC:
        return "ext4"
    return "unknown"

Use code with caution.
3. Branching Workflow & Preflight Integration
Once detect_image_fs(system_img) identifies the filesystem type, your provisioner branches cleanly:

    If "android_sparse": Run simg2img first, then re-run detect_image_fs() on the raw output.
    If "ext4":
        Preflight tools: e2fsck, resize2fs, mount, umount (already in your e2fsprogs / util-linux list).
        Modify flow: e2fsck -f -y → resize2fs +128M → mount -o loop,rw → inject_native_bridge() → umount → resize2fs -M.
    If "erofs":
        Preflight tools: Check shutil.which("fsck.erofs") and shutil.which("mkfs.erofs") (erofs-utils package on Fedora, Debian, and Alpine) only when an EROFS image is actually detected during provisioning, so users flashing standard ext4 images aren't blocked by missing erofs-utils.
        Modify flow:
            Extract rootfs: fsck.erofs --extract=<work_dir>/erofs_root system.img
            Run inject_native_bridge(<work_dir>/erofs_root, bundle_dir, arch, apply_selinux=False)
            Rebuild EROFS (preserving Android's file_contexts if extracted from vendor_file_contexts / plat_file_contexts):
            bash

            mkfs.erofs -zlz4hc --mount-point=/system \
              --file-contexts=<extracted_file_contexts> \
              <work_dir>/system_patched.img <work_dir>/erofs_root

            Use code with caution.
        Bonus for wsa_vhdx_packager.py: On Windows/WSA-Next, WSA expects ext4 VHDX images (system.vhdx). If a user feeds an erofs system.img into wsa_vhdx_packager.py, extracting with fsck.erofs --extract straight into the mounted ext4 VHDX avoids building a temporary EROFS image altogether.

4. CI Contract Test (tests/test_android_abi.py)
You can test all four magic-byte branches in milliseconds using synthetic bytearray(1100) buffers in tmp_path:
python

def test_detect_image_fs_signatures(tmp_path: Path) -> None:
    erofs_img = tmp_path / "erofs.img"
    buf_erofs = bytearray(1100)
    buf_erofs[1024:1028] = b"\xe2\xe1\xf5\xe0"
    erofs_img.write_bytes(buf_erofs)
    assert detect_image_fs(erofs_img) == "erofs"

    ext4_img = tmp_path / "ext4.img"
    buf_ext4 = bytearray(1100)
    buf_ext4[1080:1082] = b"\x53\xef"
    ext4_img.write_bytes(buf_ext4)
    assert detect_image_fs(ext4_img) == "ext4"

    sparse_img = tmp_path / "sparse.img"
    buf_sparse = bytearray(1100)
    buf_sparse[0:4] = b"\x3a\xff\x26\xed"
    sparse_img.write_bytes(buf_sparse)
    assert detect_image_fs(sparse_img) == "android_sparse"

Use code with caution.
Ready to cover Part 2: handling x86 APKs on arm64 hosts (stripping bogus lib/x86 folders from pure-Java APKs vs. bridging real x86 native libraries on arm64), or would you like to examine extracting plat_file_contexts for mkfs.erofs first?
AI responses may include mistakes. Learn more
extracting plat_file_contexts for mkfs.erofs
When rebuilding an EROFS system.img with mkfs.erofs --file-contexts=..., you don't need external SELinux compiler tools (sefcontext_compile is only needed to go from text to binary file_contexts.bin). In modern Android (Android 10+), plat_file_contexts inside the image is already stored as plain UTF-8 text.
1. Where plat_file_contexts Lives Across Android Partition Layouts
Depending on whether the image uses a system-as-root (SAR) layout or a separate system_ext partition, check these locations in order after running fsck.erofs --extract=<work_dir>/erofs_root system.img:

    Standard SAR system.img:
        erofs_root/system/etc/selinux/plat_file_contexts
        erofs_root/etc/selinux/plat_file_contexts (when system.img isn't SAR-nested)
    Treble split with system_ext.img:
        system_ext_root/etc/selinux/system_ext_file_contexts
    Vendor / Product partitions (if present in super.img):
        vendor_root/etc/selinux/vendor_file_contexts
        product_root/etc/selinux/product_file_contexts

(Note: For rebuilding system.img specifically, plat_file_contexts alone contains all rules for /system/...—including /system/lib(64)/.*, /system/etc/binfmt_misc/.*, and /system/build.prop—so you don't even need vendor_file_contexts unless you are also rebuilding vendor.img.)
2. Two Gotchas When Feeding plat_file_contexts to mkfs.erofs

    Path prefix mismatch (--mount-point=/system):
    Inside plat_file_contexts, every regex rule starts with /system/ (for example, /system/lib64(/.*)? u:object_r:system_lib_file:s0). However, when fsck.erofs --extract unpacks a SAR system.img, the extracted folder often has a nested system/ directory (erofs_root/system/lib64/...).
        If erofs_root/system/build.prop exists, pass --mount-point=/ to mkfs.erofs so erofs_root/system/... maps to /system/... and matches /system/lib64(/.*)?.
        If erofs_root/build.prop is at the top level (non-SAR), pass --mount-point=/system so erofs_root/lib64/... gets prefixed with /system during regex matching.
    Fallback rules for /system/etc/binfmt_misc:
    Some minimal AOSP plat_file_contexts files don't have an explicit rule for /system/etc/binfmt_misc, which means files there inherit /system/etc(/.*)? u:object_r:system_file:s0 (which is valid and readable by init). However, appending explicit rules for libndk_translation / libhoudini guarantees nothing falls back to unlabeled:

3. Drop-In Python Helper (prepare_erofs_file_contexts)
This fits cleanly into android_abi.py alongside inject_native_bridge():
python

from __future__ import annotations

from pathlib import Path

EXTRA_BRIDGE_CONTEXTS = """
# Appended by multi_distro_installer for native bridge SELinux labeling
/system/lib/libndk_translation.*      u:object_r:system_lib_file:s0
/system/lib64/libndk_translation.*    u:object_r:system_lib_file:s0
/system/lib/libhoudini.*              u:object_r:system_lib_file:s0
/system/lib64/libhoudini.*            u:object_r:system_lib_file:s0
/system/etc/binfmt_misc(/.*)?         u:object_r:system_file:s0
""".strip()


def detect_erofs_mount_point(extracted_root: Path) -> str:
    """Return '/' for System-as-Root layouts, or '/system' for flat system images."""
    if (extracted_root / "system" / "build.prop").is_file():
        return "/"
    return "/system"


def prepare_erofs_file_contexts(
    extracted_root: Path,
    output_contexts: Path,
    *,
    extra_roots: tuple[Path, ...] = (),
) -> Path | None:
    """Locate plat_file_contexts, merge optional partition contexts, and append bridge rules."""
    candidates = [
        extracted_root / "system" / "etc" / "selinux" / "plat_file_contexts",
        extracted_root / "etc" / "selinux" / "plat_file_contexts",
    ]
    plat_fc = next((p for p in candidates if p.is_file()), None)
    if plat_fc is None:
        return None

    chunks = [plat_fc.read_text(encoding="utf-8", errors="replace")]

    for extra_root in extra_roots:
        for rel in (
            "etc/selinux/system_ext_file_contexts",
            "etc/selinux/product_file_contexts",
            "etc/selinux/vendor_file_contexts",
        ):
            extra_fc = extra_root / rel
            if extra_fc.is_file():
                chunks.append(extra_fc.read_text(encoding="utf-8", errors="replace"))

    chunks.append(EXTRA_BRIDGE_CONTEXTS)
    output_contexts.write_text("\n\n".join(chunks) + "\n", encoding="utf-8")
    return output_contexts

Use code with caution.
4. Exact mkfs.erofs Invocation
When rebuilding system.img in android_provisioner.py:
python

mount_point = detect_erofs_mount_point(erofs_root)
fc_file = prepare_erofs_file_contexts(erofs_root, work_dir / "merged_file_contexts")

cmd = [
    "mkfs.erofs",
    "-zlz4hc",
    f"--mount-point={mount_point}",
]
if fc_file is not None:
    cmd.extend(["--file-contexts", str(fc_file)])
cmd.extend([str(patched_system_img), str(erofs_root)])

Use code with caution.

    Why -zlz4hc: Android's kernel EROFS driver enables LZ4 decompression unconditionally in all AOSP/WSL kernels (CONFIG_EROFS_FS_ZIP=y), whereas LZMA or ZSTD inside EROFS may not be enabled in older or custom WSL kernel configs.
    Why fc_file is not None guard: If a stripped-down GSI lacks plat_file_contexts, mkfs.erofs still builds a valid image rather than crashing, while logging a warning in your provisioner output.

Would you like to move on to Part 2: handling x86 APKs on arm64 hosts (stripping unused lib/x86 folders from pure-DEX APKs vs. bridging real x86 native libraries on arm64), or check how android_abi.py integrates into your gui/?
AI responses may include mistakes. Learn more
android_abi.py integrates into your gui/
Because your gui/ directory uses PyQt6, spawns privileged Linux backend scripts via pkexec (and runs Windows WSL/WSA commands directly on Windows), and passes temporary 0600 JSON specs to the backend, android_abi.py fits cleanly into both sides of your GUI architecture:

    Unprivileged Pre-flight Inspection in PyQt6 (before pkexec):
        When the user selects an Android source directory/ZIP/tar in either the Linux Fresh Install / Android Maintenance tab or the Windows WSL/WSA tab, the GUI can call inspect_android_root() (or a lightweight inspect_android_source() wrapper that peeks at build.prop inside ZIP/tar archives without extracting GBs of images).
        Display a live ABI Status Badge directly under the Android image picker (e.g., x86_64 native only — ARM64 translation missing vs. x86_64 + libndk_translation detected).
        Automatically enable/disable the "Inject Native Bridge (libndk_translation / libhoudini)" file picker based on whether the target architecture is x86_64/amd64 and whether the image already ships with a bridge.
    Passing --native-bridge Through Your 0600 JSON Spec:
        Add an optional "native_bridge_dir": str | None field to your temporary 0600 JSON specification schema (and --native-bridge CLI flag on android_provisioner.py, multiboot_maint.py, and wsa_vhdx_packager.py).
        Validate the bundle path in the GUI with validate_bridge_bundle(Path(bridge_path), target_arch) before launching pkexec or PowerShell, so invalid folder structures fail immediately with a PyQt6 warning dialog instead of after a password prompt.
    Drop-In PyQt6 Widget Snippet (gui/android_abi_widget.py):
    This self-contained widget can be embedded in both your Linux Android installer panel and your Windows WSA-Next panel:

python

from __future__ import annotations

from pathlib import Path
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from android_abi import AbiReport, validate_bridge_bundle


class NativeBridgeSelector(QWidget):
    """OS-aware PyQt6 selector and ABI status indicator for Android cross-arch translation."""

    bridgeChanged = pyqtSignal(str)

    def __init__(self, target_arch: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._target_arch = target_arch

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.status_label = QLabel("ABI Status: Select an Android image source to inspect.")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        row = QHBoxLayout()
        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText("Optional: path to libndk_translation / libhoudini bundle dir...")
        self.path_edit.textChanged.connect(self._on_text_changed)

        self.browse_btn = QPushButton("Browse Bridge...")
        self.browse_btn.clicked.connect(self._browse_bundle)

        row.addWidget(self.path_edit)
        row.addWidget(self.browse_btn)
        layout.addLayout(row)

        self._apply_arch_availability()

    def set_target_arch(self, target_arch: str) -> None:
        self._target_arch = target_arch
        self._apply_arch_availability()

    def _apply_arch_availability(self) -> None:
        is_x86 = self._target_arch in ("x86_64", "amd64")
        self.path_edit.setEnabled(is_x86)
        self.browse_btn.setEnabled(is_x86)
        if not is_x86:
            self.path_edit.clear()
            self.status_label.setText(
                f"Target architecture is {self._target_arch}: ARM64 APKs run natively; "
                "x86-to-arm64 injection is not applicable."
            )

    def update_from_report(self, report: AbiReport) -> None:
        abis = ", ".join(report.abilist) if report.abilist else "unknown"
        if report.supports_cross_arch:
            self.status_label.setText(
                f"ABI Status: Ready ({abis}) — active bridge: {report.native_bridge}"
            )
        else:
            warn_text = " ".join(report.warnings) if report.warnings else "No cross-arch bridge detected."
            self.status_label.setText(f"ABI Status: {warn_text} (Detected: {abis})")

    def selected_bridge_dir(self) -> str | None:
        raw = self.path_edit.text().strip()
        return raw if raw else None

    def _browse_bundle(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Select Native Bridge Bundle Directory")
        if chosen:
            self.path_edit.setText(chosen)

    def _on_text_changed(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned:
            self.bridgeChanged.emit("")
            return
        try:
            bridge_name = validate_bridge_bundle(Path(cleaned), self._target_arch)
            self.status_label.setText(f"Valid bridge bundle selected: {bridge_name}")
            self.bridgeChanged.emit(cleaned)
        except (FileNotFoundError, ValueError) as exc:
            self.status_label.setText(f"Invalid bridge bundle: {exc}")
            self.bridgeChanged.emit("")

Use code with caution.

    CI / Headless Testing Compatibility:
        Since your GitHub Actions runner (ci.yml) runs headless without a display server, you can test NativeBridgeSelector in tests/ using QT_QPA_PLATFORM=offscreen (if PyQt6 is installed in CI) or keep all validation logic inside android_abi.py so the widget stays a thin UI wrapper over already-tested functions.

Would you like to move on to Part 2: handling x86 APKs on arm64 hosts (such as a pre-install APK repacker to strip bogus lib/x86 directories from pure-DEX APKs and how to route true x86 native binaries on arm64), or inspect peeking inside ZIP/tar Android archives without full extraction for that GUI status label?
AI responses may include mistakes. Learn more
peeking inside ZIP/tar Android archives
Peeking inside ZIP and tar Android archives without extracting multi-gigabyte images lets your PyQt6 GUI update its ABI status badge in milliseconds—even before pkexec is called.
Because build.prop files are small UTF-8 text files (usually 4–12 KB), Python's standard zipfile and tarfile modules can stream just those entries into memory.
1. What Cases to Handle in inspect_android_source()
Depending on how the user supplies the Android build to android_provisioner.py or wsa_vhdx_packager.py, build.prop can sit in one of three places:

    Case A — Unpacked AOSP output directory (out/target/product/<device>/): Plain text files exist directly at system/build.prop, system_ext/etc/build.prop, and vendor/build.prop alongside system.img.
    Case B — File-level archive (.zip, .tar, .tar.gz, .tgz, .tar.xz): Contains system/build.prop (or IMAGES/system/build.prop / build.prop) directly as archive members.
    Case C — Image-only archive (OTA payload.bin, super.img, or raw system.img): build.prop is packed inside an ext4/erofs filesystem image rather than exposed as a top-level archive member. In this case, your GUI should return a clean "pending_image_unpack" status so the UI displays "Will inspect ABI after image extraction" instead of showing a false error.

2. Drop-In Archive Peeker (inspect_android_source)
Add this function to android_abi.py using only standard-library modules (zipfile, tarfile, pathlib) so it works on both Linux and Windows hosts with zero extra dependencies:
python

from __future__ import annotations

import tarfile
import zipfile
from pathlib import Path

from android_abi import AbiReport, _split_csv, inspect_android_root

_PROP_SUFFIXES = (
    "system/build.prop",
    "system_ext/etc/build.prop",
    "vendor/build.prop",
    "build.prop",
)


def _parse_prop_text(text: str) -> dict[str, str]:
    props: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        props[key.strip()] = value.strip()
    return props


def _build_report_from_archive_entries(
    merged_props: dict[str, str],
    all_member_names: set[str],
    target_arch: str,
) -> AbiReport:
    if not merged_props:
        return AbiReport(
            target_arch=target_arch,
            abilist=(),
            abilist32=(),
            abilist64=(),
            native_bridge="",
            bridge_lib_present=False,
            warnings=("build.prop is inside packed .img/payload.bin; ABI will be checked during staging.",),
        )

    abilist = _split_csv(merged_props.get("ro.product.cpu.abilist", ""))
    abilist32 = _split_csv(merged_props.get("ro.product.cpu.abilist32", ""))
    abilist64 = _split_csv(merged_props.get("ro.product.cpu.abilist64", ""))
    bridge = merged_props.get("ro.dalvik.vm.native.bridge", "")

    bridge_lib_present = False
    if bridge and bridge != "0":
        bridge_lib_present = any(
            name.endswith(f"/lib64/{bridge}") or name.endswith(f"/lib/{bridge}")
            for name in all_member_names
        )

    warnings: list[str] = []
    if target_arch in ("x86_64", "amd64") and "arm64-v8a" not in abilist:
        warnings.append("x86_64 archive lacks arm64-v8a in abilist; ARM APKs will fail to install.")
    if bridge and bridge != "0" and not bridge_lib_present:
        warnings.append(f"Native bridge '{bridge}' declared in build.prop but not found in archive tree.")
    if target_arch in ("arm64", "aarch64") and "x86" not in abilist:
        warnings.append("arm64 archive lacks x86 translation; x86-only APKs will fail ABI checks.")

    return AbiReport(
        target_arch=target_arch,
        abilist=abilist,
        abilist32=abilist32,
        abilist64=abilist64,
        native_bridge=bridge,
        bridge_lib_present=bridge_lib_present,
        warnings=tuple(warnings),
    )


def inspect_android_source(source_path: Path, target_arch: str) -> AbiReport:
    """Inspect an unpacked directory, ZIP, or tar archive without full extraction."""
    if source_path.is_dir():
        # Check for IMAGES/ subdirectory used by some fastboot bundles
        candidate = source_path / "IMAGES" if (source_path / "IMAGES").is_dir() else source_path
        return inspect_android_root(candidate, target_arch)

    if not source_path.is_file():
        raise FileNotFoundError(f"Android source not found: {source_path}")

    merged_props: dict[str, str] = {}
    member_names: set[str] = set()

    if zipfile.is_zipfile(source_path):
        with zipfile.ZipFile(source_path, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                norm = info.filename.replace("\\", "/")
                member_names.add(norm)
                if any(norm == s or norm.endswith(f"/{s}") for s in _PROP_SUFFIXES):
                    data = zf.read(info).decode("utf-8", errors="replace")
                    merged_props.update(_parse_prop_text(data))
        return _build_report_from_archive_entries(merged_props, member_names, target_arch)

    if tarfile.is_tarfile(source_path):
        with tarfile.open(source_path, "r:*") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                norm = member.name.lstrip("./").replace("\\", "/")
                member_names.add(norm)
                if any(norm == s or norm.endswith(f"/{s}") for s in _PROP_SUFFIXES):
                    extracted = tf.extractfile(member)
                    if extracted is not None:
                        data = extracted.read().decode("utf-8", errors="replace")
                        merged_props.update(_parse_prop_text(data))
        return _build_report_from_archive_entries(merged_props, member_names, target_arch)

    # Single .img or payload.bin passed directly
    return _build_report_from_archive_entries({}, set(), target_arch)

Use code with caution.
3. Performance Tip for Large .tar.xz / .tar.gz Archives in PyQt6

    ZIP files (zipfile): Reading the central directory is O(1) instant even on a 6 GB fastboot ZIP, so you can call inspect_android_source() directly on the UI thread.
    Compressed tarballs (.tar.xz / .tar.zst): tf.getmembers() scans the compressed stream sequentially. Run inspect_android_source() inside a lightweight QThread (or concurrent.futures.ThreadPoolExecutor) when source_path.suffix is .xz, .gz, or .tgz so the PyQt6 window never stutters while scanning a large archive.

Would you like to move on to Part 2: handling x86 APKs on arm64 hosts (stripping unused lib/x86 folders from pure-DEX APKs and routing standalone x86 binaries via Box64/Box32), or write the contract tests for inspect_android_source()?
AI responses may include mistakes. Learn more
contract tests for inspect_android_source()
Here are the contract tests for inspect_android_source(), ready to append to tests/test_android_abi.py. They cover all four source formats (unpacked IMAGES/ directories, ZIP archives, .tar.gz archives, and raw .img / payload.bin fallbacks) across both x86_64 and aarch64 targets using only Python's standard library and tmp_path.
python

import io
import tarfile
import zipfile
from pathlib import Path

import pytest

from android_abi import inspect_android_source


def test_inspect_android_source_directory_with_images_subdir(tmp_path: Path) -> None:
    images_dir = tmp_path / "IMAGES" / "system"
    (images_dir / "lib64").mkdir(parents=True)
    (images_dir / "build.prop").write_text(
        "ro.product.cpu.abilist=x86_64,x86,arm64-v8a,armeabi-v7a\n"
        "ro.dalvik.vm.native.bridge=libndk_translation.so\n",
        encoding="utf-8",
    )
    (images_dir / "lib64" / "libndk_translation.so").write_bytes(b"\x7fELFdummy")

    report = inspect_android_source(tmp_path, "x86_64")
    assert report.supports_cross_arch
    assert report.native_bridge == "libndk_translation.so"
    assert report.warnings == ()


def test_inspect_android_source_zip_archive(tmp_path: Path) -> None:
    zip_path = tmp_path / "lineage-x86_64.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(
            "system/build.prop",
            "ro.product.cpu.abilist=x86_64,x86,arm64-v8a\n"
            "ro.dalvik.vm.native.bridge=libhoudini.so\n",
        )
        zf.writestr("system/lib64/libhoudini.so", b"\x7fELFdummy")

    report = inspect_android_source(zip_path, "amd64")
    assert report.supports_cross_arch
    assert report.bridge_lib_present
    assert "arm64-v8a" in report.abilist


def test_inspect_android_source_zip_warns_when_bridge_so_missing(tmp_path: Path) -> None:
    zip_path = tmp_path / "broken-bridge.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(
            "system/build.prop",
            "ro.product.cpu.abilist=x86_64,x86,arm64-v8a\n"
            "ro.dalvik.vm.native.bridge=libndk_translation.so\n",
        )

    report = inspect_android_source(zip_path, "x86_64")
    assert not report.supports_cross_arch
    assert not report.bridge_lib_present
    assert any("not found in archive tree" in w for w in report.warnings)


def test_inspect_android_source_tar_archive_arm64(tmp_path: Path) -> None:
    tar_path = tmp_path / "aosp-arm64.tar.gz"
    prop_bytes = b"ro.product.cpu.abilist=arm64-v8a,armeabi-v7a\n"

    with tarfile.open(tar_path, "w:gz") as tf:
        info = tarfile.TarInfo(name="./system/build.prop")
        info.size = len(prop_bytes)
        tf.addfile(info, io.BytesIO(prop_bytes))

    report = inspect_android_source(tar_path, "aarch64")
    assert not report.supports_cross_arch
    assert "arm64-v8a" in report.abilist
    assert any("lacks x86 translation" in w for w in report.warnings)


def test_inspect_android_source_packed_img_or_payload_graceful_fallback(tmp_path: Path) -> None:
    payload_path = tmp_path / "payload.bin"
    payload_path.write_bytes(b"CrAU\x00\x00\x00\x02dummy_ota_payload")

    report = inspect_android_source(payload_path, "x86_64")
    assert not report.supports_cross_arch
    assert report.abilist == ()
    assert any("inside packed .img/payload.bin" in w for w in report.warnings)


def test_inspect_android_source_missing_path_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="Android source not found"):
        inspect_android_source(tmp_path / "does_not_exist.zip", "x86_64")

Use code with caution.
CI Notes for .github/workflows/ci.yml

    Ruff & Mypy clean: All functions use explicit Path / None type annotations and avoid unused variables, matching your existing Ruff and Mypy gates.
    Matrix coverage: Parameterizing @pytest.mark.parametrize("arch", ["x86_64", "amd64"]) or running under your existing 2×2 (aarch64 × x86_64) GitHub Actions matrix ensures path normalization (\ vs /) behaves identically across Linux and Windows runners.

Ready to tackle Part 2: handling x86 APKs on arm64 hosts (stripping unused lib/x86 folders from pure-DEX APKs and routing standalone x86 binaries via Box64/Box32), or do you want to wire inspect_android_source() into wsa_vhdx_packager.py first?
AI responses may include mistakes. Learn more
Please,
Here is how to wire inspect_android_source() (and the optional --native-bridge injection hook) cleanly into wsa_vhdx_packager.py, preserving your existing manifest structure, WSL helper-distro workflow, and contract-test compatibility.
1. Three Integration Points in wsa_vhdx_packager.py

    Pre-flight ABI Inspection (Windows Host, Before Spawning WSL):
        Call inspect_android_source(android_source, target_arch) right after resolving the input source path and target architecture (x86_64 vs. arm64).
        If --native-bridge is provided on the CLI, call validate_bridge_bundle(bridge_dir, target_arch) immediately so invalid directories fail fast before creating any VHDX files.
    In-WSL Staging Hook (Inside --helper-distro):
        When your helper WSL distribution unpacks or mounts system.img (whether ext4 or erofs) to populate system.vhdx:
            If --native-bridge was supplied, run inject_native_bridge() on the mounted system tree before unmounting and sealing system.vhdx.
            Run inspect_android_root() on the mounted system tree so even packed .img / payload.bin inputs get an accurate post-staging AbiReport.
    Manifest Metadata Enrichment (manifest.json):
        Record abi_support (abilist, native_bridge, supports_cross_arch, and warnings) inside your generated VHDX manifest. This lets wsa_host_orchestrator.py and the PyQt6 GUI display cross-architecture readiness when serving cached VHDX streams.

2. Drop-In Helper & Manifest Schema Extension (wsa_vhdx_packager.py)
python

from __future__ import annotations

import argparse
import logging
from dataclasses import asdict
from pathlib import Path
from typing import Any

from android_abi import (
    AbiReport,
    inject_native_bridge,
    inspect_android_root,
    inspect_android_source,
    validate_bridge_bundle,
)

logger = logging.getLogger(__name__)


def add_abi_cli_arguments(parser: argparse.ArgumentParser) -> None:
    """Register native-bridge CLI options on wsa_vhdx_packager's argument parser."""
    parser.add_argument(
        "--native-bridge",
        type=Path,
        default=None,
        help="Optional directory containing libndk_translation or libhoudini overlay for x86_64 builds.",
    )
    parser.add_argument(
        "--strict-abi",
        action="store_true",
        help="Abort packaging if the Android image lacks cross-architecture APK translation.",
    )


def preflight_wsa_abi(
    android_source: Path,
    target_arch: str,
    native_bridge_dir: Path | None = None,
    *,
    strict_abi: bool = False,
) -> AbiReport:
    """Validate source ABI properties and optional bridge bundle before WSL VHDX creation."""
    if native_bridge_dir is not None:
        bridge_name = validate_bridge_bundle(native_bridge_dir, target_arch)
        logger.info("Validated native bridge overlay (%s) at %s", bridge_name, native_bridge_dir)

    report = inspect_android_source(android_source, target_arch)
    for warning in report.warnings:
        logger.warning("ABI preflight: %s", warning)

    if strict_abi and native_bridge_dir is None and not report.supports_cross_arch:
        raise ValueError(
            f"Strict ABI check failed for {target_arch}: "
            f"abilist={list(report.abilist)}, bridge={report.native_bridge or 'none'}"
        )

    return report


def finalize_staged_system_tree(
    mounted_system_root: Path,
    target_arch: str,
    native_bridge_dir: Path | None = None,
) -> AbiReport:
    """Inject native bridge (if requested) and return final post-staging ABI report."""
    if native_bridge_dir is not None:
        return inject_native_bridge(
            mounted_system_root,
            native_bridge_dir,
            target_arch,
            apply_selinux=True,
        )
    return inspect_android_root(mounted_system_root, target_arch)


def format_abi_manifest_section(report: AbiReport) -> dict[str, Any]:
    """Serialize AbiReport for inclusion in wsa_vhdx_packager's manifest.json."""
    raw = asdict(report)
    raw["abilist"] = list(report.abilist)
    raw["abilist32"] = list(report.abilist32)
    raw["abilist64"] = list(report.abilist64)
    raw["warnings"] = list(report.warnings)
    raw["supports_cross_arch"] = report.supports_cross_arch
    return raw

Use code with caution.
3. Wiring Into Your Existing Packaging Flow
Inside your main package_wsa_images(...) function in wsa_vhdx_packager.py:

    At startup: Call abi_report = preflight_wsa_abi(android_source, target_arch, args.native_bridge, strict_abi=args.strict_abi).
    Inside the WSL helper staging step (where system.vhdx is mounted before umount + zstd compression):
        If you pass --native-bridge into WSL, translate its Windows path via wslpath -u (reusing the same Windows-to-WSL path helper you already use for --android-source).
        Call abi_report = finalize_staged_system_tree(wsl_system_mount, target_arch, wsl_bridge_path) so abi_report reflects the actual packaged VHDX even when the input was a raw super.img or system.img.
    When writing manifest.json: Add "abi": format_abi_manifest_section(abi_report) alongside your existing partition hashes and sizes.

4. Contract Test Addition (tests/test_wsa_vhdx_packager.py)
To keep your existing Windows/WSL-free contract tests green while covering the new hooks:

    Test preflight_wsa_abi() with an x86_64 directory lacking libndk_translation.so (strict_abi=False logs a warning and succeeds; strict_abi=True raises ValueError).
    Test format_abi_manifest_section() to assert JSON-serializable list types (no tuple serialization surprises) and supports_cross_arch == True after finalize_staged_system_tree().

Ready to move on to Part 2: handling x86 APKs on arm64 hosts (stripping unused lib/x86 folders from pure-DEX APKs and routing standalone x86 binaries via Box64/Box32), or would you like to inspect the wsl_multi_distro_installer.py CLI passthrough for --native-bridge?
AI responses may include mistakes. Learn more
wsl_multi_distro_installer.py CLI passthrough
To pass --native-bridge and --strict-abi cleanly through wsl_multi_distro_installer.py to wsa_vhdx_packager.py (and keep your existing tests/test_wsl.py contract tests green), wire the arguments into both your CLI parser and the wsa_vhdx_packager.py subprocess builder.
1. CLI Argument Registration (wsl_multi_distro_installer.py)
Register the flags alongside your existing --android-source and --wsa-next-exe options so users can invoke them directly from PowerShell:
python

parser.add_argument(
    "--native-bridge",
    type=Path,
    default=None,
    help="Optional directory containing libndk_translation or libhoudini overlay for x86_64 Android builds.",
)
parser.add_argument(
    "--strict-abi",
    action="store_true",
    help="Fail Android packaging if cross-architecture ABI translation is missing.",
)

Use code with caution.
2. Argument Validation & Subprocess Command Builder
Before spawning wsa_vhdx_packager.py (or running preflight_wsa_abi() directly in Python), validate that --native-bridge and --strict-abi are only used when android_aosp is selected, and forward them cleanly into your packager invocation:
python

from __future__ import annotations

from pathlib import Path
import sys


def validate_wsl_android_abi_args(
    selected_distros: list[str],
    native_bridge: Path | None,
    strict_abi: bool,
) -> None:
    """Reject Android-specific ABI flags when android_aosp is not selected."""
    if (native_bridge is not None or strict_abi) and "android_aosp" not in selected_distros:
        raise ValueError("--native-bridge and --strict-abi require --distro android_aosp.")
    if native_bridge is not None and not native_bridge.is_dir():
        raise FileNotFoundError(f"Native bridge directory not found: {native_bridge}")


def build_wsa_packager_command(
    packager_script: Path,
    *,
    root_dir: Path,
    helper_distro: str,
    android_source: Path,
    native_bridge: Path | None = None,
    strict_abi: bool = False,
) -> list[str]:
    """Build subprocess argv for wsa_vhdx_packager.py without mutating existing default flags."""
    cmd = [
        sys.executable,
        str(packager_script),
        "--root",
        str(root_dir),
        "--helper-distro",
        helper_distro,
        "--android-source",
        str(android_source),
    ]
    if native_bridge is not None:
        cmd.extend(["--native-bridge", str(native_bridge.resolve())])
    if strict_abi:
        cmd.append("--strict-abi")
    return cmd

Use code with caution.
3. Why Keeping Optional Flags Conditional Matters for tests/test_wsl.py

    Zero regression on existing contract tests: Because --native-bridge and --strict-abi are only appended to cmd when explicitly set, any existing assertions in tests/test_wsl.py that inspect the exact wsa_vhdx_packager.py CLI argument list remain 100% unchanged.
    Host-side path resolution: Calling native_bridge.resolve() on Windows before forwarding ensures wsa_vhdx_packager.py receives an absolute drive-letter path (such as D:\bridges\ndk_translation) that converts reliably via wslpath -u inside --helper-distro.

4. Example End-to-End Invocation & Contract Tests
Users on x86_64 Windows can now provision Fedora + Android with ARM64 APK translation in a single command:
powershell

python .\wsl_multi_distro_installer.py `
  --root D:\WSL `
  --helper-distro Debian `
  --distro fedora_kde `
  --distro android_aosp `
  --rootfs fedora_kde=D:\rootfs\fedora.tar `
  --android-source D:\aosp\out\target\product\wsa_x86_64 `
  --native-bridge D:\bridges\libndk_translation `
  --wsa-next-exe D:\src\wsa-next\bin\WSA-Next.exe `
  --username dev

Use code with caution.
And in tests/test_wsl.py, you can verify both the guard and the passthrough without invoking Windows or WSL:
python

from pathlib import Path
import pytest
from wsl_multi_distro_installer import (
    build_wsa_packager_command,
    validate_wsl_android_abi_args,
)


def test_validate_wsl_android_abi_args_rejects_without_android(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="require --distro android_aosp"):
        validate_wsl_android_abi_args(["fedora_kde"], tmp_path, False)


def test_build_wsa_packager_command_appends_abi_flags(tmp_path: Path) -> None:
    bridge = tmp_path / "ndk_bridge"
    bridge.mkdir()
    cmd = build_wsa_packager_command(
        Path("wsa_vhdx_packager.py"),
        root_dir=tmp_path / "WSL",
        helper_distro="Debian",
        android_source=tmp_path / "aosp",
        native_bridge=bridge,
        strict_abi=True,
    )
    assert "--native-bridge" in cmd
    assert str(bridge.resolve()) in cmd
    assert "--strict-abi" in cmd

Use code with caution.
Ready to move on to Part 2: handling x86 APKs on arm64 hosts (stripping unused lib/x86 folders from pure-DEX APKs and routing standalone x86 binaries via Box64/Box32), or would you like to wire these same --native-bridge / --strict-abi fields into gui/'s Windows WSL/WSA JSON spec?
AI responses may include mistakes. Learn more
Wire these same --native-bridge / --strict-abi fields into gui/'s Windows WSL/WSA JSON spec, please.
Here is how to wire --native-bridge and --strict-abi cleanly into gui/'s 0600 JSON specification pipeline and its Windows WSL/WSA panel, keeping the GUI thin and preserving your existing 0600 temp-file cleanup contract.
1. JSON Spec Schema & Serializer (gui/ → wsl_multi_distro_installer.py)
Extend your temporary 0600 JSON specification payload with two optional top-level keys (native_bridge and strict_abi) that default cleanly to None and False when android_aosp isn't selected:
python

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class WslInstallSpec:
    root_dir: str
    helper_distro: str
    distros: list[str]
    rootfs_map: dict[str, str]
    username: str
    android_source: str | None = None
    wsa_next_exe: str | None = None
    native_bridge: str | None = None
    strict_abi: bool = False


def write_secure_wsl_spec(spec: WslInstallSpec) -> Path:
    """Write a temporary 0600 JSON spec file for the WSL/WSA backend runner."""
    fd, raw_path = tempfile.mkstemp(prefix="wsl_spec_", suffix=".json")
    spec_path = Path(raw_path)
    try:
        os.chmod(spec_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(asdict(spec), fh, indent=2)
    except Exception:
        spec_path.unlink(missing_ok=True)
        raise
    return spec_path

Use code with caution.
2. Backend Loader (wsl_multi_distro_installer.py --spec-file)
In wsl_multi_distro_installer.py, map those JSON keys onto your existing validate_wsl_android_abi_args() and build_wsa_packager_command() helpers right before unlinking the 0600 spec file:
python

def load_and_delete_wsl_spec(spec_path: Path) -> WslInstallSpec:
    """Read the 0600 GUI spec file and delete it immediately after loading."""
    try:
        payload = json.loads(spec_path.read_text(encoding="utf-8"))
    finally:
        spec_path.unlink(missing_ok=True)

    return WslInstallSpec(
        root_dir=str(payload["root_dir"]),
        helper_distro=str(payload["helper_distro"]),
        distros=[str(d) for d in payload.get("distros", [])],
        rootfs_map={str(k): str(v) for k, v in payload.get("rootfs_map", {}).items()},
        username=str(payload["username"]),
        android_source=str(payload["android_source"]) if payload.get("android_source") else None,
        wsa_next_exe=str(payload["wsa_next_exe"]) if payload.get("wsa_next_exe") else None,
        native_bridge=str(payload["native_bridge"]) if payload.get("native_bridge") else None,
        strict_abi=bool(payload.get("strict_abi", False)),
    )

Use code with caution.
(Note: Because load_and_delete_wsl_spec() deletes spec_path in a finally: block, malformed specs never linger on disk even if validation fails.)
3. Connecting NativeBridgeSelector in Your Windows WSL/WSA Panel
Inside your PyQt6 Windows WSL/WSA tab, embed the NativeBridgeSelector widget alongside a QCheckBox("Strict ABI check (require cross-arch translation)"), enable both only when android_aosp is checked, and update the ABI status badge automatically whenever --android-source changes:
python

from __future__ import annotations

import platform
from pathlib import Path
from PyQt6.QtWidgets import QCheckBox, QVBoxLayout, QWidget

from android_abi import inspect_android_source
from gui.android_abi_widget import NativeBridgeSelector


def _host_target_arch() -> str:
    machine = platform.machine().lower()
    return "arm64" if machine in ("arm64", "aarch64") else "x86_64"


class WsaAbiPanelSection(QWidget):
    """Sub-panel inside the GUI's Windows WSL/WSA view for Android ABI options."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._arch = _host_target_arch()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.bridge_selector = NativeBridgeSelector(self._arch, self)
        self.strict_abi_checkbox = QCheckBox(
            "Strict ABI check (abort if cross-architecture translation is missing)"
        )

        layout.addWidget(self.bridge_selector)
        layout.addWidget(self.strict_abi_checkbox)

    def set_android_selected(self, enabled: bool) -> None:
        self.setVisible(enabled)
        if not enabled:
            self.bridge_selector.path_edit.clear()
            self.strict_abi_checkbox.setChecked(False)

    def on_android_source_changed(self, source_text: str) -> None:
        cleaned = source_text.strip()
        if not cleaned:
            return
        source_path = Path(cleaned)
        if not source_path.exists():
            return
        try:
            report = inspect_android_source(source_path, self._arch)
            self.bridge_selector.update_from_report(report)
        except OSError as exc:
            self.bridge_selector.status_label.setText(f"ABI inspection skipped: {exc}")

    def export_spec_fields(self) -> tuple[str | None, bool]:
        if not self.isVisible():
            return None, False
        return (
            self.bridge_selector.selected_bridge_dir(),
            self.strict_abi_checkbox.isChecked(),
        )

Use code with caution.
4. Headless Contract Test for the JSON Spec Roundtrip (tests/test_wsl.py)
You can verify the 0600 creation, native_bridge / strict_abi serialization, and immediate deletion upon loading without PyQt6 or Windows:
python

from pathlib import Path
from wsl_multi_distro_installer import (
    WslInstallSpec,
    load_and_delete_wsl_spec,
    write_secure_wsl_spec,
)


def test_wsl_spec_roundtrip_deletes_file_and_preserves_abi_fields(tmp_path: Path) -> None:
    bridge_dir = tmp_path / "libndk_translation"
    bridge_dir.mkdir()

    spec = WslInstallSpec(
        root_dir=str(tmp_path / "WSL"),
        helper_distro="Debian",
        distros=["fedora_kde", "android_aosp"],
        rootfs_map={"fedora_kde": str(tmp_path / "fedora.tar")},
        username="dev",
        android_source=str(tmp_path / "aosp"),
        wsa_next_exe=str(tmp_path / "WSA-Next.exe"),
        native_bridge=str(bridge_dir),
        strict_abi=True,
    )

    spec_file = write_secure_wsl_spec(spec)
    assert spec_file.is_file()

    loaded = load_and_delete_wsl_spec(spec_file)
    assert not spec_file.exists()
    assert loaded.native_bridge == str(bridge_dir)
    assert loaded.strict_abi is True

Use code with caution.
Ready to move on to Part 2: handling x86 APKs on arm64 hosts (stripping unused lib/x86 folders from pure-DEX APKs and routing standalone x86 binaries via Box64/Box32), or do you want to mirror these same native_bridge / strict_abi fields into your Linux bare-metal Android JSON spec as well?
AI responses may include mistakes. Learn more
Mirror these same native_bridge / strict_abi fields into your Linux bare-metal Android JSON spec as well, please..
Here is how to mirror native_bridge and strict_abi into your Linux bare-metal Android JSON spec (multi_distro_installer.py, multiboot_maint.py, android_provisioner.py, and your Linux PyQt6 panels) so both platforms share an identical schema and validation path.
1. Shared Linux Bare-Metal Spec Fields (multiboot_common.py)
Define a shared dataclass/helper in multiboot_common.py so both fresh installs (multi_distro_installer.py) and maintenance installs (multiboot_maint.py) read the exact same 0600 JSON schema from pkexec:
python

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class BareMetalAndroidSpec:
    source_path: str
    userdata_gb: int
    native_bridge: str | None = None
    strict_abi: bool = False


def parse_baremetal_android_spec(payload: dict[str, object]) -> BareMetalAndroidSpec | None:
    """Extract optional Android provisioning fields from a Linux GUI 0600 JSON spec."""
    raw_android = payload.get("android")
    if not isinstance(raw_android, dict):
        return None

    raw_bridge = raw_android.get("native_bridge")
    return BareMetalAndroidSpec(
        source_path=str(raw_android["source_path"]),
        userdata_gb=int(raw_android.get("userdata_gb", 16)),
        native_bridge=str(raw_bridge) if raw_bridge else None,
        strict_abi=bool(raw_android.get("strict_abi", False)),
    )


def write_secure_linux_spec(payload: dict[str, object]) -> Path:
    """Write a temporary 0600 JSON spec file for pkexec execution on Linux."""
    fd, raw_path = tempfile.mkstemp(prefix="multiboot_spec_", suffix=".json")
    spec_path = Path(raw_path)
    try:
        os.chmod(spec_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
    except Exception:
        spec_path.unlink(missing_ok=True)
        raise
    return spec_path


def load_and_delete_linux_spec(spec_path: Path) -> dict[str, object]:
    """Load the 0600 Linux spec inside the privileged backend and delete it immediately."""
    try:
        data = json.loads(spec_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Invalid JSON spec format: expected top-level object.")
        return data
    finally:
        spec_path.unlink(missing_ok=True)

Use code with caution.
2. Forwarding Into android_provisioner.py & multiboot_maint.py
Add --native-bridge and --strict-abi to android_provisioner.py (and multiboot_maint.py's Android install/reinstall flow) so CLI users and the pkexec spec loader execute the exact same validation and injection steps:

    Preflight check before partitioning: Run preflight_wsa_abi(Path(spec.source_path), target_arch, bridge_path, strict_abi=spec.strict_abi) (which you can rename to preflight_android_abi() in android_abi.py so its name fits both bare-metal and WSL).
    Partition sizing buffer when --native-bridge is set: In android_provisioner.py, when computing the GPT super (or system) partition size before carving space out of MULTIBOOT_POOL, add +128 MiB (128 * 1024 * 1024 bytes) to the calculated super partition allocation whenever native_bridge is supplied so the repacked super.img never overflows its GPT partition boundary.
    Post-unpack injection: After unpacking super.img (or mounting system.img directly for non-dynamic partitions), call finalize_staged_system_tree() before lpmake repacks super.img and flashes it to disk.

3. Reusing WsaAbiPanelSection Across Both GUI Views
Because WsaAbiPanelSection (from gui/android_abi_widget.py) only depends on android_abi.inspect_android_source() and validate_bridge_bundle(), rename it to AndroidAbiPanelSection and embed it in three places in your PyQt6 GUI:

    Linux Fresh Installer View: Shown whenever android_aosp is checked in the target OS list.
    Linux Maintenance View (Install / Reinstall Android dialog): Shown next to the image/archive picker and userdata size spinner.
    Windows WSL/WSA View: Shown whenever android_aosp is checked.

When building the 0600 JSON spec in the Linux GUI before invoking pkexec:
python

bridge_dir, strict_abi = self.android_abi_section.export_spec_fields()
spec_payload["android"] = {
    "source_path": android_source_text,
    "userdata_gb": userdata_gb,
    "native_bridge": bridge_dir,
    "strict_abi": strict_abi,
}
spec_path = write_secure_linux_spec(spec_payload)

Use code with caution.
4. CI Contract Test (tests/test_android_provisioner.py)
Add a contract test verifying that parse_baremetal_android_spec() handles both legacy specs (without native_bridge/strict_abi) and updated specs, and that load_and_delete_linux_spec() removes the 0600 file even on malformed JSON:
python

from pathlib import Path
import pytest
from multiboot_common import (
    load_and_delete_linux_spec,
    parse_baremetal_android_spec,
    write_secure_linux_spec,
)


def test_baremetal_android_spec_roundtrip_and_cleanup(tmp_path: Path) -> None:
    bridge = tmp_path / "ndk_bridge"
    bridge.mkdir()
    payload: dict[str, object] = {
        "target_disk": "/dev/nvme0n1",
        "os_ids": ["fedora_kde", "android_aosp"],
        "android": {
            "source_path": str(tmp_path / "lineage.zip"),
            "userdata_gb": 32,
            "native_bridge": str(bridge),
            "strict_abi": True,
        },
    }

    spec_file = write_secure_linux_spec(payload)
    loaded = load_and_delete_linux_spec(spec_file)
    assert not spec_file.exists()

    android_spec = parse_baremetal_android_spec(loaded)
    assert android_spec is not None
    assert android_spec.native_bridge == str(bridge)
    assert android_spec.strict_abi is True
    assert android_spec.userdata_gb == 32


def test_load_and_delete_linux_spec_cleans_up_on_corrupt_json(tmp_path: Path) -> None:
    bad_file = tmp_path / "corrupt.json"
    bad_file.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ValueError):
        load_and_delete_linux_spec(bad_file)
    assert not bad_file.exists()

Use code with caution.
Ready to move on to Part 2: handling x86 APKs on arm64 hosts (building an APK ABI sanitizer/repacker for pure-DEX apps with bogus lib/x86 folders and routing standalone x86 ELF binaries via Box64/Box32)?
AI responses may include mistakes. Learn more
Yes, please.
Handling x86 APKs on arm64 Android hosts requires separating APKs into three buckets, because Android's PackageManager rejects any APK containing a lib/x86/ folder if arm64 is the only declared ABI—even when those x86 libraries are never actually called at runtime.
Here is how to build a clean, pure-Python APK ABI Analyzer & Repacker (apk_abi_helper.py) plus a Box64/Box32 binfmt_misc integration for arm64 Android images in your repo.
1. The Three Types of "x86-Only" APKs
When a user tries to install an x86 APK on an arm64 host (adb install fails with INSTALL_FAILED_NO_MATCHING_ABIS), one of three things is inside the ZIP archive:

    Mislabeled / Pure-DEX APKs (Zero native code): The APK contains no lib/ directory at all, or lib/x86/ only holds empty/unused stub files while all app logic is Java/Kotlin (classes.dex). Stripping lib/x86* and re-signing makes it run natively on arm64 at 100% speed.
    Bundled Standalone CLI Binaries (assets/ or lib/x86/lib*_exec.so): Many apps package standalone x86 or x86_64 Linux executables (such as ffmpeg, aria2c, or game servers) disguised as .so files inside lib/x86/ so Android extracts them during install, then launches them via ProcessBuilder. Because your repo already compiles Box64 + Box32 for arm64, registering Box64/Box32 via binfmt_misc inside your arm64 Android rootfs allows the kernel to execute those extracted x86/x86_64 binaries transparently.
    True JNI Native Apps (System.loadLibrary()): Apps (like Unity/Unreal games or NDK C++ libraries) whose Java code directly calls dlopen() on x86 .so libraries inside the Zygote process. These require a user-space Android Native Bridge (x86-to-arm64 translator) inside the Android image itself.

2. APK Inspector & Repacker (apk_abi_helper.py)
This module uses Python's standard zipfile to classify any APK, strip lib/x86* directories when requested, re-align with zipalign, and re-sign with a local debug/user keystore via apksigner (both standard Android build-tools):
python

from __future__ import annotations

import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

ARM_ABIS = {"arm64-v8a", "armeabi-v7a", "armeabi"}
X86_ABIS = {"x86_64", "x86"}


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
    """Inspect native .so libraries and DEX presence inside an APK archive."""
    if not apk_path.is_file():
        raise FileNotFoundError(f"APK not found: {apk_path}")

    abis: set[str] = set()
    x86_libs: list[str] = []
    arm_libs: list[str] = []
    has_dex = False

    with zipfile.ZipFile(apk_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = info.filename.replace("\\", "/")
            if name.startswith("classes") and name.endswith(".dex"):
                has_dex = True
            if name.startswith("lib/") and name.count("/") >= 2:
                parts = name.split("/")
                abi = parts[1]
                abis.add(abi)
                if abi in X86_ABIS:
                    x86_libs.append(name)
                elif abi in ARM_ABIS:
                    arm_libs.append(name)

    return ApkAbiInspection(
        apk_path=apk_path,
        declared_abis=tuple(sorted(abis)),
        x86_libraries=tuple(sorted(x86_libs)),
        arm_libraries=tuple(sorted(arm_libs)),
        has_dex=has_dex,
    )


def strip_x86_libs_and_resign(
    apk_path: Path,
    output_apk: Path,
    keystore_path: Path,
    *,
    keystore_pass: str = "android",
    key_alias: str = "androiddebugkey",
) -> Path:
    """Remove lib/x86* entries, zipalign, and re-sign an APK for arm64 installation."""
    for tool in ("zipalign", "apksigner"):
        if shutil.which(tool) is None:
            raise FileNotFoundError(f"Required Android SDK tool not found in PATH: {tool}")

    with tempfile.TemporaryDirectory(prefix="apk_repack_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        stripped_zip = tmp_root / "stripped.apk"
        aligned_zip = tmp_root / "aligned.apk"

        with zipfile.ZipFile(apk_path, "r") as zin, zipfile.ZipFile(stripped_zip, "w") as zout:
            for item in zin.infolist():
                norm = item.filename.replace("\\", "/")
                if norm.startswith(("lib/x86/", "lib/x86_64/", "META-INF/")):
                    continue
                data = zin.read(item.filename)
                # Preserve uncompressed storage for resources.arsc (required on Android 11+)
                compress = zipfile.ZIP_STORED if norm == "resources.arsc" else item.compress_type
                zout.writestr(item, data, compress_type=compress)

        subprocess.run(
            ["zipalign", "-f", "-p", "4", str(stripped_zip), str(aligned_zip)],
            check=True,
        )
        output_apk.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                "apksigner",
                "sign",
                "--ks",
                str(keystore_path),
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

Use code with caution.
Note on resources.arsc: Android 11+ (API 30+) refuses to install any APK whose resources.arsc is compressed or unaligned. Preserving ZIP_STORED and running zipalign -p 4 guarantees clean installation on modern AOSP/LineageOS and WSA-Next builds.
3. Routing Standalone x86 ELF Binaries via Box64/Box32 on arm64 Android
Because your multiboot_maint.py already builds Box64 v0.4.4 (with built-in Box32 for 32-bit i386 ELFs) on arm64 Linux hosts, you can reuse that exact compiled static/musl box64 binary inside your arm64 Android image:

    Build a static box64 binary (using your Alpine arm64 environment or -DSTATICBUILD=ON in CMake) so it has zero glibc dependencies inside Android's bionic rootfs.
    Stage into /system/bin/box64 and /system/etc/init/box64.rc:
    rc

    on boot
        mount binfmt_misc none /proc/sys/fs/binfmt_misc
        write /proc/sys/fs/binfmt_misc/register ":x86_64:M::\x7fELF\x02\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\x3e\x00:\xff\xff\xff\xff\xff\xfe\xfe\x00\xff\xff\xff\xff\xff\xff\xff\xff\xfe\xff\xff\xff:/system/bin/box64:"
        write /proc/sys/fs/binfmt_misc/register ":i386:M::\x7fELF\x01\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\x03\x00:\xff\xff\xff\xff\xff\xfe\xfe\x00\xff\xff\xff\xff\xff\xff\xff\xff\xfe\xff\xff\xff:/system/bin/box64:"

    Use code with caution.
    Ensure kernel support: Verify CONFIG_BINFMT_MISC=y is enabled in your arm64 Android/WSL kernel (enabled by default in Microsoft/config-wsl-arm64).

4. CI Contract Tests (tests/test_apk_abi_helper.py)
You can test inspect_apk_abis() and the ZIP stripping logic in CI without needing zipalign or apksigner installed on the runner:
python

import zipfile
from pathlib import Path
from apk_abi_helper import inspect_apk_abis


def test_inspect_apk_abis_detects_x86_only_with_dex(tmp_path: Path) -> None:
    apk = tmp_path / "legacy_x86.apk"
    with zipfile.ZipFile(apk, "w") as zf:
        zf.writestr("classes.dex", b"dex\n035\x00")
        zf.writestr("lib/x86/libstub.so", b"\x7fELF")

    report = inspect_apk_abis(apk)
    assert report.is_x86_only
    assert report.can_strip_to_universal
    assert report.declared_abis == ("x86",)


def test_inspect_apk_abis_fat_apk_is_not_x86_only(tmp_path: Path) -> None:
    apk = tmp_path / "universal.apk"
    with zipfile.ZipFile(apk, "w") as zf:
        zf.writestr("classes.dex", b"dex\n035\x00")
        zf.writestr("lib/x86_64/libcore.so", b"\x7fELF")
        zf.writestr("lib/arm64-v8a/libcore.so", b"\x7fELF")

    report = inspect_apk_abis(apk)
    assert not report.is_x86_only
    assert not report.can_strip_to_universal

Use code with caution.
Would you like to expose this APK ABI Inspector & Stripper as a subcommand in multiboot_maint.py / wsl_maint.py (plus a button in gui/), or look at auto-generating a local debug keystore when apksigner runs on a fresh machine?
AI responses may include mistakes. Learn more
First,
To prevent apksigner from failing on a fresh machine that lacks an existing ~/.android/debug.keystore, you can add a lightweight ensure_debug_keystore() helper to apk_abi_helper.py.
This helper uses keytool (which ships with any standard OpenJDK / Android SDK installation) to generate a valid PKCS12 debug keystore on demand, sets 0600 file permissions, and caches it inside your toolkit's local cache directory so repeated APK re-signing operations reuse the same signing certificate.
1. Drop-In Keystore Generator (apk_abi_helper.py)
Add this function right above strip_x86_libs_and_resign() in apk_abi_helper.py:
python

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

DEFAULT_KEYSTORE_PASS = "android"
DEFAULT_KEY_ALIAS = "androiddebugkey"


def ensure_debug_keystore(
    keystore_path: Path,
    *,
    keystore_pass: str = DEFAULT_KEYSTORE_PASS,
    key_alias: str = DEFAULT_KEY_ALIAS,
) -> Path:
    """Create a local PKCS12 debug keystore via keytool if it does not already exist."""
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

Use code with caution.
2. Wire Into strip_x86_libs_and_resign()
Make keystore_path: Path | None = None optional so callers don't have to manage paths manually. If omitted, it automatically falls back to ~/.cache/multi_distro_installer/android_debug.keystore (which works consistently across Linux, macOS, and Windows Path.home()):
python

def default_debug_keystore_path() -> Path:
    return Path.home() / ".cache" / "multi_distro_installer" / "android_debug.keystore"


def strip_x86_libs_and_resign(
    apk_path: Path,
    output_apk: Path,
    keystore_path: Path | None = None,
    *,
    keystore_pass: str = DEFAULT_KEYSTORE_PASS,
    key_alias: str = DEFAULT_KEY_ALIAS,
) -> Path:
    """Remove lib/x86* entries, zipalign, and re-sign an APK for arm64 installation."""
    resolved_ks = ensure_debug_keystore(
        keystore_path or default_debug_keystore_path(),
        keystore_pass=keystore_pass,
        key_alias=key_alias,
    )
    # ... existing zipalign + apksigner steps using resolved_ks ...

Use code with caution.
3. Key Implementation Details

    PKCS12 format (-storetype PKCS12): Modern OpenJDK 17/21+ builds default to PKCS12 and emit deprecation warnings if asked to create legacy JKS keystores. apksigner reads PKCS12 natively without extra flags.
    Consistent certificate across updates: Caching the generated keystore at ~/.cache/multi_distro_installer/android_debug.keystore ensures that if a user re-signs v1.0 and later v1.1 of the same stripped APK, Android allows an in-place upgrade rather than throwing INSTALL_FAILED_UPDATE_INCOMPATIBLE.
    CI Contract Test (tests/test_apk_abi_helper.py): You can test ensure_debug_keystore() without keytool by testing the fast-path (existing_ks.write_bytes(b"dummy") returns immediately without invoking subprocess.run) and mocking shutil.which("keytool") -> None to assert FileNotFoundError.

Would you like to expose this APK ABI Inspector & Stripper as a CLI subcommand in multiboot_maint.py / wsl_maint.py and a button in gui/ next?
AI responses may include mistakes. Learn more
Sure..
Exposing apk_abi_helper.py across wsl_maint.py, multiboot_maint.py, and gui/ works cleanest as a shared CLI subcommand (apk-sanitize) plus an unprivileged PyQt6 dialog that works identically on both Linux and Windows hosts (since inspecting and repacking APKs needs no root or pkexec).
1. Shared CLI Entry Point (apk_abi_helper.py + wsl_maint.py / multiboot_maint.py)
Add a reusable run_apk_cli(argv) handler in apk_abi_helper.py so both wsl_maint.py (which already uses subcommands like list, export, mount, unmount, remove) and multiboot_maint.py (when invoked with --apk-sanitize or as menu item 17) share the exact same behavior:
python

from __future__ import annotations

import argparse
from pathlib import Path
from apk_abi_helper import inspect_apk_abis, strip_x86_libs_and_resign

def register_apk_subcommand(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Attach 'apk-sanitize' subcommand to wsl_maint.py or multiboot_maint.py."""
    parser = subparsers.add_parser(
        "apk-sanitize",
        help="Inspect an APK's native ABIs and optionally strip lib/x86* for arm64 hosts.",
    )
    parser.add_argument("apk", type=Path, help="Path to input .apk file.")
    parser.add_argument(
        "--strip-x86",
        action="store_true",
        help="Strip lib/x86 and lib/x86_64 entries, zipalign, and re-sign the APK.",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Output path for the repacked APK (defaults to <name>-arm64-signed.apk).",
    )
    parser.add_argument(
        "--keystore",
        type=Path,
        default=None,
        help="Optional custom PKCS12/JKS keystore path (auto-generates debug keystore if omitted).",
    )
    parser.set_defaults(func=handle_apk_subcommand)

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

    out_path = args.output or args.apk.with_name(f"{args.apk.stem}-arm64-signed.apk")
    signed = strip_x86_libs_and_resign(args.apk, out_path, keystore_path=args.keystore)
    print(f"Repacked APK:  {signed}")
    return 0

Use code with caution.

    In wsl_maint.py: Call register_apk_subcommand(subparsers) where your existing subcommands (list, export, etc.) are registered. Users can run python .\wsl_maint.py apk-sanitize app.apk --strip-x86 directly from PowerShell.
    In multiboot_maint.py: Add option 17. Inspect / Sanitize x86 APK for arm64 to your interactive maintenance menu, prompting for the .apk path, displaying inspect_apk_abis(), and asking Strip lib/x86* and re-sign? [y/N].

2. PyQt6 Tool Dialog (gui/apk_sanitizer_dialog.py)
Because APK inspection and repacking run entirely in user space, add a "Sanitize x86 APK..." button next to your Android / WSA controls in gui/ that opens this self-contained dialog:
python

from __future__ import annotations

from pathlib import Path
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from apk_abi_helper import inspect_apk_abis, strip_x86_libs_and_resign

class ApkSanitizerDialog(QDialog):
    """Unprivileged PyQt6 dialog to inspect APKs and strip x86 libs for arm64 hosts."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("APK ABI Inspector & x86 Stripper")
        self.resize(520, 220)

        layout = QVBoxLayout(self)

        row = QHBoxLayout()
        self.apk_edit = QLineEdit()
        self.apk_edit.setPlaceholderText("Select an .apk file to inspect...")
        self.apk_edit.textChanged.connect(self._on_path_changed)

        browse_btn = QPushButton("Browse APK...")
        browse_btn.clicked.connect(self._browse_apk)
        row.addWidget(self.apk_edit)
        row.addWidget(browse_btn)
        layout.addLayout(row)

        self.info_label = QLabel("Select an APK to inspect its native libraries.")
        self.info_label.setWordWrap(True)
        layout.addWidget(self.info_label)

        btn_row = QHBoxLayout()
        self.strip_btn = QPushButton("Strip lib/x86* & Re-Sign...")
        self.strip_btn.setEnabled(False)
        self.strip_btn.clicked.connect(self._run_strip_and_sign)

        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)

        btn_row.addStretch()
        btn_row.addWidget(self.strip_btn)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

    def _browse_apk(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self, "Select Android APK", "", "Android Packages (*.apk)"
        )
        if chosen:
            self.apk_edit.setText(chosen)

    def _on_path_changed(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned or not Path(cleaned).is_file():
            self.strip_btn.setEnabled(False)
            return
        try:
            report = inspect_apk_abis(Path(cleaned))
            abis = ", ".join(report.declared_abis) if report.declared_abis else "none (pure DEX)"
            self.info_label.setText(
                f"Detected ABIs: {abis} | DEX present: {report.has_dex} | "
                f"x86-only: {report.is_x86_only}"
            )
            self.strip_btn.setEnabled(report.can_strip_to_universal)
        except Exception as exc:
            self.info_label.setText(f"Failed to read APK: {exc}")
            self.strip_btn.setEnabled(False)

    def _run_strip_and_sign(self) -> None:
        src = Path(self.apk_edit.text().strip())
        default_out = src.with_name(f"{src.stem}-arm64-signed.apk")
        out_str, _ = QFileDialog.getSaveFileName(
            self, "Save Repacked APK", str(default_out), "Android Packages (*.apk)"
        )
        if not out_str:
            return
        try:
            result = strip_x86_libs_and_resign(src, Path(out_str))
            QMessageBox.information(self, "APK Repacked", f"Signed APK saved to:\n{result}")
        except Exception as exc:
            QMessageBox.critical(self, "Repack Failed", str(exc))

Use code with caution.
3. CI Contract Test for the Subcommand (tests/test_apk_abi_helper.py)
You can verify register_apk_subcommand() and handle_apk_subcommand() directly in pytest without spawning subprocesses:
python

import argparse
import zipfile
from pathlib import Path
import pytest
from apk_abi_helper import register_apk_subcommand

def test_apk_subcommand_inspect_and_reject_dexless_strip(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    register_apk_subcommand(sub)

    apk = tmp_path / "native_only.apk"
    with zipfile.ZipFile(apk, "w") as zf:
        zf.writestr("lib/x86/libnative.so", b"\x7fELF")

    args = parser.parse_args(["apk-sanitize", str(apk)])
    assert args.func(args) == 0
    captured = capsys.readouterr().out
    assert "x86-only:      True" in captured

    strip_args = parser.parse_args(["apk-sanitize", str(apk), "--strip-x86"])
    with pytest.raises(ValueError, match="no classes.dex"):
        strip_args.func(strip_args)

Use code with caution.
Would you like to summarize all the new modules and CI additions into a clean integration checklist for your README.md and .github/workflows/ci.yml, or add adb install push support directly after re-signing?
AI responses may include mistakes. Learn more
Yes, please.
Here is the complete integration checklist for README.md, .github/workflows/ci.yml, and the optional adb install push hook inside apk_abi_helper.py so everything ties together cleanly across your codebase.
1. Optional adb install Push Support (apk_abi_helper.py)
Add an optional --adb-install (and --adb-serial) flag to register_apk_subcommand() and a checkbox to ApkSanitizerDialog so users can immediately push the re-signed APK to a running WSA-Next instance (127.0.0.1:58526) or bare-metal Android device:
python

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

def install_apk_via_adb(apk_path: Path, *, serial: str | None = None) -> None:
    """Install a signed APK onto a running Android/WSA-Next target via adb."""
    if shutil.which("adb") is None:
        raise FileNotFoundError("Android Platform Tool 'adb' not found in PATH.")
    if not apk_path.is_file():
        raise FileNotFoundError(f"Signed APK not found for adb install: {apk_path}")

    cmd = ["adb"]
    if serial:
        cmd.extend(["-s", serial])
    cmd.extend(["install", "-r", str(apk_path)])
    subprocess.run(cmd, check=True)

Use code with caution.
In register_apk_subcommand():

    Add --adb-install (action="store_true") and --adb-serial (default=None, e.g., 127.0.0.1:58526 for WSA-Next).
    In handle_apk_subcommand(), call install_apk_via_adb(signed, serial=args.adb_serial) when args.adb_install is set.

2. .github/workflows/ci.yml Checklist
Update your 2×2 (Python 3.11 & 3.12 × aarch64 & x86_64) CI matrix to include the two new pure-Python modules and their contract tests:

    Ruff Lint & Format:
    bash

    ruff check android_abi.py apk_abi_helper.py tests/test_android_abi.py tests/test_apk_abi_helper.py
    ruff format --check android_abi.py apk_abi_helper.py tests/test_android_abi.py tests/test_apk_abi_helper.py

    Use code with caution.
    Mypy Static Typecheck:
    bash

    mypy android_abi.py apk_abi_helper.py

    Use code with caution.
    Pytest Contract Suite:
    bash

    pytest tests/test_android_abi.py tests/test_apk_abi_helper.py

    Use code with caution.
    (Keep gui/android_abi_widget.py and gui/apk_sanitizer_dialog.py out of mandatory headless pytest unless QT_QPA_PLATFORM=offscreen and .[gui] are installed in that job, while still linting them with Ruff.)

3. README.md Integration Checklist
Here is a concise summary of sections to update in README.md so documentation stays aligned with your implementation:

    Repository Structure:
        android_abi.py — Android build.prop / archive ABI inspector, ext4 vs. erofs detector, plat_file_contexts merger, and libndk_translation / libhoudini overlay injector.
        apk_abi_helper.py — APK ABI analyzer, lib/x86* stripper, zipalign + apksigner repacker with auto-generated PKCS12 debug keystore, and optional adb install push helper.
        gui/android_abi_widget.py & gui/apk_sanitizer_dialog.py — PyQt6 ABI status badge, native-bridge bundle selector, and unprivileged APK sanitizer dialog.
        tests/test_android_abi.py & tests/test_apk_abi_helper.py — Contract tests for ABI inspection, archive peeking, EROFS/ext4 magic detection, and APK stripping.
    Key Features & Usage Guide:
        Document --native-bridge <dir> and --strict-abi under both Fresh/Maintenance Android (android_provisioner.py / multiboot_maint.py) and WSL2/WSA-Next (wsl_multi_distro_installer.py / wsa_vhdx_packager.py).
        Document apk-sanitize <app.apk> --strip-x86 [--adb-install] under wsl_maint.py and maintenance menu item 17 in multiboot_maint.py.
        Note that erofs-utils (fsck.erofs, mkfs.erofs) is checked lazily only when patching an EROFS system.img, and zipalign, apksigner, and keytool are required only when re-signing stripped APKs.
