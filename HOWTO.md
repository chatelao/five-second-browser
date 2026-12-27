# `5s-browser` — 2-Step Setup Guide (`HP Pavilion 17-g111nz` / `P5N65EA#UUZ`)

`5s-browser` turns your **HP Pavilion 17-g111nz (`P5N65EA#UUZ`, Pentium 3825U, 4 GB RAM)** into a dedicated **Gmail & YouTube** appliance that cold-boots into your cached inbox and feed in **≤ 3–5 seconds** while connecting 5 GHz Wi-Fi and syncing live updates in the background.

---

## Verified Hardware Specifications

| Component | Verified Specification (`P5N65EA#UUZ`) |
| :--- | :--- |
| **Laptop Model** | **HP Pavilion 17-g111nz (`P5N65EA#UUZ`)** — System Board ID `8094`, BIOS `F.77` |
| **CPU** | **Intel Pentium 3825U @ 1.90 GHz** (Broadwell-U, 2 cores / 4 threads, `SSE4.2` + `MOVBE`, no `AVX`) |
| **RAM** | **4 GB DDR3L-1600** + 1024 MB 4-stream LZ4 `zram0` (auto-configured) |
| **GPU & Display** | **Intel HD Graphics (Broadwell Gen8)** (`i915` KMS + hardware VA-API H.264/VP8 decode via `i965-va-driver`) driving 17.3" **1600×900** (`eDP-1`) |
| **Storage** | **Option A:** Any **USB 3.0 stick** or **SD card** (≥ 4 GB) — *leaves internal drive untouched*<br>**Option B:** Internal 2.5" SATA III HDD/SSD (`/dev/sda`, ≥ 4 GB) |
| **Wi-Fi Card** | **Intel Dual Band Wireless-AC 3165** (`FCC ID: PD93165NG`, 802.11ac 5 GHz + 2.4 GHz, `iwlwifi` + `firmware-iwlwifi`) |

---

## Installation (2 Steps Only)

### Step 1: Flash & Boot (UEFI or Legacy BIOS)
Choose **either** the 100% portable USB 3.0 / SD card image (leaves your internal drive untouched) **or** the internal-disk installer ISO:

- **Option A — Run 100% from USB 3.0 Stick or SD Card (Zero Internal Disk Changes):**
  1. Download **`5s-browser-0.20.0-usb-sd-amd64.img.xz`** from the [GitHub Releases page](https://github.com/chatelao/five-second-browser/releases).
  2. Flash it directly to a USB 3.0 stick (recommended for ~2.5 s cold boot) or SD card (≥ 4 GB) using **BalenaEtcher**, **Rufus**, or **Raspberry Pi Imager** (they decompress `.img.xz` automatically).
  3. *(Optional)* Open the small **`5S-USB-EFI`** FAT32 drive on any Windows/Mac/Linux PC and edit **`wifi.txt`** with `SSID=YourWiFiName` and `PASSWORD=YourWiFiPassword` to pre-configure Wi-Fi before booting (you can also enable/disable features with `ENABLE_GMAIL=true|false`, `ENABLE_YOUTUBE=true|false`, and `ENABLE_DISC=true|false`).
  4. Insert the USB stick into a **SuperSpeed USB 3.0 port** (or insert the SD card), power on, and press **`F9`** to select it in the HP Boot Menu. *(Supports both UEFI `F.77` and Legacy Boot modes; disable Secure Boot in `F10` BIOS Setup if prompted.)*
  5. *(Recommended for fastest power-on)* In **`F10` BIOS Setup → System Configuration → Boot Options**, set **Legacy Support = `Disabled`**, **POST Hotkey Delay = `0 sec`**, **Network Boot = `Disabled`**, and move **USB Diskette on Key/USB Hard Disk** to #1 in **UEFI Boot Order** (skips the multi-second HP pre-boot delay and `F9` menu).

- **Option B — Install Permanently to Internal Drive (`/dev/sda`):**
  1. Download **`5s-browser-0.20.0-amd64.iso`**, flash to a USB stick, and boot with **`F9`**.
  2. Wait ~60–90 seconds while it automatically partitions `/dev/sda` (UEFI ESP + ext4), installs Debian 12 + `firmware-iwlwifi` + `i965-va-driver` + `cage` + `chromium` + `5s-browser`, and **reboots automatically**.

### Step 2: Enter Wi-Fi Name + Password (On Screen or via `wifi.txt`)
1. Either edit **`wifi.txt`** on the **`5S-USB-EFI`** FAT32 partition before booting (`SSID=...` / `PASSWORD=...`, plus optional `ENABLE_GMAIL=...`, `ENABLE_YOUTUBE=...`, `ENABLE_DISC=...`), **or** on first boot use the on-screen **Connect to Wi-Fi** setup card.
2. Enter your **Wi-Fi Name (SSID)** (5 GHz or 2.4 GHz) and **Wi-Fi Password**, then click **Connect & Start**.
3. Everything else is automatic:
   - `iwd` saves your credentials and pre-caches your IP lease and DNS records.
   - The dual-tab **Gmail & YouTube** browser opens (`F1` / `F2`) with Broadwell VA-API hardware video decoding up to 1080p.
   - Every shutdown automatically saves your `1600×900` framebuffer, SQLite cache, and V8 bytecode cache.

---

## Daily Hotkeys & Recovery

| Key | Action |
| :--- | :--- |
| `F1` or `Alt+1` | Switch instantly to **Gmail** |
| `F2` or `Alt+2` | Switch instantly to **YouTube** |
| `F3` or `Alt+3` | Switch to **Disc** (built-in DVD / Blu-ray player) |
| `Power Button` | Save snapshot and power off cleanly |

- **Optical Disc Playback (DVD & Blu-ray):**
  - Press `F3` (or click **Watch DVD / Blu-ray Offline** on the Wi-Fi setup screen) to open the **Disc** tab.
  - The built-in optical drive is probed automatically for DVD and Blu-ray capability.
  - For encrypted Blu-ray discs (when supported by the drive), place your `KEYDB.cfg` file on the `5S-USB-EFI` FAT32 partition (`/boot/efi/KEYDB.cfg`).
  - For commercial CSS-encrypted DVDs, build the image with `ENABLE_LIBDVDCSS=1` (subject to local laws).
- **Status Pill (Top Right):** `● Cached (Connecting...)` (instant local cache) → `● Live` (synced).
- **Persistent USB-Stick Logs:** Every boot writes structured logs (`boot-timeline.log`, `init.log`, `network.log`, `apps.log`, `cage-*.log`, `kernel-dmesg.log`, `system-snapshot.log`) to **`logs/current/`** (and previous boot in **`logs/prev/`**) on the **`5S-USB-EFI`** FAT32 partition.
- **Maintenance / Recovery Shell:** Hold `Shift` (or `Esc`) during power-on to open GRUB, press `e`, and change `init=/opt/5s-browser/bin/5s-init` to `init=/bin/bash`.

*(Advanced users who already have Debian 12 `amd64` installed can alternatively install `5s-browser_0.20.0_amd64.deb` manually via `sudo dpkg -i 5s-browser_0.20.0_amd64.deb`.)*

---

## Hardware Maintenance: CR2032 CMOS Battery & HDD / SSD Upgrade

This guide applies to the **HP Pavilion 17-g111nz (`P5N65EA#UUZ`)** (17-g000 / 17-g100 chassis). There is no small bottom service door on this model—you must remove the **full bottom cover (base enclosure)** to reach both the **CR2032 RTC battery** and the **2.5" SATA drive bay**.

### Video & Reference Guides
- **Official HP Support — Full Disassembly (`17-g000` series):** [Removing and replacing parts | HP Pavilion 17-g000 Notebook PC (YouTube)](https://www.youtube.com/watch?v=F1lZN18bomY) *(chaptered walkthrough covering base enclosure removal and internal parts)*
- **Official HP Support — CR2032 RTC Battery:** [Replace the Real Time Clock (RTC) Battery | HP Pavilion (YouTube)](https://www.youtube.com/watch?v=KQh8TynE6XI) *(battery, optical drive, rear corner covers, base enclosure, and RTC battery swap)*
- **HDD → 2.5" SATA SSD Upgrade (`17-g141dx`):** [Upgrading Hard Drive to SSD in HP 17.3" Laptop (YouTube)](https://www.youtube.com/watch?v=CHddAzG8e_4)
- **Full Teardown (`17-g121wm`):** [HP Pavilion 17 17-g 17-g121wm Complete Take Apart (YouTube)](https://www.youtube.com/watch?v=ZVhsitqs44U)
- **Photo Guide & Official Manual:** [iFixit `17-g173ca` Disassembly Guide](https://www.ifixit.com/Guide/HP+Pavilion+-+17+g173ca+Disassembly+to+access+RAM+and+Hard+drive/62710) · [HP Maintenance and Service Guide (PDF)](https://h10032.www1.hp.com/ctg/Manual/c04655191.pdf)

### Can I Install a 2.5" SSD?
**Yes.** The internal bay uses a standard **2.5" SATA III (`6 Gb/s`)** interface, so any **2.5" SATA SSD** (7 mm or 9.5 mm height — e.g., Samsung 870 EVO, Crucial MX500/BX500, WD Blue, Kingston A400) is a **direct drop-in replacement** for the original HDD. *(Note: M.2 NVMe SSDs are **not** supported—only 2.5" SATA.)*

- **Bonus for `5s-browser`:** Replacing the spinning HDD with a 2.5" SATA SSD eliminates seek latency and noticeably speeds up boot, checkpoint writes, and browser caching.

### Tools & Parts Needed
- **Phillips `#0` / `#00` screwdriver**
- **Plastic pry tool or guitar pick** (avoid metal screwdrivers on plastic clips and the CMOS battery)
- **Replacement battery:** Standard **3V `CR2032` lithium coin cell** *(HP spare `811080-001`)*
- **Replacement drive (optional):** Standard **2.5" SATA III SSD** (7 mm preferred, 9.5 mm fits)
- Anti-static wrist strap (or touch a grounded metal surface first)

### Step 1: Open the Laptop (Remove Base Enclosure)
1. **Shut down completely**, unplug the AC charger, and remove any USB sticks or SD cards.
2. Turn the laptop upside down and **remove the main removable battery** using its locking latch.
3. **Remove all bottom screws** (Phillips `#0`/`#00`):
   - All visible perimeter and center screws on the base enclosure.
   - The **optical drive retaining screw** (near the middle of the bottom cover), then **slide the optical drive straight out**.
   - **Two hidden screws** located under the small **silver stickers / rubber covers** on the bottom.
   - **Two hidden screws** under the **black plastic corner covers** near the display hinges (gently pop the covers off with a plastic pry tool).
   - *Tip: Keep screws organized on a tray, as most are the same length, and re-check for any missed screw if the cover resists lifting.*
4. Turn the laptop upright, open the lid, and run a **plastic pry tool / guitar pick** gently around the seam between the palmrest/keyboard deck and the bottom cover to unclip the retaining tabs.
5. Close the lid, turn the laptop back upside down, lift the front edge of the bottom cover, and remove it.

### Step 2: Replace the CR2032 RTC (CMOS) Battery
1. Locate the round silver **`CR2032`** coin-cell socket on the system board.
2. Using a **non-metallic** flat tool (plastic spudger or fingernail), gently release the retaining clip and lift the old `CR2032` battery out of its socket.
3. Insert the new **`CR2032`** with the **positive (`+`) side facing up** (label side visible), sliding one edge under the clip and pressing gently until it snaps flat into place.
   - *Caution: Do not use metal tools to pry the battery, as this can short the socket.*

### Step 3: Replace the 2.5" HDD with a 2.5" SATA SSD
1. Locate the 2.5" hard drive bay on the exposed motherboard.
2. **Disconnect the SATA cable carefully:** Gently lift the drive slightly from the connector end and unplug the SATA adapter/cable. **Be very gentle—the flat ribbon cable to the motherboard is fragile.** Do not yank or bend it sharply.
3. Slide the drive slightly toward the center to release it from the bay and lift it out.
4. Remove the **rubber/metal mounting frame (caddy)** from the old HDD (on 17-g models it is usually held by friction or four small side screws) and attach it to the new **2.5" SATA SSD** in the same orientation.
5. Reconnect the **SATA cable** straight and firmly to the SSD's SATA pins, then seat the SSD back into the drive bay.

### Step 4: Reassemble
1. Place the bottom cover back on **hinge-side first**, then press around the edges until all plastic clips snap shut.
2. Slide the **optical drive** back into its bay.
3. Reinstall all screws (including the optical drive screw, the two screws under the hinge corner covers, and the two screws under the bottom stickers/covers).
4. Snap the rear hinge corner covers and stickers back into place, then **reinsert the main battery**.

### Step 5: Post-Replacement BIOS & `5s-browser` Setup
- **After changing the CR2032**, BIOS settings reset to factory defaults. Power on and press **`F10`** to open BIOS Setup:
  1. Set the correct **System Date and Time** (important for HTTPS/TLS certificates).
  2. Re-apply fast-boot settings if using `5s-browser`: **Legacy Support = `Disabled`**, **POST Hotkey Delay = `0 sec`**, **Network Boot = `Disabled`**, and **Secure Boot = `Disabled`** if prompted.
  3. Verify the new **2.5" SSD** is detected in BIOS.
- **If using a brand-new blank SSD:**
  - To install `5s-browser` permanently onto the new SSD, boot **`5s-browser-0.20.0-amd64.iso`** from a USB stick using **`F9`** (note: it automatically partitions and formats `/dev/sda`).
  - If you run `5s-browser` from a USB 3.0 stick or SD card (Option A), no OS reinstall is needed—just select your USB stick as #1 in UEFI Boot Order.

