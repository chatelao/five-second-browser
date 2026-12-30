#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

DIST_DIR="$ROOT_DIR/dist"
WORK_DIR="$ROOT_DIR/build/ipxe_work"
IPXE_SRC_DIR="${IPXE_SRC_DIR:-$WORK_DIR/ipxe-src}"
IPXE_REPO="${IPXE_REPO:-https://github.com/ipxe/ipxe.git}"
NETBOOT_SCRIPT_URL="${NETBOOT_SCRIPT_URL:-https://chatelao.github.io/five-second-browser/netboot/boot.ipxe}"
CA_BUNDLE="${CA_BUNDLE:-/etc/ssl/certs/ca-certificates.crt}"
EFI_OUT="$DIST_DIR/5s-browser-ipxe.efi"
IMG_RAW="$WORK_DIR/5s-browser-ipxe-usb-amd64.img"
IMG_XZ="$DIST_DIR/5s-browser-ipxe-usb-amd64.img.xz"
FAT_IMG="$WORK_DIR/esp.fat32"
IMG_SIZE_MB="${IPXE_IMG_SIZE_MB:-64}"

mkdir -p "$DIST_DIR" "$WORK_DIR"

EMBED_IPXE="$WORK_DIR/embed.ipxe"
cat > "$EMBED_IPXE" <<EOF
#!ipxe
echo
echo === 5s-browser iPXE Netboot ===
echo Boot URL: ${NETBOOT_SCRIPT_URL}
echo

:retry_dhcp
echo Requesting DHCP lease...
dhcp || goto dhcp_fail
echo IP: \${net0/ip}  GW: \${net0/gateway}  DNS: \${net0/dns}
echo Loading latest effective boot script...
chain ${NETBOOT_SCRIPT_URL} || goto boot_fail

:dhcp_fail
echo DHCP failed. Retrying in 5s (press Ctrl-B for iPXE shell)...
sleep 5
goto retry_dhcp

:boot_fail
echo Failed to load ${NETBOOT_SCRIPT_URL}
echo Dropping to iPXE shell...
shell
EOF

if [[ -n "${IPXE_EFI:-}" && -f "$IPXE_EFI" ]]; then
  echo "1. Reusing prebuilt iPXE EFI binary: $IPXE_EFI"
  cp -f "$IPXE_EFI" "$EFI_OUT"
else
  echo "1. Preparing iPXE source in $IPXE_SRC_DIR..."
  if [[ ! -d "$IPXE_SRC_DIR/.git" ]]; then
    mkdir -p "$(dirname "$IPXE_SRC_DIR")"
    git clone --depth 1 "$IPXE_REPO" "$IPXE_SRC_DIR"
  fi

  mkdir -p "$IPXE_SRC_DIR/src/config/local"
  cat > "$IPXE_SRC_DIR/src/config/local/general.h" <<'EOF'
#define DOWNLOAD_PROTO_HTTPS
#define IMAGE_TRUST_CMD
#define CONSOLE_CMD
#define PING_CMD
EOF

  MAKE_ARGS=(
    -C "$IPXE_SRC_DIR/src"
    -j"$(nproc)"
    "EMBED=$EMBED_IPXE"
    bin-x86_64-efi/ipxe.efi
  )
  if [[ -f "$CA_BUNDLE" ]]; then
    MAKE_ARGS+=("TRUST=$CA_BUNDLE")
  fi

  echo "2. Building HTTPS-enabled bin-x86_64-efi/ipxe.efi..."
  make "${MAKE_ARGS[@]}"
  cp -f "$IPXE_SRC_DIR/src/bin-x86_64-efi/ipxe.efi" "$EFI_OUT"
  if [[ -n "${IPXE_EFI:-}" ]]; then
    mkdir -p "$(dirname "$IPXE_EFI")"
    cp -f "$EFI_OUT" "$IPXE_EFI"
  fi
fi

echo "3. Building ${IMG_SIZE_MB}MB UEFI FAT32 USB image (label: 5S-IPXE-EFI)..."
ESP_SIZE_MB=$(( IMG_SIZE_MB - 1 ))
rm -f "$FAT_IMG" "$IMG_RAW"
truncate -s "${ESP_SIZE_MB}M" "$FAT_IMG"
mkfs.vfat -F 32 -n 5S-IPXE-EFI "$FAT_IMG" >/dev/null

mmd -i "$FAT_IMG" ::/EFI ::/EFI/BOOT ::/logs ::/logs/current
mcopy -i "$FAT_IMG" "$EFI_OUT" ::/EFI/BOOT/BOOTX64.EFI

WIFI_TMPL="$WORK_DIR/wifi.txt"
cat > "$WIFI_TMPL" <<'EOF'
# 5s-browser iPXE USB Configuration & Logs (FAT32 partition: 5S-IPXE-EFI)
# Logs from booted sessions are automatically written to /logs/current/
# Uncomment and fill in SSID and PASSWORD below to auto-connect Wi-Fi after netboot:
#SSID=YourWiFiName
#PASSWORD=YourWiFiPassword
#
# Optional feature toggles (true/false, 1/0, yes/no, on/off; default: true):
#ENABLE_MEDIA=true
#ENABLE_DISCOVER=false
#ENABLE_GMAIL=true
#ENABLE_YOUTUBE=true
#ENABLE_DISC=true
EOF
mcopy -i "$FAT_IMG" "$WIFI_TMPL" ::/wifi.txt

truncate -s "${IMG_SIZE_MB}M" "$IMG_RAW"
parted -s "$IMG_RAW" mklabel msdos
parted -s "$IMG_RAW" mkpart primary fat32 1MiB 100%
parted -s "$IMG_RAW" set 1 esp on
dd if="$FAT_IMG" of="$IMG_RAW" bs=1M seek=1 conv=notrunc status=none

echo "4. Compressing iPXE USB image with xz..."
xz -T0 -2 -c "$IMG_RAW" > "$IMG_XZ"
rm -f "$IMG_RAW" "$FAT_IMG"

ls -lh "$EFI_OUT" "$IMG_XZ"
