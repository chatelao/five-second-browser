#!/usr/bin/env bash
set -euo pipefail

# Centralized persistent USB-stick logging helper for 5s-browser.
# Can be sourced for usb_log / ensure_usb_log_dir / rotate_usb_logs / sync_usb_logs,
# or executed directly with: --rotate | --sync | --log <component> <message...>

STATE_DIR="${STATE_DIR:-/var/cache/5s}"
MOCK_MODE="${MOCK_MODE:-0}"
LOCAL_LOG_DIR="${LOCAL_LOG_DIR:-$STATE_DIR/logs}"
_EFI_MOUNTED_BY_US=0

_resolve_usb_log_dir() {
  if [[ -n "${USB_LOG_DIR:-}" ]]; then
    echo "$USB_LOG_DIR"
    return 0
  fi
  if [[ "$MOCK_MODE" == "1" ]]; then
    echo "$STATE_DIR/usb_logs"
    return 0
  fi
  echo "/boot/efi/logs"
}

ensure_usb_log_dir() {
  mkdir -p "$LOCAL_LOG_DIR"
  local udir
  udir="$(_resolve_usb_log_dir)"
  _EFI_MOUNTED_BY_US=0

  if [[ "$MOCK_MODE" != "1" && "$udir" == /boot/efi* ]]; then
    if ! mountpoint -q /boot/efi 2>/dev/null; then
      local efi_dev=""
      local lbl
      for lbl in 5S-IPXE-EFI 5S-USB-EFI 5S-EFI; do
        if [[ -e "/dev/disk/by-label/$lbl" ]]; then
          efi_dev="/dev/disk/by-label/$lbl"
          break
        fi
      done
      if [[ -z "$efi_dev" ]] && command -v blkid >/dev/null 2>&1; then
        for lbl in 5S-IPXE-EFI 5S-USB-EFI 5S-EFI; do
          efi_dev="$(blkid -L "$lbl" 2>/dev/null || true)"
          [[ -n "$efi_dev" ]] && break
        done
      fi
      if [[ -n "$efi_dev" ]]; then
        mkdir -p /boot/efi
        if mount -o rw "$efi_dev" /boot/efi 2>/dev/null; then
          _EFI_MOUNTED_BY_US=1
        fi
      fi
    else
      mount -o remount,rw /boot/efi 2>/dev/null || true
    fi
    if ! mountpoint -q /boot/efi 2>/dev/null; then
      return 1
    fi
  fi

  mkdir -p "$udir/current" 2>/dev/null || true
}

release_usb_log_dir() {
  if [[ "$MOCK_MODE" != "1" ]]; then
    sync 2>/dev/null || true
    if [[ "${_EFI_MOUNTED_BY_US:-0}" == "1" ]]; then
      if ! umount /boot/efi 2>/dev/null; then
        sleep 0.1
        umount /boot/efi 2>/dev/null || true
      fi
      _EFI_MOUNTED_BY_US=0
    fi
  fi
}

_rotate_usb_logs_mounted() {
  local udir="$1"
  if [[ -d "$udir/current" ]]; then
    rm -rf "$udir/prev" 2>/dev/null || true
    mv "$udir/current" "$udir/prev" 2>/dev/null || true
  fi
  mkdir -p "$udir/current" 2>/dev/null || true
}

rotate_usb_logs() {
  if ! ensure_usb_log_dir; then
    return 0
  fi
  local udir
  udir="$(_resolve_usb_log_dir)"
  _rotate_usb_logs_mounted "$udir"
  release_usb_log_dir
}

usb_log() {
  local comp="${1:-general}"
  shift || true
  local msg="${*:-}"
  [[ -d "$LOCAL_LOG_DIR" ]] || mkdir -p "$LOCAL_LOG_DIR"
  local up="0.00"
  if [[ -r /proc/uptime ]]; then
    read -r up _ < /proc/uptime || up="0.00"
  fi
  local ts
  TZ=UTC printf -v ts '%(%Y-%m-%dT%H:%M:%SZ)T' -1 2>/dev/null || ts="unknown"
  local line="[${up}s] [${ts}] [${comp}] ${msg}"
  printf '%s\n' "$line" >> "$LOCAL_LOG_DIR/${comp}.log" 2>/dev/null || true
  printf '%s\n' "$line" >> "$LOCAL_LOG_DIR/boot-timeline.log" 2>/dev/null || true
}

capture_pre_init_timing() {
  local out_file="$LOCAL_LOG_DIR/pre-init-timing.log"
  {
    echo "=== 5s-browser pre-init & boot gap timing ==="
    echo "captured_at_uptime: $(cat /proc/uptime 2>/dev/null || echo unknown)"
    echo "cmdline: $(cat /proc/cmdline 2>/dev/null || echo unknown)"
    local loader_guid="4a67b082-0a4c-41cf-b6c7-440b29bb8c4f"
    local ev_dir="/sys/firmware/efi/efivars"
    local loader_info=""
    if [[ -r "$ev_dir/LoaderInfo-$loader_guid" ]]; then
      loader_info="$(dd if="$ev_dir/LoaderInfo-$loader_guid" bs=1 skip=4 2>/dev/null | tr -d '\0' || true)"
    fi
    echo "uefi_loader: ${loader_info:-unknown}"
    echo "--- firmware / power-on timing (ACPI FPDT & systemd-boot) ---"
    if [[ -d /sys/firmware/acpi/fpdt/boot ]]; then
      for fp in /sys/firmware/acpi/fpdt/boot/*; do
        [[ -r "$fp" ]] || continue
        local fn val
        fn="$(basename "$fp")"
        val="$(tr -d '[:space:]' < "$fp" 2>/dev/null || true)"
        if [[ "$val" =~ ^[0-9]+$ && "$fn" == *_ns ]]; then
          awk -v k="$fn" -v ns="$val" 'BEGIN { printf "fpdt.%s: %s (%.3fs)\n", k, ns, ns / 1e9 }'
        else
          echo "fpdt.${fn}: ${val}"
        fi
      done
    else
      echo "fpdt.sysfs: unavailable (needs CONFIG_ACPI_FPDT=y)"
    fi
    if [[ -r /sys/firmware/acpi/tables/FPDT ]]; then
      local fpdt_sz
      fpdt_sz="$(wc -c < /sys/firmware/acpi/tables/FPDT 2>/dev/null || echo 0)"
      echo "fpdt.table_bytes: ${fpdt_sz}"
    fi
    for evn in LoaderEntrySelected LoaderTimeInitUSec LoaderTimeExecUSec LoaderTimeMenuUSec; do
      if [[ -r "$ev_dir/${evn}-${loader_guid}" ]]; then
        local evv
        evv="$(dd if="$ev_dir/${evn}-${loader_guid}" bs=1 skip=4 2>/dev/null | tr -d '\0' || true)"
        if [[ "$evv" =~ ^[0-9]+$ && "$evn" == *USec ]]; then
          awk -v k="$evn" -v us="$evv" 'BEGIN { printf "efi.%s: %s (%.3fs)\n", k, us, us / 1e6 }'
        else
          echo "efi.${evn}: ${evv}"
        fi
      fi
    done
    echo "--- /run/5s-boot-marks ---"
    if [[ -f /run/5s-boot-marks ]]; then
      cat /run/5s-boot-marks 2>/dev/null || true
    else
      echo "(no /run/5s-boot-marks)"
    fi
    echo "--- kernel dmesg gaps >= 0.20s (first 20s) ---"
    if command -v dmesg >/dev/null 2>&1; then
      dmesg 2>/dev/null | awk '
        /^\[[[:space:]]*[0-9]+\.[0-9]+\]/ {
          s = $0
          sub(/^\[[[:space:]]*/, "", s)
          sub(/\].*$/, "", s)
          t = s + 0.0
          if (t > 20.0) exit
          if (have_prev && (t - prev_t) >= 0.20) {
            printf "+%6.3fs  (%6.3fs -> %6.3fs)  %s\n", (t - prev_t), prev_t, t, $0
          }
          prev_t = t
          have_prev = 1
        }
      ' || true
    fi
  } > "$out_file" 2>&1 || true
}

sync_usb_logs() {
  local lock_file="/run/5s-usb-log.lock"
  if [[ "$MOCK_MODE" == "1" || ! -w /run ]]; then
    mkdir -p "$LOCAL_LOG_DIR"
    lock_file="$LOCAL_LOG_DIR/.usb-log.lock"
  fi
  if command -v flock >/dev/null 2>&1; then
    (
      flock -w 5 9 || exit 0
      _sync_usb_logs_unlocked
    ) 9>"$lock_file"
  else
    _sync_usb_logs_unlocked
  fi
}

_sync_usb_logs_unlocked() {
  if ! ensure_usb_log_dir; then
    return 0
  fi
  local udir
  udir="$(_resolve_usb_log_dir)"

  if [[ "$MOCK_MODE" != "1" && ! -f /run/5s-usb-logs-rotated && -d /run ]]; then
    _rotate_usb_logs_mounted "$udir"
    touch /run/5s-usb-logs-rotated 2>/dev/null || true
  fi

  if [[ "$MOCK_MODE" != "1" ]]; then
    for rlog in /run/5s-cage-*.log; do
      if [[ -f "$rlog" ]]; then
        cp -f "$rlog" "$LOCAL_LOG_DIR/${rlog#/run/5s-}" 2>/dev/null || true
      fi
    done
    capture_pre_init_timing
    if command -v dmesg >/dev/null 2>&1; then
      dmesg > "$LOCAL_LOG_DIR/kernel-dmesg.log" 2>/dev/null || true
    fi
    local snap_ts
    TZ=UTC printf -v snap_ts '%(%Y-%m-%dT%H:%M:%SZ)T' -1 2>/dev/null || snap_ts="unknown"
    {
      echo "=== 5s-browser system snapshot (${snap_ts}) ==="
      echo "uptime: $(cat /proc/uptime 2>/dev/null || true)"
      echo "uname: $(uname -a 2>/dev/null || true)"
      echo "--- memory ---"
      free -m 2>&1 || true
      echo "--- audio ---"
      cat /proc/asound/cards 2>&1 || true
      echo "--- network interfaces ---"
      ip -4 -o addr 2>&1 || true
      ip -4 route 2>&1 || true
      echo "--- /etc/resolv.conf ---"
      cat /etc/resolv.conf 2>&1 || true
      echo "--- /etc/hosts ---"
      cat /etc/hosts 2>&1 || true
      echo "--- id kiosk ---"
      id kiosk 2>&1 || true
      echo "--- devices ---"
      ls -la /dev/dri /dev/sr* /dev/input /dev/fb* 2>&1 || true
      echo "--- processes ---"
      ps -eo pid,ppid,stat,comm,args 2>&1 || ps 2>&1 || true
    } > "$LOCAL_LOG_DIR/system-snapshot.log" 2>&1 || true
  fi

  if [[ -d "$udir/current" ]]; then
    cp -f "$LOCAL_LOG_DIR"/* "$udir/current/" 2>/dev/null || true
  fi
  release_usb_log_dir
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  case "${1:-}" in
    --rotate)
      rotate_usb_logs
      ;;
    --sync)
      sync_usb_logs
      ;;
    --log)
      shift
      usb_log "$@"
      ;;
    *)
      echo "Usage: $0 --rotate|--sync|--log <component> <message>" >&2
      exit 2
      ;;
  esac
fi
