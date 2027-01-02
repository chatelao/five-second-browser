#!/usr/bin/env bash
set -euo pipefail

ACTION=""
CONNECT_SSID=""
STATE_DIR="${STATE_DIR:-/var/cache/5s}"
PROXY_URL="${PROXY_URL:-http://127.0.0.1:8555}"
MOCK_MODE="${MOCK_MODE:-0}"

detect_wlan_if() {
  local cand
  for cand in /sys/class/net/wl*; do
    if [[ -e "$cand" ]]; then
      basename "$cand"
      return 0
    fi
  done
  return 1
}

WLAN_IF="${WLAN_IF:-}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --boot)
      ACTION="boot"
      shift
      ;;
    --shutdown)
      ACTION="shutdown"
      shift
      ;;
    --connect)
      ACTION="connect"
      CONNECT_SSID="$2"
      shift 2
      ;;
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

NET_DIR="$STATE_DIR/net"
LOCAL_LOG_DIR="$STATE_DIR/logs"
mkdir -p "$NET_DIR" "$LOCAL_LOG_DIR"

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
  usb_log() {
    printf '[%s] %s\n' "${1:-network}" "${2:-}" >> "$LOCAL_LOG_DIR/network.log" 2>/dev/null || true
  }
  sync_usb_logs() { :; }
fi

DOMAINS=(
  "debian.local"
  "mail.google.com"
  "www.youtube.com"
  "i.ytimg.com"
  "googlevideo.com"
)

resolve_domain() {
  local dom="$1"
  if [[ "$MOCK_MODE" == "1" ]]; then
    echo "142.250.185.10"
    return 0
  fi
  if command -v timeout >/dev/null 2>&1; then
    timeout 1 getent ahostsv4 "$dom" 2>/dev/null | awk 'NR==1{print $1}' || true
  else
    getent ahostsv4 "$dom" 2>/dev/null | awk 'NR==1{print $1}' || true
  fi
}

do_shutdown() {
  local iface="${WLAN_IF:-$(detect_wlan_if || echo wlan0)}"
  local cached_ip=""
  local cached_gw=""
  local cached_ssid=""

  if [[ "$MOCK_MODE" == "1" ]]; then
    cached_ip="192.168.1.42/24"
    cached_gw="192.168.1.1"
    cached_ssid="HomeWiFi"
  else
    cached_ip="$(ip -4 -o addr show dev "$iface" 2>/dev/null | awk 'NR==1{print $4}' || true)"
    cached_gw="$(ip -4 route show default dev "$iface" 2>/dev/null | awk 'NR==1{print $3}' || true)"
    cached_ssid="$(iwctl station "$iface" show 2>/dev/null | awk -F'Connected network' 'NF>1{gsub(/^[ \t]+|[ \t]+$/, "", $2); print $2}' || true)"
  fi

  cat > "$NET_DIR/last_lease.env" <<EOF
WLAN_IF=${iface}
CACHED_IP=${cached_ip}
CACHED_GW=${cached_gw}
CACHED_SSID=${cached_ssid}
EOF

  : > "$NET_DIR/hosts.cache.tmp"
  for d in "${DOMAINS[@]}"; do
    local ip
    ip="$(resolve_domain "$d")"
    if [[ -n "$ip" ]]; then
      echo "$ip $d" >> "$NET_DIR/hosts.cache.tmp"
    fi
  done
  mv "$NET_DIR/hosts.cache.tmp" "$NET_DIR/hosts.cache"

  # Only disconnect on actual shutdown/reboot (never when do_shutdown is called from do_connect to save lease/hosts)
  if [[ "$ACTION" == "shutdown" && "$MOCK_MODE" != "1" ]] && command -v iwctl >/dev/null 2>&1; then
    if command -v timeout >/dev/null 2>&1; then
      timeout 2 iwctl station "$iface" disconnect >/dev/null 2>&1 || true
    else
      iwctl station "$iface" disconnect >/dev/null 2>&1 || true
    fi
  fi
}

merge_hosts_cache() {
  local hosts_cache="$NET_DIR/hosts.cache"
  [[ -f "$hosts_cache" ]] || return 0
  cp "$hosts_cache" "$NET_DIR/active_hosts"

  if [[ "$MOCK_MODE" != "1" && "$(id -u)" == "0" && -w /etc ]]; then
    local tmp_hosts
    tmp_hosts="$(mktemp)"
    if [[ -f /etc/hosts ]]; then
      awk '
        /^# BEGIN 5S-CACHE$/ { skip=1; next }
        /^# END 5S-CACHE$/ { skip=0; next }
        !skip { print }
      ' /etc/hosts > "$tmp_hosts"
    else
      printf '127.0.0.1\tlocalhost 5s-browser\n::1\t\tlocalhost\n' > "$tmp_hosts"
    fi
    local cache_lines=""
    cache_lines="$(awk '
      NR==FNR {
        if ($0 ~ /^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+/) {
          for (i=2; i<=NF; i++) seen[$i]=1
        }
        next
      }
      NF>=2 && !seen[$2] { print }
    ' "$tmp_hosts" "$hosts_cache")"
    {
      echo "# BEGIN 5S-CACHE"
      [[ -n "$cache_lines" ]] && printf '%s\n' "$cache_lines"
      echo "# END 5S-CACHE"
    } >> "$tmp_hosts"
    chmod 0644 "$tmp_hosts"
    mv "$tmp_hosts" /etc/hosts
  fi
}

json_escape() {
  local s="$1"
  s="${s//\\/\\\\}"
  s="${s//\"/\\\"}"
  printf '%s' "$s"
}

prewarm_jellyfin_background() {
  if [[ "$MOCK_MODE" == "1" ]] || ! command -v curl >/dev/null 2>&1; then
    return 0
  fi
  (
    local info_m index_m hdr_file body_file cc_hdr etag_hdr enc_hdr js_path js_hdrs js_m
    hdr_file="/tmp/5s-jf-hdrs.$$"
    body_file="/tmp/5s-jf-index.$$"
    info_m="$(curl -fsS -o /dev/null -m 3 \
      -w 'dns=%{time_namelookup}s tcp=%{time_connect}s ttfb=%{time_starttransfer}s total=%{time_total}s code=%{http_code}' \
      "http://debian.local:8096/System/Info/Public" 2>/dev/null || echo "failed")"
    usb_log "network" "jellyfin prewarm (/System/Info/Public): ${info_m}"
    index_m="$(curl -fsS -D "$hdr_file" -o "$body_file" -m 3 \
      -w 'dns=%{time_namelookup}s tcp=%{time_connect}s ttfb=%{time_starttransfer}s total=%{time_total}s size=%{size_download}B code=%{http_code}' \
      "http://debian.local:8096/web/index.html" 2>/dev/null || echo "failed")"
    cc_hdr="$(grep -i '^cache-control:' "$hdr_file" 2>/dev/null | head -n 1 | tr -d '\r' | cut -d: -f2- | xargs || true)"
    etag_hdr="$(grep -i '^etag:' "$hdr_file" 2>/dev/null | head -n 1 | tr -d '\r' | cut -d: -f2- | xargs || true)"
    enc_hdr="$(grep -i '^content-encoding:' "$hdr_file" 2>/dev/null | head -n 1 | tr -d '\r' | cut -d: -f2- | xargs || true)"
    usb_log "network" "jellyfin prewarm (/web/index.html): ${index_m} cc='${cc_hdr:-none}' etag='${etag_hdr:-none}' enc='${enc_hdr:-none}'"
    js_path="$(grep -oE 'src="[^"]+\.js[^"]*"' "$body_file" 2>/dev/null | head -n 1 | sed 's/^src="//;s/"$//' || true)"
    if [[ -n "$js_path" ]]; then
      [[ "$js_path" != /* ]] && js_path="/web/${js_path}"
      js_hdrs="/tmp/5s-jf-js-hdrs.$$"
      js_m="$(curl -fsS -I -D "$js_hdrs" -o /dev/null -m 3 \
        -w 'ttfb=%{time_starttransfer}s code=%{http_code}' \
        "http://debian.local:8096${js_path}" 2>/dev/null || echo "failed")"
      cc_hdr="$(grep -i '^cache-control:' "$js_hdrs" 2>/dev/null | head -n 1 | tr -d '\r' | cut -d: -f2- | xargs || true)"
      etag_hdr="$(grep -i '^etag:' "$js_hdrs" 2>/dev/null | head -n 1 | tr -d '\r' | cut -d: -f2- | xargs || true)"
      usb_log "network" "jellyfin asset (${js_path}): ${js_m} cc='${cc_hdr:-none}' etag='${etag_hdr:-none}'"
      rm -f "$js_hdrs"
    fi
    rm -f "$hdr_file" "$body_file"
  ) >/dev/null 2>&1 &
}

notify_proxy_online() {
  local online="${1:-true}"
  local ssid="${2:-}"
  local ip="${3:-}"
  local gw="${4:-}"
  local internet_ok="${5:-true}"
  local net_error="${6:-}"
  local mdns_async=0
  if [[ "$online" == "true" ]]; then
    if [[ -r /etc/hosts ]] && grep -qE '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+[[:space:]].*\bdebian\.local\b' /etc/hosts 2>/dev/null; then
      mdns_async=1
    else
      ensure_avahi_daemon
      resolve_mdns_host "debian.local"
    fi
  fi
  local payload
  payload="{\"online\":${online},\"ssid\":\"$(json_escape "$ssid")\",\"ip\":\"$(json_escape "$ip")\",\"gw\":\"$(json_escape "$gw")\",\"internet_ok\":${internet_ok},\"error\":\"$(json_escape "$net_error")\"}"
  for _ in $(seq 1 40); do
    if curl -fsS -m 1 -X POST "${PROXY_URL}/__5s__/net-online" \
        -H "Content-Type: application/json" \
        -d "$payload" >/dev/null 2>&1; then
      if [[ "$online" == "true" && "$MOCK_MODE" != "1" ]]; then
        prewarm_jellyfin_background
      fi
      if [[ "$mdns_async" == "1" && "$MOCK_MODE" != "1" ]]; then
        (ensure_avahi_daemon; resolve_mdns_host "debian.local") >/dev/null 2>&1 &
      fi
      if [[ "$MOCK_MODE" != "1" ]]; then
        sync_usb_logs >/dev/null 2>&1 &
      fi
      return 0
    fi
    sleep 0.02
  done
  if [[ "$mdns_async" == "1" && "$MOCK_MODE" != "1" ]]; then
    (ensure_avahi_daemon; resolve_mdns_host "debian.local") >/dev/null 2>&1 &
  fi
  return 0
}

parse_bool() {
  local val="${1:-}"
  val="${val#"${val%%[![:space:]]*}"}"
  val="${val%"${val##*[![:space:]]}"}"
  val="${val%\"}"
  val="${val#\"}"
  val="${val%\'}"
  val="${val#\'}"
  val="${val,,}"
  case "$val" in
    1|true|yes|on|enable|enabled) echo "true" ;;
    0|false|no|off|disable|disabled) echo "false" ;;
    *) echo "" ;;
  esac
}

import_external_wifi_config() {
  if [[ "$MOCK_MODE" != "1" && -f "$STATE_DIR/wifi_configured" && ! -f "$STATE_DIR/wifi.txt" ]]; then
    return 0
  fi
  local wifi_file=""
  for cand in "$STATE_DIR/wifi.txt" /boot/efi/wifi.txt /boot/efi/WIFI.TXT; do
    if [[ -f "$cand" ]]; then
      wifi_file="$cand"
      break
    fi
  done

  local efi_mounted_by_us=0
  if [[ "$MOCK_MODE" != "1" && -z "$wifi_file" && ! -f "$STATE_DIR/wifi_configured" ]]; then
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
      if mount -o ro "$efi_dev" /boot/efi 2>/dev/null; then
        efi_mounted_by_us=1
      fi
      for cand in /boot/efi/wifi.txt /boot/efi/WIFI.TXT; do
        if [[ -f "$cand" ]]; then
          wifi_file="$cand"
          break
        fi
      done
    fi
  fi

  if [[ -z "$wifi_file" || ! -f "$wifi_file" ]]; then
    if [[ "$efi_mounted_by_us" == "1" ]]; then
      umount /boot/efi 2>/dev/null || true
    fi
    usb_log "network" "wifi.txt: not found in $STATE_DIR or /boot/efi"
    return 0
  fi

  local ext_ssid=""
  local ext_pass=""
  local ext_static_ip=""
  local ext_static_gw=""
  local ext_static_dns=""
  local enable_media="true"
  local enable_discover="false"
  local enable_gmail="true"
  local enable_youtube="true"
  local enable_disc="true"
  if [[ -f "$STATE_DIR/features.json" ]] && command -v python3 >/dev/null 2>&1; then
    local _cur_feats=""
    _cur_feats="$(python3 - "$STATE_DIR/features.json" <<'PYEOF' 2>/dev/null || true
import json, sys
with open(sys.argv[1], "r", encoding="utf-8") as f:
    d = json.load(f)
vals = [
    "true" if d.get("media", True) is not False else "false",
    "true" if d.get("discover", False) is True else "false",
    "true" if d.get("gmail", True) is not False else "false",
    "true" if d.get("youtube", True) is not False else "false",
    "true" if d.get("disc", True) is not False else "false",
]
print(" ".join(vals))
PYEOF
    )"
    if [[ -n "$_cur_feats" ]]; then
      read -r enable_media enable_discover enable_gmail enable_youtube enable_disc <<< "$_cur_feats"
    fi
  fi
  while IFS= read -r raw_line || [[ -n "$raw_line" ]]; do
    local line="${raw_line%$'\r'}"
    [[ -z "${line//[[:space:]]/}" || "$line" =~ ^[[:space:]]*# ]] && continue
    if [[ "$line" =~ ^[[:space:]]*SSID=(.*)$ ]]; then
      ext_ssid="${BASH_REMATCH[1]}"
    elif [[ "$line" =~ ^[[:space:]]*(PASSWORD|PSK|PASS)=(.*)$ ]]; then
      ext_pass="${BASH_REMATCH[2]}"
    elif [[ "$line" =~ ^[[:space:]]*STATIC_IP=(.*)$ ]]; then
      ext_static_ip="${BASH_REMATCH[1]}"
    elif [[ "$line" =~ ^[[:space:]]*STATIC_GW=(.*)$ ]]; then
      ext_static_gw="${BASH_REMATCH[1]}"
    elif [[ "$line" =~ ^[[:space:]]*STATIC_DNS=(.*)$ ]]; then
      ext_static_dns="${BASH_REMATCH[1]}"
    elif [[ "$line" =~ ^[[:space:]]*(ENABLE_MEDIA|ENABLE_JELLYFIN)=(.*)$ ]]; then
      local parsed
      parsed="$(parse_bool "${BASH_REMATCH[2]}")"
      [[ -n "$parsed" ]] && enable_media="$parsed"
    elif [[ "$line" =~ ^[[:space:]]*(ENABLE_DISCOVER|ENABLE_JUKEBOX)=(.*)$ ]]; then
      local parsed
      parsed="$(parse_bool "${BASH_REMATCH[2]}")"
      [[ -n "$parsed" ]] && enable_discover="$parsed"
    elif [[ "$line" =~ ^[[:space:]]*ENABLE_GMAIL=(.*)$ ]]; then
      local parsed
      parsed="$(parse_bool "${BASH_REMATCH[1]}")"
      [[ -n "$parsed" ]] && enable_gmail="$parsed"
    elif [[ "$line" =~ ^[[:space:]]*ENABLE_YOUTUBE=(.*)$ ]]; then
      local parsed
      parsed="$(parse_bool "${BASH_REMATCH[1]}")"
      [[ -n "$parsed" ]] && enable_youtube="$parsed"
    elif [[ "$line" =~ ^[[:space:]]*ENABLE_DISC=(.*)$ ]]; then
      local parsed
      parsed="$(parse_bool "${BASH_REMATCH[1]}")"
      [[ -n "$parsed" ]] && enable_disc="$parsed"
    elif [[ -z "$ext_ssid" ]]; then
      ext_ssid="$line"
    elif [[ -z "$ext_pass" ]]; then
      ext_pass="$line"
    fi
  done < "$wifi_file"

  cat > "$STATE_DIR/features.json" <<EOF
{"media": ${enable_media}, "discover": ${enable_discover}, "gmail": ${enable_gmail}, "youtube": ${enable_youtube}, "disc": ${enable_disc}}
EOF

  if [[ "$efi_mounted_by_us" == "1" ]]; then
    umount /boot/efi 2>/dev/null || true
  fi

  if [[ -z "$ext_ssid" ]]; then
    usb_log "network" "wifi.txt: found at $wifi_file but no active SSID configured"
    return 0
  fi

  echo "5s-net: importing Wi-Fi credentials for SSID '$ext_ssid' from $wifi_file"
  usb_log "network" "wifi.txt: imported SSID='$ext_ssid' from $wifi_file (password_len=${#ext_pass})"
  local iwd_dir="${IWD_DIR:-/var/lib/iwd}"
  mkdir -p "$iwd_dir"
  local psk_path="$iwd_dir/${ext_ssid}.psk"
  umask 0077
  {
    if [[ -n "$ext_pass" ]]; then
      printf '[Security]\nPassphrase=%s\n\n' "$ext_pass"
    fi
    printf '[Settings]\nAutoConnect=true\n'
    if [[ -n "$ext_static_ip" && -n "$ext_static_gw" ]]; then
      printf '\n[IPv4]\nAddress=%s\nGateway=%s\n' "$ext_static_ip" "$ext_static_gw"
      if [[ -n "$ext_static_dns" ]]; then
        printf 'DNS=%s\n' "$ext_static_dns"
      else
        printf 'DNS=1.1.1.1\n'
      fi
    fi
  } > "$psk_path"
  printf '%s\n' "$ext_ssid" > "$STATE_DIR/wifi_configured"
  CACHED_SSID="$ext_ssid"
}

ensure_system_dbus() {
  if [[ ! -S /run/dbus/system_bus_socket && -x /usr/bin/dbus-daemon ]]; then
    mkdir -p /run/dbus /var/lib/dbus
    if [[ -x /usr/bin/dbus-uuidgen ]]; then
      /usr/bin/dbus-uuidgen --ensure 2>/dev/null || true
    fi
    /usr/bin/dbus-daemon --system --fork --nopidfile 2>/dev/null || true
  fi
}

ensure_avahi_daemon() {
  if [[ "$MOCK_MODE" == "1" ]]; then
    return 0
  fi
  if [[ ! -x /usr/sbin/avahi-daemon ]]; then
    return 0
  fi
  ensure_system_dbus
  mkdir -p /run/avahi-daemon
  if ! /usr/sbin/avahi-daemon --check 2>/dev/null; then
    if /usr/sbin/avahi-daemon --daemonize --no-rlimits --no-chroot 2>/dev/null || \
       /usr/sbin/avahi-daemon --daemonize --no-rlimits --no-chroot --no-drop-root 2>/dev/null; then
      usb_log "network" "started avahi-daemon for .local mDNS resolution"
    else
      usb_log "network" "WARN: avahi-daemon failed to start; will use direct mDNS fallback"
    fi
  fi
}

resolve_mdns_host() {
  local host="${1:-debian.local}"
  if [[ "$MOCK_MODE" == "1" ]]; then
    return 0
  fi
  local ip=""
  if command -v timeout >/dev/null 2>&1; then
    ip="$(timeout 1.5 getent ahostsv4 "$host" 2>/dev/null | awk 'NR==1{print $1}' || true)"
  else
    ip="$(getent ahostsv4 "$host" 2>/dev/null | awk 'NR==1{print $1}' || true)"
  fi

  if [[ -z "$ip" ]] && command -v python3 >/dev/null 2>&1; then
    ip="$(python3 - "$host" <<'PYEOF' 2>/dev/null || true
import socket, struct, sys, time

host = sys.argv[1].rstrip(".")
labels = b"".join(bytes([len(p)]) + p.encode("ascii") for p in host.split(".")) + b"\x00"
# Standard mDNS A-record query with unicast-response (QU) bit set (0x8001)
query = struct.pack("!HHHHHH", 0, 0, 1, 0, 0, 0) + labels + struct.pack("!HH", 1, 0x8001)

def skip_name(buf, off):
    while off < len(buf):
        ln = buf[off]
        if ln == 0:
            return off + 1
        if (ln & 0xC0) == 0xC0:
            return off + 2
        off += 1 + ln
    return len(buf)

def read_name(buf, off, depth=0):
    if depth > 8:
        return ""
    parts = []
    while off < len(buf):
        ln = buf[off]
        if ln == 0:
            break
        if (ln & 0xC0) == 0xC0 and off + 1 < len(buf):
            ptr = ((ln & 0x3F) << 8) | buf[off + 1]
            tail = read_name(buf, ptr, depth + 1)
            if tail:
                parts.append(tail)
            break
        off += 1
        parts.append(buf[off:off + ln].decode("ascii", errors="ignore"))
        off += ln
    return ".".join(parts).lower()

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
if hasattr(socket, "SO_REUSEPORT"):
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    except OSError:
        pass
sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
sock.settimeout(0.5)
try:
    try:
        sock.bind(("", 5353))
        mreq = struct.pack("4s4s", socket.inet_aton("224.0.0.251"), socket.inet_aton("0.0.0.0"))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
    except OSError:
        sock.bind(("", 0))
    deadline = time.monotonic() + 1.5
    sock.sendto(query, ("224.0.0.251", 5353))
    while time.monotonic() < deadline:
        try:
            data, _ = sock.recvfrom(4096)
        except socket.timeout:
            if time.monotonic() + 0.3 < deadline:
                sock.sendto(query, ("224.0.0.251", 5353))
            continue
        if len(data) < 12:
            continue
        _, _, qd, an, ns, ar = struct.unpack("!HHHHHH", data[:12])
        off = 12
        for _ in range(qd):
            off = skip_name(data, off) + 4
        for _ in range(an + ns + ar):
            if off >= len(data):
                break
            rname = read_name(data, off)
            off = skip_name(data, off)
            if off + 10 > len(data):
                break
            rtype, _rclass, _ttl, rdlen = struct.unpack("!HHIH", data[off:off + 10])
            off += 10
            if rtype == 1 and rdlen == 4 and off + 4 <= len(data) and rname == host.lower():
                print(socket.inet_ntoa(data[off:off + 4]))
                sys.exit(0)
            off += rdlen
finally:
    sock.close()
PYEOF
    )"
  fi

  if [[ -n "$ip" ]]; then
    usb_log "network" "mDNS resolved ${host} -> ${ip}"
    if [[ "$(id -u)" == "0" && -w /etc ]]; then
      local tmp_hosts
      tmp_hosts="$(mktemp)"
      if [[ -f /etc/hosts ]]; then
        awk '
          /^# BEGIN 5S-MDNS$/ { skip=1; next }
          /^# END 5S-MDNS$/ { skip=0; next }
          !skip { print }
        ' /etc/hosts > "$tmp_hosts"
      else
        printf '127.0.0.1\tlocalhost 5s-browser\n::1\t\tlocalhost\n' > "$tmp_hosts"
      fi
      {
        echo "# BEGIN 5S-MDNS"
        echo "${ip} ${host}"
        echo "# END 5S-MDNS"
      } >> "$tmp_hosts"
      chmod 0644 "$tmp_hosts"
      mv "$tmp_hosts" /etc/hosts
    fi
  else
    usb_log "network" "mDNS lookup for ${host} returned no IPv4 address"
  fi
}

wait_for_wlan_if() {
  if [[ -n "$WLAN_IF" && -e "/sys/class/net/$WLAN_IF" ]]; then
    return 0
  fi
  local found=""
  for _ in $(seq 1 750); do
    if found="$(detect_wlan_if)"; then
      WLAN_IF="$found"
      return 0
    fi
    sleep 0.02
  done
  return 1
}

ensure_iwd_running() {
  if [[ ! -x /usr/libexec/iwd ]]; then
    return 0
  fi
  (
    flock -w 5 9 || true
    if iwctl device list >/dev/null 2>&1 || pgrep -x iwd >/dev/null 2>&1; then
      exit 0
    fi
    if [[ -f /run/5s-iwd-supervisor.pid ]]; then
      local _sup_pid
      _sup_pid="$(cat /run/5s-iwd-supervisor.pid 2>/dev/null || true)"
      if [[ -n "$_sup_pid" ]] && kill -0 "$_sup_pid" 2>/dev/null; then
        exit 0
      fi
    fi
    mkdir -p /var/lib/iwd /etc/iwd
    if [[ ! -f /etc/iwd/main.conf ]] || \
       ! grep -q 'EnableNetworkConfiguration=true' /etc/iwd/main.conf 2>/dev/null || \
       ! grep -q 'DisablePeriodicScan=true' /etc/iwd/main.conf 2>/dev/null; then
      cat > /etc/iwd/main.conf <<'EOF'
[General]
EnableNetworkConfiguration=true
[Network]
EnableIPv6=false
[Scan]
DisablePeriodicScan=true
EOF
    fi
    # Supervise iwd with bounded restarts to recover from transient libell segfaults (Debian 12)
    (
      echo "${BASHPID:-$$}" > /run/5s-iwd-supervisor.pid 2>/dev/null || true
      _iwd_pid=""
      trap '[[ -n "$_iwd_pid" ]] && kill "$_iwd_pid" 2>/dev/null || true; rm -f /run/5s-iwd-supervisor.pid; exit 0' TERM INT
      _restarts=0
      while [[ "$_restarts" -le 5 ]]; do
        _start_ts="$(date +%s 2>/dev/null || echo 0)"
        /usr/libexec/iwd >> "$LOCAL_LOG_DIR/iwd.log" 2>&1 &
        _iwd_pid=$!
        _rc=0
        wait "$_iwd_pid" || _rc=$?
        _iwd_pid=""
        if [[ "$_rc" -eq 0 ]]; then
          break
        fi
        _end_ts="$(date +%s 2>/dev/null || echo 0)"
        if [[ "$_start_ts" -gt 0 && $(( _end_ts - _start_ts )) -ge 60 ]]; then
          _restarts=0
        fi
        _restarts=$(( _restarts + 1 ))
        printf '[5s-net] iwd exited with code %s (restart %d/5)\n' "$_rc" "$_restarts" >> "$LOCAL_LOG_DIR/iwd.log" 2>/dev/null || true
        if [[ "$_restarts" -gt 5 ]]; then
          break
        fi
        sleep 1
      done
      rm -f /run/5s-iwd-supervisor.pid 2>/dev/null || true
    ) >/dev/null 2>&1 &
    for _ in $(seq 1 25); do
      if iwctl device list >/dev/null 2>&1; then
        break
      fi
      sleep 0.1
    done
  ) 9>/run/5s-iwd.lock
}

is_wifi_associated() {
  local iface="$1"
  local st_out="$2"
  if printf '%s\n' "$st_out" | grep -qiE 'State[[:space:]]+connected'; then
    return 0
  fi
  # iwd stays in "State connecting" while waiting for its built-in DHCP client even after L2 association
  if printf '%s\n' "$st_out" | grep -qiE 'Connected network[[:space:]]+\S'; then
    if [[ "$(cat "/sys/class/net/${iface}/carrier" 2>/dev/null || echo 0)" == "1" ]] || \
       printf '%s\n' "$st_out" | grep -qiE 'State[[:space:]]+connecting'; then
      return 0
    fi
  fi
  return 1
}

strip_ansi() {
  sed -r 's/\x1B\[[0-9;]*[[:alpha:]]//g'
}

scan_and_connect_wifi() {
  local iface="$1"
  local target_ssid="$2"

  if [[ -z "$target_ssid" ]]; then
    usb_log "network" "NETWORK_FOUND=no (reason=no_ssid_configured)"
    return 1
  fi

  if ! command -v iwctl >/dev/null 2>&1; then
    usb_log "network" "ERROR: iwctl not found"
    return 1
  fi

  # Let iwd's AutoConnect=true finish first (avoids fighting its initial scan),
  # and proactively connect as soon as target_ssid appears in get-networks.
  local st_out=""
  local _i
  local _early_conn_sent=0
  for _i in $(seq 1 30); do
    st_out="$(iwctl station "$iface" show 2>&1 || true)"
    if is_wifi_associated "$iface" "$st_out"; then
      usb_log "network" "NETWORK_FOUND=yes (ssid='$target_ssid' iface='$iface' autoconnect=1)"
      usb_log "network" "WIFI_ASSOCIATED=yes (ssid='$target_ssid' iface='$iface')"
      return 0
    fi
    if [[ "$_early_conn_sent" -eq 0 && $(( _i % 4 )) -eq 0 ]] && \
       ! printf '%s\n' "$st_out" | grep -qiE 'State[[:space:]]+connecting'; then
      local _seen=""
      _seen="$(iwctl station "$iface" get-networks 2>/dev/null || true)"
      if printf '%s\n' "$_seen" | grep -Fq "$target_ssid"; then
        usb_log "network" "NETWORK_FOUND=yes (ssid='$target_ssid' iface='$iface' early_connect=1)"
        iwctl station "$iface" connect "$target_ssid" >/dev/null 2>&1 || true
        _early_conn_sent=1
      fi
    fi
    sleep 0.15
  done

  # Fallback: explicit scan + connect if AutoConnect/early connect didn't complete within 4.5s
  iwctl station "$iface" scan 2>&1 | strip_ansi >> "$LOCAL_LOG_DIR/network.log" || true
  sleep 1.0

  local networks_out=""
  networks_out="$(iwctl station "$iface" get-networks 2>&1 || true)"
  usb_log "network" "scan results on $iface:"
  printf '%s\n' "$networks_out" | strip_ansi >> "$LOCAL_LOG_DIR/network.log" 2>/dev/null || true

  if printf '%s\n' "$networks_out" | grep -Fq "$target_ssid"; then
    usb_log "network" "NETWORK_FOUND=yes (ssid='$target_ssid' iface='$iface')"
  else
    usb_log "network" "NETWORK_FOUND=no (ssid='$target_ssid' not visible in scan; attempting connect anyway)"
  fi

  local conn_out=""
  conn_out="$(iwctl station "$iface" connect "$target_ssid" 2>&1 || true)"
  if [[ -n "$conn_out" ]]; then
    usb_log "network" "iwctl connect output: $conn_out"
  fi

  local assoc_ok=0
  for _ in $(seq 1 60); do
    st_out="$(iwctl station "$iface" show 2>&1 || true)"
    if is_wifi_associated "$iface" "$st_out"; then
      assoc_ok=1
      break
    fi
    sleep 0.2
  done

  if [[ "$assoc_ok" -eq 1 ]]; then
    usb_log "network" "WIFI_ASSOCIATED=yes (ssid='$target_ssid' iface='$iface')"
    return 0
  fi

  usb_log "network" "WIFI_ASSOCIATED=no (ssid='$target_ssid' iface='$iface')"
  printf '%s\n' "$st_out" | strip_ansi >> "$LOCAL_LOG_DIR/network.log" 2>/dev/null || true
  return 1
}

wait_for_ip_and_internet() {
  local iface="$1"
  local ssid="$2"

  # Wait up to 3s for iwd's built-in DHCP client first (no dhcpcd / 8021q overhead)
  local cur_ip=""
  local cur_gw=""
  local dhcp_fallback_started=0
  for i in $(seq 1 75); do
    cur_ip="$(ip -4 -o addr show dev "$iface" 2>/dev/null | awk 'NR==1{print $4}' || true)"
    cur_gw="$(ip -4 route show default dev "$iface" 2>/dev/null | awk 'NR==1{print $3}' || true)"
    if [[ -n "$cur_ip" && -n "$cur_gw" ]]; then
      break
    fi
    if [[ "$i" -eq 15 && "$dhcp_fallback_started" -eq 0 ]] && command -v dhcpcd >/dev/null 2>&1; then
      dhcp_fallback_started=1
      usb_log "network" "iwd DHCP still pending after 3s; starting dhcpcd fallback on $iface"
      dhcpcd -4 -q --noarp --nohook lookup-hostname "$iface" >> "$LOCAL_LOG_DIR/dhcpcd.log" 2>&1 &
    fi
    sleep 0.2
  done

  if [[ -z "$cur_ip" || -z "$cur_gw" ]]; then
    usb_log "network" "CONNECTION_ESTABLISHED=no (ssid='$ssid' ip='${cur_ip:-none}' gw='${cur_gw:-none}' reason=dhcp_timeout)"
    notify_proxy_online "false" "$ssid" "${cur_ip:-}" "${cur_gw:-}" "false" "DHCP lease timeout"
    return 1
  fi

  if [[ ! -s /etc/resolv.conf ]] || grep -q "127.0.0.53" /etc/resolv.conf 2>/dev/null; then
    usb_log "network" "replacing broken/stub /etc/resolv.conf with fallback DNS (1.1.1.1, 8.8.8.8)"
    rm -f /etc/resolv.conf 2>/dev/null || true
    printf 'nameserver 1.1.1.1\nnameserver 8.8.8.8\n' > /etc/resolv.conf 2>/dev/null || true
  fi

  # Notify proxy immediately once IP + default gateway are configured (don't block on ping/curl)
  usb_log "network" "CONNECTION_ESTABLISHED=yes (ssid='$ssid' ip='$cur_ip' gw='$cur_gw' internet=ok)"
  notify_proxy_online "true" "$ssid" "$cur_ip" "$cur_gw" "true" ""

  # Persist lease immediately so unclean power-offs still have cached lease data on next boot
  cat > "$NET_DIR/last_lease.env" <<EOF
WLAN_IF=${iface}
CACHED_IP=${cur_ip}
CACHED_GW=${cur_gw}
CACHED_SSID=${ssid}
EOF
  sync_clock_background
  return 0
}

sync_clock_background() {
  if [[ "$MOCK_MODE" == "1" ]]; then
    return 0
  fi
  (
    local cur_year
    cur_year="$(date -u +%Y 2>/dev/null || echo 1970)"
    # Try sntp / ntpdate if installed, otherwise fall back to HTTPS Date header
    if command -v sntp >/dev/null 2>&1; then
      if timeout 4 sntp -S pool.ntp.org >/dev/null 2>&1; then
        usb_log "network" "clock synced via sntp (pool.ntp.org)"
        exit 0
      fi
    fi
    if [[ "$cur_year" -lt 2025 ]] && command -v curl >/dev/null 2>&1; then
      local http_date
      http_date="$(curl -fsSI --max-time 4 -k https://www.google.com 2>/dev/null | awk -F': ' 'tolower($1)=="date"{print $2; exit}' | tr -d '\r' || true)"
      if [[ -n "$http_date" ]] && date -u -s "$http_date" >/dev/null 2>&1; then
        usb_log "network" "clock synced via HTTPS Date header: $http_date"
      fi
    fi
  ) >/dev/null 2>&1 &
}

start_late_online_monitor() {
  local iface="$1"
  local ssid="$2"
  if [[ "$MOCK_MODE" == "1" ]]; then
    return 0
  fi
  if [[ -f /run/5s-net-watch.pid ]]; then
    local _wpid
    _wpid="$(cat /run/5s-net-watch.pid 2>/dev/null || true)"
    if [[ -n "$_wpid" ]] && kill -0 "$_wpid" 2>/dev/null; then
      return 0
    fi
  fi
  (
    echo "${BASHPID:-$$}" > /run/5s-net-watch.pid 2>/dev/null || true
    trap 'rm -f /run/5s-net-watch.pid; exit 0' TERM INT
    local _dhcp_tried=0
    local _i _ip _gw
    for _i in $(seq 1 120); do
      _ip="$(ip -4 -o addr show dev "$iface" 2>/dev/null | awk 'NR==1{print $4}' || true)"
      _gw="$(ip -4 route show default dev "$iface" 2>/dev/null | awk 'NR==1{print $3}' || true)"
      if [[ -n "$_ip" && -n "$_gw" ]]; then
        if [[ ! -s /etc/resolv.conf ]] || grep -q "127.0.0.53" /etc/resolv.conf 2>/dev/null; then
          rm -f /etc/resolv.conf 2>/dev/null || true
          printf 'nameserver 1.1.1.1\nnameserver 8.8.8.8\n' > /etc/resolv.conf 2>/dev/null || true
        fi
        usb_log "network" "CONNECTION_ESTABLISHED=yes (ssid='$ssid' ip='$_ip' gw='$_gw' internet=ok late_monitor=1)"
        notify_proxy_online "true" "$ssid" "$_ip" "$_gw" "true" ""
        cat > "$NET_DIR/last_lease.env" <<EOF
WLAN_IF=${iface}
CACHED_IP=${_ip}
CACHED_GW=${_gw}
CACHED_SSID=${ssid}
EOF
        sync_clock_background
        break
      fi
      if [[ "$_i" -ge 5 && "$_dhcp_tried" -eq 0 && "$(cat "/sys/class/net/${iface}/carrier" 2>/dev/null || echo 0)" == "1" ]] && command -v dhcpcd >/dev/null 2>&1; then
        _dhcp_tried=1
        usb_log "network" "late monitor: carrier up on $iface without IP; starting dhcpcd fallback"
        dhcpcd -4 -q --noarp --nohook lookup-hostname "$iface" >> "$LOCAL_LOG_DIR/dhcpcd.log" 2>&1 &
      fi
      sleep 1
    done
    rm -f /run/5s-net-watch.pid 2>/dev/null || true
  ) >/dev/null 2>&1 &
}

try_wired_ethernet() {
  if command -v modprobe >/dev/null 2>&1; then
    modprobe virtio_net 2>/dev/null || true
    modprobe r8169 2>/dev/null || true
  fi
  local max_if_polls=2
  local max_carrier_polls=5
  if grep -qi '0x1af4' /sys/bus/pci/devices/*/vendor 2>/dev/null; then
    max_if_polls=40
    max_carrier_polls=25
  fi
  local eth_if=""
  for _ in $(seq 1 "$max_if_polls"); do
    for p in /sys/class/net/*; do
      [[ -e "$p" ]] || continue
      local n="${p##*/}"
      case "$n" in
        lo|wl*) continue ;;
        eth*|en*)
          eth_if="$n"
          break 2
          ;;
      esac
    done
    sleep 0.1
  done
  [[ -n "$eth_if" ]] || return 1

  ip link set "$eth_if" up 2>/dev/null || true
  local carrier="0"
  for _ in $(seq 1 "$max_carrier_polls"); do
    carrier="$(cat "/sys/class/net/${eth_if}/carrier" 2>/dev/null || echo 0)"
    [[ "$carrier" == "1" ]] && break
    sleep 0.1
  done
  if [[ "$carrier" != "1" ]]; then
    return 1
  fi

  usb_log "network" "wired Ethernet link up on $eth_if; requesting DHCP..."
  if command -v dhcpcd >/dev/null 2>&1; then
    dhcpcd -4 -q --noarp --nohook lookup-hostname "$eth_if" >> "$LOCAL_LOG_DIR/dhcpcd.log" 2>&1 &
  fi

  local cur_ip=""
  local cur_gw=""
  for _ in $(seq 1 75); do
    cur_ip="$(ip -4 -o addr show dev "$eth_if" 2>/dev/null | awk 'NR==1{print $4}' || true)"
    cur_gw="$(ip -4 route show default dev "$eth_if" 2>/dev/null | awk 'NR==1{print $3}' || true)"
    if [[ -n "$cur_ip" && -n "$cur_gw" ]]; then
      break
    fi
    sleep 0.2
  done
  if [[ -z "$cur_ip" || -z "$cur_gw" ]]; then
    return 1
  fi

  if [[ ! -s /etc/resolv.conf ]] || grep -q "127.0.0.53" /etc/resolv.conf 2>/dev/null; then
    rm -f /etc/resolv.conf 2>/dev/null || true
    printf 'nameserver 1.1.1.1\nnameserver 8.8.8.8\n' > /etc/resolv.conf 2>/dev/null || true
  fi
  usb_log "network" "CONNECTION_ESTABLISHED=yes (ssid='Ethernet' iface='$eth_if' ip='$cur_ip' gw='$cur_gw' internet=ok)"
  notify_proxy_online "true" "Ethernet" "$cur_ip" "$cur_gw" "true" ""
  sync_clock_background
  return 0
}

do_boot() {
  usb_log "network" "boot network sequence started (mock=$MOCK_MODE)"
  merge_hosts_cache

  if [[ -f "$NET_DIR/last_lease.env" ]]; then
    # shellcheck disable=SC1091
    source "$NET_DIR/last_lease.env"
  fi
  if [[ -z "${CACHED_SSID:-}" && -f "$STATE_DIR/wifi_configured" ]]; then
    CACHED_SSID="$(head -n 1 "$STATE_DIR/wifi_configured" 2>/dev/null | tr -d '\r\n' || true)"
  fi

  # Start loading Wi-Fi driver/firmware immediately in parallel with config/wired checks
  if [[ "$MOCK_MODE" != "1" ]] && command -v modprobe >/dev/null 2>&1; then
    (modprobe iwlwifi 2>/dev/null; modprobe iwlmvm 2>/dev/null) >/dev/null 2>&1 &
  fi

  import_external_wifi_config

  if [[ "$MOCK_MODE" == "1" ]]; then
    local mock_ssid="${CACHED_SSID:-MockWiFi}"
    usb_log "network" "NETWORK_FOUND=yes (ssid='$mock_ssid' mock=1)"
    usb_log "network" "CONNECTION_ESTABLISHED=yes (ssid='$mock_ssid' ip='${CACHED_IP:-192.168.1.42/24}' gw='${CACHED_GW:-192.168.1.1}' internet=ok mock=1)"
    notify_proxy_online "true" "$mock_ssid" "${CACHED_IP:-192.168.1.42/24}" "${CACHED_GW:-192.168.1.1}" "true" ""
    return 0
  fi

  local skip_pre_wired=0
  if [[ -f "$STATE_DIR/wifi_configured" ]] && ! grep -qi '0x1af4' /sys/bus/pci/devices/*/vendor 2>/dev/null; then
    skip_pre_wired=1
  fi

  if [[ "$skip_pre_wired" != "1" ]] && try_wired_ethernet; then
    return 0
  fi

  if ! wait_for_wlan_if; then
    if try_wired_ethernet; then
      return 0
    fi
    usb_log "network" "ERROR: no wireless interface (/sys/class/net/wl*) appeared within 15s"
    usb_log "network" "CONNECTION_ESTABLISHED=no (reason=no_wifi_interface)"
    notify_proxy_online "false" "" "" "" "false" "No Wi-Fi adapter detected"
    return 0
  fi
  usb_log "network" "wireless interface detected: $WLAN_IF"

  if command -v rfkill >/dev/null 2>&1; then
    rfkill unblock wifi >/dev/null 2>&1 || true
  fi
  ensure_system_dbus
  ensure_iwd_running

  ip link set "$WLAN_IF" up 2>/dev/null || true

  if [[ -z "${CACHED_SSID:-}" ]]; then
    usb_log "network" "no SSID configured yet; waiting for user setup"
    return 0
  fi

  if scan_and_connect_wifi "$WLAN_IF" "$CACHED_SSID"; then
    if ! wait_for_ip_and_internet "$WLAN_IF" "$CACHED_SSID"; then
      start_late_online_monitor "$WLAN_IF" "$CACHED_SSID"
    fi
  else
    usb_log "network" "CONNECTION_ESTABLISHED=no (ssid='$CACHED_SSID' reason=wifi_association_failed)"
    notify_proxy_online "false" "$CACHED_SSID" "" "" "false" "Wi-Fi association failed for $CACHED_SSID"
    start_late_online_monitor "$WLAN_IF" "$CACHED_SSID"
  fi
}

do_connect() {
  if [[ -z "$CONNECT_SSID" ]]; then
    echo "ERROR: --connect requires an SSID" >&2
    exit 2
  fi
  usb_log "network" "interactive --connect requested for SSID='$CONNECT_SSID'"

  if [[ "$MOCK_MODE" == "1" ]]; then
    usb_log "network" "NETWORK_FOUND=yes (ssid='$CONNECT_SSID' mock=1)"
    usb_log "network" "CONNECTION_ESTABLISHED=yes (ssid='$CONNECT_SSID' ip='192.168.1.42/24' gw='192.168.1.1' internet=ok mock=1)"
    do_shutdown
    merge_hosts_cache
    notify_proxy_online "true" "$CONNECT_SSID" "192.168.1.42/24" "192.168.1.1" "true" ""
    return 0
  fi

  if ! wait_for_wlan_if; then
    usb_log "network" "CONNECTION_ESTABLISHED=no (ssid='$CONNECT_SSID' reason=no_wifi_interface)"
    notify_proxy_online "false" "$CONNECT_SSID" "" "" "false" "No Wi-Fi adapter detected"
    sync_usb_logs
    return 1
  fi

  if command -v rfkill >/dev/null 2>&1; then
    rfkill unblock wifi >/dev/null 2>&1 || true
  fi
  ensure_system_dbus
  ensure_iwd_running
  ip link set "$WLAN_IF" up 2>/dev/null || true

  if scan_and_connect_wifi "$WLAN_IF" "$CONNECT_SSID"; then
    if wait_for_ip_and_internet "$WLAN_IF" "$CONNECT_SSID"; then
      do_shutdown
      merge_hosts_cache
      sync_usb_logs
      return 0
    fi
  else
    usb_log "network" "CONNECTION_ESTABLISHED=no (ssid='$CONNECT_SSID' reason=wifi_association_failed)"
    notify_proxy_online "false" "$CONNECT_SSID" "" "" "false" "Wi-Fi association failed for $CONNECT_SSID"
  fi

  sync_usb_logs
  return 1
}

case "$ACTION" in
  shutdown)
    do_shutdown
    ;;
  boot)
    do_boot
    ;;
  connect)
    do_connect
    ;;
  *)
    echo "Usage: $0 --boot|--shutdown|--connect <ssid> [--state-dir <dir>]" >&2
    exit 2
    ;;
esac
