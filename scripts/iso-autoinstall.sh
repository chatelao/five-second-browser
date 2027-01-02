#!/usr/bin/env bash
set -euo pipefail

# Automated unattended installer executed when booted from the 5s-browser USB ISO
# (triggered when /proc/cmdline contains 5s_autoinstall=1).

if ! grep -qw '5s_autoinstall=1' /proc/cmdline 2>/dev/null; then
  exit 0
fi

if grep -q 'console=ttyS0' /proc/cmdline 2>/dev/null && [[ -w /dev/ttyS0 ]]; then
  exec > >(tee -a /dev/ttyS0) 2>&1
fi

on_error() {
  local rc=$?
  local line=$1
  echo ""
  echo "============================================================"
  echo "ERROR: 5s-browser installer failed at line ${line} (exit ${rc})"
  echo "============================================================"
  lsblk -o NAME,SIZE,TYPE,TRAN,MOUNTPOINTS 2>/dev/null || lsblk 2>/dev/null || true
  echo "Dropping to recovery shell so you can inspect the error..."
  exec /bin/bash
}
trap 'on_error $LINENO' ERR

MOUNT_TARGET="/mnt/5s-target"

echo "=== 5s-browser Unattended Installer (HP Pavilion 3825U) ==="

# 1. Locate SquashFS image on live medium
SQUASHFS_PATH="${SQUASHFS_PATH:-}"
if [[ -z "$SQUASHFS_PATH" ]]; then
  for cand in \
    /run/live/medium/live/filesystem.squashfs \
    /usr/lib/live/mount/medium/live/filesystem.squashfs \
    /lib/live/mount/medium/live/filesystem.squashfs; do
    if [[ -f "$cand" ]]; then
      SQUASHFS_PATH="$cand"
      break
    fi
  done
fi

if [[ -z "$SQUASHFS_PATH" || ! -f "$SQUASHFS_PATH" ]]; then
  echo "ERROR: SquashFS image not found on live medium." >&2
  false
fi

# 2. Detect live boot disk so we never overwrite the installer USB stick
LIVE_SRC=""
for mp in /run/live/medium /usr/lib/live/mount/medium /lib/live/mount/medium; do
  LIVE_SRC="$(findmnt -n -o SOURCE "$mp" 2>/dev/null || true)"
  [[ -n "$LIVE_SRC" ]] && break
done

LIVE_DISK=""
if [[ -n "$LIVE_SRC" ]]; then
  LIVE_PARENT="$(lsblk -no PKNAME "$LIVE_SRC" 2>/dev/null | head -n 1 || true)"
  if [[ -n "$LIVE_PARENT" ]]; then
    LIVE_DISK="/dev/${LIVE_PARENT}"
  else
    LIVE_DISK="$LIVE_SRC"
  fi
fi

TARGET_DISK="${TARGET_DISK:-}"
if [[ -z "$TARGET_DISK" ]]; then
  udevadm settle --timeout=5 2>/dev/null || true
  FALLBACK_DISK=""
  while read -r dev type rm_flag; do
    [[ "$type" == "disk" ]] || continue
    [[ "$dev" == /dev/loop* || "$dev" == /dev/ram* || "$dev" == /dev/zram* || "$dev" == /dev/sr* ]] && continue
    if [[ -n "$LIVE_DISK" && "$dev" == "$LIVE_DISK" ]]; then
      continue
    fi
    if [[ "$rm_flag" == "0" ]]; then
      TARGET_DISK="$dev"
      break
    fi
    [[ -z "$FALLBACK_DISK" ]] && FALLBACK_DISK="$dev"
  done < <(lsblk -dpno NAME,TYPE,RM 2>/dev/null || true)
  if [[ -z "$TARGET_DISK" && -n "$FALLBACK_DISK" ]]; then
    TARGET_DISK="$FALLBACK_DISK"
  fi
fi

echo "Live medium: ${LIVE_DISK:-unknown} (${SQUASHFS_PATH})"
echo "Target disk: ${TARGET_DISK:-none}"

if [[ -z "$TARGET_DISK" || ! -b "$TARGET_DISK" ]]; then
  echo "ERROR: No suitable internal target disk found (live USB is ${LIVE_DISK:-unknown})." >&2
  false
fi

if [[ -n "$LIVE_DISK" && "$TARGET_DISK" == "$LIVE_DISK" ]]; then
  echo "ERROR: Refusing to overwrite live boot medium $LIVE_DISK." >&2
  false
fi

if [[ "${AUTO_CONFIRM:-0}" != "1" ]] && ! grep -qw '5s_autoinstall_yes=1' /proc/cmdline 2>/dev/null; then
  if command -v modprobe >/dev/null 2>&1; then
    for kmod in i8042 atkbd hid_generic usbhid; do
      modprobe "$kmod" 2>/dev/null || true
    done
  fi
  if command -v chvt >/dev/null 2>&1; then
    chvt 1 2>/dev/null || true
  fi
  PREV_LOGLEVEL=""
  if [[ -r /proc/sys/kernel/printk ]]; then
    PREV_LOGLEVEL="$(awk '{print $1}' /proc/sys/kernel/printk 2>/dev/null || true)"
  fi
  if command -v dmesg >/dev/null 2>&1; then
    dmesg -n 1 2>/dev/null || true
  fi
  TARGET_INFO="$(lsblk -dno SIZE,MODEL "$TARGET_DISK" 2>/dev/null | xargs || echo "unknown size")"
  echo ""
  echo "============================================================"
  echo "WARNING: ALL DATA ON ${TARGET_DISK} (${TARGET_INFO}) WILL BE"
  echo "PERMANENTLY ERASED!"
  echo "============================================================"
  printf "Type 'yes' to erase %s and install 5s-browser: " "$TARGET_DISK"
  CONFIRM=""
  if grep -q 'console=ttyS0' /proc/cmdline 2>/dev/null && [[ -r /dev/ttyS0 ]]; then
    CONFIRM="$(python3 - <<'PYEOF'
import os, select, sys

fds = []
for path in ("/dev/tty1", "/dev/ttyS0"):
    try:
        fds.append(os.open(path, os.O_RDONLY | os.O_NONBLOCK))
    except OSError:
        pass

if not fds:
    try:
        line = sys.stdin.readline()
    except Exception:
        line = ""
    print(line.strip())
    sys.exit(0)

bufs = {fd: bytearray() for fd in fds}
try:
    while True:
        rlist, _, _ = select.select(fds, [], [])
        for fd in rlist:
            try:
                chunk = os.read(fd, 256)
            except OSError:
                continue
            if not chunk:
                continue
            for b in chunk:
                if b in (10, 13):  # \n or \r
                    print(bufs[fd].decode("utf-8", errors="ignore").strip())
                    sys.exit(0)
                bufs[fd].append(b)
finally:
    for fd in fds:
        try:
            os.close(fd)
        except OSError:
            pass
PYEOF
    )"
  else
    if ! IFS= read -r CONFIRM; then
      CONFIRM=""
    fi
  fi
  if [[ -n "$PREV_LOGLEVEL" ]] && command -v dmesg >/dev/null 2>&1; then
    dmesg -n "$PREV_LOGLEVEL" 2>/dev/null || true
  fi
  echo ""
  echo "Confirmation input received: '${CONFIRM}'"
  if [[ "$CONFIRM" != "yes" ]]; then
    echo "Installation aborted. No disks were modified."
    echo "Dropping to recovery shell..."
    exec /bin/bash
  fi
  echo ""
fi

# 3. Partition target disk: 256MiB FAT32 ESP + ext4 root (supports both Direct UEFI F.77 and Legacy BIOS)
echo "Partitioning $TARGET_DISK..."
parted -s "$TARGET_DISK" mklabel msdos
parted -s "$TARGET_DISK" mkpart primary fat32 1MiB 257MiB
parted -s "$TARGET_DISK" set 1 esp on
parted -s "$TARGET_DISK" mkpart primary ext4 257MiB 100%
parted -s "$TARGET_DISK" set 2 boot on
partprobe "$TARGET_DISK" 2>/dev/null || true
udevadm settle --timeout=5 2>/dev/null || sleep 2

if [[ "$TARGET_DISK" =~ [0-9]$ ]]; then
  EFI_PART="${TARGET_DISK}p1"
  ROOT_PART="${TARGET_DISK}p2"
else
  EFI_PART="${TARGET_DISK}1"
  ROOT_PART="${TARGET_DISK}2"
fi

for _ in $(seq 1 20); do
  [[ -b "$EFI_PART" && -b "$ROOT_PART" ]] && break
  partprobe "$TARGET_DISK" 2>/dev/null || true
  sleep 0.25
done

echo "Formatting $EFI_PART (FAT32) and $ROOT_PART (ext4)..."
mkfs.vfat -F 32 -n 5S-EFI "$EFI_PART"
mkfs.ext4 -F -E lazy_itable_init=0,lazy_journal_init=0 -L 5s-root "$ROOT_PART"

mkdir -p "$MOUNT_TARGET"
mount "$ROOT_PART" "$MOUNT_TARGET"

# 4. Extract pre-configured Debian 12 + 5s-browser rootfs
echo "Installing system image from $SQUASHFS_PATH..."
unsquashfs -f -d "$MOUNT_TARGET" "$SQUASHFS_PATH"

mkdir -p "$MOUNT_TARGET/boot/efi"
mount "$EFI_PART" "$MOUNT_TARGET/boot/efi"

# Remove live-only autoinstall hook from installed disk
rm -f "$MOUNT_TARGET/etc/systemd/system/multi-user.target.wants/5s-autoinstall.service"
rm -f "$MOUNT_TARGET/etc/systemd/system/5s-autoinstall.service"

# 5. Write /etc/fstab
cat > "$MOUNT_TARGET/etc/fstab" <<EOF
LABEL=5s-root  /          ext4  defaults,noatime  0  1
LABEL=5S-EFI   /boot/efi  vfat  umask=0077        0  2
EOF

# 6. Install both UEFI (x86_64-efi --removable) and Legacy BIOS (i386-pc) GRUB2 bootloaders
echo "Installing UEFI + Legacy BIOS GRUB2 to $TARGET_DISK..."
mount --bind /dev "$MOUNT_TARGET/dev"
mount --bind /proc "$MOUNT_TARGET/proc"
mount --bind /sys "$MOUNT_TARGET/sys"

# Slim initramfs for internal SATA SSD (drop live-boot, keep SATA/ext4/i915/touchpad/USB HID)
rm -f "$MOUNT_TARGET/etc/initramfs-tools/conf.d/"*live* \
      "$MOUNT_TARGET/usr/share/initramfs-tools/scripts/init-bottom/"*live* 2>/dev/null || true
mkdir -p "$MOUNT_TARGET/etc/initramfs-tools/conf.d" "$MOUNT_TARGET/etc/initramfs-tools/scripts/init-top"
cat > "$MOUNT_TARGET/etc/initramfs-tools/conf.d/5s-fastboot.conf" <<'EOF'
COMPRESS=lz4
COMPRESSLEVEL=1
MODULES=list
EOF
cat > "$MOUNT_TARGET/etc/initramfs-tools/scripts/init-top/00-5s-boot-mark" <<'EOF'
#!/bin/sh
PREREQ=""
prereqs() { echo "$PREREQ"; }
case "${1:-}" in
  prereqs) prereqs; exit 0 ;;
esac
mkdir -p /run
if [ -r /proc/uptime ]; then
  read -r up _ < /proc/uptime
  echo "initramfs_top_uptime=${up}" >> /run/5s-boot-marks
fi
EOF
chmod +x "$MOUNT_TARGET/etc/initramfs-tools/scripts/init-top/00-5s-boot-mark"
if [[ -f "$MOUNT_TARGET/usr/share/initramfs-tools/scripts/init-top/udev" ]]; then
  cp "$MOUNT_TARGET/usr/share/initramfs-tools/scripts/init-top/udev" \
     "$MOUNT_TARGET/etc/initramfs-tools/scripts/init-top/udev"
  sed -i 's/udevadm settle/udevadm settle --timeout=1/g' \
     "$MOUNT_TARGET/etc/initramfs-tools/scripts/init-top/udev"
  sed -i 's/udevadm trigger --type=devices --action=add/udevadm trigger --type=devices --action=add --subsystem-match=pci --subsystem-match=scsi --subsystem-match=block/g' \
     "$MOUNT_TARGET/etc/initramfs-tools/scripts/init-top/udev"
  chmod +x "$MOUNT_TARGET/etc/initramfs-tools/scripts/init-top/udev"
fi
: > "$MOUNT_TARGET/etc/initramfs-tools/modules"
# Keep only what is needed to mount the internal SATA SSD + PS/2 keyboard;
# i915, psmouse, xhci_hcd, and usbhid are loaded in parallel after pivot_root.
for mod in ahci libahci libata sd_mod scsi_mod ext4 crc32c_generic jbd2 mbcache atkbd i8042; do
  echo "$mod" >> "$MOUNT_TARGET/etc/initramfs-tools/modules"
done
mkdir -p "$MOUNT_TARGET/etc/default"
if [[ ! -f "$MOUNT_TARGET/etc/default/intel-microcode" ]]; then
  cat > "$MOUNT_TARGET/etc/default/intel-microcode" <<'EOF'
IUCODE_TOOL_INITRAMFS=yes
EOF
fi
chroot "$MOUNT_TARGET" update-initramfs -u || true

chroot "$MOUNT_TARGET" grub-install --target=i386-pc --recheck "$TARGET_DISK" || true
chroot "$MOUNT_TARGET" grub-install --target=x86_64-efi --efi-directory=/boot/efi --bootloader-id=GRUB --no-nvram || true
chroot "$MOUNT_TARGET" update-grub

SDBOOT_EFI=""
for cand in \
  "$MOUNT_TARGET/opt/5s-browser/boot/systemd-bootx64.efi" \
  "$MOUNT_TARGET/usr/lib/systemd/boot/efi/systemd-bootx64.efi"; do
  if [[ -f "$cand" ]]; then
    SDBOOT_EFI="$cand"
    break
  fi
done
if [[ -z "$SDBOOT_EFI" ]]; then
  echo "ERROR: systemd-bootx64.efi not found on installed target." >&2
  false
fi

SSD_VMLINUZ="$(find "$MOUNT_TARGET/boot" -maxdepth 1 -name 'vmlinuz-*' | sort | tail -n 1)"
SSD_INITRD="$(find "$MOUNT_TARGET/boot" -maxdepth 1 -name 'initrd.img-*' | sort | tail -n 1)"
mkdir -p "$MOUNT_TARGET/boot/efi/EFI/BOOT" "$MOUNT_TARGET/boot/efi/EFI/systemd" "$MOUNT_TARGET/boot/efi/loader/entries"
cp -f "$SDBOOT_EFI" "$MOUNT_TARGET/boot/efi/EFI/BOOT/BOOTX64.EFI"
cp -f "$SDBOOT_EFI" "$MOUNT_TARGET/boot/efi/EFI/systemd/systemd-bootx64.efi"
cp -f "$SSD_VMLINUZ" "$MOUNT_TARGET/boot/efi/vmlinuz"
cp -f "$SSD_INITRD" "$MOUNT_TARGET/boot/efi/initrd.img"

cat > "$MOUNT_TARGET/boot/efi/loader/loader.conf" <<'EOF'
default 5s-browser.conf
timeout 0
editor no
console-mode keep
EOF

cat > "$MOUNT_TARGET/boot/efi/loader/entries/5s-browser-stock.conf" <<'EOF'
title 5s-browser (Stock Debian Kernel Fallback)
linux /vmlinuz
initrd /initrd.img
options root=LABEL=5s-root ro quiet loglevel=3 log_buf_len=4M rd.udev.log_level=3 mitigations=off initcall_blacklist=crb_acpi_driver_init usb-storage.delay_use=0 i915.fastboot=1 vt.global_cursor_default=0 iwlwifi.enable_ini=0 random.trust_cpu=on modprobe.blacklist=r8169,btusb,bluetooth,uvcvideo,pcspkr,hp_accel,lis3lv02d,i2c_i801,at24,intel_rapl_common,intel_rapl_msr,hp_wmi init=/opt/5s-browser/bin/5s-init
EOF

ROOT_PARTUUID=""
if command -v blkid >/dev/null 2>&1; then
  ROOT_PARTUUID="$(blkid -s PARTUUID -o value "$ROOT_PART" 2>/dev/null || true)"
fi

if [[ -f "$MOUNT_TARGET/opt/5s-browser/boot/vmlinuz-5s-fast" && -n "$ROOT_PARTUUID" ]]; then
  echo "Enabling zero-initramfs fast kernel (root=PARTUUID=${ROOT_PARTUUID})..."
  cp -f "$MOUNT_TARGET/opt/5s-browser/boot/vmlinuz-5s-fast" "$MOUNT_TARGET/boot/efi/vmlinuz-fast"
  cat > "$MOUNT_TARGET/boot/efi/loader/entries/5s-browser.conf" <<EOF
title 5s-browser (SSD Fast Zero-Initramfs Kernel)
linux /vmlinuz-fast
options root=PARTUUID=${ROOT_PARTUUID} rw rootwait quiet loglevel=3 log_buf_len=4M mitigations=off usb-storage.delay_use=0 i915.fastboot=1 vt.global_cursor_default=0 iwlwifi.enable_ini=0 random.trust_cpu=on modprobe.blacklist=r8169,btusb,bluetooth,uvcvideo,pcspkr,hp_accel,lis3lv02d,i2c_i801,at24,intel_rapl_common,intel_rapl_msr,hp_wmi init=/opt/5s-browser/bin/5s-init
EOF
else
  cp -f "$MOUNT_TARGET/boot/efi/loader/entries/5s-browser-stock.conf" \
        "$MOUNT_TARGET/boot/efi/loader/entries/5s-browser.conf"
fi

if [[ -d /sys/firmware/efi/efivars ]] && command -v efibootmgr >/dev/null 2>&1; then
  efibootmgr -c -d "$TARGET_DISK" -p 1 -L "5s-browser" -l '\EFI\BOOT\BOOTX64.EFI' >/dev/null 2>&1 || true
fi

umount "$MOUNT_TARGET/sys" "$MOUNT_TARGET/proc" "$MOUNT_TARGET/dev" "$MOUNT_TARGET/boot/efi" "$MOUNT_TARGET"
sync

echo "Installation complete! Remove the USB stick and rebooting into 5s-browser..."
sleep 3
reboot || reboot -f
