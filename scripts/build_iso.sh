#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

VERSION="${VERSION:-$(tr -d '[:space:]' < "$ROOT_DIR/VERSION")}"
DEB_FILE="$ROOT_DIR/dist/5s-browser_${VERSION}_amd64.deb"
ISO_OUT="$ROOT_DIR/dist/5s-browser-${VERSION}-amd64.iso"
WORK_DIR="$ROOT_DIR/build/iso_work"
ROOTFS="$WORK_DIR/rootfs"
ISO_DIR="$WORK_DIR/iso"

if [[ "${BASE_ROOTFS_ONLY:-0}" != "1" && ! -f "$DEB_FILE" ]]; then
  VERSION="$VERSION" bash "$ROOT_DIR/scripts/build_release.sh"
fi

rm -rf "$WORK_DIR"
mkdir -p "$ROOTFS" "$ISO_DIR/live" "$ISO_DIR/boot/grub"

# shellcheck source=scripts/trim_rootfs.sh
source "$ROOT_DIR/scripts/trim_rootfs.sh"

cleanup_mounts() {
  umount "$ROOTFS/var/cache/apt/archives" 2>/dev/null || true
  umount "$ROOTFS/sys" 2>/dev/null || true
  umount "$ROOTFS/proc" 2>/dev/null || true
  umount "$ROOTFS/dev" 2>/dev/null || true
}
trap cleanup_mounts EXIT

if [[ -n "${BASE_ROOTFS_CACHE_TAR:-}" && -f "$BASE_ROOTFS_CACHE_TAR" ]]; then
  echo "1. Restoring cached base Debian 12 rootfs from $BASE_ROOTFS_CACHE_TAR..."
  tar --numeric-owner -I "lz4 -d" -xf "$BASE_ROOTFS_CACHE_TAR" -C "$ROOTFS"
  mount --bind /dev "$ROOTFS/dev"
  mount --bind /proc "$ROOTFS/proc"
  mount --bind /sys "$ROOTFS/sys"
else
  echo "1. Bootstrapping minimal Debian 12 (bookworm) amd64 rootfs..."
  DEBOOTSTRAP_ARGS=(
    --arch=amd64
    --variant=minbase
    "--include=linux-image-amd64,live-boot,systemd-sysv,grub-pc,grub-pc-bin,grub-efi-amd64-bin,dosfstools,parted,e2fsprogs,squashfs-tools,kmod,udev,python3,lz4,curl,ca-certificates"
  )
  if [[ -n "${DEBOOTSTRAP_CACHE_DIR:-}" ]]; then
    mkdir -p "$DEBOOTSTRAP_CACHE_DIR"
    DEBOOTSTRAP_ARGS+=(--cache-dir="$DEBOOTSTRAP_CACHE_DIR")
  fi
  debootstrap "${DEBOOTSTRAP_ARGS[@]}" bookworm "$ROOTFS" http://deb.debian.org/debian

  configure_dpkg_filters "$ROOTFS"

  cat > "$ROOTFS/etc/apt/sources.list" <<'EOF'
deb http://deb.debian.org/debian bookworm main contrib non-free-firmware
deb http://deb.debian.org/debian-security bookworm-security main contrib non-free-firmware
EOF

  printf '#!/bin/sh\nexit 101\n' > "$ROOTFS/usr/sbin/policy-rc.d"
  chmod +x "$ROOTFS/usr/sbin/policy-rc.d"

  mount --bind /dev "$ROOTFS/dev"
  mount --bind /proc "$ROOTFS/proc"
  mount --bind /sys "$ROOTFS/sys"

  APT_KEEP_OPTS=()
  if [[ -n "${CHROOT_APT_CACHE_DIR:-}" ]]; then
    mkdir -p "$CHROOT_APT_CACHE_DIR/partial" "$ROOTFS/var/cache/apt/archives"
    mount --bind "$CHROOT_APT_CACHE_DIR" "$ROOTFS/var/cache/apt/archives"
    APT_KEEP_OPTS=(-o 'APT::Keep-Downloaded-Packages=true')
  fi

  echo "2. Installing Intel AC-3165 Wi-Fi firmware, Gen8 VA-API driver, iwd, seatd, xwayland, cage, chromium, mpv/disc libs..."
  chroot "$ROOTFS" apt-get update
  DEBIAN_FRONTEND=noninteractive INITRD=No chroot "$ROOTFS" apt-get install -y --no-install-recommends "${APT_KEEP_OPTS[@]}" \
    firmware-iwlwifi bluez intel-microcode iucode-tool wireless-regdb iproute2 i965-va-driver dbus avahi-daemon libnss-mdns iwd dhcpcd-base seatd xwayland cage chromium \
    mpv libdvdnav4 libdvdread8 libbluray2 libaacs0 libbdplus0 eject alsa-utils
  if [[ -f "$ROOTFS/etc/nsswitch.conf" ]] && ! grep -q "mdns4_minimal" "$ROOTFS/etc/nsswitch.conf"; then
    sed -i 's/^hosts:.*/hosts:          files mdns4_minimal [NOTFOUND=return] dns/' "$ROOTFS/etc/nsswitch.conf"
  fi
  if [[ "${ENABLE_LIBDVDCSS:-0}" == "1" ]]; then
    chroot "$ROOTFS" sh -c 'echo "libdvd-pkg libdvd-pkg/first-install note" | debconf-set-selections'
    chroot "$ROOTFS" sh -c 'echo "libdvd-pkg libdvd-pkg/build boolean true" | debconf-set-selections'
    chroot "$ROOTFS" sh -c 'echo "libdvd-pkg libdvd-pkg/post-invoke_hook-install boolean false" | debconf-set-selections'
    DEBIAN_FRONTEND=noninteractive INITRD=No chroot "$ROOTFS" apt-get install -y --no-install-recommends "${APT_KEEP_OPTS[@]}" libdvd-pkg
    DEBIAN_FRONTEND=noninteractive INITRD=No chroot "$ROOTFS" dpkg-reconfigure -f noninteractive libdvd-pkg
    mkdir -p "$ROOTFS/tmp/libdvdcss-keep"
    cp -a "$ROOTFS"/usr/lib/x86_64-linux-gnu/libdvdcss.so.2* "$ROOTFS/tmp/libdvdcss-keep/"
    DEBIAN_FRONTEND=noninteractive INITRD=No chroot "$ROOTFS" apt-get purge -y libdvd-pkg
    DEBIAN_FRONTEND=noninteractive INITRD=No chroot "$ROOTFS" apt-get autoremove -y --purge
    cp -a "$ROOTFS"/tmp/libdvdcss-keep/libdvdcss.so.2* "$ROOTFS/usr/lib/x86_64-linux-gnu/"
    rm -rf "$ROOTFS/tmp/libdvdcss-keep" "$ROOTFS/usr/src/libdvd-pkg"
    chroot "$ROOTFS" ldconfig
    test -f "$ROOTFS/usr/lib/x86_64-linux-gnu/libdvdcss.so.2"
  fi

  if [[ -n "${CHROOT_APT_CACHE_DIR:-}" ]]; then
    umount "$ROOTFS/var/cache/apt/archives" 2>/dev/null || true
    rm -rf "$CHROOT_APT_CACHE_DIR/partial" "$CHROOT_APT_CACHE_DIR/lock"
  fi
  chroot "$ROOTFS" apt-get clean

  if [[ -n "${BASE_ROOTFS_CACHE_TAR:-}" ]]; then
    echo "Saving base rootfs cache to $BASE_ROOTFS_CACHE_TAR..."
    cleanup_mounts
    mkdir -p "$(dirname "$BASE_ROOTFS_CACHE_TAR")"
    tar --numeric-owner -I "lz4 -1" -cf "${BASE_ROOTFS_CACHE_TAR}.tmp" -C "$ROOTFS" .
    mv -f "${BASE_ROOTFS_CACHE_TAR}.tmp" "$BASE_ROOTFS_CACHE_TAR"
    if [[ "${BASE_ROOTFS_ONLY:-0}" == "1" ]]; then
      echo "BASE_ROOTFS_ONLY=1: base rootfs cache warmed successfully."
      exit 0
    fi
    mount --bind /dev "$ROOTFS/dev"
    mount --bind /proc "$ROOTFS/proc"
    mount --bind /sys "$ROOTFS/sys"
  fi
fi

if [[ "${BASE_ROOTFS_ONLY:-0}" == "1" ]]; then
  echo "BASE_ROOTFS_ONLY=1: base rootfs already present."
  exit 0
fi

echo "2b. Installing 5s-browser package..."
cp "$DEB_FILE" "$ROOTFS/tmp/5s-browser.deb"
chroot "$ROOTFS" dpkg -i /tmp/5s-browser.deb
rm -f "$ROOTFS/tmp/5s-browser.deb" "$ROOTFS/usr/sbin/policy-rc.d"
if [[ ! -f "$ROOTFS/opt/5s-browser/boot/systemd-bootx64.efi" ]]; then
  mkdir -p "$ROOTFS/opt/5s-browser/boot"
  if [[ -f /usr/lib/systemd/boot/efi/systemd-bootx64.efi ]]; then
    cp /usr/lib/systemd/boot/efi/systemd-bootx64.efi "$ROOTFS/opt/5s-browser/boot/systemd-bootx64.efi"
  else
    chroot "$ROOTFS" apt-get update
    DEBIAN_FRONTEND=noninteractive INITRD=No chroot "$ROOTFS" apt-get install -y --no-install-recommends systemd-boot-efi
    if [[ -f "$ROOTFS/usr/lib/systemd/boot/efi/systemd-bootx64.efi" ]]; then
      cp "$ROOTFS/usr/lib/systemd/boot/efi/systemd-bootx64.efi" "$ROOTFS/opt/5s-browser/boot/systemd-bootx64.efi"
    fi
  fi
  chmod 0644 "$ROOTFS/opt/5s-browser/boot/systemd-bootx64.efi" 2>/dev/null || true
fi
if [[ -n "${FAST_KERNEL_TAR:-}" && -f "$FAST_KERNEL_TAR" ]]; then
  echo "2c. Installing custom zero-initramfs fast kernel from $FAST_KERNEL_TAR..."
  tar --numeric-owner --keep-directory-symlink -I "lz4 -d" -xf "$FAST_KERNEL_TAR" -C "$ROOTFS"
  for _fmod_dir in "$ROOTFS/lib/modules/"*-5s-fast; do
    if [[ -d "$_fmod_dir" ]]; then
      PATH=/usr/sbin:/usr/bin:/sbin:/bin chroot "$ROOTFS" depmod -a "$(basename "$_fmod_dir")"
    fi
  done
fi
chroot "$ROOTFS" apt-get clean

if ! chroot "$ROOTFS" id -u kiosk >/dev/null 2>&1; then
  chroot "$ROOTFS" useradd -r -m -d /home/kiosk -s /bin/sh kiosk
fi
for grp in video render input audio tty cdrom; do
  if chroot "$ROOTFS" getent group "$grp" >/dev/null 2>&1; then
    chroot "$ROOTFS" usermod -aG "$grp" kiosk || true
  fi
done

echo "5s-browser" > "$ROOTFS/etc/hostname"
rm -f "$ROOTFS/etc/resolv.conf"
cat > "$ROOTFS/etc/resolv.conf" <<'EOF'
nameserver 1.1.1.1
nameserver 8.8.8.8
EOF

mkdir -p "$ROOTFS/etc/iwd"
cat > "$ROOTFS/etc/iwd/main.conf" <<'EOF'
[General]
EnableNetworkConfiguration=true
[Network]
EnableIPv6=false
[Scan]
DisablePeriodicScan=true
EOF

mkdir -p "$ROOTFS/etc/default/grub.d"
cp "$ROOTFS/opt/5s-browser/config/grub-5s.cfg" "$ROOTFS/etc/default/grub.d/5s-browser.cfg"
if [[ -f "$ROOTFS/opt/5s-browser/config/asound-5s.conf" ]]; then
  cp -f "$ROOTFS/opt/5s-browser/config/asound-5s.conf" "$ROOTFS/etc/asound.conf"
fi
cp "$ROOT_DIR/scripts/iso-autoinstall.sh" "$ROOTFS/opt/5s-browser/bin/iso-autoinstall.sh"
chmod 0755 "$ROOTFS/opt/5s-browser/bin/iso-autoinstall.sh"

cat > "$ROOTFS/etc/systemd/system/5s-autoinstall.service" <<'EOF'
[Unit]
Description=5s-browser Unattended USB Installer
After=local-fs.target
Conflicts=getty@tty1.service serial-getty@ttyS0.service
Before=getty@tty1.service serial-getty@ttyS0.service
ConditionKernelCommandLine=5s_autoinstall=1

[Service]
Type=oneshot
ExecStart=/opt/5s-browser/bin/iso-autoinstall.sh
StandardInput=tty
StandardOutput=tty
StandardError=tty
TTYPath=/dev/tty1
TTYReset=yes
TTYVHangup=yes

[Install]
WantedBy=multi-user.target
EOF

mkdir -p "$ROOTFS/etc/systemd/system/multi-user.target.wants"
ln -sf /etc/systemd/system/5s-autoinstall.service \
  "$ROOTFS/etc/systemd/system/multi-user.target.wants/5s-autoinstall.service"

trim_rootfs "$ROOTFS"

if [[ -f "$ROOTFS/etc/initramfs-tools/initramfs.conf" ]]; then
  sed -i 's/^COMPRESS=.*/COMPRESS=lz4/' "$ROOTFS/etc/initramfs-tools/initramfs.conf"
fi

if [[ -f "$ROOTFS/usr/share/initramfs-tools/scripts/init-top/udev" ]]; then
  mkdir -p "$ROOTFS/etc/initramfs-tools/scripts/init-top" "$ROOTFS/etc/initramfs-tools/conf.d"
  cat > "$ROOTFS/etc/initramfs-tools/conf.d/5s-fastboot.conf" <<'EOF'
COMPRESS=lz4
COMPRESSLEVEL=1
EOF
  cp "$ROOTFS/usr/share/initramfs-tools/scripts/init-top/udev" \
     "$ROOTFS/etc/initramfs-tools/scripts/init-top/udev"
  sed -i 's/udevadm settle/udevadm settle --timeout=2/g' \
     "$ROOTFS/etc/initramfs-tools/scripts/init-top/udev"
  chmod +x "$ROOTFS/etc/initramfs-tools/scripts/init-top/udev"
  chroot "$ROOTFS" update-initramfs -u
fi

cleanup_mounts
trap - EXIT

echo "3. Extracting kernel/initrd and building SquashFS..."
VMLINUZ="$(find "$ROOTFS/boot" -maxdepth 1 -name 'vmlinuz-*' | sort | tail -n 1)"
INITRD="$(find "$ROOTFS/boot" -maxdepth 1 -name 'initrd.img-*' | sort | tail -n 1)"
cp "$VMLINUZ" "$ISO_DIR/live/vmlinuz"
cp "$INITRD" "$ISO_DIR/live/initrd.img"

mksquashfs "$ROOTFS" "$ISO_DIR/live/filesystem.squashfs" -comp lz4 -noappend

cat > "$ISO_DIR/boot/grub/grub.cfg" <<'EOF'
set default=0
set timeout=3

menuentry "Install 5s-browser automatically to internal disk (HP Pavilion 3825U)" {
    linux /live/vmlinuz boot=live components loglevel=7 console=ttyS0,115200 console=tty0 modprobe.blacklist=btusb,bluetooth,btintel systemd.mask=bluetooth.service 5s_autoinstall=1
    initrd /live/initrd.img
}
EOF

echo "4. Creating hybrid BIOS/UEFI ISO: $ISO_OUT"
grub-mkrescue -o "$ISO_OUT" "$ISO_DIR"

(
  cd "$ROOT_DIR/dist"
  sha256sum ./*.deb ./*.iso HOWTO.md > SHA256SUMS
)
ls -lh "$ISO_OUT"
