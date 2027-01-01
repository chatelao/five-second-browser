#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KERNEL_VERSION="${KERNEL_VERSION:-6.1.197}"
LOCALVERSION="${LOCALVERSION:--5s-fast}"
KERNEL_CONFIG="${KERNEL_CONFIG:-$ROOT_DIR/src/kernel/5s-fast.config}"
WORK_DIR="${FAST_KERNEL_WORK_DIR:-$ROOT_DIR/build/fast-kernel}"
FAST_KERNEL_CACHE_TAR="${FAST_KERNEL_CACHE_TAR:-$WORK_DIR/fast-kernel.tar.lz4}"
FORCE_REBUILD="${FORCE_REBUILD:-0}"

if [[ ! -f "$KERNEL_CONFIG" ]]; then
  echo "ERROR: kernel config fragment not found: $KERNEL_CONFIG" >&2
  exit 1
fi

if [[ "$FORCE_REBUILD" != "1" && -f "$FAST_KERNEL_CACHE_TAR" ]]; then
  echo "[fast-kernel] Cache hit: $FAST_KERNEL_CACHE_TAR (set FORCE_REBUILD=1 to rebuild)"
  exit 0
fi

MAJOR_VER="${KERNEL_VERSION%%.*}"
TARBALL_NAME="linux-${KERNEL_VERSION}.tar.xz"
TARBALL_URL="https://cdn.kernel.org/pub/linux/kernel/v${MAJOR_VER}.x/${TARBALL_NAME}"
SRC_ROOT="$WORK_DIR/src"
KSRC="$SRC_ROOT/linux-${KERNEL_VERSION}"
KBUILD="$WORK_DIR/obj"
STAGE="$WORK_DIR/stage"

mkdir -p "$SRC_ROOT" "$(dirname "$FAST_KERNEL_CACHE_TAR")"

TARBALL_PATH="$SRC_ROOT/$TARBALL_NAME"
if [[ ! -f "$TARBALL_PATH" ]]; then
  echo "[fast-kernel] Downloading $TARBALL_URL..."
  curl -fSL --retry 3 --retry-delay 2 "$TARBALL_URL" -o "${TARBALL_PATH}.tmp"
  mv -f "${TARBALL_PATH}.tmp" "$TARBALL_PATH"
fi

if [[ ! -f "$KSRC/Makefile" ]]; then
  echo "[fast-kernel] Extracting $TARBALL_NAME..."
  rm -rf "$KSRC"
  tar -xf "$TARBALL_PATH" -C "$SRC_ROOT"
fi

rm -rf "$KBUILD" "$STAGE"
mkdir -p "$KBUILD" "$STAGE/opt/5s-browser/boot"

echo "[fast-kernel] Configuring linux-${KERNEL_VERSION}${LOCALVERSION} from allnoconfig + 5s-fast.config..."
make -C "$KSRC" O="$KBUILD" allnoconfig
KCONFIG_CONFIG="$KBUILD/.config" "$KSRC/scripts/kconfig/merge_config.sh" -m -O "$KBUILD" "$KBUILD/.config" "$KERNEL_CONFIG"
make -C "$KSRC" O="$KBUILD" olddefconfig

# Built-in early microcode (fixes TSC_DEADLINE/SRBDS on Broadwell) when the build host has it.
UCODE_FILE="intel-ucode/06-3d-04"
if [[ -f "/lib/firmware/$UCODE_FILE" ]]; then
  echo "[fast-kernel] Embedding built-in microcode $UCODE_FILE"
  "$KSRC/scripts/config" --file "$KBUILD/.config" --set-str EXTRA_FIRMWARE "$UCODE_FILE"
  make -C "$KSRC" O="$KBUILD" olddefconfig
else
  echo "[fast-kernel] WARNING: /lib/firmware/$UCODE_FILE not found; building without built-in microcode" >&2
fi

REQUIRED_SYMBOLS=(
  "CONFIG_64BIT=y"
  "CONFIG_GENERIC_CPU=y"
  "CONFIG_EFI_STUB=y"
  "CONFIG_KERNEL_LZ4=y"
  "CONFIG_SATA_AHCI=y"
  "CONFIG_ATA_PIIX=y"
  "CONFIG_BLK_DEV_SD=y"
  "CONFIG_EXT4_FS=y"
  "CONFIG_DEVTMPFS_MOUNT=y"
  "CONFIG_FB_EFI=y"
  "CONFIG_SERIAL_8250_CONSOLE=y"
  "CONFIG_DRM_I915=m"
  "CONFIG_DRM_VIRTIO_GPU=m"
  "CONFIG_IWLWIFI=m"
  "CONFIG_IWLMVM=m"
  "CONFIG_R8169=m"
  "CONFIG_VIRTIO_NET=m"
  "CONFIG_SND_HDA_INTEL=m"
  "CONFIG_SND_HDA_CODEC_REALTEK=m"
  "CONFIG_SND_HDA_CODEC_HDMI=m"
  "CONFIG_BT_HCIBTUSB=m"
  "CONFIG_BT_INTEL=m"
  "CONFIG_ZRAM=m"
  "CONFIG_USB_XHCI_PCI=m"
  "CONFIG_USB_STORAGE=m"
  "CONFIG_ITCO_WDT=m"
  "CONFIG_SECCOMP_FILTER=y"
  "CONFIG_USER_NS=y"
  "CONFIG_CRYPTO_USER_API_HASH=y"
  "CONFIG_CRYPTO_USER_API_SKCIPHER=y"
  "CONFIG_CRYPTO_CMAC=y"
  "CONFIG_KEY_DH_OPERATIONS=y"
  "CONFIG_IP_MULTICAST=y"
  "CONFIG_PACKET=y"
  "CONFIG_EFIVAR_FS=y"
  "CONFIG_RANDOM_TRUST_CPU=y"
)

MISSING_SYMS=()
for sym in "${REQUIRED_SYMBOLS[@]}"; do
  if ! grep -Fxq "$sym" "$KBUILD/.config"; then
    MISSING_SYMS+=("$sym")
  fi
done
if (( ${#MISSING_SYMS[@]} > 0 )); then
  echo "ERROR: Required kernel config symbol(s) dropped after olddefconfig:" >&2
  for sym in "${MISSING_SYMS[@]}"; do
    key="${sym%%=*}"
    actual="$(grep -E "^(# )?${key}(=| is not set)" "$KBUILD/.config" || echo "<absent>")"
    echo "  expected: $sym | actual: $actual" >&2
  done
  exit 1
fi
echo "[fast-kernel] All ${#REQUIRED_SYMBOLS[@]} required config symbols verified."

JOBS="$(nproc)"
echo "[fast-kernel] Compiling bzImage + modules (-j${JOBS})..."
make -C "$KSRC" O="$KBUILD" -j"$JOBS" \
  LOCALVERSION="$LOCALVERSION" \
  KBUILD_BUILD_USER=5s \
  KBUILD_BUILD_HOST=browser \
  bzImage modules

KREL="$(make -s -C "$KSRC" O="$KBUILD" LOCALVERSION="$LOCALVERSION" kernelrelease)"
echo "[fast-kernel] Built kernelrelease: $KREL"

cp -f "$KBUILD/arch/x86/boot/bzImage" "$STAGE/opt/5s-browser/boot/vmlinuz-5s-fast"
chmod 0644 "$STAGE/opt/5s-browser/boot/vmlinuz-5s-fast"

make -C "$KSRC" O="$KBUILD" INSTALL_MOD_PATH="$STAGE" INSTALL_MOD_STRIP=1 modules_install
rm -rf "$STAGE/lib/modules/$KREL/build" "$STAGE/lib/modules/$KREL/source"
depmod -b "$STAGE" "$KREL"

REQUIRED_MODS=(
  "i915"
  "virtio-gpu"
  "iwlwifi"
  "iwlmvm"
  "snd-hda-intel"
  "snd-hda-codec-realtek"
  "btusb"
  "btintel"
  "zram"
  "r8169"
  "virtio_net"
  "iTCO_wdt"
)

MOD_ROOT="$STAGE/lib/modules/$KREL"
MISSING_MODS=()
for mod in "${REQUIRED_MODS[@]}"; do
  if ! find "$MOD_ROOT" -type f -name "${mod}.ko*" | grep -q .; then
    MISSING_MODS+=("$mod")
  fi
done
if (( ${#MISSING_MODS[@]} > 0 )); then
  echo "ERROR: Missing expected kernel module(s) under $MOD_ROOT:" >&2
  printf '  %s\n' "${MISSING_MODS[@]}" >&2
  exit 1
fi

BZ_BYTES="$(wc -c < "$STAGE/opt/5s-browser/boot/vmlinuz-5s-fast")"
MOD_COUNT="$(find "$MOD_ROOT" -type f -name '*.ko*' | wc -l)"
echo "[fast-kernel] Staging archive: $FAST_KERNEL_CACHE_TAR"
tar --numeric-owner -I "lz4 -1" -cf "${FAST_KERNEL_CACHE_TAR}.tmp" -C "$STAGE" .
mv -f "${FAST_KERNEL_CACHE_TAR}.tmp" "$FAST_KERNEL_CACHE_TAR"

TAR_BYTES="$(wc -c < "$FAST_KERNEL_CACHE_TAR")"
echo "[fast-kernel] Done: bzImage=${BZ_BYTES} bytes, modules=${MOD_COUNT}, archive=${TAR_BYTES} bytes"
