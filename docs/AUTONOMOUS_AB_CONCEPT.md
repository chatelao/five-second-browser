# Autonomous Hardware-in-the-Loop (HIL) A/B Testing Blueprint for `5s-browser`

> **Target Device Under Test (DUT):** HP Pavilion 17-g111nz (`P5N65EA#UUZ`, Board `8094`, InsydeH2O UEFI `F.77`, Intel Pentium 3825U, 4 GB RAM, **battery removed**)
> **Locked Hardware Stack:** **`debian.local` Host** + **Pair of Seeed Studio XIAO RP2040s** + **SG90/MG90S Micro-Servo** + **IKEA Zigbee Smart Plug / DIRIGERA** + **Permanent `5S-HIL-RESCUE` USB Stick** + **Old USB Webcam**
> **Goal:** 100% autonomous, unattended A/B testing and boot-time optimization with **zero manual USB-stick carrying**, **zero iPXE overhead during SSD benchmarks**, and **guaranteed recovery even from a completely wiped or corrupted installation**.

---

## 1. End-to-End Architecture

```mermaid
flowchart TB
    subgraph ControlHost["Debian Host (debian.local)"]
        ORCH["HIL Orchestrator & Watchdog<br/>(Python + systemd)"]
        AGENT["Optional AI Optimization Loop<br/>(proposes B, runs QEMU pre-flight)"]
        AB["A/B Statistical Engine<br/>(Interleaved ABABAB, Mann-Whitney U)"]
        HTTPSRV["Local HTTP / iPXE Rescue Server<br/>(serves boot.ipxe + Rescue RAM OS + A/B images)"]
        CAMPROC["Optical Inspector & Telemetry Collector<br/>(OpenCV/v4l2 + HTTP :8080)"]
    end

    subgraph Bridge["Double XIAO RP2040 Bridge + Power Plane"]
        DIRIGERA["IKEA DIRIGERA Hub<br/>(Local LAN API)"]
        PLUG["IKEA Zigbee Smart Plug"]
        X1["XIAO RP2040 #1 (Host Side)<br/>USB-C to Host + Servo PWM"]
        X2["XIAO RP2040 #2 (Laptop Side)<br/>USB HID Keyboard (F9 / F10 / GRUB)"]
        SERVO["SG90 / MG90S Servo<br/>(3M VHB mounted, short horn)"]
    end

    subgraph DUT["HP Pavilion 17-g111nz (Battery REMOVED)"]
        AC["AC Power Input"]
        PWRBTN["Physical Power Button"]
        SSD["Internal SATA SSD (/dev/sda)<br/>UEFI Boot #1 (Native Speed)"]
        IPXEUSB["Permanent 5S-HIL-RESCUE USB Stick<br/>UEFI Boot #2 (Rescue via F9)"]
        ETH["Wired Ethernet (r8169)<br/>+ 5 GHz Wi-Fi (AC 3165)"]
        SCREEN["1600x900 eDP-1 Display"]
    end

    WEBCAM["Old USB Webcam<br/>(Fixed mount, manual exposure)"]

    ORCH -->|"Cut / Restore AC"| DIRIGERA -->|"Zigbee"| PLUG -->|"Hard G3 Power"| AC
    ORCH -->|"USB Serial"| X1
    X1 -->|"PWM (300ms press)"| SERVO -->|"Mechanical click"| PWRBTN
    X1 <-->|"UART (TX/RX/GND)"| X2 -->|"USB HID (F9 menu)"| IPXEUSB
    HTTPSRV <-->|"LAN HTTP (Rescue & Flash)"| ETH
    ETH -->|"POST boot-timeline.log (t=15s)"| CAMPROC
    SCREEN -.->|"Optical Inspection"| WEBCAM -->|"USB"| CAMPROC
    CAMPROC --> AB --> ORCH
    AGENT -->|"Candidate B"| ORCH
```

### Why This Exact Combo Works So Well
1. **Zero iPXE overhead during benchmarks:** UEFI Boot Order stays **`#1 Internal SATA SSD`**, **`#2 5S-HIL-RESCUE USB stick`**. Normal benchmark runs just power-cycle the laptop — it boots straight from the SSD at full native speed.
2. **100% unbrickable recovery:** Whenever the controller needs to flash Variant A/B or recover a dead/corrupt SSD, **XIAO #2** acts as a USB HID keyboard and taps **`F9`** (HP Boot Device Options) to select the permanent `5S-HIL-RESCUE` USB stick → boots the RAM-only Rescue flasher over Ethernet → re-flashes `/dev/sda` cleanly without ever touching the broken SSD to boot.
3. **True `G3` hard reset:** Removing the Pavilion's external clip-in battery means cutting the **IKEA smart plug** guarantees an immediate hard power-off even on a total kernel/GPU lockup.
4. **Zero `i915` perturbation:** Pointing an old USB webcam at the `1600×900` `eDP-1` screen avoids plugging anything into HDMI (which can alter Intel Gen8 KMS/fastboot modesetting) while capturing true wall-clock timing from power-button press to first pixel, splash, cached UI, `● Live` pill, and any BIOS/kernel panic screens.

---

## 2. Double XIAO RP2040 + SG90 Wiring & Pinout

> [!IMPORTANT]
> **Keep the SG90 on XIAO #1 (Host Side), NOT XIAO #2 (Laptop Side).**
> XIAO #1 stays powered continuously by **`debian.local`** even when the HP Pavilion is powered off (`G3`) by the IKEA smart plug — so XIAO #1 can always press the power button!

### Pinout Table

| From | Pin | To | Pin | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **`debian.local` Host** | USB-A/C | **XIAO #1** | USB-C | Power (5 V) + USB-CDC serial control (`/dev/xiao-hil`) |
| **`debian.local` Host** | USB-A | **Old USB Webcam** | USB-A | Optical timing & panic capture (`/dev/webcam-hil`) |
| **XIAO #1** | `D6` (`UART0 TX`) | **XIAO #2** | `D7` (`UART0 RX`) | **4.7 kΩ series resistor**, 115200 baud, 3.3 V logic |
| **XIAO #1** | `D7` (`UART0 RX`) | **XIAO #2** | `D6` (`UART0 TX`) | **4.7 kΩ series resistor**, optional ACK/status back to `debian.local` |
| **XIAO #2** | `3V3` | **XIAO #1** | `D1` (digital in) | **4.7 kΩ series resistor** — `LAPTOP_POWER_GOOD` sensor + prevents UART back-powering |
| **XIAO #1** | `GND` | **XIAO #2** | `GND` | **Common ground (required for UART)** |
| **XIAO #1** | `5V` (`VBUS`) | **SG90 Servo** | Red (`+5V`) | Add **470 µF–1000 µF** electrolytic cap across `5V` and `GND` near servo |
| **XIAO #1** | `GND` | **SG90 Servo** | Brown (`GND`) | Common ground |
| **XIAO #1** | `D0` (PWM) | **SG90 Servo** | Orange (`SIG`) | 50 Hz PWM (3.3 V logic is fine for SG90 signal) |
| **XIAO #2** | USB-C | **HP Pavilion** | USB 2.0/3.0 Port | Enumerates as standard USB HID Keyboard |

> [!TIP]
> **Why the `D1` sense wire (`XIAO #2 3V3 → 4.7 kΩ → XIAO #1 D1`) matters:**
> 1. **Zero UART back-powering:** When the IKEA smart plug cuts AC (`G3`), XIAO #1 keeps `D6` (`TX`) in `Hi-Z` / `LOW` whenever `D1 == LOW`, so it never back-feeds current into unpowered XIAO #2's protection diodes.
> 2. **Exact sub-millisecond `t = 0` & shutdown sensing:** The rising edge on `D1` gives `debian.local` the exact instant the laptop's USB rail powers up (eliminating servo travel jitter), and the falling edge confirms clean shutdown completed before cutting AC.

### Mechanical Mounting Notes (SG90)
- Use the **short single-arm plastic horn** (~10–15 mm from shaft) — gives ~500 g comfortable working force (~2–3× the ~200 g laptop button force), no lever needed.
- Mount the servo body rigidly with **3M VHB double-sided foam tape** or a **small C-clamp / weighted bridge** so the reaction force does not lift the servo body.
- Put a tiny rubber dot or drop of hot glue on the tip of the horn so it contacts the power button squarely without slipping.
- **Brownout safety:** Calibrate the down angle in 2° increments so it *just* clicks the button without stalling hard against the chassis, and disable PWM (`duty = 0`) after retracting.

---

## 3. Simple Serial / UART Control Protocol

Both XIAO RP2040s can run tiny CircuitPython or Arduino/Pico-SDK firmware (~80 lines each). The Controller Host sends plain ASCII lines to XIAO #1 over USB serial (`/dev/xiao-hil`, `115200 8N1`):

| Command (Host → XIAO #1) | Action |
| :--- | :--- |
| `PING` | Returns `OK PONG PWR=<0|1>` (verifies XIAO #1 + `D1` laptop power state + UART link to XIAO #2 when powered). |
| `PWR?` | Returns `OK PWR=1` (laptop USB rail up) or `OK PWR=0` (off / `G3`). |
| `SERVO SET <deg>` | Moves servo to `<deg>` (used once during initial angle calibration). |
| `SERVO PRESS [ms]` | Moves to `PRESS_DEG`, holds `[ms]` (default `300`), returns to `IDLE_DEG`, cuts PWM. |
| `HID TAP <KEY>` | Forwarded over UART to XIAO #2 (only if `D1 == HIGH`): taps `F9`, `F10`, `ESC`, `UP`, `DOWN`, `ENTER`. |
| `HID SPAM <KEY> <ms>` | Forwarded to XIAO #2: taps `<KEY>` every `200 ms` for `<ms>` (e.g. `HID SPAM F9 3500` right after `D1` rises so HP UEFI never misses the `F9` Boot Menu window). |

> [!TIP]
> **Why `HID SPAM F9 3500` triggered by `D1` rising is rock-solid:** XIAO #2 boots in ~50 ms the instant the laptop's 5 V USB rail comes up (`D1` goes `HIGH`), XIAO #1 enables UART, waits `300 ms`, and executes `HID SPAM F9 3500` cleanly every time.

---

## 4. Optical Inspection Pipeline (Old USB Webcam)

Even a 10-year-old 480p/720p USB webcam (30 fps = **33 ms resolution**) is plenty for measuring 3–5 s cold boots and detecting boot failures.

### Setup for Repeatable Optical Timing
1. **Lock camera settings** on startup with `v4l2-ctl` (disable auto-exposure, auto-white-balance, auto-focus) so backlight transitions don't cause exposure hunting:
   ```bash
   v4l2-ctl -d /dev/video0 -c auto_exposure=1 -c exposure_time_absolute=150 -c white_balance_automatic=0
   ```
2. **Place in a consistent lighting environment** (dim room or cardboard hood/side-shield if near a window) and lock the tripod/mount so Regions of Interest (ROIs) never shift.
3. **Define 4 simple ROIs** (calibrated once from a reference frame):
   - **Full-screen mean luminance** (`ROI_ALL`):
     - Dark (`< 15`) → Jump (`> 35`) = **`T_backlight`** (BIOS/eDP-1 lit).
     - Static dark for `> 10 s` after `SERVO PRESS` = **Power-button miss** (retry servo press).
   - **Splash / App transition** (`ROI_MAIN` frame-diff / SSIM vs. reference splash & Chromium frame):
     - Matches `last_frame.fb` / first non-BIOS frame = **`T_wall_splash`** (Visual Ready).
     - Topbar pixels appear (`ROI_TOPBAR`) = **`T_wall_interactive`** (Chromium + Appliance UI Ready).
   - **Top-right Status Pill** (`ROI_PILL`, where `● Cached` turns to `● Live`):
     - Color shift to green (`● Live`) = **`T_wall_live`**.
   - **Failure / Panic / F9 Menu Capture:**
     - On any watchdog timeout, save the last 5 webcam frames as PNGs (`fail_<run_id>.png`) so you (or an AI agent) can immediately inspect BIOS errors, GRUB prompts, or kernel panics.
     - During `RESCUE_FLASH`, optionally verify the `F9` HP Boot Manager screen appeared before sending `DOWN` + `ENTER` (with automatic retry if missed!).
4. **Eliminate V4L2 frame-queue lag:** Set `cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)` and run capture in a dedicated reader thread that stamps every frame immediately with `time.monotonic()` (prevents OpenCV's internal 4-frame queue from adding `100+ ms` of artificial latency).

---

## 5. Two-Mode Boot & Corrupt-Installation Recovery

### One-Time Laptop Setup
1. **Remove the HP Pavilion battery** (runs strictly on AC via the IKEA smart plug) **and verify/replace the internal `CR2032` CMOS coin cell** (a flat coin cell causes BIOS `F.77` to halt every `G3` cold boot on `CMOS Checksum Invalid (502)`).
2. **Flash a small USB stick once** with `5s-browser-ipxe-usb-amd64.img.xz` (built by [build_ipxe_usb.sh](../scripts/build_ipxe_usb.sh)) pointing `NETBOOT_SCRIPT_URL` to `http://debian.local:8080/boot.ipxe`, **relabel its FAT32 partition from `5S-IPXE-EFI` to `5S-HIL-RESCUE`**, and leave it plugged into the laptop **permanently**.
   > [!WARNING]
   > **Why relabeling to `5S-HIL-RESCUE` is mandatory:** Both [5s-usb-log.sh](../src/config/5s-usb-log.sh#L35) and [5s-net-fast.sh](../src/net/5s-net-fast.sh#L235) mount `5S-IPXE-EFI` *before* `5S-EFI`. Leaving the default label shadows the SSD's `wifi.txt` and logs! UEFI `F9` boots `/EFI/BOOT/BOOTX64.EFI` regardless of label.
3. **Plug in Ethernet** (for fast LAN Rescue flashing) and leave **5 GHz Wi-Fi** configured (with `BENCH_FORCE_WIFI=true` in `wifi.txt` during benchmarks; see Section 6).
4. **In `F10` BIOS Setup:** Legacy Support = `Disabled`, POST Hotkey Delay = `0 sec`, UEFI Boot Order = **`#1 Internal SATA SSD`**, **`#2 USB Diskette on Key / 5S-HIL-RESCUE`**.

### Operational Flows

- **`RESCUE_FLASH` Flow (Installing A/B or Recovering a Corrupt SSD):**
  1. Controller cuts IKEA smart plug (`OFF`) → waits `5 s` → restores plug (`ON`) → waits `2 s`.
  2. Controller sets its HTTP `/boot.ipxe` endpoint to serve the tiny **RAM-only Rescue Flasher** (`~40 MB` kernel + initrd with `r8169` Ethernet enabled).
  3. Controller sends `SERVO PRESS 300` → waits for `D1` rising edge → `HID SPAM F9 3500` → selects the rescue USB stick (`DOWN` count cycles **`1 → 0 → 2`** across retries if `GET /boot.ipxe` doesn't arrive within `15 s` — handles both healthy SSDs where USB is `#2` and wiped/corrupt SSDs where USB shifts up to `#1`).
  4. Laptop netboots the RAM-only Rescue OS (never mounts the SSD to boot!).
  5. **Safe target-disk resolution (never hardcode `/dev/sda`):** Rescue resolves the internal SSD strictly by transport (`lsblk -dpno NAME,TRAN | awk '$2=="sata"{print $1}'` or `/dev/disk/by-path/*-ata-*`) and **explicitly refuses** any disk with `TRAN=="usb"` or label `5S-HIL-RESCUE` (matching [iso-autoinstall.sh](../scripts/iso-autoinstall.sh#L58-L92)).
  6. *(If recovering from a failed run)* Rescue first tries mounting the SSD's `5S-EFI` partition read-only and uploads `logs/current/*` to `debian.local` for post-mortem analysis.
  7. Rescue downloads the requested image (`baseline-A.img.zst` or `candidate-B.img.zst`) over Ethernet, streams it to the verified SATA SSD, verifies `SHA-256`, writes `wifi.txt` + `BENCH_*` config to `5S-EFI`, syncs, and runs `poweroff -f`.

- **`BENCHMARK` Flow (True Native Cold Boot):**
  1. Controller cuts IKEA plug (`5 s`) → restores plug (`ON`) → waits `2 s`.
  2. Controller starts webcam frame-timestamp recorder (`t = 0` at `D1` rising edge, or `SERVO PRESS 300`).
  3. Laptop boots `#1 Internal SATA SSD` natively with zero iPXE delay.
  4. Webcam records `T_backlight`, `T_wall_splash`, `T_wall_interactive`, `T_wall_live`.
  5. At `t ≈ 15–20 s` (after `● Live` is reached, off the critical path), `5s-browser` POSTs `boot-timeline.log`, `pre-init-timing.log`, and `/__5s__/diagnostics` to `debian.local`, then executes `5s-checkpoint.sh` for a clean shutdown (confirmed when `D1` drops `LOW`).

### Failure & Corruption Recovery Matrix

| Failure / Corruption Scenario | Detection | Autonomous Recovery |
| :--- | :--- | :--- |
| **Wiped SSD / Corrupt GRUB / "Boot Device Not Found"** | `60 s` watchdog expires + webcam saves BIOS error frame. | IKEA plug OFF (`5 s`) → ON → `SERVO PRESS` + `F9` HID (`DOWN` `1 → 0 → 2`) → RAM Rescue re-flashes Baseline **A**. |
| **Kernel Panic / Bad `initrd.img` / Bad Cmdline** | `60 s` watchdog expires + webcam captures panic screen. | IKEA plug OFF → ON → `F9` HID → RAM Rescue re-flashes **A**. |
| **`5s-init` / Chromium / GPU Hang** | `90 s` watchdog expires; `● Live` never reached. | IKEA plug OFF → ON → `F9` HID → RAM Rescue harvests logs from `5S-EFI`, marks **B** `FAIL`, re-flashes **A**. |
| **Wi-Fi Regression in Candidate B** | Webcam sees UI, but no HTTP telemetry arrives in `60 s`. | IKEA plug OFF → ON → `F9` HID → RAM Rescue harvests `logs/current/network.log`, marks **B** `FAIL`, re-flashes **A**. |
| **Servo Miss (Laptop didn't turn on)** | `D1` stays `LOW` (and webcam stays dark) for `6 s` after `SERVO PRESS`. | Retry `SERVO PRESS` up to 3× before pausing loop and alerting user. |
| **Missed `F9` Window / Shifted Menu Entry** | No `GET /boot.ipxe` request arrives on `debian.local:8080` within `15 s`. | IKEA plug OFF → ON → retry `SERVO PRESS` + `HID SPAM F9` with next `DOWN` offset (`1 → 0 → 2`). |

---

## 6. Minimal Opt-In Hooks Needed in `5s-browser`

Zero impact on normal production boots when unset:

1. **Bench keys in `wifi.txt` (on `5S-EFI`):**
   ```ini
   BENCH_REPORT_URL=http://debian.local:8080/api/report
   BENCH_RUN_ID=exp-042-B-trial-3
   BENCH_AUTO_SHUTDOWN_SEC=25
   BENCH_FORCE_WIFI=true
   ```
   > [!IMPORTANT]
   > **`BENCH_FORCE_WIFI=true` prevents Ethernet from shadowing Wi-Fi:** In [5s-net-fast.sh](../src/net/5s-net-fast.sh#L817-L914), `try_wired_ethernet()` explicitly runs `modprobe r8169` and returns early on a live Ethernet cable — skipping `iwd`/`iwlwifi` completely. Checking `BENCH_FORCE_WIFI=true` skips Ethernet during benchmark boots while leaving LAN Ethernet ready for RAM Rescue flashing.
2. **Deferred Telemetry Push (in [5s-usb-log.sh](../src/config/5s-usb-log.sh) / Track B):**
   - Triggers **only** if `BENCH_REPORT_URL` is present, and **only after** `● Live` (or `20 s` fallback) so it never competes with the 3–5 s boot path.
   - POSTs `boot-timeline.log`, `pre-init-timing.log` (`dmesg` gaps ≥ 0.20 s), `init.log`, `network.log`, `apps.log`, and `/__5s__/diagnostics` from [cache_proxy.py](../src/proxy/cache_proxy.py).
   - Waits `BENCH_AUTO_SHUTDOWN_SEC` and invokes `5s-checkpoint.sh` so the next cold boot tests a populated warm checkpoint (`last_frame.fb`, V8 bytecode cache, DHCP lease).

---

## 7. Autonomous A/B Loop & Statistical Gate

```mermaid
stateDiagram-v2
    [*] --> Propose: Candidate B created (human or AI agent)
    Propose --> PreflightCI: make build + check-isa + QEMU E2E
    PreflightCI --> Rejected: Fails ISA / Unit / QEMU gate
    PreflightCI --> InterleavedAB: Passes pre-flight

    state InterleavedAB {
        [*] --> FlashVariant: F9 HID -> 5S-HIL-RESCUE -> RAM Rescue
        FlashVariant --> WarmupBoot: Cold boot #1 (populates checkpoint)
        WarmupBoot --> MeasuredBoots: Cold boots #2..#4 (native SSD)
        MeasuredBoots --> CrashRecover: Watchdog Timeout (>60s)
        CrashRecover --> HarvestLogs: F9 -> Rescue pulls /boot/efi/logs
        HarvestLogs --> FailVariant: Abort B, restore A
        MeasuredBoots --> NextPair: Swap A <-> B (interleaved ABABAB)
    }

    InterleavedAB --> StatGate: All pairs complete (N=8-10)
    StatGate --> PromoteB: p < 0.05 & >=50ms faster & 100% pass
    StatGate --> Rejected: Noise / slower / regression
    PromoteB --> [*]: Promote B -> new Baseline A
    Rejected --> [*]: Revert & log findings
```

- **Interleaved Paired Trials (`A → B → A → B`, `N = 8–10` pairs):** Cancels out Wi-Fi congestion, router jitter, and thermal drift. *(Note: `N = 5` pairs cannot mathematically reach `p < 0.05` in a two-sided Wilcoxon signed-rank test — minimum `p = 2 / 2^5 = 0.0625`. Grouping `Warmup + 3 measured boots` per flash keeps total runtime manageable at ~15 minutes per experiment.)*
- **Hard Safety Gates:** `100%` boot success (`0` hangs/panics), `0` X11/software-renderer fallbacks, `make check-isa` clean (no AVX/BMI, glibc ≤ 2.36).
- **Promotion Rule:** Candidate **B** replaces Baseline **A** only if all safety gates pass and median `T_wall_interactive` (and/or `T_kernel_to_ui`) improves by **≥ 50 ms** with statistical significance (`Mann-Whitney U` / Wilcoxon `p < 0.05`).

---

## 8. Debian Host (`debian.local`) Software Stack

Because everything runs on your existing **`debian.local`** host (which is already x86_64 Debian — matching `5s-browser`'s Debian 12 target!), you get a single unified machine for **building, QEMU pre-flight, serving Rescue/iPXE images, controlling hardware, and running the A/B loop**:

- **System packages (`apt`):**
  ```bash
  sudo apt-get install -y python3-venv python3-opencv v4l-utils zstd qemu-system-x86 ovmf
  ```
- **Python venv (`pip`):**
  ```bash
  pip install dirigera pyserial fastapi uvicorn scipy
  ```
- **Stable USB device symlinks (`/etc/udev/rules.d/99-5s-hil.rules`):**
  Pin **XIAO #1** to `/dev/xiao-hil` (by USB serial number / `ATTRS{idVendor}=="2886"`) and the **old USB webcam** to `/dev/webcam-hil` (by USB port path or serial) so device numbers never shift across `debian.local` reboots.
- **Single-Port HTTP Server (`:8080`, FastAPI / uvicorn):**
  - `GET /boot.ipxe` — dynamically serves the Rescue RAM-boot script.
  - `GET /rescue/*` & `GET /images/{A,B}.img.zst` — streams the Rescue OS and candidate disk images over LAN Ethernet.
  - `POST /api/report` — ingests `boot-timeline.log`, `pre-init-timing.log`, and diagnostics JSON from the HP Pavilion.
- **Process supervision:** Run the HIL daemon under a `systemd` user/system unit (`5s-hil-orchestrator.service`) with a lockfile so only one experiment runs at a time, writing per-run artifacts (`metrics.json`, `boot-timeline.log`, webcam PNGs) to `/var/lib/5s-hil/runs/`.

---

## 9. Rollout Checklist

| Phase | Milestone | Verification Test |
| :--- | :--- | :--- |
| **1. Hardware Bench** | Remove laptop battery; **check/replace `CR2032` CMOS coin cell**; wire Double XIAO RP2040 + `4.7 kΩ` UART/D1 resistors + SG90 + 470–1000 µF cap; plug XIAO #1 & old USB webcam into `debian.local`; add udev rules. | Run 10 consecutive unattended IKEA DIRIGERA `OFF → ON → SERVO PRESS` cycles from `debian.local`; verify `D1` goes `HIGH`/`LOW` cleanly and 10/10 boots appear on `/dev/webcam-hil`. |
| **2. Unbrickable Rescue** | Flash permanent **`5S-HIL-RESCUE`** stick pointing to `http://debian.local:8080/boot.ipxe`; verify `HID SPAM F9` (`DOWN` `1 → 0 → 2`) enters RAM Rescue and resolves SATA transport safely. | Intentionally wipe the SATA SSD (`dd` zeros over first 100 MB) and confirm unattended full recovery back to working `5s-browser` without touching the USB stick. |
| **3. Telemetry & Optical Timing** | Add opt-in `BENCH_REPORT_URL` + `BENCH_FORCE_WIFI=true` hooks to `5s-browser` + OpenCV ROI script (`CAP_PROP_BUFFERSIZE=1` thread) on `debian.local`. | Verify Wi-Fi (not Ethernet) is used, and `T_wall_splash`, `T_wall_interactive`, `T_wall_live`, and `boot-timeline.log` all land in `/var/lib/5s-hil/runs/`. |
| **4. Autonomous A/B Loop** | Enable interleaved `ABABAB` runner (`N = 8–10` pairs) + statistical gate (+ local `make build && make check-isa && make test` QEMU pre-flight on `debian.local`). | Run an A/A sanity test (same image as A and B) to verify noise floor (`< 50 ms`) and `0%` false promotions. |

---

## Appendix A: Reusing the `debian.local` HIL Rig for Other Targets

Over **80% of the `debian.local` rig** (Orchestrator, IKEA DIRIGERA power control, A/B statistical engine, XIAO RP2040 hardware, and USB webcam) is directly reusable across your **Synology DS211j**, **Polycom CX3000**, and **HP 8600** — you only add **`tftpd-hpa`** (UDP port 69) on `debian.local` and swap in a per-device Target Driver.

### Multi-Target Comparison Matrix

| Target Device | Boot / Provisioning Path | Power-On After AC Cut | Corrupt-Install Recovery | Primary Telemetry & Verification | Extra Hardware Needed Beyond Pavilion Rig |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **HP Pavilion 17-g111nz** (`five-second-browser`) | UEFI SSD (`#1`) + `F9` HID → `5S-HIL-RESCUE` → HTTP Rescue | **SG90 Servo** (battery removed) | RAM Rescue re-flashes verified SATA SSD | Webcam ROIs + HTTP `boot-timeline.log` | *(Baseline rig)* |
| **Synology DS211j** (`synology-ds211j-linux-samba`) | **U-Boot** over 3.3 V UART → **TFTP RAM-only boot** (`uImage` + `dtb`) | **Auto-power-on via PIC** (enable once in DSM / `/dev/ttyS1`) | **Instant:** RAM-only TFTP never touches SPI-NOR; `kwboot` over UART recovers even bricked U-Boot | **UART serial log** (`115200 8N1`) + LAN probes (`ssh`, `ksmbd` SMB3, NFSv3, `mdadm`, `p910nd`, RAM/OOM) | **None!** Reuse 1× XIAO RP2040 as 3.3 V USB-UART bridge (`rp2040_uart_to_synology`) |
| **Polycom CX3000** (`polycom-cx3000`) | **EBOOT (`Aries>`)** over 3.3 V UART → **TFTP RAM-only boot** (`boot.bin` = `nk_usb_always_on.bin`) | **Auto-boots on AC/PoE restore** (no servo needed!) | **Instant:** RAM-only `EBOOT` TFTP leaves NAND intact; stock `cpe.nbt` always restorable via `EBOOT` | **UART log** (`115200 8N1`) + **USB Type-B plugged into `debian.local`** (`lsusb` / ALSA enumeration + `aplay`/`arecord` audio & AEC loopback test) | **None!** Reuse 1× XIAO RP2040 (3.3 V UART) + USB-A-to-B cable to `debian.local` (+ PoE injector or DC PSU on IKEA plug) |
| **HP OfficeJet Pro 8600** *(Printer / Scanner)* | Host-side A/B (CUPS / HPLIP / IPP / `p910nd` via DS211j / `sane-airscan`) — closed signed firmware | Auto-boots on AC or **SG90 Servo** *(prefer soft shutdown!)* | Power-cycle recovers wedged IPP/USB states *(avoid frequent hard AC cuts — triggers ink-wasting head cleans)* | EWS XML (`/DevMgmt/ProductStatusDyn.xml`), `ipptool`, **zero-ink/zero-paper flatbed `scanimage` A/B**, webcam on 4.3" touchscreen | **None!** (USB or LAN to `debian.local`; optional webcam aimed at 4.3" panel) |

---

### A.1 Synology DS211j (Marvell Kirkwood `88F6281`, ARMv5, 128 MB RAM)

Your existing [`synology-ds211j-linux-samba`](https://github.com/chatelao/synology-ds211j-linux-samba) workflow already uses an **RP2040 USB-to-UART bridge** (`115200 8N1`, 3.3 V TTL) and TFTP/U-Boot — making it the easiest target to automate on `debian.local`:

- **Zero-servo auto-power-on:** The DS211j's *"Restart automatically after a power failure"* flag is stored in its onboard **PIC microcontroller** (`synobios` / `/dev/ttyS1` serial command). Enable it once in DSM (or send the PIC byte from Linux) before starting custom Buildroot tests so every IKEA smart-plug cycle boots unattended without needing a servo.
- **Zero-wear A/B execution:** `debian.local` runs `tftpd-hpa`, cuts/restores the IKEA smart plug, listens on `/dev/xiao-uart` for the U-Boot autoboot prompt, interrupts U-Boot automatically, and injects `tftpboot` + `bootm` for **Variant A** or **Variant B** strictly in **RAM** (never touching SPI-NOR flash!).
- **Unbrickable recovery:** Because candidate kernels boot in RAM, a kernel panic or broken rootfs recovers automatically on the next IKEA smart-plug cycle. Even if you later A/B test U-Boot itself, `debian.local` can run `kwboot` directly over the XIAO RP2040 UART bridge to recover a completely dead SPI-NOR flash.
- **Automated A/B metrics (no webcam needed):**
  - Exact boot duration & panic/OOM detection parsed directly from the UART stream.
  - Automated LAN benchmark suite from `debian.local`: SMB3 (`ksmbd`) read/write MB/s, NFSv3 latency, `rsyncd` throughput, `mdadm` RAID-1 health, `p910nd` port-9100 responsiveness, and free RAM headroom under the 128 MB ceiling.

### A.2 Polycom CX3000 (TI `TNETV107X` / `Aries`, Lync Phone Edition USB-Always-On)

Your [`polycom-cx3000`](https://github.com/chatelao/polycom-cx3000) firmware-patching workflow fits the `debian.local` HIL rig almost effortlessly:

- **Zero-servo power cycling:** Plug the CX3000's external DC PSU (or PoE injector) into the IKEA smart plug. It powers on immediately when AC is restored.
- **Zero-wear A/B execution:** `debian.local` listens on the XIAO RP2040 3.3 V UART (`115200 8N1`), interrupts `EBOOT` into the **`Aries>`** prompt, serves Variant A or B as `boot.bin` (`nk_usb_always_on.bin`) via `tftpd-hpa`, and triggers RAM-only TFTP boot. A broken patch simply hangs → watchdog cuts the IKEA plug → `EBOOT` in NAND is untouched and boots cleanly on the next cycle.
- **Closed-loop USB & Audio A/B verification on `debian.local`:**
  1. Connect the CX3000's **USB Type-B** port directly to `debian.local`.
  2. Measure `T_usb_enum` until `udev` / ALSA detects `Microsoft Lync Microphone` / `Microsoft Lync Phone` (USB Audio + HID) with zero Lync server sign-in.
  3. Run an automated acoustic loopback test (`aplay` reference chirp/voice sample → CX3000 speaker → captured via `arecord` on CX3000 mic) to objectively compare **latency, dropout count, SNR, and TI C64x+ DSP echo cancellation** between Firmware A and B.
  4. *(Optional)* Point the old USB webcam at the CX3000 LCD to verify screen/mute-LED states.

### A.3 HP 8600 (HP OfficeJet Pro 8600 e-All-in-One)

> [!NOTE]
> This section assumes the **HP OfficeJet Pro 8600** multifunction printer/scanner (which pairs naturally with the `p910nd` / `USB_PRINTER` stack in your DS211j repo). If your "HP 8600" is instead an x86 HP PC/laptop, it reuses the exact same HP Pavilion flow (`debian.local` + Double XIAO RP2040 + `5S-HIL-RESCUE` via `F9`/`F12`).

- **What to A/B test:** Because the OfficeJet Pro 8600 runs closed, signed HP firmware, A/B testing focuses on the **host/print-server stack** (CUPS driverless IPP vs. HPLIP vs. `p910nd` raw TCP/9100 through the DS211j, `sane-airscan` vs. `hpaio` scanning, sleep/wake reliability, and network discovery).
- **Important inkjet hardware caution:** Avoid frequent hard AC power cuts via the IKEA smart plug — HP thermal inkjets run an **ink-wasting printhead cleaning cycle** after every unexpected power loss. Use the IKEA smart plug **only as a last-resort watchdog recovery** when the printer's IPP/USB stack wedges, and use the SG90 servo for clean front-panel power-offs if needed.
- **Zero-consumable automated A/B tests from `debian.local`:**
  - **Scanning A/B (`scanimage`):** Leave a fixed test chart on the flatbed glass to benchmark scan latency, DPI accuracy, and driver stability with **zero paper and zero ink**.
  - **Protocol/Status A/B:** Poll EWS XML (`/DevMgmt/ProductStatusDyn.xml`) and `ipptool` job-validation queries, plus point the old USB webcam at the **4.3" touchscreen** to catch error/jam/offline dialogs automatically.

### A.4 Minimal Additions on `debian.local` for All 4 Targets

1. **Install TFTP + audio/printer test tools on `debian.local`:**
   ```bash
   sudo apt-get install -y tftpd-hpa alsa-utils sane-utils cups-ipp-utils u-boot-tools
   ```
   *(Note: `u-boot-tools` provides `kwboot` for unbrickable DS211j UART recovery.)*
2. **Isolate shared TFTP paths:** Namespace `/srv/tftp/ds211j/` and `/srv/tftp/cx3000/` (and swap `/srv/tftp/boot.bin` atomically under a lockfile) so CX3000 and DS211j runs can never serve the wrong image.
3. **Plug-in Target Driver interface in the Python Orchestrator:**
   Keep one shared runner (`hil_runner.py`) with a clean per-device YAML profile (`targets/pavilion.yaml`, `targets/ds211j.yaml`, `targets/cx3000.yaml`, `targets/hp8600.yaml`) specifying:
   - `power`: IKEA DIRIGERA plug ID + `needs_servo: true|false`
   - `boot_mode`: `ipxe_f9_hid` | `uboot_tftp_uart` | `eboot_tftp_uart` | `host_driver_only`
   - `probe`: `webcam_plus_http` | `uart_plus_lan` | `uart_plus_usb_audio` | `ipp_ews_sane`
4. **One XIAO RP2040, two roles:** You can either keep a dedicated CHF 5 XIAO RP2040 wired to each UART target (`ds211j`, `cx3000`) with its own udev symlink (`/dev/xiao-ds211j`, `/dev/xiao-cx3000`), or swap one XIAO between targets when switching projects.
