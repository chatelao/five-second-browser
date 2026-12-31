#!/usr/bin/env bash
set -euo pipefail

# Asynchronous optical drive & audio initialization (runs on Track B after boot).
# Keeps ahci/sr_mod off the critical 0-5s USB/SD boot path while enabling
# built-in DVD/Blu-ray drives once the browser UI is already interactive.

MOCK_MODE="${MOCK_MODE:-0}"
OPTICAL_DEV="${OPTICAL_DEV:-/dev/sr0}"
STATE_DIR="${STATE_DIR:-/var/cache/5s}"

if [[ "$MOCK_MODE" == "1" ]]; then
  exit 0
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
USB_LOG_SH=""
for _cand in "$SCRIPT_DIR/5s-usb-log.sh" "$SCRIPT_DIR/../config/5s-usb-log.sh" "/opt/5s-browser/bin/5s-usb-log.sh"; do
  if [[ -f "$_cand" ]]; then
    USB_LOG_SH="$_cand"
    break
  fi
done
if [[ -n "$USB_LOG_SH" ]]; then
  # shellcheck source=/dev/null
  source "$USB_LOG_SH"
else
  usb_log() { :; }
fi

# Check features.json early before sleeping
if [[ -f "$STATE_DIR/features.json" ]] && grep -q '"disc"[[:space:]]*:[[:space:]]*false' "$STATE_DIR/features.json" 2>/dev/null; then
  usb_log "optical" "disc feature disabled in features.json; skipping ahci/sr_mod"
  exit 0
fi

# On internal SATA SSD, ahci is already loaded from t=0; if no optical drive (SCSI type 5)
# is present at all, skip the 15s delay and 4s polling so late Bluetooth init isn't delayed.
if [[ ( -d /sys/module/ahci || -d /sys/bus/pci/drivers/ahci ) && ! -e "$OPTICAL_DEV" ]]; then
  _has_atapi=0
  for _tfile in /sys/class/scsi_device/*/device/type; do
    if [[ -r "$_tfile" ]] && [[ "$(cat "$_tfile" 2>/dev/null || echo "")" == "5" ]]; then
      _has_atapi=1
      break
    fi
  done
  if [[ "$_has_atapi" -eq 0 ]]; then
    usb_log "optical" "ahci already loaded and no ATAPI/optical device detected; skipping wait"
    exit 0
  fi
fi

usb_log "optical" "starting optical init (sleep 15s so Track A & Wi-Fi/DHCP finish cleanly)"

# Give Track A (Cage + Chromium) and Wi-Fi/DHCP a clean 15s head start before probing AHCI/SATA
sleep 15

# Re-check features.json after delay in case 5s-net-fast.sh just imported wifi.txt
if [[ -f "$STATE_DIR/features.json" ]] && grep -q '"disc"[[:space:]]*:[[:space:]]*false' "$STATE_DIR/features.json" 2>/dev/null; then
  usb_log "optical" "disc feature disabled in features.json; skipping ahci/sr_mod"
  exit 0
fi

# Run modprobe ahci asynchronously only if not already loaded (on internal SATA SSD it is already loaded at t=0)
if [[ ! -d /sys/module/ahci && ! -d /sys/bus/pci/drivers/ahci ]]; then
  if modprobe ahci 2>/dev/null & then
    usb_log "optical" "modprobe ahci started asynchronously"
  fi
fi

# Load optical modules only if an optical device or ATAPI target is detected
for _ in $(seq 1 40); do
  if [[ -e "$OPTICAL_DEV" ]]; then
    break
  fi
  sleep 0.1
done

if [[ ! -e "$OPTICAL_DEV" ]]; then
  usb_log "optical" "no optical device detected ($OPTICAL_DEV); skipping sr_mod/cdrom/sg/udf/isofs"
  exit 0
fi

for mod in sr_mod cdrom sg udf isofs; do
  if modprobe "$mod" 2>/dev/null; then
    usb_log "optical" "modprobe $mod: ok"
  else
    usb_log "optical" "modprobe $mod: failed/unavailable"
  fi
done

# Ensure udev populates /dev/sr0 properties only (avoid global block device storm)
if command -v udevadm >/dev/null 2>&1; then
  udevadm trigger --subsystem-match=block --name-match=sr0 --action=add 2>/dev/null || true
fi

usb_log "optical" "optical device present: $OPTICAL_DEV"

# Sync optional Blu-ray AACS KEYDB.cfg and DVD libdvdcss.so.2 from FAT32 EFI partition if present
EFI_MOUNTED_BY_US=0
if [[ ! -f /boot/efi/KEYDB.cfg && ! -f /boot/efi/libdvdcss.so.2 ]] && ! mountpoint -q /boot/efi 2>/dev/null && \
   [[ -e /dev/disk/by-label/5S-IPXE-EFI || -e /dev/disk/by-label/5S-USB-EFI || -e /dev/disk/by-label/5S-EFI ]]; then
  mkdir -p /boot/efi
  if mount -o ro /dev/disk/by-label/5S-IPXE-EFI /boot/efi 2>/dev/null || \
     mount -o ro /dev/disk/by-label/5S-USB-EFI /boot/efi 2>/dev/null || \
     mount -o ro /dev/disk/by-label/5S-EFI /boot/efi 2>/dev/null; then
    EFI_MOUNTED_BY_US=1
  fi
fi

if [[ -f /boot/efi/KEYDB.cfg ]]; then
  KIOSK_HOME="/home/kiosk"
  if id -u kiosk >/dev/null 2>&1; then
    KIOSK_HOME="$(getent passwd kiosk | cut -d: -f6 || echo /home/kiosk)"
  fi
  mkdir -p "${KIOSK_HOME}/.config/aacs"
  cp -f /boot/efi/KEYDB.cfg "${KIOSK_HOME}/.config/aacs/KEYDB.cfg"
  chmod 0644 "${KIOSK_HOME}/.config/aacs/KEYDB.cfg"
  if id -u kiosk >/dev/null 2>&1; then
    chown -R kiosk:kiosk "${KIOSK_HOME}/.config" 2>/dev/null || true
  fi
  usb_log "optical" "synced /boot/efi/KEYDB.cfg to ${KIOSK_HOME}/.config/aacs/KEYDB.cfg"
fi

if [[ -f /boot/efi/libdvdcss.so.2 ]]; then
  mkdir -p "${STATE_DIR}/lib"
  cp -f /boot/efi/libdvdcss.so.2 "${STATE_DIR}/lib/libdvdcss.so.2"
  chmod 0644 "${STATE_DIR}/lib/libdvdcss.so.2"
  usb_log "optical" "synced /boot/efi/libdvdcss.so.2 to ${STATE_DIR}/lib/libdvdcss.so.2"
fi

if [[ "$EFI_MOUNTED_BY_US" == "1" ]]; then
  umount /boot/efi 2>/dev/null || true
fi
