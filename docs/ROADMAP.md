# `5s-browser` Engineering Roadmap (Post-`v0.25.7` / `61c7b0e`)

> **Target Platform:** HP Pavilion 17-g111nz (`P5N65EA#UUZ`, Board `8094`, InsydeH2O UEFI `F.77`, Intel Pentium 3825U 2C/4T, 4 GB DDR3L, Broadwell GT1 `i915` `1600×900` `eDP-1`, Intel Wireless-AC 3165, Kingston `SH103S3240G` SATA SSD, AC-only / battery removed)
> **Companion Documents:** [PLAN.md](../PLAN.md) (initial architecture), [FEASABILITY_PLAN_Xsec.md](../FEASABILITY_PLAN_Xsec.md) (long-term `< 2s` / `< 1s` cold-boot variants), [docs/AUTONOMOUS_AB_CONCEPT.md](AUTONOMOUS_AB_CONCEPT.md) (HIL A/B testbench)
> **Objective:** Bring cold-boot time (`Kernel t=0.00s → interactive Jellyfin`) reproducibly **below `5.0 s`** (realistic target **`3.6 – 4.3 s`**) with zero `EXT4-fs recovery`, zero `eDP-1` modeset failures, and 100% deterministic SSD installation.

---

## 1. Current Baseline & Status Audit (vs. *Pending Improvements Plan*)

Several items from the *Pending Improvements Plan* (`v0.25.2` baseline) have already been implemented on `main` (`v0.25.3`–`v0.25.7` + `61c7b0e`), while hardware logs (`5s-browser-logs-20270102-074516.zip`) exposed two hidden bottlenecks (`try_wired_ethernet` loading `r8169` and unsigned `regulatory.db` disabling 80 MHz 802.11ac VHT).

| Area | Item from Pending Plan | Repo Status (`main` @ `61c7b0e`) | Notes / Required Adjustment |
| :--- | :--- | :---: | :--- |
| **Init / CI** | Remove `>= 4000L` from `offline_ready`; fix QEMU CI | **Done (`v0.25.7`)** | Fixed in `e61bf7a`/`5b400cc` + `4ad70c8` (`TRACK_A_CPUS=0-3`). |
| **Init / SSD** | Unpinned Chromium (`0-3`), persistent SSD `chromium_cache`, deferred Track B, `signalfd`/`eventfd`, clean `MS_RDONLY` shutdown | **Coded (`v0.25.7`) — Needs SSD Verify** | Coded in `30a5fdc`..`5b400cc`; needs Boot #1 + Boot #2 log verification on the laptop (`074516.zip` was still `v0.25.2`). |
| **Display** | Boot #2+ boot-text / `fb-splash` vs `i915`/`fbcon` vs `Cage` race | **Coded (`61c7b0e`) — Unreleased** | Synchronous `5s-fb-splash` before `modprobe i915`, plus wait for `i915/initstate == live` and `/dev/fb0` before launching `cage`. |
| **Display** | `WLR_DRM_NO_ATOMIC=1`, 10 s black-screen watchdog, `Sessions/*` cleanup, `i915.fastboot=0` A/B test | **Pending (Phase 1 & 2)** | `cage-wayland-vaapi.log` still shows 3 `Basic output test failed for eDP-1` errors; watchdog in `5s-browser-launch.sh` is still `25s`. |
| **Network** | Skip `wifi.txt` probe & stop `r8169` probe on Wi-Fi boots | **Partially Done — Bug Found (Phase 2)** | `5s-net-fast.sh` still calls `try_wired_ethernet` *before* `wait_for_wlan_if`, which runs `modprobe r8169` (bypassing `modprobe.blacklist`) and sleeps `5 × 0.1s` polling unplugged `eno1` carrier, delaying `wlan0` from `1.01s` (`phy0` ready) to `3.23s`. |
| **Network** | Static IP in `iwd`, SAE `status 77` fix, async mDNS | **Pending (Phase 2)** | `status 77` is IEEE 802.11 `SAE_HASH_TO_ELEMENT` (H2E retry costs ~200 ms). `notify_proxy_online` currently blocks on `avahi-daemon` even when `debian.local` is cached in `/etc/hosts`. |
| **Web / Proxy** | Direct online redirect, `curl -w` Gen10 TTFB profiling, `cache_proxy.py` static `/web/` cache | **Pending — Architectural Gate (Phase 2 & 3)** | `074516.zip` showed Jellyfin loaded in **`1.23 s`** (`33.09s → 34.32s`) when CPU/network contention was absent. Chromium navigates directly to `debian.local:8096` (not via `:8555`), so measure persistent SSD `chromium_cache` + `curl -w` TTFB before adding reverse-proxy SWR to `cache_proxy.py`. |
| **Kernel** | `5s-fast.config` rev 2 (`NR_CPUS=4`, `PERFORMANCE` gov, MGLRU, `CFG80211_CERTIFICATION_ONUS`, BBR, SSSE3 SHA) + vendored `06-3d-04` builtin microcode + cache-key hardening | **Pending (Phase 4)** | Builtin early microcode via `CONFIG_EXTRA_FIRMWARE="intel-ucode/06-3d-04"` is supported on 64-bit x86 (`Documentation/arch/x86/microcode.rst`) once the blob is vendored in-repo. Fixing `regulatory.db` also unlocks **80 MHz VHT** on Intel AC-3165. |
| **Installer** | GPT target layout, `efibootmgr` NVRAM refresh, clean `reboot`, dual-mode USB `.img`, `RM=0` disk filter | **Partially Done (Phase 5)** | `iso-autoinstall.sh` already has `ERR` trap, `5s_autoinstall=1`, `yes` prompt, and dynamic `lsblk` lookup, **but** still uses `mklabel msdos`, omits `efibootmgr -c`, and finishes with `reboot -f`. |

---

## 2. Phased Roadmap

```mermaid
flowchart LR
    P1["Phase 1 (v0.25.8)<br/>Display Stability &<br/>SSD Baseline Verify"] --> P2["Phase 2 (v0.26.0)<br/>Fast Wi-Fi Path &<br/>Direct Online Launch"]
    P2 --> P3["Phase 3 (v0.26.x)<br/>Jellyfin TTFB Audit &<br/>Optional Asset Proxy"]
    P3 --> P4["Phase 4 (v0.27.0)<br/>Fast-Kernel Rev 2 &<br/>Vendored Microcode"]
    P4 --> P5["Phase 5 (v0.28.0)<br/>GPT/UEFI Installer &<br/>HIL A/B Integration"]
```

---

### Phase 1 (`v0.25.8`): Display Stability, Build Hygiene & Real-SSD Baseline Verification
**Goal:** Ship a rock-solid graphical boot across repeated cold/warm reboots and capture clean Boot #1 + Boot #2 `v0.25.8` telemetry on the Kingston SSD.

1. **Compositor & `eDP-1` modeset hardening (`src/checkpoint/5s-browser-launch.sh`):**
   - Keep commit `61c7b0e` (`5s-fb-splash` synchronous before `modprobe i915`; wait for `/sys/module/i915/initstate == live` and `/dev/fb0`).
   - Export `WLR_DRM_NO_ATOMIC=1` prior to launching `cage` in the `wayland-vaapi` tier to eliminate `types/output/output.c:656 Basic output test failed for eDP-1`.
   - Reduce `STALL_TIMEOUT_SEC` from `25` to `10`: if `/run/5s-first-app-served` is not created within 10 s (or `cage` exits early), automatically retry once with `WLR_DRM_NO_ATOMIC=1 WLR_DRM_NO_MODIFIERS=1`, and on final failure switch to `tty1` and print the last 20 lines of `/run/5s-cage-wayland-vaapi.log`.
   - Purge stale Chromium `Sessions/*` (`Session_*`, `Tabs_*`) on boot when `profile_switch_requested` is absent so hard AC power loss (`battery absent`) cannot corrupt session restore.
2. **Build & group hygiene (`Makefile`, target verification):**
   - Add `-U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=2` (or `=3` **only** if `make check-isa` confirms zero `GLIBC_2.37+` symbols for Debian 12 Bookworm `glibc 2.36` compatibility).
   - Include `id kiosk` output in `system-snapshot.log` (`5s-usb-log.sh`) to verify `video` and `render` group membership on target hardware.
3. **Verification Gate:**
   - `make test` + GitHub Actions `CI` & `Release` green.
   - 5 cold boots + 5 warm reboots on HP Pavilion `8094`: **0** boot-text hangs, **0** `Basic output test failed for eDP-1` lines in `cage-wayland-vaapi.log`, and **0** `EXT4-fs (sda2): recovery complete` lines on Boot #2+.

---

### Phase 2 (`v0.26.0`): Sub-2s Network Critical Path & Direct Online Launch
**Goal:** Eliminate ~1.2–1.8 s of scripting, DHCP, and `/app` intermediate-page overhead.

1. **Fast Wi-Fi path in `src/net/5s-net-fast.sh`:**
   - **Skip `try_wired_ethernet` before Wi-Fi when `$STATE_DIR/wifi_configured` exists:** Stop calling `modprobe r8169` and polling unplugged `eno1` carrier for 500 ms on normal Wi-Fi boots. Keep `try_wired_ethernet` (using `modprobe -b r8169` or explicit fallback) **only** when Wi-Fi is unconfigured, Wi-Fi fails, or `0x1af4` VirtIO is present in QEMU/HIL rescue.
   - **Instant `import_external_wifi_config` fast-exit:** Return immediately (`0 ms`, no `/boot/efi` stat/mount or log noise) when `$STATE_DIR/wifi_configured` exists and `$STATE_DIR/wifi.txt` is absent.
   - **Event-driven `wlan0` readiness:** Poll `/sys/class/net/wl*` at `20 ms` intervals (or `ip monitor link`) instead of `200 ms` sleeps so `iwd` starts as soon as `iwlwifi` registers `phy0` (`~1.01 s`).
   - **Non-blocking mDNS refresh:** In `notify_proxy_online()`, if `debian.local` is already present in `/etc/hosts` (`5S-CACHE` / `5S-MDNS`), fire `/__5s__/net-online` immediately and run `ensure_avahi_daemon && resolve_mdns_host "debian.local"` asynchronously in the background.
2. **Optional Static IPv4 & WPA3-SAE `status 77` fix (`iwd`):**
   - Support optional static IPv4 (`STATIC_IP`, `STATIC_GW`, `STATIC_DNS` via `/diag` or `wifi.txt`, written into `/var/lib/iwd/<SSID>.psk` `[IPv4]` with `EnableNetworkConfiguration=true` in `/etc/iwd/main.conf`), keeping DHCP as automatic default for portable networks (~`0.20 s` saved).
   - Investigate/eliminate the `status 77` (`WLAN_STATUS_SAE_HASH_TO_ELEMENT`) auth retry against AP `CGB` (`dc:15:c8:76:9d:5d`) by enabling SAE H2E preference / band hint in `iwd` or tuning WPA2/WPA3 transition settings on the AP (~`0.19 s` saved).
3. **Eliminate `/app` wait when already online (`src/proxy/cache_proxy.py` & `src/ext/background.js`):**
   - When `GET /app` arrives and `state.online` is already `True` (and `debian.local` is resolved in `/etc/hosts`), touch `/run/5s-first-app-served` and issue an immediate `HTTP 302` redirect to the primary enabled startup tab (`http://debian.local:8096/web/#/home`) so Chromium does not spend ~0.85 s parsing/rendering `/app` first.
4. **Verification Gate:**
   - `bash tests/test_net_fast.sh` and `python3 tests/test_cache_proxy.py` green.
   - On hardware: `net_online < 2.2 s` (down from `4.09 s` in `v0.25.1`), zero `r8169` lines in `dmesg` on Wi-Fi boots, zero `net::ERR_ABORTED`, `first_web_loaded < 4.5 s`.

---

### Phase 3 (`v0.26.x`): Jellyfin Server TTFB Profiling & Conditional Asset Caching
**Goal:** Measure the real server-vs-CPU breakdown on Boot #2+ (with persistent SSD `chromium_cache` active) before adding proxy complexity.

1. **Profile Gen10 vs. Pentium 3825U split:**
   - Capture `curl -w "dns=%{time_namelookup} connect=%{time_connect} ttfb=%{time_starttransfer} total=%{time_total}\n"` from the laptop against `http://debian.local:8096/web/index.html`, main Jellyfin JS/CSS bundles, and `/Users/Public` API endpoints (cold vs. warm Gen10 state).
   - Compare Boot #1 vs. Boot #2 `first_web_loaded_uptime` now that `chromium_cache` persists on the Kingston SSD (`v0.25.7`+) and V8 bytecode caching (`--v8-cache-options=code`) is retained across reboots.
   - Verify Broadwell hardware H.264 decode during playback (`vainfo` + `chrome://media-internals` / GPU video engine busy, confirming `VaapiVideoDecoder` vs. newer Chromium 130+ `--enable-features=AcceleratedVideoDecodeLinuxGL,VaapiVideoDecodeLinuxGL` flags).
2. **Conditional Implementation Gate (pick based on Step 1 measurements):**
   - **Path A (if Gen10 TTFB is `< 150 ms` and persistent Chromium SSD + V8 cache brings Jellyfin load `< 1.2 s`):** Keep direct `http://debian.local:8096` navigation (zero proxy maintenance or auth/WebSocket edge cases); apply server-side Gen10 tuning (SSD metadata tiering, Gzip/Brotli, light home screen).
   - **Path B (if Gen10 HDD spin-up or cache headers cause `> 1.2 s` reloads):** Enable a same-origin reverse-proxy route in `cache_proxy.py` (e.g., `http://127.0.0.1:8555/jellyfin/...` or `:8096` local listener) with `stale-while-revalidate` SSD/RAM caching strictly for immutable `/web/*` static assets (`.js`, `.css`, `.woff2`, icons) and transparent passthrough for API/auth headers and `/socket` WebSockets (`cached_items > 0` in `diagnostics.json`).
3. **Verification Gate:**
   - `first_web_loaded_uptime < 4.2 s` on warm-cache cold boot; confirmed hardware VA-API decode (`< 25%` CPU at 1080p30 H.264).

---

### Phase 4 (`v0.27.0`): `5s-fast` Kernel Rev 2, Vendored Broadwell Microcode & Build Hardening
**Goal:** Eliminate remaining kernel warnings/errata (`revision=0x22`, `regulatory.db` VHT lock, `schedutil` ramp delay) and make `fast-kernel` builds 100% reproducible.

1. **Vendor Broadwell microcode (`06-3d-04`) for early builtin loading:**
   - Extract and commit `intel-ucode/06-3d-04` (Pentium 3825U `sig=0x306d4`, `pf=0x40`) under `src/kernel/firmware/intel-ucode/06-3d-04`.
   - Configure `CONFIG_MICROCODE=y`, `CONFIG_MICROCODE_INTEL=y`, `CONFIG_EXTRA_FIRMWARE="intel-ucode/06-3d-04"`, and `CONFIG_EXTRA_FIRMWARE_DIR` pointing to `src/kernel/firmware` in `scripts/build_fast_kernel.sh` (fail hard if missing; remove host `/lib/firmware` fallback).
2. **`src/kernel/5s-fast.config` Rev 2:**
   - **Enable:**
     - `CONFIG_NR_CPUS=4` (exact 2C/4T match for 3825U + QEMU `-smp 4`).
     - `CONFIG_CPU_FREQ_DEFAULT_GOV_PERFORMANCE=y` (full 1.90 GHz clock throughout boot; optional switch to `schedutil` after `first_web_loaded`).
     - `CONFIG_CFG80211_CERTIFICATION_ONUS=y` + `# CONFIG_CFG80211_REQUIRE_SIGNED_REGDB is not set` (stops `olddefconfig` from re-enabling signed regdb checks, fixing the `regulatory.db` error and re-enabling **80 MHz VHT** on `wlan0`).
     - MGLRU (`CONFIG_LRU_GEN=y`, `CONFIG_LRU_GEN_ENABLED=y`), PSI (`CONFIG_PSI=y`, `/proc/pressure/*` for boot contention telemetry), cgroup v2 CPU/IO (`CONFIG_CGROUP_SCHED=y`, `CONFIG_BLK_CGROUP=y`, `CONFIG_CGROUP_WRITEBACK=y`), TCP BBR + `fq` default, `CONFIG_BPF_UNPRIV_DEFAULT_OFF=y`, and SSSE3 SHA (`CONFIG_CRYPTO_SHA1_SSSE3=y`, `CONFIG_CRYPTO_SHA256_SSSE3=y`, `CONFIG_CRYPTO_SHA512_SSSE3=y`).
   - **Strip:** `CONFIG_IOSCHED_BFQ`, `CONFIG_ATA_GENERIC`, `CONFIG_USB_EHCI_HCD`, `CONFIG_USB_EHCI_PCI`, `CONFIG_INTEL_MEI`, `CONFIG_INTEL_MEI_ME`, `CONFIG_MEDIA_CEC_SUPPORT`, `CONFIG_DRM_SIMPLEDRM`, `CONFIG_CFG80211_WEXT`.
   - **Keep `CONFIG_R8169=m`** (required by the [HIL Rescue/Telemetry link](AUTONOMOUS_AB_CONCEPT.md) and wired fallback), controlled via blacklist + Phase 2 `5s-net-fast.sh` skip.
   - **A/B candidate (via HIL or manual test):** Compare `CONFIG_DRM=y` + `CONFIG_DRM_I915=y` + `i915.fastboot=0/1` vs. modular `i915=m`; optionally test `CONFIG_I2C_I801=m` + `CONFIG_MOUSE_PS2_SYNAPTICS_SMBUS=y` + `CONFIG_RMI4_CORE=y` + `CONFIG_RMI4_SMB=y` (removing `i2c_i801` from blacklist) if the built-in touchpad is used.
3. **Harden `scripts/build_fast_kernel.sh` & CI cache keys:**
   - Pin SHA-256 verification on `linux-6.1.197.tar.xz`.
   - Hash `scripts/build_fast_kernel.sh`, `src/kernel/5s-fast.config`, `KERNEL_VERSION`, and `src/kernel/firmware/**` in both local cache stamps and `.github/workflows/{release,warm-release-cache}.yml` cache keys.
   - Enforce both positive (`CONFIG_X=y/m`) and negative (`# CONFIG_X is not set`) symbol assertions after `olddefconfig`.
4. **Verification Gate:**
   - `dmesg` on target shows updated microcode (`revision >= 0x25`, no `TSC_DEADLINE disabled` or `SRBDS: No microcode`), `lru_gen` enabled, zero `regulatory.db` errors, and 80 MHz VHT association on 5 GHz.

---

### Phase 5 (`v0.28.0`): GPT/UEFI Installer Safety, Dual-Mode USB 3.0 Image & HIL Integration
**Goal:** Make manual USB 3.0 installs and autonomous HIL re-flashing 100% deterministic with zero risk of accidental disk wipes.

1. **Harden `scripts/iso-autoinstall.sh`:**
   - Switch target disk partitioning from `mklabel msdos` to **`mklabel gpt`** (256 MiB FAT32 ESP `PARTLABEL=5S-EFI` + ext4 root `PARTLABEL=5s-root`).
   - Tighten target disk selection with `udevadm settle` + `lsblk -dnpo NAME,TYPE,RM,TRAN` filtering (`TYPE=="disk"`, `RM=="0"`, excluding `LIVE_DISK`, preferring `TRAN=="sata"` / `nvme`, with `virtio` allowed in QEMU CI).
   - Register/refresh UEFI NVRAM `Boot0000` via `efibootmgr -c -d "$TARGET_DISK" -p 1 -L "5s-browser" -l '\EFI\BOOT\BOOTX64.EFI'` when `/sys/firmware/efi/efivars` is writable (in addition to `\EFI\BOOT\BOOTX64.EFI` fallback).
   - Replace `reboot -f` (line 342) with clean `sync && reboot` after recursive `umount`.
2. **Dual-mode raw GPT USB 3.0 `.img` (`scripts/build_usb_img.sh`):**
   - Configure `systemd-boot` on the USB 3.0 `.img` (`timeout 3`, `editor no`) with two entries:
     - **Entry 1 (Default — safe on unattended reboot):** *5s-browser Live USB Kiosk* (never touches internal SSD).
     - **Entry 2 (Explicit selection or `/INSTALL_NOW` one-shot sentinel on FAT32 ESP):** *Install 5s-browser to Internal SSD* (boots without `ahci` blacklist and runs the interactive/`/INSTALL_NOW`-guarded installer at USB 3.0 speed).
   - Keep `.iso` generation (with explicit `-append_partition 2 0xef` EFI partition check in CI) until USB `.img` installer CI coverage (`tests/test_qemu_usb_uefi.sh`) supersedes it.
3. **BIOS `F.77` & HIL Testbench Alignment (`docs/AUTONOMOUS_AB_CONCEPT.md`):**
   - Document locking UEFI boot order to `Boot0000` (Internal Kingston SSD first, automatic USB boot disabled in `F10`, `F9` used for intentional USB 3.0 installs or XIAO RP2040 `5S-HIL-RESCUE` recovery).
4. **Verification Gate:**
   - `tests/test_qemu_iso_install.sh` and `tests/test_qemu_usb_uefi.sh` green; booting with the USB stick left plugged in defaults safely to Live Kiosk with zero unintended disk writes.
