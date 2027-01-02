#!/usr/bin/env bash
set -euo pipefail

STATE_DIR="${STATE_DIR:-/var/cache/5s}"
PROXY_URL="${PROXY_URL:-http://127.0.0.1:8555}"
MOCK_MODE="${MOCK_MODE:-0}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --state-dir)
      STATE_DIR="$2"
      shift 2
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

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
  sync_usb_logs() { :; }
fi

log_msg() {
  echo "$*"
  echo "<6>$*" > /dev/kmsg 2>/dev/null || true
  usb_log "apps" "$*"
}

mkdir -p "$STATE_DIR/chromium_cache" "$STATE_DIR/chromium_profile" "$STATE_DIR/logs"

if [[ "$MOCK_MODE" == "1" ]]; then
  for _ in $(seq 1 150); do
    if curl -fsS -m 1 "${PROXY_URL}/__5s__/status" >/dev/null 2>&1; then
      break
    fi
    sleep 0.02
  done
  curl -fsS -m 2 "${PROXY_URL}/app" > "$STATE_DIR/browser_app.html"
  python3 -c 'import time; print(int(time.monotonic()*1000))' > "$STATE_DIR/browser_ready.ts"
  usb_log "apps" "MOCK_MODE=1 browser_app.html fetched from ${PROXY_URL}/app"
  while true; do
    sleep 1
  done
fi

PROXY_READY="async"
log_msg "5s-browser: proxy_ready=${PROXY_READY}, preparing Wayland & DRM..."

if [[ ! -e /dev/dri/card0 && ! -e /dev/dri/card1 && ! -e /sys/module/i915 ]] && command -v modprobe >/dev/null 2>&1; then
  modprobe i915 >/dev/null 2>&1 &
fi

EXT_DIR=""
for _ext_cand in "/opt/5s-browser/ext" "$SCRIPT_DIR/../ext"; do
  if [[ -f "${_ext_cand}/manifest.json" ]]; then
    EXT_DIR="$_ext_cand"
    break
  fi
done

BASE_CHROMIUM_FLAGS=(
  "--kiosk"
  "--start-fullscreen"
  "--no-first-run"
  "--no-default-browser-check"
  "--disable-vulkan"
  "--enable-logging=stderr"
  "--log-level=2"
  "--no-crash-upload"
  "--disable-breakpad"
  "--disable-crash-reporter"
  "--renderer-process-limit=2"
  "--process-per-site"
  "--js-flags=--max-old-space-size=768"
  "--v8-cache-options=code"
  "--password-store=basic"
  "--use-mock-keychain"
  "--alsa-output-device=default"
  "--disable-notifications"
  "--disable-component-update"
  "--disable-sync"
  "--disable-translate"
  "--disable-background-networking"
  "--disable-default-apps"
  "--disable-client-side-phishing-detection"
  "--disable-domain-reliability"
  "--no-pings"
  "--disable-speech-api"
  "--no-service-autorun"
  "--disable-hang-monitor"
  "--disable-ipc-flooding-protection"
  "--disable-prompt-on-repost"
  "--metrics-recording-only"
  "--disable-renderer-backgrounding"
  "--disable-backgrounding-occluded-windows"
  "--disable-features=Vulkan,Translate,OptimizationHints,MediaRouter,DialMediaRouteProvider,BackForwardCache,SpareRendererForSitePerProcess,CalculateNativeWinOcclusion,AutofillServerCommunication,CertificateTransparencyComponentUpdater"
)

if [[ -n "$EXT_DIR" ]]; then
  BASE_CHROMIUM_FLAGS+=("--disable-extensions-except=${EXT_DIR}" "--load-extension=${EXT_DIR}")
  log_msg "5s-browser: loading appliance extension from ${EXT_DIR}"
else
  BASE_CHROMIUM_FLAGS+=("--disable-extensions")
fi

# Load KEYBOARD_LAYOUT, TIMEZONE, DEBUG_TTY from wifi.txt if present
DEBUG_VT_SWITCH=0
if [[ -r /proc/cmdline ]]; then
  _cmdline="$(< /proc/cmdline)"
  case " ${_cmdline,,} " in
    *" 5s.debug=1 "*) DEBUG_VT_SWITCH=1 ;;
  esac
fi
for _cfg_cand in "$STATE_DIR/wifi.txt" "/boot/efi/wifi.txt" "/boot/efi/WIFI.TXT"; do
  if [[ -f "$_cfg_cand" ]]; then
    while IFS= read -r _raw_ln || [[ -n "$_raw_ln" ]]; do
      _ln="${_raw_ln//$'\r'/}"
      [[ -z "$_ln" || "$_ln" == \#* || "$_ln" != *=* ]] && continue
      _k="${_ln%%=*}"
      _v="${_ln#*=}"
      _k="${_k#"${_k%%[![:space:]]*}"}"
      _k="${_k%"${_k##*[![:space:]]}"}"
      _k="${_k^^}"
      _v="${_v#"${_v%%[![:space:]]*}"}"
      _v="${_v%"${_v##*[![:space:]]}"}"
      _v="${_v#\"}"
      _v="${_v%\"}"
      case "$_k" in
        KEYBOARD_LAYOUT)
          if [[ -n "$_v" ]]; then
            export XKB_DEFAULT_LAYOUT="$_v"
          fi
          ;;
        KEYBOARD_VARIANT)
          export XKB_DEFAULT_VARIANT="$_v"
          ;;
        TIMEZONE)
          if [[ -n "$_v" ]]; then
            export TZ="$_v"
          fi
          ;;
        DEBUG_TTY)
          case "${_v,,}" in
            1|true|yes|on) DEBUG_VT_SWITCH=1 ;;
          esac
          ;;
      esac
    done < "$_cfg_cand"
    break
  fi
done

export XKB_DEFAULT_LAYOUT="${XKB_DEFAULT_LAYOUT:-ch}"
export XKB_DEFAULT_VARIANT="${XKB_DEFAULT_VARIANT:-}"
export XDG_VTNR="${XDG_VTNR:-1}"
export WLR_LIBINPUT_NO_DEVICES="${WLR_LIBINPUT_NO_DEVICES:-1}"
export WLR_RENDERER_ALLOW_SOFTWARE="${WLR_RENDERER_ALLOW_SOFTWARE:-1}"
export WLR_DRM_NO_ATOMIC="${WLR_DRM_NO_ATOMIC:-1}"

RUN_USER=""
RUN_UID=""
RUN_GID=""
SEATD_PID=""
DEFAULT_LIBSEAT_BACKEND="builtin"

lookup_user_passwd() {
  local target="$1"
  local line u _p uid gid _g home _sh
  while IFS=: read -r u _p uid gid _g home _sh; do
    if [[ "$u" == "$target" ]]; then
      RUN_USER="$u"
      RUN_UID="$uid"
      RUN_GID="$gid"
      HOME_DIR="${home:-/home/$u}"
      return 0
    fi
  done < /etc/passwd
  return 1
}

if [[ "$EUID" -eq 0 ]]; then
  if lookup_user_passwd "kiosk" || lookup_user_passwd "nobody"; then
    export HOME="${HOME_DIR:-/home/$RUN_USER}"
    export XDG_RUNTIME_DIR="/run/user/${RUN_UID}"
    mkdir -p "$XDG_RUNTIME_DIR" "$HOME/.pki/nssdb" /tmp /tmp/.X11-unix
    chmod 1777 /tmp /tmp/.X11-unix
    chown "${RUN_UID}:${RUN_GID}" "$XDG_RUNTIME_DIR"
    chmod 0700 "$XDG_RUNTIME_DIR"
    mkdir -p "$STATE_DIR/profiles"
    _own_stamp="$STATE_DIR/.ownership_ok"
    _want_own="${RUN_UID}:${RUN_GID}"
    if [[ ! -f "$_own_stamp" || "$(< "$_own_stamp")" != "$_want_own" ]]; then
      if [[ "$(stat -c %u "$STATE_DIR" 2>/dev/null || echo -1)" != "$RUN_UID" ]]; then
        chown "${RUN_UID}:${RUN_GID}" "$STATE_DIR" 2>/dev/null || true
      fi
      for _dir in "$HOME" "$STATE_DIR/chromium_cache" "$STATE_DIR/chromium_profile" "$STATE_DIR/profiles"; do
        if [[ "$(stat -c %u "$_dir" 2>/dev/null || echo -1)" != "$RUN_UID" ]]; then
          chown -R "${RUN_UID}:${RUN_GID}" "$_dir"
        fi
      done
      printf '%s\n' "$_want_own" > "$_own_stamp" 2>/dev/null || true
    fi
  else
    export HOME="${HOME:-/root}"
    export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/0}"
    mkdir -p "$XDG_RUNTIME_DIR" "$HOME"
    chmod 0700 "$XDG_RUNTIME_DIR"
    BASE_CHROMIUM_FLAGS+=("--no-sandbox" "--test-type")
  fi

  if command -v seatd >/dev/null 2>&1; then
    rm -f /run/seatd.sock
    SEATD_GROUP="video"
    if [[ "$RUN_USER" == "nobody" ]] || ! grep -q '^video:' /etc/group 2>/dev/null; then
      SEATD_GROUP="${RUN_USER:-root}"
    fi
    seatd -g "$SEATD_GROUP" >"$STATE_DIR/logs/seatd.log" 2>&1 &
    SEATD_PID=$!
    for _ in $(seq 1 200); do
      [[ -S /run/seatd.sock ]] && break
      sleep 0.005
    done
    DEFAULT_LIBSEAT_BACKEND="seatd"
  fi
else
  export HOME="${HOME:-/tmp}"
  export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/${EUID}}"
  mkdir -p "$XDG_RUNTIME_DIR" "$HOME"
  chmod 0700 "$XDG_RUNTIME_DIR"
fi

export LIBSEAT_BACKEND="${LIBSEAT_BACKEND:-$DEFAULT_LIBSEAT_BACKEND}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=${XDG_RUNTIME_DIR}/bus}"

if command -v dbus-daemon >/dev/null 2>&1 && [[ ! -S "${XDG_RUNTIME_DIR}/bus" ]]; then
  if [[ "$EUID" -eq 0 && -n "$RUN_UID" ]] && command -v setpriv >/dev/null 2>&1; then
    setpriv --reuid="$RUN_UID" --regid="$RUN_GID" --init-groups \
      dbus-daemon --session --address="unix:path=${XDG_RUNTIME_DIR}/bus" --fork --nopidfile 2>/dev/null || true
  else
    dbus-daemon --session --address="unix:path=${XDG_RUNTIME_DIR}/bus" --fork --nopidfile 2>/dev/null || true
  fi
fi

if [[ ! -e /dev/dri/card0 && ! -e /dev/dri/card1 ]] && command -v modprobe >/dev/null 2>&1; then
  log_msg "5s-browser: waiting for i915 (loaded early by 5s-init)..."
  for _ in $(seq 1 25); do
    [[ -e /dev/dri/card0 || -e /dev/dri/card1 ]] && break
    sleep 0.02
  done
  if [[ ! -e /dev/dri/card0 && ! -e /dev/dri/card1 ]]; then
    log_msg "5s-browser: running modprobe i915..."
    modprobe i915 2>&1 | while IFS= read -r line; do log_msg "modprobe i915: $line"; done || true
  fi
fi

for _ in $(seq 1 200); do
  if [[ -e /dev/dri/card0 || -e /dev/dri/card1 ]]; then
    break
  fi
  sleep 0.05
done

# Wait for i915drmfb (/dev/fb0) and fbcon console switch to finish before Cage claims VT1.
if [[ -e /sys/module/i915 ]]; then
  for _ in $(seq 1 50); do
    if [[ ( ! -r /sys/module/i915/initstate || "$(< /sys/module/i915/initstate)" == "live" ) && -e /dev/fb0 ]]; then
      break
    fi
    sleep 0.02
  done
fi

# Mesa/libEGL opens /dev/dri/renderD* directly inside the kiosk process (not via seatd).
# If udev created renderD* as root:render 0660 before/without kiosk having render access,
# EGL initialization fails with "Permission denied" and Cage renders a black screen.
if [[ "$EUID" -eq 0 && -n "$RUN_GID" ]]; then
  for _rn in /dev/dri/renderD*; do
    [[ -e "$_rn" ]] || continue
    chgrp "$RUN_GID" "$_rn" 2>/dev/null || true
    chmod 0666 "$_rn" 2>/dev/null || chmod g+rw "$_rn" 2>/dev/null || true
  done
fi

dump_debug_log() {
  local reason="${1:-snapshot}"
  local local_log="$STATE_DIR/debug.log"

  {
    echo "=== 5s-browser debug (${reason}) ==="
    echo "uptime: $(cat /proc/uptime 2>/dev/null || true)"
    echo "uname: $(uname -a 2>/dev/null || true)"
    echo "full_logs: /boot/efi/logs/current/"
    echo "--- proxy status ---"
    curl -fsS -m 1 "${PROXY_URL}/__5s__/status" 2>&1 || echo "(proxy unreachable)"
    echo ""
    echo "--- devices (/dev/dri, /dev/input, /dev/fb*, /dev/sr*) ---"
    ls -la /dev/dri /dev/input /dev/fb* /dev/sr* 2>&1 || true
    echo "--- processes ---"
    ps -eo pid,ppid,stat,comm,args 2>&1 || ps 2>&1 || true
    if [[ -f "$STATE_DIR/logs/seatd.log" ]]; then
      echo "--- seatd.log (last 40 lines) ---"
      tail -n 40 "$STATE_DIR/logs/seatd.log" 2>&1 || true
    fi
    echo "--- dmesg (last 80 lines) ---"
    dmesg 2>/dev/null | tail -n 80 || true
  } > "$local_log" 2>&1 || true

  cp -f "$local_log" "$STATE_DIR/logs/debug.log" 2>/dev/null || true
  sync_usb_logs
}

DRI_NODES=""
for _d in /dev/dri/card*; do
  [[ -e "$_d" ]] && DRI_NODES+="${_d} "
done
FB_NODES=""
for _f in /dev/fb*; do
  [[ -e "$_f" ]] && FB_NODES+="${_f} "
done
log_msg "5s-browser: starting Cage + Chromium (user=${RUN_USER:-unknown} backend=${LIBSEAT_BACKEND} dri=[${DRI_NODES:-none}] fb=[${FB_NODES:-none}] proxy=${PROXY_URL}/app)..."

CHROMIUM_BIN="/usr/bin/chromium"
if [[ -x /usr/lib/chromium/chromium ]]; then
  CHROMIUM_BIN="/usr/lib/chromium/chromium"
fi

run_cage_tier() {
  local tier="$1"
  shift
  local cage_log="/run/5s-cage-${tier}.log"
  if [[ ! -w /run ]]; then
    cage_log="$STATE_DIR/logs/cage-${tier}.log"
  fi
  local tier_flags=("${BASE_CHROMIUM_FLAGS[@]}" "$@")
  local cage_flags=(-d)
  if [[ "$DEBUG_VT_SWITCH" == "1" ]]; then
    cage_flags+=(-s)
  fi

  if [[ -r /proc/uptime && -w /run ]]; then
    read -r _up _ < /proc/uptime || _up="0.00"
    echo "cage_launch_${tier}_uptime=${_up}" >> /run/5s-boot-marks 2>/dev/null || true
  fi
  log_msg "5s-browser: launching tier '${tier}' (${CHROMIUM_BIN}) -> ${cage_log}"

  # shellcheck disable=SC2016
  local wrapper='
    state_dir="$1"
    proxy_url="$2"
    bin="$3"
    shift 3
    while true; do
      prof_id="p1"
      if [ -f "$state_dir/active_profile" ]; then
        prof_id=$(tr -d "[:space:]" < "$state_dir/active_profile" 2>/dev/null || echo "p1")
      fi
      case "$prof_id" in
        p1|p2|p3|p4|p5) ;;
        *) prof_id="p1" ;;
      esac
      if [ "$prof_id" = "p1" ]; then
        prof_dir="$state_dir/chromium_profile"
        cache_dir="$state_dir/chromium_cache"
      else
        prof_dir="$state_dir/profiles/$prof_id/chromium_profile"
        cache_dir="$state_dir/profiles/$prof_id/chromium_cache"
      fi
      mkdir -p "$prof_dir" "$cache_dir"
      rm -f "$prof_dir/Singleton"* 2>/dev/null || true
      if [ ! -f "$state_dir/profile_switch_requested" ]; then
        rm -f "$prof_dir/Default/Sessions/Session_"* "$prof_dir/Default/Sessions/Tabs_"* 2>/dev/null || true
      fi
      rm -f "$state_dir/profile_switch_requested"
      if [ -r /proc/uptime ] && [ -w /run/5s-boot-marks ]; then
        read -r _cup _ < /proc/uptime || _cup="0.00"
        echo "chromium_exec_uptime=${_cup}" >> /run/5s-boot-marks 2>/dev/null || true
      fi
      "$bin" "$@" "--user-data-dir=$prof_dir" "--disk-cache-dir=$cache_dir" "${proxy_url}/app" &
      cpid=$!
      echo "$cpid" > "$state_dir/chromium_pid"
      (
        sleep 4
        http_kb=$(du -sk "$cache_dir" 2>/dev/null | awk '{print $1}' || echo 0)
        code_kb=$(du -sk "$prof_dir/Default/Code Cache" 2>/dev/null | awk '{print $1}' || echo 0)
        code_n=$(find "$prof_dir/Default/Code Cache" -type f 2>/dev/null | wc -l || echo 0)
        echo "5s-browser: chromium cache stats: http_cache=${http_kb}KB code_cache=${code_kb}KB (${code_n} files)" >> "$state_dir/logs/apps.log" 2>/dev/null || true
      ) >/dev/null 2>&1 &
      wait "$cpid"
      rc=$?
      rm -f "$state_dir/chromium_pid"
      if [ -f "$state_dir/profile_switch_requested" ]; then
        rm -f "$state_dir/profile_switch_requested"
        echo "5s-browser: switching family profile..." >&2
        continue
      fi
      echo "5s-browser: chromium exited with code $rc" >&2
      exit "$rc"
    done
  '

  local extra_env=("WLR_DRM_NO_ATOMIC=1" "WLR_DRM_NO_MODIFIERS=1")

  set +e
  if [[ "$EUID" -eq 0 && -n "$RUN_UID" ]] && command -v setpriv >/dev/null 2>&1; then
    env "${extra_env[@]}" setpriv --reuid="$RUN_UID" --regid="$RUN_GID" --init-groups \
      /usr/bin/cage "${cage_flags[@]}" -- /bin/sh -c "$wrapper" _ "$STATE_DIR" "$PROXY_URL" "$CHROMIUM_BIN" "${tier_flags[@]}" >"$cage_log" 2>&1 &
  else
    env "${extra_env[@]}" /usr/bin/cage "${cage_flags[@]}" -- /bin/sh -c "$wrapper" _ "$STATE_DIR" "$PROXY_URL" "$CHROMIUM_BIN" "${tier_flags[@]}" >"$cage_log" 2>&1 &
  fi
  CAGE_PID=$!

  local stall_timeout="${STALL_TIMEOUT_SEC:-10}"
  (
    # Defer USB log/debug flush until +stall_timeout; detect dead Chromium OR stalled first-app-served (dark screen)
    sleep "$stall_timeout"
    if kill -0 "$CAGE_PID" 2>/dev/null; then
      if ! pidof chromium >/dev/null 2>&1; then
        log_msg "5s-browser: watchdog: chromium not running after ${stall_timeout}s (${tier}); last log lines:"
        while IFS= read -r line; do
          log_msg "  [cage:${tier}] $line"
        done < <(tail -n 20 "$cage_log" 2>/dev/null || true)
        dump_debug_log "${stall_timeout}s-dead-${tier}"
        if [[ "$tier" != "x11-software" ]]; then
          log_msg "5s-browser: watchdog: stopping tier '${tier}' to trigger fallback"
          kill "$CAGE_PID" 2>/dev/null || true
        fi
      elif [[ -f /run/5s-boot-marks && ! -f /run/5s-first-app-served ]]; then
        log_msg "5s-browser: watchdog: /app not loaded after ${stall_timeout}s (${tier}); last log lines:"
        while IFS= read -r line; do
          log_msg "  [cage:${tier}] $line"
        done < <(tail -n 20 "$cage_log" 2>/dev/null || true)
        dump_debug_log "${stall_timeout}s-stalled-${tier}"
        if [[ "$tier" != "x11-software" ]]; then
          log_msg "5s-browser: watchdog: killing stalled tier '${tier}' to trigger fallback"
          kill "$CAGE_PID" 2>/dev/null || true
        fi
      fi
    fi
  ) >/dev/null 2>&1 &
  WATCHDOG_PID=$!

  local t_start
  t_start="$(date +%s)"
  wait "$CAGE_PID"
  RC=$?
  local t_end
  t_end="$(date +%s)"
  ELAPSED=$(( t_end - t_start ))

  kill "$WATCHDOG_PID" 2>/dev/null || true
  wait "$WATCHDOG_PID" 2>/dev/null || true
  set -e

  if [[ "$cage_log" != "$STATE_DIR/logs/cage-${tier}.log" && -f "$cage_log" ]]; then
    cp -f "$cage_log" "$STATE_DIR/logs/cage-${tier}.log" 2>/dev/null || true
  fi

  CHROMIUM_RC="$(grep -oE 'chromium exited with code [0-9]+' "$cage_log" 2>/dev/null | tail -n 1 | awk '{print $NF}' || true)"
  if [[ "$RC" -eq 0 && ( -z "$CHROMIUM_RC" || "$CHROMIUM_RC" -eq 0 ) && "$ELAPSED" -ge 8 ]]; then
    log_msg "5s-browser: tier '${tier}' exited cleanly after ${ELAPSED}s"
    sync_usb_logs
    return 0
  fi
  log_msg "5s-browser: tier '${tier}' failed after ${ELAPSED}s (cage_rc=${RC}, chromium_rc=${CHROMIUM_RC:-unknown}). Last log lines:"
  while IFS= read -r line; do
    log_msg "  [cage:${tier}] $line"
  done < <(tail -n 25 "$cage_log" 2>/dev/null || true)
  sync_usb_logs
  return 1
}

FINAL_RC=1
if run_cage_tier "wayland-vaapi" "--ozone-platform=wayland" "--enable-features=UseOzonePlatform,VaapiVideoDecoder" "--enable-gpu-rasterization"; then
  FINAL_RC=0
elif run_cage_tier "x11-vaapi" "--ozone-platform=x11" "--enable-features=VaapiVideoDecoder"; then
  FINAL_RC=0
elif run_cage_tier "x11-software" "--ozone-platform=x11" "--disable-gpu"; then
  FINAL_RC=0
fi

if [[ "$FINAL_RC" -ne 0 ]]; then
  if command -v chvt >/dev/null 2>&1; then
    chvt 1 2>/dev/null || true
  fi
  _last_log="/run/5s-cage-wayland-vaapi.log"
  [[ -f "$_last_log" ]] || _last_log="$STATE_DIR/logs/cage-wayland-vaapi.log"
  if [[ -w /dev/tty1 && -f "$_last_log" ]]; then
    {
      echo "=== 5s-browser: all display tiers failed (last 20 lines of $_last_log) ==="
      tail -n 20 "$_last_log" 2>/dev/null || true
    } > /dev/tty1 2>/dev/null || true
  fi
fi

if [[ -n "$SEATD_PID" ]]; then
  kill "$SEATD_PID" 2>/dev/null || true
  wait "$SEATD_PID" 2>/dev/null || true
fi

dump_debug_log "exit-${FINAL_RC}"
exit "$FINAL_RC"
