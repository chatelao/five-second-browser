#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REQUIRE_QEMU="${REQUIRE_QEMU:-0}"
VERSION="${VERSION:-$(tr -d '[:space:]' < "$ROOT_DIR/VERSION")}"
IMG_XZ="${IMG_XZ:-$ROOT_DIR/dist/5s-browser-${VERSION}-usb-sd-amd64.img.xz}"

skip_or_fail() {
  local msg="$1"
  if [[ "$REQUIRE_QEMU" == "1" ]]; then
    echo "ERROR: $msg" >&2
    exit 1
  fi
  echo "SKIP: $msg"
  exit 0
}

for cmd in qemu-system-x86_64 xz losetup mount umount; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    skip_or_fail "$cmd not installed; skipping USB/UEFI QEMU boot test"
  fi
done

if [[ "$(id -u)" -ne 0 ]]; then
  skip_or_fail "USB image loop-mount inspection requires root (run under sudo in CI/release)"
fi

if [[ ! -f "$IMG_XZ" ]]; then
  skip_or_fail "USB/SD image $IMG_XZ not found; build it with scripts/build_usb_img.sh first"
fi

OVMF_CODE=""
for candidate in \
  /usr/share/OVMF/OVMF_CODE_4M.fd \
  /usr/share/OVMF/OVMF_CODE.fd \
  /usr/share/ovmf/OVMF.fd; do
  if [[ -f "$candidate" ]]; then
    OVMF_CODE="$candidate"
    break
  fi
done
if [[ -z "$OVMF_CODE" ]]; then
  skip_or_fail "OVMF firmware not found; skipping UEFI USB QEMU test"
fi

OVMF_VARS=""
for candidate in \
  /usr/share/OVMF/OVMF_VARS_4M.fd \
  /usr/share/OVMF/OVMF_VARS.fd; do
  if [[ -f "$candidate" ]]; then
    OVMF_VARS="$candidate"
    break
  fi
done

WORK_DIR="$(mktemp -d /tmp/5s-qemu-usb-XXXXXX)"
TEST_IMG="$WORK_DIR/usb-test.img"
MNT_DIR="$WORK_DIR/mnt"
SQFS_DIR="$WORK_DIR/sqfs"
SERIAL_LOG="$WORK_DIR/serial.log"
LOOP_DEV=""
QEMU_PID=""

cleanup() {
  if [[ -n "$QEMU_PID" ]] && kill -0 "$QEMU_PID" 2>/dev/null; then
    kill "$QEMU_PID" 2>/dev/null || true
    wait "$QEMU_PID" 2>/dev/null || true
  fi
  umount "$SQFS_DIR" 2>/dev/null || true
  umount "$MNT_DIR/boot/efi" 2>/dev/null || true
  umount "$MNT_DIR" 2>/dev/null || true
  if [[ -n "$LOOP_DEV" ]]; then
    losetup -d "$LOOP_DEV" 2>/dev/null || true
  fi
  rm -rf "$WORK_DIR"
}
trap cleanup EXIT

echo "[usb-uefi] Decompressing $IMG_XZ to temporary test image..."
xz -dc "$IMG_XZ" > "$TEST_IMG"

mkdir -p "$MNT_DIR" "$SQFS_DIR"
LOOP_DEV="$(losetup --find --show --partscan "$TEST_IMG")"
EFI_PART="${LOOP_DEV}p1"
ROOT_PART="${LOOP_DEV}p2"
for _ in $(seq 1 20); do
  [[ -b "$ROOT_PART" ]] && break
  partprobe "$LOOP_DEV" 2>/dev/null || true
  sleep 0.2
done

if [[ ! -b "$EFI_PART" || ! -b "$ROOT_PART" ]]; then
  echo "ERROR: Expected EFI (${EFI_PART}) and root (${ROOT_PART}) partitions on USB image" >&2
  exit 1
fi

mount "$ROOT_PART" "$MNT_DIR"
mkdir -p "$MNT_DIR/boot/efi"
mount "$EFI_PART" "$MNT_DIR/boot/efi"

for required in \
  "$MNT_DIR/boot/efi/EFI/BOOT/BOOTX64.EFI" \
  "$MNT_DIR/boot/efi/vmlinuz" \
  "$MNT_DIR/boot/efi/initrd.img" \
  "$MNT_DIR/boot/efi/loader/loader.conf" \
  "$MNT_DIR/boot/efi/loader/entries/5s-browser.conf" \
  "$MNT_DIR/boot/grub/grub.cfg"; do
  if [[ ! -e "$required" ]]; then
    echo "ERROR: Missing $required in USB/SD image" >&2
    exit 1
  fi
done

if [[ -f "$MNT_DIR/rootfs.squashfs" ]]; then
  mount -o loop,ro "$MNT_DIR/rootfs.squashfs" "$SQFS_DIR"
  for sqfs_req in \
    "$SQFS_DIR/opt/5s-browser/bin/5s-init" \
    "$SQFS_DIR/usr/bin/cage" \
    "$SQFS_DIR/usr/bin/Xwayland"; do
    if [[ ! -e "$sqfs_req" ]]; then
      echo "ERROR: Missing ${sqfs_req#"$SQFS_DIR"} in rootfs.squashfs" >&2
      exit 1
    fi
  done
  mkdir -p "$MNT_DIR/overlay/upper/opt/5s-browser/bin"
  cp -a "$SQFS_DIR/opt/5s-browser/bin/5s-browser-launch.sh" \
    "$MNT_DIR/overlay/upper/opt/5s-browser/bin/5s-browser-launch.sh"
  LAUNCH_SCRIPT="$MNT_DIR/overlay/upper/opt/5s-browser/bin/5s-browser-launch.sh"
  umount "$SQFS_DIR"
else
  for root_req in \
    "$MNT_DIR/opt/5s-browser/bin/5s-init" \
    "$MNT_DIR/usr/bin/cage" \
    "$MNT_DIR/usr/bin/Xwayland"; do
    if [[ ! -e "$root_req" ]]; then
      echo "ERROR: Missing ${root_req#"$MNT_DIR"} in USB/SD image" >&2
      exit 1
    fi
  done
  LAUNCH_SCRIPT="$MNT_DIR/opt/5s-browser/bin/5s-browser-launch.sh"
fi

for boot_cfg in "$MNT_DIR/boot/efi/loader/entries/5s-browser.conf" "$MNT_DIR/boot/grub/grub.cfg"; do
  if ! grep -q "init=/opt/5s-browser/bin/5s-init" "$boot_cfg"; then
    echo "ERROR: $boot_cfg missing init=/opt/5s-browser/bin/5s-init" >&2
    exit 1
  fi
  if ! grep -q "root=LABEL=5s-usb-root" "$boot_cfg"; then
    echo "ERROR: $boot_cfg missing root=LABEL=5s-usb-root" >&2
    exit 1
  fi
done

# Enable serial console logging and software renderer fallback ONLY on the temporary test image copy
sed -i -E 's/(quiet )?loglevel=[0-7]/loglevel=7 console=ttyS0,115200 5s.e2e=1/g' \
  "$MNT_DIR/boot/efi/loader/entries/5s-browser.conf" \
  "$MNT_DIR/boot/grub/grub.cfg"
# shellcheck disable=SC2016
sed -i '/export LIBSEAT_BACKEND=/a export WLR_RENDERER=pixman\nexport WLR_RENDERER_ALLOW_SOFTWARE=1\nexport STALL_TIMEOUT_SEC=60\nmodprobe i915 2>&1 | while IFS= read -r line; do log_msg "modprobe i915: $line"; done || true' "$LAUNCH_SCRIPT"
sync

umount "$MNT_DIR/boot/efi"
umount "$MNT_DIR"
losetup -d "$LOOP_DEV"
LOOP_DEV=""

QEMU_MON="$WORK_DIR/qemu-monitor.sock"
SCREEN_PPM="$WORK_DIR/screen.ppm"
BOOT_TIMEOUT_SEC="${BOOT_TIMEOUT_SEC:-240}"
PROXY_FWD_PORT="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')"

QEMU_MACHINE="q35"
if [[ -r /dev/kvm && -w /dev/kvm ]]; then
  QEMU_MACHINE="q35,accel=kvm"
  echo "[usb-uefi] Using KVM hardware acceleration (/dev/kvm)"
else
  echo "[usb-uefi] /dev/kvm unavailable; falling back to QEMU TCG software emulation"
fi

QEMU_ARGS=(
  -machine "$QEMU_MACHINE"
  -cpu "qemu64,+ssse3,+sse4.1,+sse4.2,+popcnt,-avx,-avx2"
  -smp 4
  -m 4096
  -vga virtio
  -display none
  -netdev "user,id=net0,hostfwd=tcp:127.0.0.1:${PROXY_FWD_PORT}-:8555"
  -device "virtio-net-pci,netdev=net0"
  -serial "file:${SERIAL_LOG}"
  -monitor "unix:${QEMU_MON},server,nowait"
  -no-reboot
  -drive "if=pflash,format=raw,readonly=on,file=${OVMF_CODE}"
  -device "qemu-xhci,id=xhci"
  -drive "id=usbstick,if=none,format=raw,cache=unsafe,file=${TEST_IMG}"
  -device "usb-storage,bus=xhci.0,drive=usbstick,bootindex=1"
)

if [[ -n "$OVMF_VARS" ]]; then
  cp "$OVMF_VARS" "$WORK_DIR/OVMF_VARS.fd"
  QEMU_ARGS+=(-drive "if=pflash,format=raw,file=${WORK_DIR}/OVMF_VARS.fd")
fi

echo "[usb-uefi] Booting USB 3.0 image under OVMF UEFI (Pentium 3825U 4C/4GB -avx,-avx2, timeout ${BOOT_TIMEOUT_SEC}s)..."
: > "$SERIAL_LOG"
qemu-system-x86_64 "${QEMU_ARGS[@]}" >/dev/null 2>&1 &
QEMU_PID=$!

DEADLINE=$((SECONDS + BOOT_TIMEOUT_SEC))
BOOTED_KERNEL=0
RAN_ZRAM_INIT=0
NET_ONLINE=0
STARTED_BROWSER=0
FIRST_APP_SERVED=0
GMAIL_LOADED=0
GMAIL_SCREEN_OK=0
SENT_GMAIL=0
SENT_F2=0
F2_LINE_MARK=0
YOUTUBE_LOADED=0
YOUTUBE_SCREEN_OK=0
GMAIL_SCREEN_STATS="(not captured)"
YOUTUBE_SCREEN_STATS="(not captured)"
LAST_SCREEN_STATS="(not captured)"
NEXT_SCREEN_CHECK=0
NEXT_GMAIL_SEND=0
NEXT_F2_SEND=0

FATAL_RE="Kernel panic|Invalid opcode|Attempted to kill init|XDG_RUNTIME_DIR is not set|5s-init: browser (exited|killed)|Unable to create the wlroots backend|Unable to drop root|Cannot find Xwayland|Cannot create XWayland server|Unknown symbol in module"
GMAIL_URL_RE="page loaded: https://(mail\.google\.com|accounts\.google\.com|consent\.google\.com)"
YOUTUBE_URL_RE="page loaded: https://((www|m)\.youtube\.com|consent\.youtube\.com|accounts\.google\.com)"

while (( SECONDS < DEADLINE )); do
  if ! kill -0 "$QEMU_PID" 2>/dev/null; then
    break
  fi
  if grep -qE "$FATAL_RE" "$SERIAL_LOG" 2>/dev/null; then
    echo "ERROR: Fatal kernel/PID 1/browser/module failure detected during USB UEFI boot:" >&2
    tail -n 60 "$SERIAL_LOG" >&2 || true
    exit 1
  fi
  if grep -q "init=/opt/5s-browser/bin/5s-init" "$SERIAL_LOG" 2>/dev/null; then
    BOOTED_KERNEL=1
  fi
  if grep -qE "zram0: (detected capacity change|configured)|Adding .* swap on /dev/zram0" "$SERIAL_LOG" 2>/dev/null; then
    RAN_ZRAM_INIT=1
  fi
  if grep -q "5s-browser: network online" "$SERIAL_LOG" 2>/dev/null; then
    NET_ONLINE=1
  fi
  if grep -q "5s-browser: starting Cage + Chromium" "$SERIAL_LOG" 2>/dev/null; then
    STARTED_BROWSER=1
  fi
  if grep -q "5s-browser: first /app served" "$SERIAL_LOG" 2>/dev/null; then
    FIRST_APP_SERVED=1
  fi
  if [[ "$FIRST_APP_SERVED" == "1" && "$NET_ONLINE" == "1" && "$GMAIL_LOADED" == "0" && -S "$QEMU_MON" ]] && (( SECONDS >= NEXT_GMAIL_SEND )); then
    KEY_OUT="$(python3 "$ROOT_DIR/tests/verify_qemu_screen.py" --monitor "$QEMU_MON" --sendkey f2 2>&1 || true)"
    API_OUT="$(curl -fsS -m 5 -X POST "http://127.0.0.1:${PROXY_FWD_PORT}/__5s__/switch-tab" -H "Content-Type: application/json" -d '{"tab":"gmail"}' 2>&1 || true)"
    SENT_GMAIL=$((SENT_GMAIL + 1))
    NEXT_GMAIL_SEND=$((SECONDS + 15))
    echo "[usb-uefi] Requested Gmail tab (#${SENT_GMAIL}): key=[${KEY_OUT}] api=[${API_OUT}]"
  fi
  if [[ "$GMAIL_LOADED" == "0" ]] && grep -qE "$GMAIL_URL_RE" "$SERIAL_LOG" 2>/dev/null; then
    GMAIL_LOADED=1
    echo "[usb-uefi] Gmail / Google login page loaded: $(grep -E "$GMAIL_URL_RE" "$SERIAL_LOG" | tail -n 1)"
  fi
  if [[ "$GMAIL_LOADED" == "1" && "$GMAIL_SCREEN_OK" == "0" && -S "$QEMU_MON" ]] && (( SECONDS >= NEXT_SCREEN_CHECK )); then
    NEXT_SCREEN_CHECK=$((SECONDS + 3))
    if SCREEN_OUT="$(python3 "$ROOT_DIR/tests/verify_qemu_screen.py" --monitor "$QEMU_MON" --out "$SCREEN_PPM" 2>&1)"; then
      GMAIL_SCREEN_STATS="$SCREEN_OUT"
      LAST_SCREEN_STATS="$SCREEN_OUT"
      GMAIL_SCREEN_OK=1
      echo "[usb-uefi] Gmail virtual display verified: ${GMAIL_SCREEN_STATS}"
    else
      LAST_SCREEN_STATS="$SCREEN_OUT"
    fi
  fi
  if [[ "$GMAIL_SCREEN_OK" == "1" && "$YOUTUBE_LOADED" == "0" && -S "$QEMU_MON" ]] && (( SECONDS >= NEXT_F2_SEND )); then
    if [[ "$SENT_F2" == "0" ]]; then
      F2_LINE_MARK="$(wc -l < "$SERIAL_LOG" 2>/dev/null || echo 0)"
    fi
    KEY_OUT="$(python3 "$ROOT_DIR/tests/verify_qemu_screen.py" --monitor "$QEMU_MON" --sendkey f3 2>&1 || true)"
    API_OUT="$(curl -fsS -m 5 -X POST "http://127.0.0.1:${PROXY_FWD_PORT}/__5s__/switch-tab" -H "Content-Type: application/json" -d '{"tab":"youtube"}' 2>&1 || true)"
    SENT_F2=$((SENT_F2 + 1))
    NEXT_F2_SEND=$((SECONDS + 15))
    NEXT_SCREEN_CHECK=$((SECONDS + 3))
    echo "[usb-uefi] Requested YouTube tab (#${SENT_F2}): key=[${KEY_OUT}] api=[${API_OUT}]"
  fi
  if [[ "$SENT_F2" -gt 0 && "$YOUTUBE_LOADED" == "0" ]]; then
    if tail -n "+$((F2_LINE_MARK + 1))" "$SERIAL_LOG" 2>/dev/null | grep -qE "$YOUTUBE_URL_RE"; then
      YOUTUBE_LOADED=1
      echo "[usb-uefi] YouTube page loaded: $(tail -n "+$((F2_LINE_MARK + 1))" "$SERIAL_LOG" | grep -E "$YOUTUBE_URL_RE" | tail -n 1)"
    fi
  fi
  if [[ "$YOUTUBE_LOADED" == "1" && "$YOUTUBE_SCREEN_OK" == "0" && -S "$QEMU_MON" ]] && (( SECONDS >= NEXT_SCREEN_CHECK )); then
    NEXT_SCREEN_CHECK=$((SECONDS + 3))
    if SCREEN_OUT="$(python3 "$ROOT_DIR/tests/verify_qemu_screen.py" --monitor "$QEMU_MON" --out "$SCREEN_PPM" 2>&1)"; then
      YOUTUBE_SCREEN_STATS="$SCREEN_OUT"
      LAST_SCREEN_STATS="$SCREEN_OUT"
      YOUTUBE_SCREEN_OK=1
      echo "[usb-uefi] YouTube virtual display verified: ${YOUTUBE_SCREEN_STATS}"
    else
      LAST_SCREEN_STATS="$SCREEN_OUT"
    fi
  fi
  if [[ "$BOOTED_KERNEL" == "1" && "$RAN_ZRAM_INIT" == "1" && "$NET_ONLINE" == "1" && "$STARTED_BROWSER" == "1" && "$FIRST_APP_SERVED" == "1" && "$GMAIL_SCREEN_OK" == "1" && "$YOUTUBE_SCREEN_OK" == "1" ]]; then
    break
  fi
  sleep 1
done

kill "$QEMU_PID" 2>/dev/null || true
wait "$QEMU_PID" 2>/dev/null || true
QEMU_PID=""

if [[ "$BOOTED_KERNEL" != "1" || "$RAN_ZRAM_INIT" != "1" || "$NET_ONLINE" != "1" || "$STARTED_BROWSER" != "1" || "$FIRST_APP_SERVED" != "1" || "$GMAIL_SCREEN_OK" != "1" || "$YOUTUBE_SCREEN_OK" != "1" ]]; then
  echo "ERROR: USB 3.0 UEFI boot verification timed out (BOOTED_KERNEL=$BOOTED_KERNEL RAN_ZRAM_INIT=$RAN_ZRAM_INIT NET_ONLINE=$NET_ONLINE STARTED_BROWSER=$STARTED_BROWSER FIRST_APP_SERVED=$FIRST_APP_SERVED GMAIL_LOADED=$GMAIL_LOADED GMAIL_SCREEN_OK=$GMAIL_SCREEN_OK YOUTUBE_LOADED=$YOUTUBE_LOADED YOUTUBE_SCREEN_OK=$YOUTUBE_SCREEN_OK last_screen=${LAST_SCREEN_STATS})" >&2
  tail -n 80 "$SERIAL_LOG" >&2 || true
  exit 1
fi

echo "PASS: OVMF UEFI + qemu-xhci USB 3.0 boot test passed (Gmail [${GMAIL_SCREEN_STATS}] + YouTube [${YOUTUBE_SCREEN_STATS}] rendered on virtual screen)."
