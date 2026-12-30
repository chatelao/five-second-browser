#!/usr/bin/env bash
set -euo pipefail

# Very-late Bluetooth initialization for Intel Wireless-AC 3165 (8087:0a2a)
# and Chromium WebAuthn Passkey QR (hybrid/caBLE) login on accounts.google.com.
# Spawned by 5s-init only after Track A and all other Track B device scripts
# (network, audio, zram, optical) have finished, keeping Bluetooth off the
# critical boot path.

MOCK_MODE="${MOCK_MODE:-0}"
BT_INIT_DELAY_SEC="${BT_INIT_DELAY_SEC:-5}"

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

usb_log "bluetooth" "starting late bluetooth init (delay=${BT_INIT_DELAY_SEC}s after other devices)"

if [[ "$BT_INIT_DELAY_SEC" -gt 0 ]]; then
  sleep "$BT_INIT_DELAY_SEC"
fi

# Give Chromium a chance to finish serving /app if still booting slowly
if [[ -f /run/5s-boot-marks && ! -f /run/5s-first-app-served ]]; then
  for _ in $(seq 1 30); do
    [[ -f /run/5s-first-app-served ]] && break
    sleep 0.5
  done
fi

# Ensure system D-Bus is running (required by bluetoothd and Chromium org.bluez calls)
if [[ ! -S /run/dbus/system_bus_socket && -x /usr/bin/dbus-daemon ]]; then
  mkdir -p /run/dbus /var/lib/dbus
  if [[ -x /usr/bin/dbus-uuidgen ]]; then
    /usr/bin/dbus-uuidgen --ensure 2>/dev/null || true
  fi
  /usr/bin/dbus-daemon --system --fork --nopidfile 2>/dev/null || true
fi

# Explicitly load kernel modules (bypasses modprobe.blacklist used to keep udev from loading BT early)
if command -v modprobe >/dev/null 2>&1; then
  for mod in bluetooth btintel btusb; do
    if modprobe "$mod" 2>/dev/null; then
      usb_log "bluetooth" "modprobe $mod: ok"
    else
      usb_log "bluetooth" "modprobe $mod: skipped/unavailable"
    fi
  done
fi

BT_HCI=""
for _ in $(seq 1 50); do
  for cand in /sys/class/bluetooth/hci*; do
    if [[ -e "$cand" ]]; then
      BT_HCI="$(basename "$cand")"
      break 2
    fi
  done
  sleep 0.1
done

if [[ -z "$BT_HCI" ]]; then
  usb_log "bluetooth" "no bluetooth adapter detected (/sys/class/bluetooth/hci*)"
  exit 0
fi

usb_log "bluetooth" "bluetooth adapter detected: $BT_HCI"

# Start BlueZ daemon if installed and not already running
BLUETOOTH_BIN=""
for _bt_cand in /usr/libexec/bluetooth/bluetoothd /usr/sbin/bluetoothd; do
  if [[ -x "$_bt_cand" ]]; then
    BLUETOOTH_BIN="$_bt_cand"
    break
  fi
done

if [[ -z "$BLUETOOTH_BIN" ]]; then
  usb_log "bluetooth" "WARN: bluetoothd not installed; cannot enable Passkey QR BLE"
  exit 0
fi

if ! pgrep -x bluetoothd >/dev/null 2>&1; then
  mkdir -p /var/lib/bluetooth /run/bluetooth
  "$BLUETOOTH_BIN" >/dev/null 2>&1 &
  sleep 0.8
  if pgrep -x bluetoothd >/dev/null 2>&1; then
    usb_log "bluetooth" "started bluetoothd"
  else
    usb_log "bluetooth" "WARN: bluetoothd failed to stay running"
    exit 0
  fi
fi

# Best-effort power on adapter (unblock rfkill if present)
if command -v rfkill >/dev/null 2>&1; then
  rfkill unblock bluetooth 2>/dev/null || true
fi
if command -v bluetoothctl >/dev/null 2>&1; then
  if timeout 4 bluetoothctl power on >/dev/null 2>&1; then
    usb_log "bluetooth" "Bluetooth controller ready ($BT_HCI powered on)"
  else
    usb_log "bluetooth" "bluetoothd running ($BT_HCI; power on command returned non-zero)"
  fi
else
  usb_log "bluetooth" "Bluetooth controller ready ($BT_HCI)"
fi
