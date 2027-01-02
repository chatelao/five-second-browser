#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KERNEL_VERSION="${KERNEL_VERSION:-6.1.197}"
KERNEL_SHA256="${KERNEL_SHA256:-bd44769b914564ff33dce472b8fd265b93fa30b88d4ddbc39d4a7c9275cbab27}"
LOCALVERSION="${LOCALVERSION:--5s-fast}"
KERNEL_CONFIG="${KERNEL_CONFIG:-$ROOT_DIR/src/kernel/5s-fast.config}"
FIRMWARE_DIR="${KERNEL_FIRMWARE_DIR:-$ROOT_DIR/src/kernel/firmware}"
UCODE_REL="intel-ucode/06-3d-04"
UCODE_PATH="$FIRMWARE_DIR/$UCODE_REL"
WORK_DIR="${FAST_KERNEL_WORK_DIR:-$ROOT_DIR/build/fast-kernel}"
FAST_KERNEL_CACHE_TAR="${FAST_KERNEL_CACHE_TAR:-$WORK_DIR/fast-kernel.tar.lz4}"
CACHE_KEY_FILE="${FAST_KERNEL_CACHE_TAR}.key"
FORCE_REBUILD="${FORCE_REBUILD:-0}"

if [[ ! -f "$KERNEL_CONFIG" ]]; then
  echo "ERROR: kernel config fragment not found: $KERNEL_CONFIG" >&2
  exit 1
fi

if [[ ! -f "$UCODE_PATH" ]]; then
  echo "ERROR: vendored Broadwell microcode not found: $UCODE_PATH" >&2
  exit 1
fi

BUILD_KEY="$(
  {
    printf 'KERNEL_VERSION=%s\nLOCALVERSION=%s\n' "$KERNEL_VERSION" "$LOCALVERSION"
    sha256sum "$0" "$KERNEL_CONFIG" "$UCODE_PATH"
  } | sha256sum | awk '{print $1}'
)"

if [[ "$FORCE_REBUILD" != "1" && -f "$FAST_KERNEL_CACHE_TAR" && -f "$CACHE_KEY_FILE" ]] && \
   [[ "$(< "$CACHE_KEY_FILE")" == "$BUILD_KEY" ]]; then
  echo "[fast-kernel] Cache hit (key=${BUILD_KEY:0:12}): $FAST_KERNEL_CACHE_TAR"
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

if [[ "$KERNEL_VERSION" == "6.1.197" || -n "${KERNEL_SHA256:-}" ]]; then
  ACTUAL_SHA="$(sha256sum "$TARBALL_PATH" | awk '{print $1}')"
  if [[ "$ACTUAL_SHA" != "$KERNEL_SHA256" ]]; then
    echo "ERROR: SHA-256 mismatch for $TARBALL_PATH" >&2
    echo "  expected: $KERNEL_SHA256" >&2
    echo "  actual:   $ACTUAL_SHA" >&2
    exit 1
  fi
  echo "[fast-kernel] Verified $TARBALL_NAME SHA-256 (${ACTUAL_SHA:0:12}...)."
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

echo "[fast-kernel] Embedding vendored early microcode $UCODE_REL from $FIRMWARE_DIR..."
"$KSRC/scripts/config" --file "$KBUILD/.config" \
  --set-str EXTRA_FIRMWARE "$UCODE_REL" \
  --set-str EXTRA_FIRMWARE_DIR "$FIRMWARE_DIR"
make -C "$KSRC" O="$KBUILD" olddefconfig

REQUIRED_SYMBOLS=(
  "CONFIG_64BIT=y"
  "CONFIG_NR_CPUS=4"
  "CONFIG_GENERIC_CPU=y"
  "CONFIG_CPU_FREQ_DEFAULT_GOV_PERFORMANCE=y"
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
  "CONFIG_CFG80211_CERTIFICATION_ONUS=y"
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
  "CONFIG_CGROUP_SCHED=y"
  "CONFIG_BLK_CGROUP=y"
  "CONFIG_CGROUP_WRITEBACK=y"
  "CONFIG_LRU_GEN=y"
  "CONFIG_LRU_GEN_ENABLED=y"
  "CONFIG_PSI=y"
  "CONFIG_BPF_UNPRIV_DEFAULT_OFF=y"
  "CONFIG_TCP_CONG_BBR=y"
  "CONFIG_DEFAULT_BBR=y"
  "CONFIG_NET_SCH_FQ=y"
  "CONFIG_NET_SCH_DEFAULT=y"
  "CONFIG_DEFAULT_FQ=y"
  "CONFIG_CRYPTO_SHA1_SSSE3=y"
  "CONFIG_CRYPTO_SHA256_SSSE3=y"
  "CONFIG_CRYPTO_SHA512_SSSE3=y"
  "CONFIG_CRYPTO_USER_API_HASH=y"
  "CONFIG_CRYPTO_USER_API_SKCIPHER=y"
  "CONFIG_CRYPTO_CMAC=y"
  "CONFIG_KEY_DH_OPERATIONS=y"
  "CONFIG_IP_MULTICAST=y"
  "CONFIG_PACKET=y"
  "CONFIG_EFIVAR_FS=y"
  "CONFIG_ACPI_FPDT=y"
  "CONFIG_RANDOM_TRUST_CPU=y"
  "CONFIG_MICROCODE_INTEL=y"
  "CONFIG_EXTRA_FIRMWARE=\"$UCODE_REL\""
)

FORBIDDEN_SYMBOLS=(
  "CONFIG_CFG80211_REQUIRE_SIGNED_REGDB"
  "CONFIG_CFG80211_WEXT"
  "CONFIG_IOSCHED_BFQ"
  "CONFIG_ATA_GENERIC"
  "CONFIG_USB_EHCI_HCD"
  "CONFIG_USB_EHCI_PCI"
  "CONFIG_INTEL_MEI"
  "CONFIG_INTEL_MEI_ME"
  "CONFIG_MEDIA_CEC_SUPPORT"
  "CONFIG_DRM_SIMPLEDRM"
)

MISSING_SYMS=()
for sym in "${REQUIRED_SYMBOLS[@]}"; do
  if ! grep -Fxq "$sym" "$KBUILD/.config"; then
    MISSING_SYMS+=("$sym")
  fi
done

ENABLED_FORBIDDEN=()
for key in "${FORBIDDEN_SYMBOLS[@]}"; do
  if grep -Eq "^${key}=(y|m)$" "$KBUILD/.config"; then
    ENABLED_FORBIDDEN+=("$key")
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

if (( ${#ENABLED_FORBIDDEN[@]} > 0 )); then
  echo "ERROR: Forbidden kernel config symbol(s) enabled after olddefconfig:" >&2
  for key in "${ENABLED_FORBIDDEN[@]}"; do
    echo "  unexpected: $(grep -E "^${key}=" "$KBUILD/.config")" >&2
  done
  exit 1
fi
echo "[fast-kernel] All ${#REQUIRED_SYMBOLS[@]} required and ${#FORBIDDEN_SYMBOLS[@]} forbidden config assertions verified."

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
echo "[fast-kernel] Staging archive: $FAST_KERNEL_CACHE_TAR (key=${BUILD_KEY:0:12})"
tar --numeric-owner -I "lz4 -1" -cf "${FAST_KERNEL_CACHE_TAR}.tmp" -C "$STAGE" .
mv -f "${FAST_KERNEL_CACHE_TAR}.tmp" "$FAST_KERNEL_CACHE_TAR"
printf '%s\n' "$BUILD_KEY" > "$CACHE_KEY_FILE"

TAR_BYTES="$(wc -c < "$FAST_KERNEL_CACHE_TAR")"
echo "[fast-kernel] Done: bzImage=${BZ_BYTES} bytes, modules=${MOD_COUNT}, archive=${TAR_BYTES} bytes"
