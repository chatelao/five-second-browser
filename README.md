# `5s-browser` — Five-Second Browser Appliance

**Turn an HP Pavilion 17-g111nz (`P5N65EA#UUZ`, Intel Pentium 3825U, 4 GB RAM) into a dedicated Gmail, YouTube & Optical Disc appliance that cold-boots into its last cached screen in ≤ 3–5 seconds.**

[![Latest Release](https://img.shields.io/github/v/release/chatelao/five-second-browser)](https://github.com/chatelao/five-second-browser/releases/latest)
[![Docs & Pages](https://img.shields.io/badge/docs-GitHub%20Pages-blue)](https://chatelao.github.io/five-second-browser/)

- **Documentation site (GitHub Pages):** https://chatelao.github.io/five-second-browser/
- **2-Step Setup & Hardware Maintenance Guide:** [HOWTO.md](HOWTO.md)
- **Download Latest Release (`v0.21.2`):** [GitHub Releases](https://github.com/chatelao/five-second-browser/releases/latest)

---

## Release Artifacts

Every tagged release (`v*.*.*`) builds, verifies, and publishes five artifacts via GitHub Actions:

| Artifact | Purpose |
| :--- | :--- |
| `5s-browser-<VERSION>-usb-sd-amd64.img.xz` | Portable hybrid UEFI + Legacy BIOS USB 3.0 / SD card disk image (`SquashFS` + writable `OverlayFS`). Zero internal disk changes. |
| `5s-browser-<VERSION>-amd64.iso` | Unattended internal-disk installer ISO (wipes target SATA disk with 128 MiB FAT32 ESP + ext4 root, slims initramfs, reboots automatically). |
| `5s-browser_<VERSION>_amd64.deb` | Standalone Debian 12 (`bookworm`) `amd64` package for advanced users on existing Debian 12 systems. |
| `HOWTO.md` | Version-stamped 2-step installation guide, hotkeys, and HP 17-g111nz CR2032 / 2.5" SATA SSD upgrade guide. |
| `SHA256SUMS` | SHA-256 checksums for all release artifacts. |

---

## Verified Target Hardware

Every binary flag, kernel module, firmware file, and driver is locked to the verified **HP Pavilion 17-g111nz (`P5N65EA#UUZ`)** hardware profile:

| Component | Verified Specification | Locked Software Configuration |
| :--- | :--- | :--- |
| **Laptop / BIOS** | **HP Pavilion 17-g111nz (`P5N65EA#UUZ`)** — Board ID `8094`, BIOS `F.77` | InsydeH2O UEFI 2.4 (`BOOTX64.EFI` removable fallback) + Legacy CSM (`i386-pc`) |
| **CPU** | **Intel Pentium 3825U @ 1.90 GHz** (Broadwell-U, 2 cores / 4 threads, 2 MB L3) | `SSE4.1`, `SSE4.2`, `POPCNT`, `MOVBE` enabled; **`AVX`/`AVX2`/`BMI`/`FMA` forbidden** |
| **Compiler Flags** | Debian 12 Bookworm glibc ABI (`<= 2.36`) | `cc -O2 -march=nehalem -mtune=broadwell -mmovbe -mno-avx -mno-avx2 -mno-bmi -mno-bmi2 -mno-fma -Wall -Wextra -Werror -pthread` |
| **RAM & Swap** | **4 GB DDR3L-1600** | **1024 MB 4-stream LZ4 `zram0`** + V8 heap capped at `768 MB` per renderer |
| **GPU & Display** | **Intel HD Graphics (Broadwell GT1, Gen8)**, 17.3" **1600×900** (`eDP-1`) | `i915` KMS (`i915.fastboot=1`), dynamic `FBIOGET_FSCREENINFO`, VA-API via `i965-va-driver` |
| **Wi-Fi** | **Intel Dual Band Wireless-AC 3165** (`PD93165NG`, 802.11ac 5 GHz + 2.4 GHz) | Mainline `iwlwifi` / `iwlmvm` + `firmware-iwlwifi` (pruned to `iwlwifi-7265*`), `iwd` + `dhcpcd-base` |
| **Optical Drive** | Built-in DVD/CD (optional Blu-ray drive swap) | `mpv`, `libdvdnav4`, `libdvdread8`, `libbluray2`, `libaacs0`, `libbdplus0`, optional `libdvdcss2` |
| **Storage** | 2.5" SATA III (`ahci`) **or** USB 3.0 (`xhci_pci`) / SD card (`rtsx_pci_sdmmc`) | Hybrid MBR (`msdos`) + FAT32 EFI partition (`5S-USB-EFI` / `5S-EFI`) + ext4 root |
| **Audio** | Intel PCH analog audio | `alsa-utils` + custom `/etc/asound.conf` (`src/config/asound-5s.conf`) |
| **OS Stack** | Debian 12 (`bookworm`) `amd64` minbase | Hybrid GRUB2 (`GRUB_TIMEOUT=0`) → custom C PID 1 (`5s-init`) → `seatd` + `cage` + `Xwayland` + `chromium` |

---

## Architecture & Boot Pipeline

Cold boot is split across the two physical cores of the Pentium 3825U to decouple immediate UI display from Wi-Fi, audio, zram, and optical-drive initialization:

```mermaid
flowchart LR
    subgraph Boot["0.0 – 1.8 s: Firmware & Kernel"]
        B0["UEFI/BIOS + GRUB2 (TIMEOUT=0)"] --> B1["Linux 6.1 + i915 KMS + LZ4 initramfs"]
        B1 --> B2["5s-init (PID 1) + 5s-fb-splash mmap (/dev/fb0)"]
    end

    subgraph TrackA["Track A: Core 0 (CPUs 0, 2) — Critical UI Path"]
        B2 --> A1["seatd + non-root kiosk user"]
        A1 --> A2["cage + Xwayland + Chromium (VA-API + V8 Code Cache)"]
        A2 --> A3["Interactive Cached App Shell (Gmail / YouTube / Disc)"]
    end

    subgraph TrackB["Track B: Core 1 (CPUs 1, 3) — Deferred Background Services"]
        B2 --> P1["cache_proxy.py (127.0.0.1:8555, SQLite WAL)"]
        A3 -. "/run/5s-first-app-served or 5s timeout" .-> N1["udev trigger + 5s-net-fast.sh (iwd + dhcpcd)"]
        N1 --> N2["5s-audio-init.sh + zram-setup.sh (1024M LZ4)"]
        N2 --> N3["5s-optical-init.sh (disc probe)"]
        N1 -. "POST /__5s__/net-online" .-> P1
    end
```

### Detailed Boot Order, Major Kernel Modules & Time Budget

The exact boot sequence below lists the major kernel modules loaded in initramfs (`COMPRESS=lz4`, `COMPRESSLEVEL=1`, `MODULES=list`) and the **design target** duration for each stage (actual per-boot timestamps are recorded to `logs/current/boot-timeline.log` via `/run/5s-boot-marks` on the FAT32 EFI partition):

```mermaid
flowchart TD
    S0["1. Firmware POST + UEFI/BIOS Boot<br/>HP InsydeH2O F.77 (Legacy OFF, POST Delay 0s)<br/>Target: ~0.0 – 0.8 s (800 ms)"]
    S1["2. GRUB2 Bootloader<br/>GRUB_TIMEOUT=0, hidden menu, i915.fastboot=1<br/>Loads vmlinuz-6.1 + LZ4 initrd.img<br/>Target: ~0.8 – 1.1 s (300 ms)"]
    S2["3. Linux Kernel + initramfs (init-top)<br/>00-5s-boot-mark + udevadm settle --timeout=1<br/>Target: ~1.1 – 1.4 s (300 ms)"]
    S3_USB["4a. USB/SD Modules (build_usb_img.sh)<br/>Storage: xhci_pci, xhci_hcd, usb_storage, uas, sd_mod, scsi_mod<br/>FS: ext4, crc32c_generic, jbd2, mbcache, loop, squashfs, overlay, lz4_decompress<br/>Input/SD: atkbd, i8042, hid, usbhid, hid_generic, rtsx_pci, rtsx_pci_sdmmc, mmc_block<br/>GPU: rc-core, cec, drm, drm_kms_helper, drm_display_helper, drm_buddy, ttm, video, i2c_algo_bit, intel_gtt, i915<br/>Target: ~1.4 – 1.7 s (300 ms)"]
    S3_SSD["4b. Internal SATA SSD Modules (iso-autoinstall.sh)<br/>Storage: ahci, libahci, libata, sd_mod, scsi_mod<br/>FS: ext4, crc32c_generic, jbd2, mbcache<br/>Input/GPU: atkbd, i8042, i915<br/>Target: ~1.4 – 1.6 s (200 ms)"]
    S4["5. Root Mount & OverlayFS (local-bottom/5s-overlay)<br/>USB/SD: mount rootfs.squashfs (ro) + overlay (rw)<br/>SSD: mount ext4 LABEL=5s-root directly<br/>Target: ~1.7 – 1.8 s (100 ms)"]
    S5["6. 5s-init (PID 1) + Instant Splash<br/>Mounts proc/sys/dev/run, arms 60s watchdog<br/>5s-fb-splash mmap()s 1600x900 last_frame.fb -> /dev/fb0<br/>Target: ~1.8 – 2.0 s (200 ms — Visual Ready)"]
    S6A["7a. Track A — Core 0 (CPUs 0, 2, nice -10)<br/>seatd + setpriv (kiosk) + cage + Xwayland + Chromium<br/>VA-API (i965-va-driver) + V8 bytecode cache<br/>Target: ~2.0 – 4.8 s (2,800 ms — Interactive)"]
    S6B["7b. Track B (immediate) — Core 1 (CPUs 1, 3)<br/>cache_proxy.py (127.0.0.1:8555, SQLite WAL)<br/>Serves cached /app & assets offline in <5 ms<br/>Target: ~1.9 – 2.2 s (starts in parallel)"]
    S7["8. Deferred Track B Trigger<br/>Waits for /run/5s-first-app-served OR 5,000 ms timeout<br/>Prevents udev/Wi-Fi/disc from starving first paint"]
    S8["9. Background Services — Core 1 (CPUs 1, 3)<br/>async udev trigger + 5s-net-fast.sh (iwlwifi/iwlmvm, iwd, dhcpcd)<br/>5s-audio-init.sh (ALSA PCH) + zram-setup.sh (1024M LZ4)<br/>5s-optical-init.sh (/dev/sr* DVD/BD probe)<br/>Target: ~3.5 – 6.0 s+ (parallel, non-blocking)"]
    S9["10. Live Delta Sync<br/>POST /__5s__/net-online -> SSE /__5s__/events<br/>Status pill: Cached -> Live<br/>Target: ~4.5 – 6.5 s+"]

    S0 --> S1 --> S2
    S2 --> S3_USB --> S4
    S2 --> S3_SSD --> S4
    S4 --> S5
    S5 --> S6A --> S7
    S5 --> S6B --> S7
    S7 --> S8 --> S9
```

| Stage | Cumulative Target | Stage Duration | Key Modules / Binaries Loaded | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **1. Firmware POST** | `0.0 – 0.8 s` | ~800 ms | InsydeH2O UEFI `F.77` | Fastest with Legacy Support `Disabled` and POST Hotkey Delay `0 sec` in `F10` BIOS. |
| **2. Bootloader** | `0.8 – 1.1 s` | ~300 ms | GRUB2 (`BOOTX64.EFI` / `i386-pc`), `vmlinuz`, `initrd.img` | `GRUB_TIMEOUT=0`, hidden menu, `intel_iommu=off`, `i915.fastboot=1`. |
| **3. Kernel + udev** | `1.1 – 1.4 s` | ~300 ms | `00-5s-boot-mark`, `udevadm settle --timeout=1` | Boot-storage subsystems only (`pci`, `usb`, `scsi`, `block`) on USB/SD images. |
| **4. Storage / GPU Modules** | `1.4 – 1.7 s` | ~200–300 ms | USB/SD: `xhci_pci`, `usb_storage`, `uas`, `squashfs`, `overlay`, `rtsx_pci_sdmmc`, `i915` chain<br/>SSD: `ahci`, `libahci`, `libata`, `ext4`, `i915` | Unused modules pruned by `trim_rootfs.sh`. `libata.force=1.00:disable` is USB/SD-only. |
| **5. Root Mount** | `1.7 – 1.8 s` | ~100 ms | `5s-overlay` (`local-bottom`) | USB/SD mounts `rootfs.squashfs` + writable `overlay`; SSD mounts ext4 directly. |
| **6. PID 1 + Splash** | `1.8 – 2.0 s` | ~200 ms | `5s-init`, `5s-fb-splash` | **Visual ready:** `mmap()`s `5,760,000` bytes (`1600×900`) into `/dev/fb0`. |
| **7. Cache Proxy (Track B)** | `1.9 – 2.2 s` | ~300 ms | `cache_proxy.py` (`CPUs 1, 3`) | Runs in parallel; serves `/app` and SQLite WAL cache in `< 5 ms`. |
| **8. UI Launch (Track A)** | `2.0 – 4.8 s` | ~2,800 ms | `seatd`, `cage`, `Xwayland`, `chromium` (`CPUs 0, 2`) | **Interactive ready:** hardware VA-API (`i965-va-driver`) + V8 bytecode cache. |
| **9. Deferred Background** | `3.5 – 6.0 s+` | Async | `iwlwifi`/`iwlmvm`, `iwd`, `dhcpcd`, ALSA, `zram0`, `5s-optical-init.sh` | Triggered by `/run/5s-first-app-served` or `5,000 ms` fallback timeout. |
| **10. Live Sync** | `4.5 – 6.5 s+` | Async | `POST /__5s__/net-online` → SSE `/__5s__/events` | Patches live Gmail/YouTube updates without blocking or reloading the UI. |

> **Measuring real boot times:** Every boot writes exact kernel uptime markers (`initramfs_top_uptime`, `initramfs_overlay_start_uptime`, `initramfs_overlay_done_uptime`, `5s-init` milestones) to **`logs/current/boot-timeline.log`** on the FAT32 `5S-USB-EFI` / `5S-EFI` partition. Actual timings depend on USB stick / SSD speed and Wi-Fi association time.

---

## Complete Feature List

### Boot & Core Runtime
- **Custom C PID 1 (`src/init/5s_init.c`):** Bypasses `systemd` on the critical path; mounts virtual filesystems, manages cgroup/CPU affinity, arms hardware watchdog (`60 s` timeout with periodic retry), monitors child restarts, and handles ACPI power-button shutdown cleanly.
- **Zero-latency Framebuffer Splash (`src/init/5s_fb_splash.c`):** Dynamically detects framebuffer size via `FBIOGET_FSCREENINFO` (`1600×900×4 = 5,760,000` bytes on `eDP-1`, or any test buffer size) and `mmap()`s `/var/cache/5s/last_frame.fb` straight into `/dev/fb0`.
- **Physical Core Isolation:** Pins Track A (`cage` + `chromium`) to Physical Core 0 (`CPUs 0, 2`) and Track B (`cache_proxy.py`, networking, zram, audio, optical) to Physical Core 1 (`CPUs 1, 3`).
- **Deferred Track B Startup:** Keeps CPU and I/O clear for first frame by deferring `udev` trigger, networking, audio, zram, and optical init until `/run/5s-first-app-served` is created (or `5 s` elapse).
- **Deterministic Shutdown Checkpoint (`src/checkpoint/5s-checkpoint.sh`):** Stops active disc playback, snapshots app state (`POST /__5s__/snapshot`), captures `/dev/fb0`, saves Wi-Fi lease + DNS cache, flushes logs, and powers off cleanly.
- **Non-root Kiosk Security & Fallbacks (`src/checkpoint/5s-browser-launch.sh`):** Launches `cage` + `chromium` as unprivileged `kiosk` user via `seatd` + `setpriv` with session D-Bus, automatic Wayland → X11 → software renderer fallback, and Chromium policy enforcement (`src/config/chromium-policy.json`).

### Web Appliance, Caching & UI
- **Local SQLite WAL Cache Proxy (`src/proxy/cache_proxy.py`):** Serves `/app` and cached Gmail/YouTube responses locally on `127.0.0.1:8555`, spoofs `navigator.onLine = true` during offline startup, and pushes live delta updates via Server-Sent Events (`/__5s__/events`) once online.
- **Appliance Topbar & Browser Extension (`src/ext/`, `src/proxy/injected_ui.js`):** Minimal tab bar with **Gmail** (`F1` / `Alt+1`), **YouTube** (`F2` / `Alt+2`), and **Disc** (`F3` / `Alt+3`), live status pill (`● Cached` → `● Live`), clock, Wi-Fi SSID & signal strength, and hardware volume/brightness controls.
- **Broadwell Hardware Video Decode (`src/ext/h264ify.js`, `src/proxy/injected_ui.js`):** Blocks software-heavy `vp9` and `av01` streams while allowing `H.264` (`avc1`) and `vp8` up to `1080p` via Intel Gen8 VA-API (`i965-va-driver`).
- **5 Family Profiles:** Built-in profile switcher supporting up to 5 named profiles (save, switch, delete, reset), optionally pre-seeded via `PROFILES=` in `wifi.txt`.
- **Built-in Diagnostics Page (`/diag` / `/__5s__/diag`):** Live system, network, cache, and disc diagnostics accessible inside the appliance.

### Networking & Zero-Touch Configuration
- **Fast Wi-Fi Path (`src/net/5s-net-fast.sh`):** Auto-detects `wl*` interfaces (`wlan0`, `wlo1`, etc.), preloads cached IPv4 lease and `/etc/hosts` entries before association, connects via `iwd`, and renews asynchronously with `dhcpcd -4 -q --noarp`.
- **On-Screen Wi-Fi Setup & Scanner:** First-boot Wi-Fi setup card with live SSID scan (`/__5s__/wifi-scan`) and offline shortcut to the Disc player.
- **FAT32 `wifi.txt` Configuration:** Editable on any Windows, macOS, or Linux PC on the `5S-USB-EFI` / `5S-EFI` partition:

| Key | Example | Effect |
| :--- | :--- | :--- |
| `SSID` / `PASSWORD` | `SSID=Home5G` | Pre-configures `iwd` Wi-Fi credentials before first boot. |
| `ENABLE_GMAIL` | `true` / `false` | Show or hide the Gmail tab (`F1`). |
| `ENABLE_YOUTUBE` | `true` / `false` | Show or hide the YouTube tab (`F2`). |
| `ENABLE_DISC` | `true` / `false` | Enable or disable the optical Disc tab (`F3`). |
| `PROFILES` | `Alice,Bob,Kids` | Pre-seeds up to 5 family profiles. |
| `KEYBOARD_LAYOUT` | `ch` / `de` / `us` | Sets XKB keyboard layout. |
| `TIMEZONE` | `Europe/Zurich` | Sets appliance timezone for topbar clock and logs. |
| `DEBUG_TTY` | `true` / `false` | Spawns a debug shell on `tty2` when enabled. |

### Optical Disc Playback (DVD & Blu-ray)
- **Dedicated Disc Tab (`src/disc/disc_manager.py`, `src/disc/5s-optical-init.sh`):** Automatically probes `/dev/sr*` for DVD and Blu-ray capability and plays discs via `mpv` with VA-API acceleration (`play`, `stop`, `eject`, status polling).
- **Commercial DVD & Blu-ray Support:** Release builds compile and preserve `libdvdcss.so.2` (`ENABLE_LIBDVDCSS=1`, subject to local laws) across `libdvd-pkg` purge. For encrypted Blu-ray discs, drop `KEYDB.cfg` onto the `5S-USB-EFI` FAT32 partition (`/boot/efi/KEYDB.cfg`).

### Logging, Recovery & Packaging
- **Persistent FAT32 Logs (`src/config/5s-usb-log.sh`):** Writes structured boot logs (`boot-timeline.log`, `init.log`, `network.log`, `apps.log`, `cage-*.log`, `kernel-dmesg.log`, `system-snapshot.log`) to `logs/current/` and rotates the previous boot into `logs/prev/` on the FAT32 EFI partition.
- **Maintenance & Recovery:** Hold `Shift` or `Esc` during power-on for GRUB, press `e`, and replace `init=/opt/5s-browser/bin/5s-init` with `init=/bin/bash`; or set `DEBUG_TTY=true` in `wifi.txt` for a root shell on `tty2`.
- **Installation Options:**
  - **Portable USB 3.0 / SD Card (`.img.xz`):** Hybrid UEFI + Legacy BIOS image with LZ4/gzip `SquashFS` + writable `OverlayFS` (`512 MB` free overlay). Leaves internal storage untouched.
  - **Internal Drive Installer (`.iso`):** Unattended installer that partitions the first non-live disk (128 MiB FAT32 ESP + ext4 root), extracts the rootfs, slims the SATA initramfs, removes `live-boot`, installs hybrid GRUB2, and reboots automatically.
  - **Debian Package (`.deb`):** Installs into `/opt/5s-browser/` and `/etc/chromium/policies/managed/5s-family.json`.

---

## Key Architecture & Design Decisions

Every major design choice favors deterministic cold-boot speed, 4 GB RAM efficiency, and debuggability on the HP Pavilion 17-g111nz:

| Decision | Choice Made | Why (vs. Alternative) |
| :--- | :--- | :--- |
| **Target CPU Migration** | **Pentium 3825U (Broadwell-U)** with strict no-AVX/no-BMI ISA check | Replaced the original Atom N550 concept after verifying BIOS `P5N65EA#UUZ`. `SSE4.2`/`MOVBE` are enabled for speed, while `AVX`/`AVX2`/`BMI`/`FMA` remain banned because they are fused off on Pentium Broadwell-U. |
| **glibc ABI Gate** | Ban `GLIBC_2.37+` symbols in `make check-isa` | Prevents Ubuntu 24.04 CI runners from producing binaries (e.g. `__isoc23_strtol`) that fail to load on Debian 12 Bookworm (`glibc 2.36`). |
| **PID 1 Init** | Custom C **`5s-init`** instead of `systemd` | Cuts seconds of unit dependency resolution, D-Bus activation, and service serialization from the critical boot path while keeping full control of CPU affinity, watchdog, and power-button handling. |
| **Track B Deferral** | Start network/audio/zram/optical on `/run/5s-first-app-served` or `5 s` timeout | Prevents background `udev` triggers and module loading from starving Chromium and the cache proxy during cold boot. |
| **Core Isolation** | Core 0 (`0, 2`) = UI, Core 1 (`1, 3`) = Proxy/Net/Bg | Keeps L2/execution resources for V8 and Skia isolated from SQLite I/O, Wi-Fi handshakes, and optical probing. |
| **Checkpoint Strategy** | App snapshot + `/dev/fb0` mmap + lease/DNS cache | Deterministic on stock Debian 12 kernels; avoids experimental kernel `CRIU` patches and fragile process-tree restore failures. |
| **Offline-First Rendering** | Local `cache_proxy.py` (SQLite WAL) + SSE delta sync | Decouples first paint from Wi-Fi association, DHCP, DNS, and TLS latency (`< 5 ms` local cache hits, seamless live patching once connected). |
| **Media Codec Policy** | Block `vp9`/`av01`, allow `H.264`/`vp8` ≤ 1080p | Broadwell Gen8 decodes H.264/VP8 in hardware via `i965-va-driver` at minimal CPU; VP9/AV1 would peg the Pentium 3825U in software. |
| **Window Stack** | `seatd` + `cage` + `Xwayland` as non-root `kiosk` | Avoids GDM/LightDM/desktop-environment bloat while supporting Wayland KMS and legacy X11 fallbacks safely. |
| **Networking** | `iwd` + `dhcpcd-base` + optimistic lease/DNS preload | Faster and lighter than NetworkManager; works directly with Intel AC 3165 (`iwlwifi`). |
| **USB/SD Storage** | `SquashFS` + writable `OverlayFS` (`build_usb_img.sh`) | Keeps the USB/SD image compact (`~573 MB` `.img.xz`) and fast to read while preserving user state, Wi-Fi profiles, and browser cache across reboots. |
| **ISO Partitioning** | Unattended MBR (`msdos`): 128 MiB FAT32 ESP + ext4 root | Zero-prompt appliance install; supports **both** UEFI (`x86_64-efi --removable`) and Legacy BIOS (`i386-pc`) on HP `F.77`. No swap partition because `1024 MB` LZ4 `zram0` runs in RAM. |
| **Rootfs Trimming** | Prune locales, docs, unused firmware & kernel modules | Shrinks image size and initramfs load time while explicitly preserving `iwlwifi-7265*`, `iucode-tool`, and the `rc-core` → `cec` → `i915` DRM chain. |
| **Kernel Boot Flags** | `intel_iommu=off`, `initcall_blacklist=crb_acpi_driver_init`, `i915.fastboot=1`, `mitigations=off` | Eliminates multi-second DMAR/TPM stalls and flicker on Broadwell-U. `libata.force=1.00:disable` is applied **only** on USB/SD images (never on internal SATA installs). |
| **USB/EFI Logging** | `tmpfs` working logs flushed to FAT32 `logs/current/` | Avoids blocking boot on slow FAT32 writes while keeping full post-mortem logs readable from any Windows/macOS/Linux PC. |
| **Dynamic Version Stamping** | `build_release.sh` stamps `$VERSION` into `HOWTO.md` & `VERSION` | Ensures any pushed `v*.*.*` tag produces matching docs, `.deb` metadata, and checksums without failing on stale hardcoded strings. |
| **Release Diagnostics** | `console=ttyS0,115200 console=tty0` on live ISO GRUB | Keeps the laptop screen (`tty0`) as primary console while giving GitHub Actions QEMU E2E tests full serial logs and early-fail detection. |

---

## Local HTTP API (`cache_proxy.py` on `127.0.0.1:8555`)

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/app` | Main dual/triple-tab appliance shell. |
| `GET` | `/diag`, `/__5s__/diag` | Human-readable diagnostics dashboard. |
| `GET` | `/__5s__/status` | Online/offline state, active features, Wi-Fi info, and version. |
| `GET` | `/__5s__/diagnostics` | JSON diagnostics payload. |
| `GET` | `/__5s__/events` | Server-Sent Events stream for live delta updates. |
| `GET` | `/__5s__/wifi-scan` | Scans nearby Wi-Fi SSIDs and signal levels. |
| `POST` | `/__5s__/wifi-setup` | Saves Wi-Fi credentials and triggers connection. |
| `POST` | `/__5s__/net-online` | Called by `5s-net-fast.sh` to start background delta sync. |
| `POST` | `/__5s__/snapshot` | Flushes app cache state before shutdown. |
| `POST` | `/__5s__/app-log` | Appends client-side extension logs into `apps.log`. |
| `GET` | `/__5s__/disc/status` | Reports optical drive presence, media, capability, and playback state. |
| `POST` | `/__5s__/disc/play`, `/stop`, `/eject` | Controls `mpv` optical disc playback and tray eject. |
| `GET` | `/__5s__/profiles` | Lists configured family profiles (max 5). |
| `POST` | `/__5s__/profiles/save`, `/delete`, `/switch`, `/reset` | Manages family profiles. |
| `GET` | `/__5s__/hw/status` | Reads current volume and backlight brightness. |
| `POST` | `/__5s__/hw/volume`, `/__5s__/hw/brightness` | Adjusts ALSA volume and screen brightness. |

---

## Repository Structure

```text
.
├── .github/workflows/
│   ├── ci.yml                  # Lint, build, ISA/ABI check, unit tests, QEMU PID 1 boot test
│   ├── release.yml             # Full .deb + .iso + .img.xz build, USB UEFI & ISO E2E tests, Release publish
│   └── pages.yml               # Renders README.md + HOWTO.md to GitHub Pages
├── src/
│   ├── init/                   # 5s_init.c (PID 1), 5s_fb_splash.c (mmap framebuffer splash)
│   ├── proxy/                  # cache_proxy.py (SQLite WAL proxy/API), injected_ui.js
│   ├── ext/                    # Chromium extension (manifest.json, background.js, topbar.js, h264ify.js)
│   ├── net/                    # 5s-net-fast.sh (iwd + dhcpcd + wifi.txt + lease/DNS cache)
│   ├── disc/                   # disc_manager.py, 5s-optical-init.sh (DVD/Blu-ray via mpv)
│   ├── checkpoint/             # 5s-browser-launch.sh, 5s-checkpoint.sh
│   └── config/                 # grub-5s.cfg, zram-setup.sh, asound-5s.conf, 5s-audio-init.sh, 5s-usb-log.sh, chromium-policy.json
├── scripts/
│   ├── build_release.sh        # Builds .deb, version-stamped HOWTO.md, SHA256SUMS
│   ├── build_iso.sh            # Bootstraps Debian 12 + builds hybrid unattended installer ISO
│   ├── build_usb_img.sh        # Builds hybrid UEFI+BIOS SquashFS+OverlayFS .img.xz
│   ├── iso-autoinstall.sh      # Unattended internal-disk installer executed by live ISO
│   └── trim_rootfs.sh          # Rootfs size, firmware, and kernel module pruning
├── tests/                      # Unit, bundle, and QEMU E2E tests (run_all.sh, test_qemu_*.sh)
├── HOWTO.md                    # 2-step setup & HP 17-g111nz hardware upgrade guide
├── PLAN.md                     # Historical hardware-adaptation implementation plan
├── Makefile                    # build, check-isa, test, package targets
└── VERSION                     # Default version when not overridden by a Git tag
```

---

## Build, Test & CI/CD Pipeline

```bash
# Build C binaries and check Broadwell-U ISA + Debian 12 glibc ABI
make build
make check-isa

# Run all unit/integration tests and package .deb
make test
make package

# Build full disk images (Linux host with sudo, debootstrap, squashfs-tools, grub)
sudo ENABLE_LIBDVDCSS=1 bash scripts/build_iso.sh
sudo ENABLE_LIBDVDCSS=1 BASE_ROOTFS="$PWD/build/iso_work/rootfs" bash scripts/build_usb_img.sh
```

Automated verification on GitHub Actions:
- **`ci.yml` (every push / PR to `main`):** `shellcheck`, `py_compile`, `make build`, `make check-isa`, `make test`, `tests/test_release_bundle.sh`, and `tests/test_qemu_boot.sh` (Pentium 3825U `-avx,-avx2`, 4-thread affinity `0,2` vs `1,3`, `1600×900` framebuffer restore, deferred Track B `zram-setup.sh`, clean poweroff).
- **`release.yml` (every `v*.*.*` tag):** Everything in CI plus APT/debootstrap caching, `.iso` & `.img.xz` builds with `libdvdcss2`, **`tests/test_qemu_usb_uefi.sh`** (OVMF UEFI + xHCI USB 3.0 boot), **`tests/test_qemu_iso_install.sh`** (Phase 1 unattended ISO install onto blank 4 GB SATA SSD + Phase 2 cold OVMF UEFI reboot without ISO), and GitHub Release publication.
- **`pages.yml` (every push to `main` affecting docs):** Builds and deploys https://chatelao.github.io/five-second-browser/ from `README.md` and `HOWTO.md`.

---

## Known Limitations & Trade-offs

- **Unattended `.iso` wipes the first non-live disk** (`lsblk -dpno NAME,TYPE` excluding `loop`, `ram`, `zram`, `sr`, and the live USB) with no interactive partitioner. Disconnect any extra USB/SD drives before running the internal-disk installer.
- **Secure Boot must be disabled** in `F10` BIOS Setup because Debian's GRUB EFI binary is installed with `--removable` without a Microsoft-signed shim.
- **MBR (`msdos`) vs. GPT:** The hybrid `msdos` partition table is chosen intentionally so HP `F.77` boots under both UEFI and Legacy CSM modes; it is not intended for dual-booting or disks > 2 TB.
- **`libdvdcss2` legal notice:** Release builds enable `ENABLE_LIBDVDCSS=1` for commercial CSS-encrypted DVD playback; verify local laws before use or redistribution.
- **GitHub `v*` tag vs. local `VERSION`:** Release builds always use the tag name as `VERSION` and stamp it dynamically into packaged docs and metadata.
