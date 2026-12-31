#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REQUIRE_QEMU="${REQUIRE_QEMU:-0}"
VERSION="${VERSION:-$(tr -d '[:space:]' < "$ROOT_DIR/VERSION")}"
ISO_PATH="${ISO_PATH:-$ROOT_DIR/dist/5s-browser-${VERSION}-amd64.iso}"
TARGET_SIZE="${TARGET_SIZE:-4G}"
INSTALL_TIMEOUT_SEC="${INSTALL_TIMEOUT_SEC:-420}"
BOOT_TIMEOUT_SEC="${BOOT_TIMEOUT_SEC:-240}"

skip_or_fail() {
  local msg="$1"
  if [[ "$REQUIRE_QEMU" == "1" ]]; then
    echo "ERROR: $msg" >&2
    exit 1
  fi
  echo "SKIP: $msg"
  exit 0
}

for cmd in qemu-system-x86_64 losetup mount umount truncate; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    skip_or_fail "$cmd not installed; skipping ISO install + reboot E2E test"
  fi
done

if [[ "$(id -u)" -ne 0 ]]; then
  skip_or_fail "Installed disk loop-mount inspection requires root (run under sudo in CI/release)"
fi

if [[ ! -f "$ISO_PATH" ]]; then
  skip_or_fail "ISO $ISO_PATH not found; build it with scripts/build_iso.sh first"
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
  skip_or_fail "OVMF firmware not found; skipping ISO install + reboot E2E test"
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

WORK_DIR="$(mktemp -d /tmp/5s-qemu-iso-XXXXXX)"
TARGET_IMG="$WORK_DIR/target-ssd.img"
MNT_DIR="$WORK_DIR/mnt"
INSTALL_SERIAL="$WORK_DIR/install-serial.log"
BOOT_SERIAL="$WORK_DIR/boot-serial.log"
LOOP_DEV=""
QEMU_PID=""

cleanup() {
  if [[ -n "$QEMU_PID" ]] && kill -0 "$QEMU_PID" 2>/dev/null; then
    kill "$QEMU_PID" 2>/dev/null || true
    wait "$QEMU_PID" 2>/dev/null || true
  fi
  umount "$MNT_DIR/boot/efi" 2>/dev/null || true
  umount "$MNT_DIR" 2>/dev/null || true
  if [[ -n "$LOOP_DEV" ]]; then
    losetup -d "$LOOP_DEV" 2>/dev/null || true
  fi
  rm -rf "$WORK_DIR"
}
trap cleanup EXIT

echo "[iso-e2e] Creating blank ${TARGET_SIZE} virtual SATA SSD..."
truncate -s "$TARGET_SIZE" "$TARGET_IMG"
mkdir -p "$MNT_DIR"

# Phase 1: Boot the live ISO under OVMF UEFI and let iso-autoinstall.sh install to the blank SATA SSD.
# With -no-reboot, QEMU exits automatically when iso-autoinstall.sh finishes and runs "reboot -f".
QEMU_MACHINE="q35"
if [[ -r /dev/kvm && -w /dev/kvm ]]; then
  QEMU_MACHINE="q35,accel=kvm"
  echo "[iso-e2e] Using KVM hardware acceleration (/dev/kvm)"
else
  echo "[iso-e2e] /dev/kvm unavailable; falling back to QEMU TCG software emulation"
fi

INSTALL_QEMU_ARGS=(
  -machine "$QEMU_MACHINE"
  -cpu "qemu64,+ssse3,+sse4.1,+sse4.2,+popcnt,-avx,-avx2"
  -smp 4
  -m 4096
  -vga virtio
  -display none
  -net none
  -serial stdio
  -no-reboot
  -drive "if=pflash,format=raw,readonly=on,file=${OVMF_CODE}"
  -drive "id=ssd,if=none,format=raw,cache=unsafe,file=${TARGET_IMG}"
  -device "ide-hd,bus=ide.0,drive=ssd,bootindex=2"
  -drive "id=liveiso,if=none,format=raw,readonly=on,file=${ISO_PATH}"
  -device "ide-cd,bus=ide.1,drive=liveiso,bootindex=1"
)

if [[ -n "$OVMF_VARS" ]]; then
  cp "$OVMF_VARS" "$WORK_DIR/OVMF_VARS_install.fd"
  INSTALL_QEMU_ARGS+=(-drive "if=pflash,format=raw,file=${WORK_DIR}/OVMF_VARS_install.fd")
fi

echo "[iso-e2e] Phase 1: Booting $ISO_PATH for unattended install (timeout ${INSTALL_TIMEOUT_SEC}s)..."
: > "$INSTALL_SERIAL"
INSTALL_START=$SECONDS
INSTALL_RC=0
python3 - "$INSTALL_SERIAL" "$INSTALL_TIMEOUT_SEC" "${INSTALL_QEMU_ARGS[@]}" <<'PYEOF' || INSTALL_RC=$?
import os, re, select, subprocess, sys, time

log_path = sys.argv[1]
timeout_sec = int(sys.argv[2])
qemu_args = sys.argv[3:]
fatal_re = re.compile(r"ERROR: 5s-browser installer failed|Kernel panic|Invalid opcode|Attempted to kill init")

proc = subprocess.Popen(
    ["qemu-system-x86_64", *qemu_args],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.DEVNULL,
    bufsize=0,
)
assert proc.stdin is not None and proc.stdout is not None
out_fd = proc.stdout.fileno()
deadline = time.monotonic() + timeout_sec
sent_yes = False
tail = ""
rc = 0

with open(log_path, "ab", buffering=0) as logf:
    while True:
        if time.monotonic() >= deadline:
            rc = 124
            proc.terminate()
            break
        rlist, _, _ = select.select([out_fd], [], [], 0.5)
        if rlist:
            chunk = os.read(out_fd, 4096)
            if not chunk:
                break
            logf.write(chunk)
            tail = (tail + chunk.decode("utf-8", errors="ignore"))[-4096:]
            if not sent_yes and "Type 'yes' to erase" in tail:
                print("[iso-e2e] Installer confirmation prompt detected; sending 'yes' over serial...", flush=True)
                time.sleep(0.5)
                proc.stdin.write(b"yes\n")
                proc.stdin.flush()
                sent_yes = True
            if fatal_re.search(tail):
                rc = 2
                time.sleep(1.0)
                proc.terminate()
                break
        elif proc.poll() is not None:
            break

try:
    proc.wait(timeout=10)
except subprocess.TimeoutExpired:
    proc.kill()
    proc.wait(timeout=5)
sys.exit(rc)
PYEOF

INSTALL_TIMED_OUT=0
INSTALL_FAILED=0
if [[ "$INSTALL_RC" == "124" ]]; then
  INSTALL_TIMED_OUT=1
elif [[ "$INSTALL_RC" != "0" ]]; then
  INSTALL_FAILED=1
fi

if [[ "$INSTALL_FAILED" == "1" || "$INSTALL_TIMED_OUT" == "1" ]]; then
  if [[ "$INSTALL_FAILED" == "1" ]]; then
    echo "ERROR: ISO unattended install failed (detected installer/kernel error)." >&2
  else
    echo "ERROR: ISO unattended install timed out after ${INSTALL_TIMEOUT_SEC}s (did not trigger reboot)." >&2
  fi
  echo "--- target disk state ---" >&2
  ls -lh "$TARGET_IMG" >&2 || true
  if command -v parted >/dev/null 2>&1; then
    parted -s "$TARGET_IMG" print >&2 || true
  fi
  echo "--- install-serial.log (last 120 lines) ---" >&2
  tail -n 120 "$INSTALL_SERIAL" >&2 || true
  exit 1
fi
echo "[iso-e2e] Phase 1 QEMU exited in $((SECONDS - INSTALL_START))s (install complete/reboot requested)."

# Verify installed partition layout & files on the target SSD image
LOOP_DEV="$(losetup --find --show --partscan "$TARGET_IMG")"
EFI_PART="${LOOP_DEV}p1"
ROOT_PART="${LOOP_DEV}p2"
for _ in $(seq 1 20); do
  [[ -b "$ROOT_PART" ]] && break
  partprobe "$LOOP_DEV" 2>/dev/null || true
  sleep 0.2
done

if [[ ! -b "$EFI_PART" || ! -b "$ROOT_PART" ]]; then
  echo "ERROR: Expected EFI (${EFI_PART}) and root (${ROOT_PART}) partitions on installed SSD image" >&2
  tail -n 60 "$INSTALL_SERIAL" >&2 || true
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
  "$MNT_DIR/boot/grub/grub.cfg" \
  "$MNT_DIR/etc/fstab" \
  "$MNT_DIR/opt/5s-browser/bin/5s-init" \
  "$MNT_DIR/opt/5s-browser/bin/5s-browser-launch.sh" \
  "$MNT_DIR/usr/bin/cage" \
  "$MNT_DIR/usr/bin/Xwayland"; do
  if [[ ! -e "$required" ]]; then
    echo "ERROR: Missing ${required#"$MNT_DIR"} on installed SSD image" >&2
    exit 1
  fi
done

if [[ -e "$MNT_DIR/etc/systemd/system/multi-user.target.wants/5s-autoinstall.service" || \
      -e "$MNT_DIR/etc/systemd/system/5s-autoinstall.service" ]]; then
  echo "ERROR: 5s-autoinstall.service was not removed from installed SSD image" >&2
  exit 1
fi

if ! grep -q "LABEL=5s-root" "$MNT_DIR/etc/fstab" || ! grep -q "LABEL=5S-EFI" "$MNT_DIR/etc/fstab"; then
  echo "ERROR: /etc/fstab on installed SSD missing expected LABEL=5s-root / LABEL=5S-EFI entries" >&2
  cat "$MNT_DIR/etc/fstab" >&2 || true
  exit 1
fi

for boot_cfg in "$MNT_DIR/boot/efi/loader/entries/5s-browser.conf" "$MNT_DIR/boot/grub/grub.cfg"; do
  if ! grep -q "init=/opt/5s-browser/bin/5s-init" "$boot_cfg"; then
    echo "ERROR: Installed $boot_cfg missing init=/opt/5s-browser/bin/5s-init" >&2
    cat "$boot_cfg" >&2 || true
    exit 1
  fi
done
if ! grep -qE "root=(PARTUUID=|LABEL=5s-root)" "$MNT_DIR/boot/efi/loader/entries/5s-browser.conf"; then
  echo "ERROR: Installed 5s-browser.conf missing root=PARTUUID= or root=LABEL=5s-root" >&2
  cat "$MNT_DIR/boot/efi/loader/entries/5s-browser.conf" >&2 || true
  exit 1
fi
if grep -q "^linux /vmlinuz-fast" "$MNT_DIR/boot/efi/loader/entries/5s-browser.conf"; then
  if grep -q "^initrd " "$MNT_DIR/boot/efi/loader/entries/5s-browser.conf"; then
    echo "ERROR: Fast zero-initramfs 5s-browser.conf unexpectedly contains an initrd line" >&2
    cat "$MNT_DIR/boot/efi/loader/entries/5s-browser.conf" >&2 || true
    exit 1
  fi
  if [[ ! -f "$MNT_DIR/boot/efi/loader/entries/5s-browser-stock.conf" ]]; then
    echo "ERROR: Missing stock fallback entry 5s-browser-stock.conf" >&2
    exit 1
  fi
  echo "[iso-e2e] Zero-initramfs fast kernel entry (/vmlinuz-fast) + stock fallback verified."
fi

echo "[iso-e2e] Installed SSD layout verified (EFI Direct UEFI, root, fstab, GRUB fallback, autoinstall hook removed)."

# Enable serial console logging and software renderer fallback ONLY for the Phase 2 QEMU boot check
sed -i -E 's/(quiet )?loglevel=[0-7]/loglevel=7 console=ttyS0,115200 5s.e2e=1/g' \
  "$MNT_DIR/boot/efi/loader/entries/5s-browser.conf" \
  "$MNT_DIR/boot/grub/grub.cfg"
# shellcheck disable=SC2016
sed -i '/export LIBSEAT_BACKEND=/a export WLR_RENDERER=pixman\nexport WLR_RENDERER_ALLOW_SOFTWARE=1\nexport STALL_TIMEOUT_SEC=60\nmodprobe i915 2>&1 | while IFS= read -r line; do log_msg "modprobe i915: $line"; done || true' \
  "$MNT_DIR/opt/5s-browser/bin/5s-browser-launch.sh"
sync

umount "$MNT_DIR/boot/efi"
umount "$MNT_DIR"
losetup -d "$LOOP_DEV"
LOOP_DEV=""

# Phase 2: Cold-boot the installed SATA SSD with the ISO removed and a fresh OVMF NVRAM
BOOT_QEMU_MON="$WORK_DIR/qemu-boot-monitor.sock"
BOOT_SCREEN_PPM="$WORK_DIR/boot-screen.ppm"
PROXY_FWD_PORT="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')"

BOOT_QEMU_ARGS=(
  -machine "$QEMU_MACHINE"
  -cpu "qemu64,+ssse3,+sse4.1,+sse4.2,+popcnt,-avx,-avx2"
  -smp 4
  -m 4096
  -vga virtio
  -display none
  -netdev "user,id=net0,hostfwd=tcp:127.0.0.1:${PROXY_FWD_PORT}-:8555"
  -device "virtio-net-pci,netdev=net0"
  -serial "file:${BOOT_SERIAL}"
  -monitor "unix:${BOOT_QEMU_MON},server,nowait"
  -no-reboot
  -drive "if=pflash,format=raw,readonly=on,file=${OVMF_CODE}"
  -drive "id=ssd,if=none,format=raw,cache=unsafe,file=${TARGET_IMG}"
  -device "ide-hd,bus=ide.0,drive=ssd,bootindex=1"
)

if [[ -n "$OVMF_VARS" ]]; then
  cp "$OVMF_VARS" "$WORK_DIR/OVMF_VARS_boot.fd"
  BOOT_QEMU_ARGS+=(-drive "if=pflash,format=raw,file=${WORK_DIR}/OVMF_VARS_boot.fd")
fi

echo "[iso-e2e] Phase 2: Rebooting installed SATA SSD without ISO (timeout ${BOOT_TIMEOUT_SEC}s)..."
: > "$BOOT_SERIAL"
qemu-system-x86_64 "${BOOT_QEMU_ARGS[@]}" >/dev/null 2>&1 &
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

FATAL_RE="Kernel panic|Invalid opcode|Attempted to kill init|Gave up waiting for root file system device|XDG_RUNTIME_DIR is not set|5s-init: browser (exited|killed)|Unable to create the wlroots backend|Unable to drop root|Cannot find Xwayland|Cannot create XWayland server|Unknown symbol in module"
GMAIL_URL_RE="page loaded: https://(mail\.google\.com|accounts\.google\.com|consent\.google\.com)"
YOUTUBE_URL_RE="page loaded: https://((www|m)\.youtube\.com|consent\.youtube\.com|accounts\.google\.com)"

while (( SECONDS < DEADLINE )); do
  if ! kill -0 "$QEMU_PID" 2>/dev/null; then
    break
  fi
  if grep -qE "$FATAL_RE" "$BOOT_SERIAL" 2>/dev/null; then
    echo "ERROR: Fatal kernel/PID 1/browser/module failure detected on reboot from installed SSD:" >&2
    tail -n 80 "$BOOT_SERIAL" >&2 || true
    exit 1
  fi
  if [[ "${LOGGED_KERNEL_BANNER:-0}" == "0" ]] && grep -q "Linux version " "$BOOT_SERIAL" 2>/dev/null; then
    LOGGED_KERNEL_BANNER=1
    echo "[iso-e2e] Booted kernel: $(grep -m 1 "Linux version " "$BOOT_SERIAL" | tr -d '\r')"
  fi
  if grep -q "init=/opt/5s-browser/bin/5s-init" "$BOOT_SERIAL" 2>/dev/null; then
    BOOTED_KERNEL=1
  fi
  if grep -qE "zram0: (detected capacity change|configured)|Adding .* swap on /dev/zram0" "$BOOT_SERIAL" 2>/dev/null; then
    RAN_ZRAM_INIT=1
  fi
  if grep -q "5s-browser: network online" "$BOOT_SERIAL" 2>/dev/null; then
    NET_ONLINE=1
  fi
  if grep -q "5s-browser: starting Cage + Chromium" "$BOOT_SERIAL" 2>/dev/null; then
    STARTED_BROWSER=1
  fi
  if grep -q "5s-browser: first /app served" "$BOOT_SERIAL" 2>/dev/null; then
    FIRST_APP_SERVED=1
  fi
  if [[ "$FIRST_APP_SERVED" == "1" && "$NET_ONLINE" == "1" && "$GMAIL_LOADED" == "0" && -S "$BOOT_QEMU_MON" ]] && (( SECONDS >= NEXT_GMAIL_SEND )); then
    KEY_OUT="$(python3 "$ROOT_DIR/tests/verify_qemu_screen.py" --monitor "$BOOT_QEMU_MON" --sendkey f2 2>&1 || true)"
    API_OUT="$(curl -fsS -m 5 -X POST "http://127.0.0.1:${PROXY_FWD_PORT}/__5s__/switch-tab" -H "Content-Type: application/json" -d '{"tab":"gmail"}' 2>&1 || true)"
    SENT_GMAIL=$((SENT_GMAIL + 1))
    NEXT_GMAIL_SEND=$((SECONDS + 15))
    echo "[iso-e2e] Requested Gmail tab (#${SENT_GMAIL}): key=[${KEY_OUT}] api=[${API_OUT}]"
  fi
  if [[ "$GMAIL_LOADED" == "0" ]] && grep -qE "$GMAIL_URL_RE" "$BOOT_SERIAL" 2>/dev/null; then
    GMAIL_LOADED=1
    echo "[iso-e2e] Gmail / Google login page loaded: $(grep -E "$GMAIL_URL_RE" "$BOOT_SERIAL" | tail -n 1)"
  fi
  if [[ "$GMAIL_LOADED" == "1" && "$GMAIL_SCREEN_OK" == "0" && -S "$BOOT_QEMU_MON" ]] && (( SECONDS >= NEXT_SCREEN_CHECK )); then
    NEXT_SCREEN_CHECK=$((SECONDS + 3))
    if SCREEN_OUT="$(python3 "$ROOT_DIR/tests/verify_qemu_screen.py" --monitor "$BOOT_QEMU_MON" --out "$BOOT_SCREEN_PPM" 2>&1)"; then
      GMAIL_SCREEN_STATS="$SCREEN_OUT"
      LAST_SCREEN_STATS="$SCREEN_OUT"
      GMAIL_SCREEN_OK=1
      echo "[iso-e2e] Gmail virtual display verified: ${GMAIL_SCREEN_STATS}"
    else
      LAST_SCREEN_STATS="$SCREEN_OUT"
    fi
  fi
  if [[ "$GMAIL_SCREEN_OK" == "1" && "$YOUTUBE_LOADED" == "0" && -S "$BOOT_QEMU_MON" ]] && (( SECONDS >= NEXT_F2_SEND )); then
    if [[ "$SENT_F2" == "0" ]]; then
      F2_LINE_MARK="$(wc -l < "$BOOT_SERIAL" 2>/dev/null || echo 0)"
    fi
    KEY_OUT="$(python3 "$ROOT_DIR/tests/verify_qemu_screen.py" --monitor "$BOOT_QEMU_MON" --sendkey f3 2>&1 || true)"
    API_OUT="$(curl -fsS -m 5 -X POST "http://127.0.0.1:${PROXY_FWD_PORT}/__5s__/switch-tab" -H "Content-Type: application/json" -d '{"tab":"youtube"}' 2>&1 || true)"
    SENT_F2=$((SENT_F2 + 1))
    NEXT_F2_SEND=$((SECONDS + 15))
    NEXT_SCREEN_CHECK=$((SECONDS + 3))
    echo "[iso-e2e] Requested YouTube tab (#${SENT_F2}): key=[${KEY_OUT}] api=[${API_OUT}]"
  fi
  if [[ "$SENT_F2" -gt 0 && "$YOUTUBE_LOADED" == "0" ]]; then
    if tail -n "+$((F2_LINE_MARK + 1))" "$BOOT_SERIAL" 2>/dev/null | grep -qE "$YOUTUBE_URL_RE"; then
      YOUTUBE_LOADED=1
      echo "[iso-e2e] YouTube page loaded: $(tail -n "+$((F2_LINE_MARK + 1))" "$BOOT_SERIAL" | grep -E "$YOUTUBE_URL_RE" | tail -n 1)"
    fi
  fi
  if [[ "$YOUTUBE_LOADED" == "1" && "$YOUTUBE_SCREEN_OK" == "0" && -S "$BOOT_QEMU_MON" ]] && (( SECONDS >= NEXT_SCREEN_CHECK )); then
    NEXT_SCREEN_CHECK=$((SECONDS + 3))
    if SCREEN_OUT="$(python3 "$ROOT_DIR/tests/verify_qemu_screen.py" --monitor "$BOOT_QEMU_MON" --out "$BOOT_SCREEN_PPM" 2>&1)"; then
      YOUTUBE_SCREEN_STATS="$SCREEN_OUT"
      LAST_SCREEN_STATS="$SCREEN_OUT"
      YOUTUBE_SCREEN_OK=1
      echo "[iso-e2e] YouTube virtual display verified: ${YOUTUBE_SCREEN_STATS}"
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
  echo "ERROR: Installed SSD reboot verification timed out (BOOTED_KERNEL=$BOOTED_KERNEL RAN_ZRAM_INIT=$RAN_ZRAM_INIT NET_ONLINE=$NET_ONLINE STARTED_BROWSER=$STARTED_BROWSER FIRST_APP_SERVED=$FIRST_APP_SERVED GMAIL_LOADED=$GMAIL_LOADED GMAIL_SCREEN_OK=$GMAIL_SCREEN_OK YOUTUBE_LOADED=$YOUTUBE_LOADED YOUTUBE_SCREEN_OK=$YOUTUBE_SCREEN_OK last_screen=${LAST_SCREEN_STATS})" >&2
  tail -n 80 "$BOOT_SERIAL" >&2 || true
  exit 1
fi

echo "PASS: ISO unattended install + OVMF UEFI reboot E2E test passed (Gmail [${GMAIL_SCREEN_STATS}] + YouTube [${YOUTUBE_SCREEN_STATS}] rendered on virtual screen)."
