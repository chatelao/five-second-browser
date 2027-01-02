#!/usr/bin/env python3
import argparse
import errno
import hashlib
import html as html_lib
import json
import os
import queue
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_HERE = os.path.dirname(os.path.abspath(__file__))
for _cand in (_HERE, os.path.abspath(os.path.join(_HERE, "..", "disc"))):
    if os.path.isfile(os.path.join(_cand, "disc_manager.py")) and _cand not in sys.path:
        sys.path.insert(0, _cand)
        break

from disc_manager import DiscManager  # noqa: E402

DEFAULT_GMAIL_URL = "https://mail.google.com/mail/u/0/s/?v=or"
DEFAULT_YT_URL = "https://www.youtube.com/feed/subscriptions"

DEFAULT_GMAIL_HTML = """
<div class="mail-row"><b>Inbox (Cached)</b> — Ready for offline reading</div>
<div class="mail-row">Waiting for background sync...</div>
""".strip()

DEFAULT_YT_HTML = """
<div class="yt-card"><b>YouTube Feed (Cached)</b> — H.264 360p/480p30 ready</div>
<div class="yt-card">Waiting for background sync...</div>
""".strip()


def _parse_bool(val: str) -> bool | None:
    v = val.strip().strip('"').strip("'").lower()
    if v in ("1", "true", "yes", "on", "enable", "enabled"):
        return True
    if v in ("0", "false", "no", "off", "disable", "disabled"):
        return False
    return None


class ProxyState:
    def __init__(self, state_dir: str, online: bool, ui_js: str, port: int = 8555):
        self.state_dir = state_dir
        os.makedirs(self.state_dir, exist_ok=True)
        self.logs_dir = os.path.join(self.state_dir, "logs")
        os.makedirs(self.logs_dir, exist_ok=True)
        self.db_path = os.path.join(self.state_dir, "http_cache.sqlite")
        self.online = online
        self.port = port
        self.last_sync = 0.0
        self.ssid = ""
        self.ip = ""
        self.gw = ""
        self.signal_percent: int | None = None
        self.signal_dbm: int | None = None
        self._last_wifi_probe = 0.0
        self.internet_ok = online
        self.net_error = ""
        self.ui_js = ui_js
        self.lock = threading.Lock()
        self.sse_clients: list[queue.Queue] = []
        self.watch_urls: list[str] = []
        self._init_db()
        self._init_profiles()
        self.disc_manager = DiscManager(state_dir=self.state_dir)
        self._disc_monitor_started = False
        self._first_app_marked = False
        self._boot_marks_recorded: set[str] = set()
        self._pending_tab = ""
        self.log_proxy("info", f"cache_proxy started (port={port}, online={online}, state_dir={state_dir})")
        self._record_boot_mark("proxy_ready_uptime")

    def ensure_disc_monitor(self) -> None:
        if self._disc_monitor_started:
            return
        with self.lock:
            if self._disc_monitor_started:
                return
            if not self.get_features()["disc"]:
                return
            self._disc_monitor_started = True
        self.disc_manager.start_monitor(self.broadcast_disc)

    def _boot_marks_path(self) -> str:
        return os.environ.get("BOOT_MARKS_PATH", "/run/5s-boot-marks")

    def _record_boot_mark(self, key: str) -> None:
        if key in self._boot_marks_recorded:
            return
        self._boot_marks_recorded.add(key)
        if os.environ.get("MOCK_MODE", "0") == "1" and "BOOT_MARKS_PATH" not in os.environ:
            return
        marks_path = self._boot_marks_path()
        try:
            parent = os.path.dirname(marks_path) or "."
            if not os.path.isfile(marks_path) and "BOOT_MARKS_PATH" not in os.environ:
                return
            if not os.access(parent, os.W_OK):
                return
            up = None
            if os.path.isfile("/proc/uptime"):
                with open("/proc/uptime", "r", encoding="utf-8") as uf:
                    up = uf.read().strip().split()[0]
            if not up:
                return
            with open(marks_path, "a", encoding="utf-8") as mf:
                mf.write(f"{key}={up}\n")
        except OSError:
            pass

    def mark_first_app_served(self) -> None:
        if self._first_app_marked:
            return
        self._first_app_marked = True
        if os.environ.get("MOCK_MODE", "0") == "1":
            return
        marks_path = self._boot_marks_path()
        try:
            if os.path.isfile(marks_path) and os.access("/run", os.W_OK):
                with open("/run/5s-first-app-served", "w", encoding="utf-8") as f:
                    f.write("1\n")
                self._record_boot_mark("first_app_served_uptime")
                if os.path.isfile("/proc/uptime"):
                    with open("/proc/uptime", "r", encoding="utf-8") as uf:
                        up = uf.read().strip().split()[0]
                    try:
                        with open("/dev/kmsg", "w", encoding="utf-8") as kf:
                            kf.write(f"<6>5s-browser: first /app served (uptime={up}s)\n")
                    except OSError:
                        pass
        except OSError:
            pass

    def _write_log(self, filename: str, level: str, msg: str) -> None:
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        line = f"[{ts}] [{level.upper()}] {msg}\n"
        path = os.path.join(self.logs_dir, filename)
        try:
            with self.lock:
                with open(path, "a", encoding="utf-8") as f:
                    f.write(line)
        except OSError:
            pass

    def log_proxy(self, level: str, msg: str) -> None:
        self._write_log("proxy.log", level, msg)

    def log_app(self, level: str, source: str, msg: str, extra: dict | None = None) -> None:
        detail = f"[{source}] {msg}"
        if extra:
            detail += f" {json.dumps(extra)}"
        self._write_log("apps.log", level, detail)
        if source == "extension":
            if "background worker started" in msg:
                self._record_boot_mark("ext_worker_ready_uptime")
            elif msg.startswith("page loaded:"):
                if "127.0.0.1:8555/app" in msg:
                    self._record_boot_mark("app_page_loaded_uptime")
                elif "127.0.0.1:8555/" not in msg:
                    self._record_boot_mark("first_web_loaded_uptime")
        if os.environ.get("MOCK_MODE", "0") != "1" and (
            msg.startswith("page loaded:")
            or msg.startswith("navigation failed:")
            or msg.startswith("opened ")
            or msg.startswith("switch_tab")
        ):
            try:
                with open("/dev/kmsg", "w", encoding="utf-8") as kf:
                    kf.write(f"<6>5s-browser: [{source}] {msg}\n")
            except OSError:
                pass

    def get_features(self) -> dict[str, bool]:
        features = {"media": True, "discover": False, "gmail": True, "youtube": True, "disc": True}
        feat_path = os.path.join(self.state_dir, "features.json")
        if os.path.isfile(feat_path):
            try:
                with open(feat_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                for key in ("media", "discover", "gmail", "youtube", "disc"):
                    if isinstance(data.get(key), bool):
                        features[key] = data[key]
            except Exception:
                pass

        for cand in (
            os.path.join(self.state_dir, "wifi.txt"),
            "/boot/efi/wifi.txt",
            "/boot/efi/WIFI.TXT",
        ):
            if os.path.isfile(cand):
                try:
                    with open(cand, "r", encoding="utf-8", errors="replace") as f:
                        for raw_line in f:
                            line = raw_line.strip()
                            if not line or line.startswith("#") or "=" not in line:
                                continue
                            k, v = line.split("=", 1)
                            k = k.strip().upper()
                            parsed = _parse_bool(v)
                            if parsed is None:
                                continue
                            if k in ("ENABLE_MEDIA", "ENABLE_JELLYFIN"):
                                features["media"] = parsed
                            elif k in ("ENABLE_DISCOVER", "ENABLE_JUKEBOX"):
                                features["discover"] = parsed
                            elif k == "ENABLE_GMAIL":
                                features["gmail"] = parsed
                            elif k == "ENABLE_YOUTUBE":
                                features["youtube"] = parsed
                            elif k == "ENABLE_DISC":
                                features["disc"] = parsed
                except Exception:
                    pass
                break
        return features

    def save_features(self, updates: dict) -> tuple[bool, str, dict[str, bool]]:
        keys = ("media", "discover", "gmail", "youtube", "disc")
        cur = self.get_features()
        new_features = dict(cur)
        for key in keys:
            if key in updates and isinstance(updates[key], bool):
                new_features[key] = updates[key]
        if not any(new_features.values()):
            return False, "At least one tab must remain enabled.", cur

        feat_path = os.path.join(self.state_dir, "features.json")
        tmp_path = feat_path + ".tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(new_features, f)
                f.write("\n")
            os.replace(tmp_path, feat_path)
        except OSError as exc:
            return False, f"Failed to write features.json: {exc}", cur

        # Keep state_dir/wifi.txt in sync so get_features() and 5s-net-fast.sh agree on next boot
        wifi_txt = os.path.join(self.state_dir, "wifi.txt")
        if os.path.isfile(wifi_txt) and os.access(wifi_txt, os.W_OK):
            key_map = {
                "ENABLE_MEDIA": "media",
                "ENABLE_JELLYFIN": "media",
                "ENABLE_DISCOVER": "discover",
                "ENABLE_JUKEBOX": "discover",
                "ENABLE_GMAIL": "gmail",
                "ENABLE_YOUTUBE": "youtube",
                "ENABLE_DISC": "disc",
            }
            canonical = {
                "media": "ENABLE_MEDIA",
                "discover": "ENABLE_DISCOVER",
                "gmail": "ENABLE_GMAIL",
                "youtube": "ENABLE_YOUTUBE",
                "disc": "ENABLE_DISC",
            }
            seen_feats: set[str] = set()
            out_lines: list[str] = []
            try:
                with open(wifi_txt, "r", encoding="utf-8", errors="replace") as f:
                    raw_lines = f.read().splitlines()
                for raw_line in raw_lines:
                    stripped = raw_line.strip()
                    if stripped and not stripped.startswith("#") and "=" in stripped:
                        k, _ = stripped.split("=", 1)
                        k_up = k.strip().upper()
                        if k_up in key_map:
                            feat = key_map[k_up]
                            seen_feats.add(feat)
                            val_str = "true" if new_features[feat] else "false"
                            out_lines.append(f"{k.strip()}={val_str}")
                            continue
                    out_lines.append(raw_line)
                for feat in keys:
                    if feat not in seen_feats:
                        val_str = "true" if new_features[feat] else "false"
                        out_lines.append(f"{canonical[feat]}={val_str}")
                tmp_wifi = wifi_txt + ".tmp"
                with open(tmp_wifi, "w", encoding="utf-8") as f:
                    f.write("\n".join(out_lines) + "\n")
                os.replace(tmp_wifi, wifi_txt)
            except OSError:
                pass

        self.log_proxy("info", f"saved next-boot tab settings: {json.dumps(new_features)}")
        return True, "", new_features

    # --- Family Profiles (up to 5 members) ---
    MAX_PROFILES = 5
    PROFILE_COLORS = ["#3b82f6", "#10b981", "#f59e0b", "#ec4899", "#8b5cf6"]

    @staticmethod
    def _hash_pin(pin: str) -> str:
        clean = pin.strip()
        if not clean:
            return ""
        return hashlib.sha256(f"5s-pin:{clean}".encode("utf-8")).hexdigest()

    def _profiles_path(self) -> str:
        return os.path.join(self.state_dir, "profiles.json")

    def _active_profile_path(self) -> str:
        return os.path.join(self.state_dir, "active_profile")

    def _init_profiles(self) -> None:
        pfile = self._profiles_path()
        if not os.path.isfile(pfile):
            names: list[str] = []
            for cand in (
                os.path.join(self.state_dir, "wifi.txt"),
                "/boot/efi/wifi.txt",
                "/boot/efi/WIFI.TXT",
            ):
                if os.path.isfile(cand):
                    try:
                        with open(cand, "r", encoding="utf-8", errors="replace") as f:
                            for raw_line in f:
                                line = raw_line.strip()
                                if not line or line.startswith("#") or "=" not in line:
                                    continue
                                k, v = line.split("=", 1)
                                if k.strip().upper() == "PROFILES":
                                    names = [x.strip() for x in v.split(",") if x.strip()][: self.MAX_PROFILES]
                                    break
                    except Exception:
                        pass
                    if names:
                        break
            if not names:
                names = ["Standard"]
            profiles = []
            for idx, nm in enumerate(names):
                profiles.append(
                    {
                        "id": f"p{idx + 1}",
                        "name": nm[:24],
                        "color": self.PROFILE_COLORS[idx % len(self.PROFILE_COLORS)],
                        "pin_hash": "",
                        "features": None,
                    }
                )
            self._save_profiles_raw(profiles)
        if not os.path.isfile(self._active_profile_path()):
            profiles = self._load_profiles_raw()
            first_id = profiles[0]["id"] if profiles else "p1"
            self._write_active_profile_id(first_id)

    def _load_profiles_raw(self) -> list[dict]:
        pfile = self._profiles_path()
        try:
            with open(pfile, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list) and data:
                return data[: self.MAX_PROFILES]
        except Exception:
            pass
        return [{"id": "p1", "name": "Standard", "color": "#3b82f6", "pin_hash": "", "features": None}]

    def _save_profiles_raw(self, profiles: list[dict]) -> None:
        pfile = self._profiles_path()
        tmp = pfile + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(profiles[: self.MAX_PROFILES], f, indent=2)
        os.replace(tmp, pfile)

    def _write_active_profile_id(self, profile_id: str) -> None:
        ap = self._active_profile_path()
        tmp = ap + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(profile_id.strip() + "\n")
        os.replace(tmp, ap)

    def get_active_profile_id(self) -> str:
        try:
            with open(self._active_profile_path(), "r", encoding="utf-8") as f:
                val = f.read().strip()
                if val:
                    return val
        except Exception:
            pass
        return "p1"

    def get_profiles_public(self) -> dict:
        with self.lock:
            raw = self._load_profiles_raw()
            active_id = self.get_active_profile_id()
        pub = []
        active_obj = None
        for p in raw:
            item = {
                "id": p.get("id", "p1"),
                "name": p.get("name", "Standard"),
                "color": p.get("color", "#3b82f6"),
                "has_pin": bool(p.get("pin_hash")),
                "features": p.get("features"),
            }
            if item["id"] == active_id:
                active_obj = item
            pub.append(item)
        if active_obj is None and pub:
            active_obj = pub[0]
            active_id = pub[0]["id"]
        return {
            "active_id": active_id,
            "active_profile": active_obj,
            "profiles": pub,
            "max_profiles": self.MAX_PROFILES,
        }

    def save_profile(
        self,
        profile_id: str | None,
        name: str,
        color: str | None = None,
        pin: str | None = None,
        clear_pin: bool = False,
        features: dict | None = None,
    ) -> tuple[bool, str, dict | None]:
        clean_name = name.strip()[:24]
        if not clean_name:
            return False, "Profile name required", None
        with self.lock:
            profiles = self._load_profiles_raw()
            target = None
            if profile_id:
                for p in profiles:
                    if p.get("id") == profile_id:
                        target = p
                        break
            if target is not None:
                target["name"] = clean_name
                if color and re.match(r"^#[0-9a-fA-F]{6}$", color.strip()):
                    target["color"] = color.strip()
                if clear_pin:
                    target["pin_hash"] = ""
                elif pin is not None and pin.strip():
                    if not re.match(r"^\d{4}$", pin.strip()):
                        return False, "PIN must be 4 digits", None
                    target["pin_hash"] = self._hash_pin(pin)
                if isinstance(features, dict):
                    target["features"] = {
                        "gmail": features.get("gmail", True) is not False,
                        "youtube": features.get("youtube", True) is not False,
                        "disc": features.get("disc", True) is not False,
                    }
            else:
                if len(profiles) >= self.MAX_PROFILES:
                    return False, f"Maximum of {self.MAX_PROFILES} family profiles reached", None
                existing_ids = {p.get("id") for p in profiles}
                new_id = None
                for i in range(1, self.MAX_PROFILES + 1):
                    cand = f"p{i}"
                    if cand not in existing_ids:
                        new_id = cand
                        break
                if not new_id:
                    return False, "No profile slot available", None
                pin_hash = ""
                if pin is not None and pin.strip():
                    if not re.match(r"^\d{4}$", pin.strip()):
                        return False, "PIN must be 4 digits", None
                    pin_hash = self._hash_pin(pin)
                idx = len(profiles)
                target = {
                    "id": new_id,
                    "name": clean_name,
                    "color": (color.strip() if color and re.match(r"^#[0-9a-fA-F]{6}$", color.strip()) else self.PROFILE_COLORS[idx % len(self.PROFILE_COLORS)]),
                    "pin_hash": pin_hash,
                    "features": (
                        {
                            "gmail": features.get("gmail", True) is not False,
                            "youtube": features.get("youtube", True) is not False,
                            "disc": features.get("disc", True) is not False,
                        }
                        if isinstance(features, dict)
                        else None
                    ),
                }
                profiles.append(target)
            self._save_profiles_raw(profiles)
        return True, "ok", {"id": target["id"], "name": target["name"], "color": target["color"], "has_pin": bool(target.get("pin_hash"))}

    def delete_profile(self, profile_id: str) -> tuple[bool, str]:
        with self.lock:
            profiles = self._load_profiles_raw()
            if len(profiles) <= 1:
                return False, "Cannot delete the last profile"
            new_profiles = [p for p in profiles if p.get("id") != profile_id]
            if len(new_profiles) == len(profiles):
                return False, "Profile not found"
            self._save_profiles_raw(new_profiles)
            if self.get_active_profile_id() == profile_id:
                self._write_active_profile_id(new_profiles[0]["id"])
        prof_dir = os.path.join(self.state_dir, "profiles", profile_id)
        if os.path.isdir(prof_dir):
            shutil.rmtree(prof_dir, ignore_errors=True)
        return True, "ok"

    def switch_profile(self, profile_id: str, pin: str = "") -> tuple[bool, str]:
        with self.lock:
            profiles = self._load_profiles_raw()
            target = None
            for p in profiles:
                if p.get("id") == profile_id:
                    target = p
                    break
            if target is None:
                return False, "Profile not found"
            expected_hash = target.get("pin_hash", "")
            if expected_hash and self._hash_pin(pin) != expected_hash:
                return False, "Invalid PIN"
            self._write_active_profile_id(profile_id)
        req_file = os.path.join(self.state_dir, "profile_switch_requested")
        with open(req_file, "w", encoding="utf-8") as f:
            f.write(profile_id + "\n")
        self.log_proxy("info", f"profile switch requested -> {profile_id} ({target.get('name')})")
        if os.environ.get("MOCK_MODE", "0") != "1":
            pid_file = os.path.join(self.state_dir, "chromium_pid")
            if os.path.isfile(pid_file):
                try:
                    with open(pid_file, "r", encoding="utf-8") as pf:
                        cpid = int(pf.read().strip())
                    os.kill(cpid, 15)
                except Exception:
                    pass
        return True, "switching"

    def reset_profile(self, profile_id: str) -> tuple[bool, str]:
        if not re.match(r"^p[1-5]$", profile_id):
            return False, "Invalid profile id"
        if profile_id == "p1":
            pdir = os.path.join(self.state_dir, "chromium_profile")
        else:
            pdir = os.path.join(self.state_dir, "profiles", profile_id, "chromium_profile")
        if os.path.isdir(pdir):
            shutil.rmtree(pdir, ignore_errors=True)
            os.makedirs(pdir, exist_ok=True)
        fb = os.path.join(self.state_dir, f"last_frame_{profile_id}.fb")
        if os.path.isfile(fb):
            try:
                os.remove(fb)
            except OSError:
                pass
        return True, "reset"

    # --- Laptop Hardware & Overlay Controls ---
    def get_battery_info(self) -> dict | None:
        if os.environ.get("MOCK_MODE", "0") == "1":
            return {"present": True, "percent": 85, "status": "Discharging"}
        ps_dir = "/sys/class/power_supply"
        if not os.path.isdir(ps_dir):
            return None
        try:
            for name in sorted(os.listdir(ps_dir)):
                if not name.startswith("BAT"):
                    continue
                cap_path = os.path.join(ps_dir, name, "capacity")
                st_path = os.path.join(ps_dir, name, "status")
                if os.path.isfile(cap_path):
                    with open(cap_path, "r", encoding="utf-8") as f:
                        pct = int(f.read().strip())
                    st = "Unknown"
                    if os.path.isfile(st_path):
                        with open(st_path, "r", encoding="utf-8") as f:
                            st = f.read().strip()
                    return {"present": True, "percent": max(0, min(100, pct)), "status": st}
        except Exception:
            pass
        return None

    def get_overlay_usage_pct(self) -> int | None:
        target = "/mnt/5s-backing" if os.path.ismount("/mnt/5s-backing") else self.state_dir
        try:
            st = os.statvfs(target)
            if st.f_blocks > 0:
                used = st.f_blocks - st.f_bfree
                return int(round((used / st.f_blocks) * 100))
        except Exception:
            pass
        return None

    def _amixer_card_args(self) -> list[str]:
        return ["-c", "PCH"] if os.path.exists("/proc/asound/PCH") else []

    def _read_volume_state(self) -> tuple[int, bool]:
        if os.environ.get("MOCK_MODE", "0") == "1" or not shutil.which("amixer"):
            return getattr(self, "_mock_volume", 80), getattr(self, "_mock_muted", False)
        card_args = self._amixer_card_args()
        try:
            res = subprocess.run(
                ["amixer", "-M", *card_args, "get", "Master"],
                capture_output=True, text=True, timeout=1.5, check=False,
            )
            if res.returncode != 0:
                res = subprocess.run(
                    ["amixer", *card_args, "get", "Master"],
                    capture_output=True, text=True, timeout=1.5, check=False,
                )
            if res.returncode == 0:
                out = res.stdout or ""
                m = re.search(r"\[(\d{1,3})%\]", out)
                if m:
                    vol = max(0, min(100, int(m.group(1))))
                    muted = "[off]" in out and "[on]" not in out
                    return vol, muted
        except Exception:
            pass
        return getattr(self, "_mock_volume", 80), getattr(self, "_mock_muted", False)

    def get_hw_status(self) -> dict:
        vol, muted = self._read_volume_state()
        bri = 80
        if os.environ.get("MOCK_MODE", "0") != "1":
            bl_dir = "/sys/class/backlight"
            if os.path.isdir(bl_dir):
                try:
                    for name in sorted(os.listdir(bl_dir)):
                        cur_p = os.path.join(bl_dir, name, "brightness")
                        max_p = os.path.join(bl_dir, name, "max_brightness")
                        if os.path.isfile(cur_p) and os.path.isfile(max_p):
                            cur_v = int(open(cur_p, "r").read().strip())
                            max_v = max(1, int(open(max_p, "r").read().strip()))
                            bri = max(1, min(100, int(round((cur_v / max_v) * 100))))
                            break
                except Exception:
                    pass
        return {
            "battery": self.get_battery_info(),
            "volume": vol,
            "muted": muted,
            "hw_vol_keys": os.environ.get("MOCK_MODE", "0") != "1" and os.path.exists("/run/5s-boot-marks"),
            "brightness": bri,
            "overlay_usage_pct": self.get_overlay_usage_pct(),
        }

    def set_volume(self, pct: int) -> tuple[bool, int]:
        ok, val, _ = self.adjust_volume(percent=pct)
        return ok, val

    def adjust_volume(
        self,
        percent: int | None = None,
        delta: int | None = None,
        mute: str | bool | None = None,
    ) -> tuple[bool, int, bool]:
        cur_vol, cur_muted = self._read_volume_state()
        target_vol = cur_vol
        target_muted = cur_muted

        if mute == "toggle":
            target_muted = not cur_muted
        elif isinstance(mute, bool):
            target_muted = mute

        if percent is not None:
            target_vol = max(0, min(100, int(percent)))
            if mute is None:
                target_muted = target_vol == 0
        elif delta is not None:
            target_vol = max(0, min(100, cur_vol + int(delta)))
            if mute is None and (int(delta) > 0 or target_vol > 0):
                target_muted = False

        self._mock_volume = target_vol
        self._mock_muted = target_muted

        if os.environ.get("MOCK_MODE", "0") == "1" or not shutil.which("amixer"):
            return True, target_vol, target_muted

        card_args = self._amixer_card_args()
        try:
            if mute == "toggle" and percent is None and delta is None:
                res = subprocess.run(
                    ["amixer", "-M", *card_args, "-q", "sset", "Master", "toggle"],
                    timeout=1.5, check=False,
                )
            else:
                sw = "mute" if target_muted else "unmute"
                res = subprocess.run(
                    ["amixer", "-M", *card_args, "-q", "sset", "Master", f"{target_vol}%", sw],
                    timeout=1.5, check=False,
                )
                if res.returncode == 0 and not target_muted and target_vol > 0:
                    for ctrl in ("Speaker", "Bass Speaker", "Headphone", "PCM", "Front"):
                        subprocess.run(
                            ["amixer", "-M", *card_args, "-q", "sset", ctrl, "100%", "unmute"],
                            timeout=1.0, check=False,
                        )
            if res.returncode == 0:
                vol_now, muted_now = self._read_volume_state()
                self._mock_volume = vol_now
                self._mock_muted = muted_now
                return True, vol_now, muted_now
            return True, target_vol, target_muted
        except Exception:
            return False, target_vol, target_muted

    def set_brightness(self, pct: int) -> tuple[bool, int]:
        pct = max(5, min(100, int(pct)))
        if os.environ.get("MOCK_MODE", "0") != "1":
            bl_dir = "/sys/class/backlight"
            if os.path.isdir(bl_dir):
                try:
                    for name in sorted(os.listdir(bl_dir)):
                        cur_p = os.path.join(bl_dir, name, "brightness")
                        max_p = os.path.join(bl_dir, name, "max_brightness")
                        if os.path.isfile(cur_p) and os.path.isfile(max_p):
                            max_v = max(1, int(open(max_p, "r").read().strip()))
                            val = max(1, int(round((pct / 100.0) * max_v)))
                            with open(cur_p, "w", encoding="utf-8") as f:
                                f.write(str(val))
                            return True, pct
                except Exception:
                    return False, pct
        return True, pct

    def trigger_power(self, action: str) -> tuple[bool, str]:
        if action not in ("poweroff", "reboot"):
            return False, "Invalid action"
        self.log_proxy("info", f"power action requested: {action}")
        if os.environ.get("MOCK_MODE", "0") == "1" or not os.path.exists("/run/5s-boot-marks"):
            return True, action
        if action == "reboot":
            with open(os.path.join(self.state_dir, "reboot_requested"), "w", encoding="utf-8") as f:
                f.write("1\n")
        try:
            os.kill(1, 15)
        except Exception as exc:
            return False, str(exc)
        return True, action

    def scan_wifi(self) -> list[dict]:
        if os.environ.get("MOCK_MODE", "0") == "1":
            return [
                {"ssid": "HomeWiFi-5G", "security": "psk", "signal": "****"},
                {"ssid": "GuestWiFi", "security": "open", "signal": "**"},
            ]
        iface = "wlan0"
        try:
            for name in sorted(os.listdir("/sys/class/net")):
                if name.startswith("wl"):
                    iface = name
                    break
        except OSError:
            pass
        try:
            subprocess.run(["iwctl", "station", iface, "scan"], capture_output=True, text=True, timeout=4.0, check=False)
            time.sleep(0.8)
            res = subprocess.run(
                ["iwctl", "station", iface, "get-networks"],
                capture_output=True,
                text=True,
                timeout=4.0,
                check=False,
            )
            ansi_re = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
            networks: list[dict] = []
            seen: set[str] = set()
            for raw_ln in (res.stdout or "").splitlines():
                clean = ansi_re.sub("", raw_ln).strip()
                if not clean or clean.startswith("Available") or clean.startswith("Network name") or clean.startswith("---"):
                    continue
                if clean.startswith(">"):
                    clean = clean[1:].strip()
                parts = re.split(r"\s{2,}", clean)
                if len(parts) >= 2:
                    ssid = parts[0].strip()
                    sec = parts[1].strip() if len(parts) >= 2 else ""
                    sig = parts[2].strip() if len(parts) >= 3 else ""
                    if ssid and ssid not in seen:
                        seen.add(ssid)
                        networks.append({"ssid": ssid, "security": sec, "signal": sig})
            return networks
        except Exception as exc:
            self.log_proxy("warn", f"scan_wifi failed: {exc}")
            return []

    def is_wifi_configured(self) -> bool:
        if os.environ.get("SKIP_WIFI_SETUP") == "1":
            return True
        return os.path.exists(os.path.join(self.state_dir, "wifi_configured"))

    def configure_wifi(self, ssid: str, password: str) -> tuple[bool, str]:
        ssid = ssid.strip()
        if not ssid or "/" in ssid or "\n" in ssid or "\r" in ssid:
            return False, "Invalid Wi-Fi network name"
        if "\n" in password or "\r" in password:
            return False, "Invalid Wi-Fi password"

        self.log_proxy("info", f"configure_wifi requested for SSID='{ssid}'")
        mock_mode = os.environ.get("MOCK_MODE", "0") == "1"
        iwd_dir = os.environ.get("IWD_DIR") or (
            os.path.join(self.state_dir, "iwd") if mock_mode else "/var/lib/iwd"
        )
        os.makedirs(iwd_dir, exist_ok=True)
        psk_path = os.path.join(iwd_dir, f"{ssid}.psk")
        fd = os.open(psk_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            if password:
                f.write(f"[Security]\nPassphrase={password}\n")
            else:
                f.write("[Settings]\nAutoConnect=true\n")

        bin_dir = os.environ.get("BIN_DIR") or os.path.dirname(os.path.abspath(__file__))
        net_script = os.path.join(bin_dir, "5s-net-fast.sh")
        if not os.path.exists(net_script):
            net_script = os.path.abspath(
                os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "net", "5s-net-fast.sh")
            )
        if os.path.exists(net_script):
            env = os.environ.copy()
            env["PROXY_URL"] = f"http://127.0.0.1:{self.port}"
            res = subprocess.run(
                [net_script, "--connect", ssid, "--state-dir", self.state_dir],
                env=env,
                capture_output=True,
                text=True,
                check=False,
                timeout=35,
            )
            if res.returncode != 0:
                self.log_proxy("error", f"5s-net-fast.sh --connect failed (rc={res.returncode}): {res.stderr.strip()}")
                return False, f"Failed to connect to {ssid}"

        with open(os.path.join(self.state_dir, "wifi_configured"), "w", encoding="utf-8") as f:
            f.write(f"{ssid}\n")
        with self.lock:
            self.ssid = ssid
        self.log_proxy("info", f"configure_wifi succeeded for SSID='{ssid}'")
        return True, "Connected"

    def get_wifi_info(self, allow_subprocess: bool = False) -> dict:
        with self.lock:
            ssid = self.ssid
            pct = self.signal_percent
            dbm = self.signal_dbm
            online = self.online

        if not ssid:
            cfg_path = os.path.join(self.state_dir, "wifi_configured")
            if os.path.isfile(cfg_path):
                try:
                    with open(cfg_path, "r", encoding="utf-8", errors="replace") as f:
                        ssid = f.readline().strip()
                except OSError:
                    pass

        if os.environ.get("MOCK_MODE", "0") == "1":
            if pct is None and dbm is None and online and ssid:
                pct = 82
                dbm = -55
            return {"ssid": ssid, "signal_percent": pct, "signal_dbm": dbm}

        # Fast path: read /proc/net/wireless (<0.1ms, no subprocess)
        if os.path.isfile("/proc/net/wireless"):
            try:
                with open("/proc/net/wireless", "r", encoding="utf-8", errors="replace") as f:
                    lines = f.read().splitlines()
                for ln in lines[2:]:
                    if ":" not in ln:
                        continue
                    iface_part, rest = ln.split(":", 1)
                    iface_name = iface_part.strip()
                    if not iface_name:
                        continue
                    cols = rest.split()
                    if len(cols) >= 3:
                        try:
                            link_val = float(cols[1].rstrip("."))
                            level_val = float(cols[2].rstrip("."))
                            if level_val > 110:
                                level_val -= 256.0
                            dbm_cand = int(round(level_val)) if level_val < 0 else None
                            if 0 < link_val <= 70:
                                pct_cand = min(100, max(0, int(round(link_val * 100.0 / 70.0))))
                            elif dbm_cand is not None:
                                pct_cand = min(100, max(0, int(round(2 * (dbm_cand + 100)))))
                            else:
                                pct_cand = None
                            if pct_cand is not None:
                                pct = pct_cand
                            if dbm_cand is not None:
                                dbm = dbm_cand
                            if iface_name.startswith("wl"):
                                break
                        except ValueError:
                            continue
            except OSError:
                pass

        # Fallback: iwctl station <iface> show (rate-limited, only when allow_subprocess=True)
        now = time.monotonic()
        if allow_subprocess and (pct is None or not ssid) and (now - self._last_wifi_probe >= 5.0):
            self._last_wifi_probe = now
            iface = "wlan0"
            try:
                for name in sorted(os.listdir("/sys/class/net")):
                    if name.startswith("wl"):
                        iface = name
                        break
            except OSError:
                pass
            try:
                res = subprocess.run(
                    ["iwctl", "station", iface, "show"],
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                    check=False,
                )
                ansi_re = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
                for raw_ln in (res.stdout or "").splitlines():
                    clean = ansi_re.sub("", raw_ln).strip()
                    m_ssid = re.match(r"Connected network\s+(.+)$", clean, re.IGNORECASE)
                    if m_ssid and not ssid:
                        ssid = m_ssid.group(1).strip()
                    m_rssi = re.match(r"RSSI\s+(-?\d+)\s*dBm", clean, re.IGNORECASE)
                    if m_rssi:
                        dbm = int(m_rssi.group(1))
                        pct = min(100, max(0, 2 * (dbm + 100)))
                if ssid or pct is not None or dbm is not None:
                    with self.lock:
                        if ssid and not self.ssid:
                            self.ssid = ssid
                        if pct is not None:
                            self.signal_percent = pct
                        if dbm is not None:
                            self.signal_dbm = dbm
            except Exception:
                pass

        return {"ssid": ssid, "signal_percent": pct, "signal_dbm": dbm}

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5.0, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cache (
                    url TEXT PRIMARY KEY,
                    status INTEGER NOT NULL,
                    content_type TEXT NOT NULL,
                    body BLOB NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS app_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "INSERT OR IGNORE INTO app_state (key, value) VALUES ('gmail_html', ?)",
                (DEFAULT_GMAIL_HTML,),
            )
            conn.execute(
                "INSERT OR IGNORE INTO app_state (key, value) VALUES ('youtube_html', ?)",
                (DEFAULT_YT_HTML,),
            )
            conn.commit()
        finally:
            conn.close()

    def get_cache(self, url: str):
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT status, content_type, body FROM cache WHERE url = ?",
                (url,),
            ).fetchone()
            return row
        finally:
            conn.close()

    def put_cache(self, url: str, status: int, content_type: str, body: bytes) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO cache (url, status, content_type, body, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                    status=excluded.status,
                    content_type=excluded.content_type,
                    body=excluded.body,
                    updated_at=excluded.updated_at
                """,
                (url, status, content_type, body, time.time()),
            )
            conn.commit()
        finally:
            conn.close()

    def cached_count(self) -> int:
        conn = self._connect()
        try:
            row = conn.execute("SELECT COUNT(*) FROM cache").fetchone()
            return int(row[0]) if row else 0
        finally:
            conn.close()

    def get_app_state(self) -> tuple[str, str]:
        conn = self._connect()
        try:
            rows = dict(conn.execute("SELECT key, value FROM app_state").fetchall())
            return (
                rows.get("gmail_html", DEFAULT_GMAIL_HTML),
                rows.get("youtube_html", DEFAULT_YT_HTML),
            )
        finally:
            conn.close()

    def save_snapshot(self, gmail_html: str | None = None, youtube_html: str | None = None) -> None:
        conn = self._connect()
        try:
            if gmail_html is not None:
                conn.execute(
                    "INSERT OR REPLACE INTO app_state (key, value) VALUES ('gmail_html', ?)",
                    (gmail_html,),
                )
            if youtube_html is not None:
                conn.execute(
                    "INSERT OR REPLACE INTO app_state (key, value) VALUES ('youtube_html', ?)",
                    (youtube_html,),
                )
            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        finally:
            conn.close()

    def broadcast_sse(self, event_name: str, payload: dict) -> None:
        msg = f"event: {event_name}\ndata: {json.dumps(payload)}\n\n".encode("utf-8")
        with self.lock:
            for q in list(self.sse_clients):
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    pass

    def broadcast_delta(self, payload: dict) -> None:
        self.broadcast_sse("delta", payload)

    def broadcast_disc(self, payload: dict) -> None:
        self.broadcast_sse("disc", payload)

    def fetch_and_cache(self, url: str) -> bool:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "5s-browser/0.1"})
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                status = resp.getcode()
                ctype = resp.headers.get("Content-Type", "text/html; charset=utf-8")
                body = resp.read()
                self.put_cache(url, status, ctype, body)
                return True
        except Exception as exc:
            self.log_proxy("error", f"fetch_and_cache({url}) failed: {exc}")
            return False

    def update_network_state(self, data: dict) -> None:
        is_online = bool(data.get("online", True))
        ssid = str(data.get("ssid", "") or "")
        ip = str(data.get("ip", "") or "")
        gw = str(data.get("gw", "") or "")
        internet_ok = bool(data.get("internet_ok", is_online))
        net_error = str(data.get("error", "") or "")
        sig_pct = data.get("signal_percent")
        sig_dbm = data.get("signal_dbm")

        with self.lock:
            self.online = is_online
            if ssid:
                self.ssid = ssid
            if ip:
                self.ip = ip
            if gw:
                self.gw = gw
            if isinstance(sig_pct, (int, float)):
                self.signal_percent = min(100, max(0, int(sig_pct)))
            if isinstance(sig_dbm, (int, float)):
                self.signal_dbm = int(sig_dbm)
                if not isinstance(sig_pct, (int, float)):
                    self.signal_percent = min(100, max(0, 2 * (self.signal_dbm + 100)))
            self.internet_ok = internet_ok
            self.net_error = "" if is_online else net_error

        if is_online:
            self.log_proxy("info", f"network online: ssid='{self.ssid}' ip='{self.ip}' gw='{self.gw}'")
            if os.environ.get("MOCK_MODE", "0") != "1":
                try:
                    with open("/dev/kmsg", "w", encoding="utf-8") as kf:
                        kf.write(f"<6>5s-browser: network online (ssid={self.ssid} ip={self.ip})\n")
                except OSError:
                    pass
            self.trigger_online_sync()
        else:
            wifi = self.get_wifi_info(allow_subprocess=False)
            self.log_proxy("warn", f"network offline/error: ssid='{self.ssid}' err='{self.net_error}'")
            self.broadcast_sse(
                "net_status",
                {
                    "online": False,
                    "ssid": wifi["ssid"],
                    "signal_percent": wifi["signal_percent"],
                    "signal_dbm": wifi["signal_dbm"],
                    "ip": self.ip,
                    "error": self.net_error,
                },
            )

    def trigger_online_sync(self) -> None:
        with self.lock:
            self.online = True
            urls = list(self.watch_urls)
        if not urls:
            conn = self._connect()
            try:
                urls = [r[0] for r in conn.execute("SELECT url FROM cache").fetchall()]
            finally:
                conn.close()

        def _worker():
            updated = False
            for u in urls:
                if self.fetch_and_cache(u):
                    updated = True
            with self.lock:
                self.last_sync = time.time()
            gmail_html, yt_html = self.get_app_state()
            wifi = self.get_wifi_info(allow_subprocess=False)
            self.broadcast_delta(
                {
                    "updated": updated,
                    "last_sync": self.last_sync,
                    "ssid": wifi["ssid"],
                    "signal_percent": wifi["signal_percent"],
                    "signal_dbm": wifi["signal_dbm"],
                    "ip": self.ip,
                    "gmail_html": gmail_html,
                    "youtube_html": yt_html,
                }
            )

        threading.Thread(target=_worker, daemon=True).start()


def render_wifi_setup_html(features: dict[str, bool] | None = None) -> bytes:
    if features is None:
        features = {"gmail": True, "youtube": True, "disc": True}
    enabled_net = []
    if features.get("gmail", True):
        enabled_net.append("Gmail")
    if features.get("youtube", True):
        enabled_net.append("YouTube")
    subtitle_target = " &amp; ".join(enabled_net) if enabled_net else "online services"
    disc_btn_html = (
        '<button id="btn-offline-disc" type="button" class="btn-secondary">Watch DVD / Blu-ray Offline</button>'
        if features.get("disc", True)
        else ""
    )
    disc_js = (
        'document.getElementById("btn-offline-disc").addEventListener("click", function () {\n'
        '      window.location.href = "/app?tab=disc";\n'
        '    });'
        if features.get("disc", True)
        else ""
    )
    html = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>5s-browser Wi-Fi Setup</title>
<style>
  html, body {{ margin: 0; padding: 0; width: 100vw; height: 100vh; overflow: hidden; font-family: sans-serif; background: #0f172a; color: #f8fafc; display: flex; align-items: center; justify-content: center; }}
  .card {{ width: 420px; background: #1e293b; border-radius: 10px; padding: 28px; box-shadow: 0 10px 30px rgba(0,0,0,0.4); }}
  h1 {{ margin: 0 0 8px 0; font-size: 20px; }}
  p {{ margin: 0 0 20px 0; font-size: 13px; color: #94a3b8; }}
  label {{ display: block; font-size: 13px; margin-bottom: 6px; color: #cbd5e1; }}
  input {{ width: 100%; box-sizing: border-box; padding: 10px; margin-bottom: 14px; border: 1px solid #334155; border-radius: 6px; background: #0f172a; color: #fff; font-size: 14px; }}
  button {{ width: 100%; padding: 11px; border: none; border-radius: 6px; background: #3b82f6; color: #fff; font-size: 15px; font-weight: bold; cursor: pointer; }}
  .btn-secondary {{ margin-top: 10px; background: #334155; font-size: 13px; padding: 9px; }}
  .btn-scan {{ margin-bottom: 10px; background: #0f766e; font-size: 13px; padding: 8px; }}
  #scan-list {{ display: none; max-height: 120px; overflow-y: auto; margin-bottom: 12px; border: 1px solid #334155; border-radius: 6px; background: #0f172a; }}
  .net-item {{ padding: 7px 10px; font-size: 13px; cursor: pointer; display: flex; justify-content: space-between; border-bottom: 1px solid #1e293b; }}
  .net-item:hover {{ background: #1e293b; }}
  .diag-link {{ margin-top: 12px; text-align: center; font-size: 12px; color: #64748b; }}
  .diag-link a {{ color: #38bdf8; text-decoration: none; }}
  .pw-wrap {{ display: flex; gap: 8px; margin-bottom: 14px; }}
  .pw-wrap input {{ flex: 1; margin-bottom: 0; }}
  .pw-masked {{ -webkit-text-security: disc; }}
  .btn-toggle-pw {{ width: auto; flex: 0 0 auto; padding: 0 12px; background: #334155; color: #e2e8f0; font-size: 13px; font-weight: normal; border-radius: 6px; border: 1px solid #475569; cursor: pointer; }}
  .btn-toggle-pw:hover {{ background: #475569; }}
  #msg {{ margin-top: 12px; font-size: 13px; color: #fbbf24; min-height: 18px; }}
</style>
</head>
<body>
  <div class="card">
    <h1>Connect to Wi-Fi</h1>
    <p>One-time setup for {subtitle_target}. Everything else is automatic.</p>
    <button id="btn-scan-wifi" type="button" class="btn-scan">Scan Wi-Fi Networks</button>
    <div id="scan-list"></div>
    <div id="wifi-form" role="form">
      <label for="ssid">Wi-Fi Name (SSID)</label>
      <input id="ssid" name="wifi_ssid" type="text" autocomplete="off" spellcheck="false" autocapitalize="off" required autofocus placeholder="Your Wi-Fi network">
      <label for="password">Wi-Fi Password</label>
      <div class="pw-wrap">
        <input id="password" name="wifi_passphrase" type="text" class="pw-masked" autocomplete="off" spellcheck="false" autocapitalize="off" placeholder="WPA2 passphrase">
        <button id="btn-toggle-pw" type="button" class="btn-toggle-pw" aria-label="Show password" aria-pressed="false">Show</button>
      </div>
      <button id="btn-connect-wifi" type="button">Connect &amp; Start</button>
    </div>
    {disc_btn_html}
    <div id="msg"></div>
    <div class="diag-link"><a href="/diag">System Diagnostics (F12)</a></div>
  </div>
  <script>
    {disc_js}
    (function () {{
      const pwInput = document.getElementById("password");
      const toggleBtn = document.getElementById("btn-toggle-pw");
      if (pwInput && toggleBtn) {{
        toggleBtn.addEventListener("click", function () {{
          const showing = !pwInput.classList.contains("pw-masked");
          pwInput.classList.toggle("pw-masked", showing);
          toggleBtn.textContent = showing ? "Show" : "Hide";
          toggleBtn.setAttribute("aria-label", showing ? "Show password" : "Hide password");
          toggleBtn.setAttribute("aria-pressed", showing ? "false" : "true");
          pwInput.focus();
        }});
      }}
    }})();
    window.addEventListener("keydown", function (e) {{
      if (e.key === "F12") {{ e.preventDefault(); window.location.href = "/diag"; }}
    }});
    document.getElementById("btn-scan-wifi").addEventListener("click", async function () {{
      const list = document.getElementById("scan-list");
      const msg = document.getElementById("msg");
      msg.textContent = "Scanning Wi-Fi networks...";
      try {{
        const res = await fetch("/__5s__/wifi-scan");
        const data = await res.json();
        const nets = data.networks || [];
        list.innerHTML = "";
        if (nets.length === 0) {{
          list.style.display = "none";
          msg.textContent = "No Wi-Fi networks found yet. Check Diagnostics (F12).";
          return;
        }}
        nets.forEach(function (n) {{
          const row = document.createElement("div");
          row.className = "net-item";
          const left = document.createElement("span");
          left.textContent = n.ssid;
          const right = document.createElement("span");
          right.style.color = "#94a3b8";
          right.textContent = [n.security, n.signal].filter(Boolean).join(" ");
          row.appendChild(left);
          row.appendChild(right);
          row.addEventListener("click", function () {{
            document.getElementById("ssid").value = n.ssid;
            document.getElementById("password").focus();
          }});
          list.appendChild(row);
        }});
        list.style.display = "block";
        msg.textContent = "Select a network or enter SSID manually.";
      }} catch (err) {{
        msg.textContent = "Scan error: " + err;
      }}
    }});
    async function submitWifiSetup() {{
      const msg = document.getElementById("msg");
      const ssidEl = document.getElementById("ssid");
      const pwEl = document.getElementById("password");
      const ssid = ssidEl.value.trim();
      if (!ssid) {{
        msg.textContent = "Please enter a Wi-Fi name (SSID).";
        ssidEl.focus();
        return;
      }}
      msg.textContent = "Connecting...";
      const password = pwEl.value;
      try {{
        const res = await fetch("/__5s__/wifi-setup", {{
          method: "POST",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify({{ ssid: ssid, password: password }})
        }});
        const data = await res.json();
        if (data.ok) {{
          pwEl.value = "";
          window.location.href = data.redirect || "/app";
        }} else {{
          msg.textContent = data.error || "Connection failed";
        }}
      }} catch (err) {{
        msg.textContent = "Setup error: " + err;
      }}
    }}
    document.getElementById("btn-connect-wifi").addEventListener("click", submitWifiSetup);
    document.getElementById("wifi-form").addEventListener("keydown", function (e) {{
      if (e.key === "Enter") {{
        e.preventDefault();
        submitWifiSetup();
      }}
    }});
    setInterval(async function () {{
      try {{
        const r = await fetch("/__5s__/status");
        const st = await r.json();
        if (st && st.online) {{
          window.location.href = "/app";
        }}
      }} catch (_) {{}}
    }}, 2000);
  </script>
</body>
</html>
"""
    return html.encode("utf-8")


def format_wifi_status(ssid: str, signal_percent: int | None) -> str:
    if ssid and signal_percent is not None:
        return f"{ssid} ({signal_percent}%)"
    if ssid:
        return f"{ssid}"
    return "No Wi-Fi"


def render_app_html(state: ProxyState, requested_tab: str = "") -> bytes:
    features = state.get_features()
    needs_wifi = features["media"] or features["discover"] or features["gmail"] or features["youtube"]
    if not state.is_wifi_configured() and not (state.online and state.ip) and needs_wifi and not (requested_tab == "disc" and features["disc"]):
        return render_wifi_setup_html(features)

    enabled_tabs = [t for t in ("media", "discover", "gmail", "youtube", "disc") if features[t]]
    if requested_tab == "jellyfin":
        requested_tab = "media"
    elif requested_tab == "jukebox":
        requested_tab = "discover"
    if requested_tab in enabled_tabs:
        active_tab = requested_tab
    elif enabled_tabs:
        active_tab = enabled_tabs[0]
    else:
        active_tab = ""

    gmail_html, yt_html = state.get_app_state()
    pill_text = "● Live" if state.online else "● Cached (Connecting...)"
    pill_color = "#4ade80" if state.online else "#fbbf24"
    wifi = state.get_wifi_info(allow_subprocess=False)
    wifi_text = html_lib.escape(format_wifi_status(wifi["ssid"], wifi["signal_percent"]))
    wifi_title = html_lib.escape(
        f"{wifi['ssid']} ({wifi['signal_percent']}%, {wifi['signal_dbm']} dBm)"
        if wifi["ssid"] and wifi["signal_percent"] is not None and wifi["signal_dbm"] is not None
        else (wifi["ssid"] or "Wi-Fi Network & Signal")
    )

    svg_gmail = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="1.75" y="3" width="12.5" height="10" rx="1.5"/><path d="M2 4l6 4.5L14 4"/></svg>'
    svg_yt = '<svg viewBox="0 0 16 16" fill="currentColor"><path d="M5.5 3.8v8.4L12.5 8l-7-4.2z"/></svg>'
    svg_disc = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="8" cy="8" r="6"/><circle cx="8" cy="8" r="1.8"/></svg>'
    svg_media = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="12" height="9" rx="1.5"/><path d="M6 14h4"/><path d="M8 12v2"/></svg>'
    svg_discover = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M6 12V4l7-1.5V10.5"/><circle cx="4.5" cy="12" r="1.5"/><circle cx="11.5" cy="10.5" r="1.5"/></svg>'
    svg_wifi = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M2.2 6.2a8.5 8.5 0 0 1 11.6 0"/><path d="M4.6 8.9a5.2 5.2 0 0 1 6.8 0"/><circle cx="8" cy="12" r="1" fill="currentColor" stroke="none"/></svg>'

    tab_buttons = []
    if features["media"]:
        cls = "tab-btn active" if active_tab == "media" else "tab-btn"
        tab_buttons.append(f'<button id="tab-btn-media" class="{cls}">{svg_media}<span>Jellyfin</span><kbd>F1</kbd></button>')
    if features["discover"]:
        cls = "tab-btn active" if active_tab == "discover" else "tab-btn"
        tab_buttons.append(f'<button id="tab-btn-discover" class="{cls}">{svg_discover}<span>Jukebox</span><kbd>F6</kbd></button>')
    if features["gmail"]:
        cls = "tab-btn active" if active_tab == "gmail" else "tab-btn"
        tab_buttons.append(f'<button id="tab-btn-gmail" class="{cls}">{svg_gmail}<span>Gmail</span><kbd>F2</kbd></button>')
    if features["youtube"]:
        cls = "tab-btn active" if active_tab == "youtube" else "tab-btn"
        tab_buttons.append(f'<button id="tab-btn-youtube" class="{cls}">{svg_yt}<span>YouTube</span><kbd>F3</kbd></button>')
    if features["disc"]:
        cls = "tab-btn active" if active_tab == "disc" else "tab-btn"
        tab_buttons.append(f'<button id="tab-btn-disc" class="{cls}">{svg_disc}<span>Disc</span><span id="disc-tab-dot" class="disc-dot" hidden></span><kbd>F5</kbd></button>')
    tabs_html = "\n      ".join(tab_buttons)

    panes = []
    if features["media"]:
        cls = "pane active" if active_tab == "media" else "pane"
        panes.append(
            f'<div id="pane-media" class="{cls}">\n'
            '      <div class="disc-card">\n'
            '        <h2>Jellyfin</h2>\n'
            '        <div class="disc-meta">Local media library at <b>http://debian.local:8096/web/#/home</b></div>\n'
            '        <div class="disc-actions">\n'
            '          <a id="btn-open-media" class="disc-btn" href="http://debian.local:8096/web/#/home" style="text-decoration:none;display:inline-block;">Open Jellyfin</a>\n'
            '        </div>\n'
            '      </div>\n'
            '    </div>'
        )
    if features["discover"]:
        cls = "pane active" if active_tab == "discover" else "pane"
        panes.append(
            f'<div id="pane-discover" class="{cls}">\n'
            '      <div class="disc-card">\n'
            '        <h2>Jukebox</h2>\n'
            '        <div class="disc-meta">Jukebox at <b>http://debian.local:8095/#/discover</b></div>\n'
            '        <div class="disc-actions">\n'
            '          <a id="btn-open-discover" class="disc-btn" href="http://debian.local:8095/#/discover" style="text-decoration:none;display:inline-block;">Open Jukebox</a>\n'
            '        </div>\n'
            '      </div>\n'
            '    </div>'
        )
    if features["gmail"]:
        cls = "pane active" if active_tab == "gmail" else "pane"
        panes.append(f'<div id="pane-gmail" class="{cls}">\n      <div id="gmail-feed">{gmail_html}</div>\n    </div>')
    if features["youtube"]:
        cls = "pane active" if active_tab == "youtube" else "pane"
        panes.append(f'<div id="pane-youtube" class="{cls}">\n      <div id="youtube-feed">{yt_html}</div>\n    </div>')
    if features["disc"]:
        cls = "pane active" if active_tab == "disc" else "pane"
        panes.append(
            f'<div id="pane-disc" class="{cls}">\n'
            '      <div class="disc-card">\n'
            '        <h2 id="disc-title">Optical Drive</h2>\n'
            '        <div id="disc-caps" class="disc-meta">Checking built-in drive...</div>\n'
            '        <div class="disc-actions">\n'
            '          <button id="btn-disc-play" class="disc-btn" disabled>&#9654; Play Disc</button>\n'
            '          <button id="btn-disc-stop" class="disc-btn stop" disabled>&#9632; Stop</button>\n'
            '          <button id="btn-disc-eject" class="disc-btn eject" disabled>&#9167; Eject</button>\n'
            '        </div>\n'
            '        <div id="disc-msg" class="disc-msg"></div>\n'
            '        <div class="disc-keys">\n'
            '          <b>Controls while playing:</b> Space = Play/Pause &bull; &larr;/&rarr; = Seek &bull; &uarr;/&darr; = Volume &bull; j = Subtitles &bull; # = Audio &bull; Esc / q = Return to Browser\n'
            '        </div>\n'
            '      </div>\n'
            '    </div>'
        )
    if not panes:
        panes.append(
            '<div class="pane active" style="background:#0f172a;color:#94a3b8;display:flex;align-items:center;justify-content:center;">'
            'All features are disabled in wifi.txt.'
            '</div>'
        )
    panes_html = "\n    ".join(panes)

    html = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>5s-browser</title>
<style>
  html, body {{ margin: 0; padding: 0; width: 100vw; height: 100vh; overflow: hidden; font-family: system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif; background: #111; color: #eee; }}
  #topbar {{ height: 34px; background: #0f172a; border-bottom: 1px solid rgba(255, 255, 255, 0.08); display: flex; align-items: center; justify-content: space-between; padding: 0 10px; box-sizing: border-box; font-size: 12px; user-select: none; }}
  .tabs {{ display: flex; align-items: center; gap: 6px; }}
  .tab-btn {{ display: inline-flex; align-items: center; gap: 6px; height: 24px; padding: 0 10px; border: 1px solid transparent; border-radius: 6px; background: rgba(255, 255, 255, 0.06); color: #cbd5e1; font-family: inherit; font-size: 12px; font-weight: 500; cursor: pointer; transition: background 0.15s ease, color 0.15s ease, border-color 0.15s ease; outline: none; }}
  .tab-btn:hover {{ background: rgba(255, 255, 255, 0.12); color: #f8fafc; }}
  .tab-btn.active {{ background: #2563eb; border-color: rgba(255, 255, 255, 0.15); color: #ffffff; font-weight: 600; box-shadow: 0 1px 2px rgba(0, 0, 0, 0.25); }}
  .tab-btn svg, #wifi-status svg {{ width: 14px; height: 14px; flex-shrink: 0; display: block; }}
  .tab-btn kbd {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 10px; line-height: 1; padding: 2px 5px; border-radius: 4px; background: rgba(0, 0, 0, 0.25); border: 1px solid rgba(255, 255, 255, 0.12); color: inherit; opacity: 0.85; }}
  .disc-dot {{ width: 6px; height: 6px; border-radius: 50%; background: #4ade80; display: inline-block; }}
  .disc-dot[hidden] {{ display: none; }}
  .topbar-right {{ display: flex; align-items: center; gap: 10px; font-size: 11px; }}
  #wifi-status {{ display: inline-flex; align-items: center; gap: 5px; color: #94a3b8; white-space: nowrap; }}
  #topbar-clock {{ color: #e2e8f0; font-variant-numeric: tabular-nums; white-space: nowrap; }}
  .diag-link-btn {{ display: inline-flex; align-items: center; gap: 4px; height: 22px; padding: 0 8px; border-radius: 5px; border: 1px solid rgba(255, 255, 255, 0.1); background: transparent; color: #94a3b8; font-family: inherit; font-size: 11px; text-decoration: none; cursor: pointer; }}
  .diag-link-btn:hover {{ background: rgba(255, 255, 255, 0.08); color: #e2e8f0; }}
  .diag-link-btn kbd {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 10px; line-height: 1; padding: 1px 4px; border-radius: 3px; background: rgba(0, 0, 0, 0.25); border: 1px solid rgba(255, 255, 255, 0.12); color: inherit; }}
  #status-pill {{ font-size: 11px; font-weight: 500; padding: 2px 8px; border-radius: 999px; background: rgba(255, 255, 255, 0.06); border: 1px solid rgba(255, 255, 255, 0.1); white-space: nowrap; }}
  #viewport {{ position: relative; width: 100%; height: calc(100vh - 34px); }}
  .pane {{ position: absolute; inset: 0; overflow-y: auto; padding: 12px; background: #fff; color: #111; visibility: hidden; pointer-events: none; }}
  .pane.active {{ visibility: visible; pointer-events: auto; }}
  #pane-youtube {{ background: #0f0f0f; color: #f1f1f1; }}
  #pane-disc, #pane-media {{ background: #0f172a; color: #f1f5f9; display: flex; align-items: center; justify-content: center; }}
  .disc-card {{ width: 520px; background: #1e293b; border-radius: 10px; padding: 24px; box-shadow: 0 8px 24px rgba(0,0,0,0.45); }}
  .disc-card h2 {{ margin: 0 0 8px 0; font-size: 20px; }}
  .disc-meta {{ font-size: 13px; color: #94a3b8; margin-bottom: 16px; line-height: 1.5; }}
  .disc-actions {{ display: flex; gap: 10px; margin-bottom: 14px; }}
  .disc-btn {{ border: none; border-radius: 6px; padding: 10px 16px; font-size: 14px; font-weight: bold; cursor: pointer; color: #fff; background: #3b82f6; }}
  .disc-btn:disabled {{ opacity: 0.45; cursor: not-allowed; }}
  .disc-btn.stop {{ background: #dc2626; }}
  .disc-btn.eject {{ background: #475569; }}
  .disc-msg {{ font-size: 13px; color: #fbbf24; min-height: 18px; margin-bottom: 12px; }}
  .disc-keys {{ font-size: 12px; color: #94a3b8; border-top: 1px solid #334155; padding-top: 10px; }}
</style>
</head>
<body>
  <div id="topbar">
    <div class="tabs">
      {tabs_html}
    </div>
    <div class="topbar-right">
      <div id="wifi-status" title="{wifi_title}">{svg_wifi}<span id="wifi-status-text">{wifi_text}</span></div>
      <div id="topbar-clock" title="Local Time">--:--</div>
      <a class="diag-link-btn" href="/diag"><span>Diag</span><kbd>F12</kbd></a>
      <div id="status-pill" style="color: {pill_color};">{pill_text}</div>
    </div>
  </div>
  <div id="viewport">
    {panes_html}
  </div>
  <script>{state.ui_js}</script>
</body>
</html>
"""
    return html.encode("utf-8")


def get_build_info() -> dict:
    info = {
        "version": "",
        "build_tag": os.environ.get("APP_BUILD_TAG", "").strip(),
        "commit": os.environ.get("APP_BUILD_SHA", "").strip(),
        "built_at": os.environ.get("APP_BUILT_AT", "").strip(),
    }
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        "/opt/5s-browser/BUILD_INFO",
        os.path.abspath(os.path.join(here, "..", "BUILD_INFO")),
        os.path.abspath(os.path.join(here, "..", "..", "BUILD_INFO")),
    ]
    for path in candidates:
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    for key in ("version", "build_tag", "commit", "built_at"):
                        val = str(data.get(key, "") or "").strip()
                        if val and not info[key]:
                            info[key] = val
                    break
            except Exception:
                pass
    ver = get_image_version()
    if not info["version"]:
        info["version"] = ver
    if not info["build_tag"]:
        info["build_tag"] = f"v{ver}" if not ver.startswith("v") else ver
    return info


def get_image_version() -> str:
    env_ver = os.environ.get("APP_VERSION", "").strip()
    if env_ver:
        return env_ver
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        "/opt/5s-browser/VERSION",
        os.path.abspath(os.path.join(here, "..", "VERSION")),
        os.path.abspath(os.path.join(here, "..", "..", "VERSION")),
    ]
    for path in candidates:
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    ver = f.read().strip()
                if ver:
                    return ver
            except OSError:
                pass
    return "0.7.0"


def _tail_file(path: str, max_lines: int = 35) -> list[str]:
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
        return lines[-max_lines:]
    except OSError:
        return []


_BOOT_MARK_LABELS: dict[str, tuple[str, str]] = {
    "initramfs_top_uptime": ("Initramfs entered", "kernel"),
    "initramfs_overlay_start_uptime": ("OverlayFS mount start", "kernel"),
    "initramfs_overlay_done_uptime": ("OverlayFS mount done", "kernel"),
    "5s_init_entry_ms": ("5s-init started (PID 1)", "init"),
    "proxy_ready_uptime": ("cache_proxy.py ready", "init"),
    "chromium_exec_uptime": ("Chromium process exec", "ui"),
    "first_app_served_uptime": ("First /app served to Chromium", "ui"),
    "ext_worker_ready_uptime": ("Extension worker started", "ui"),
    "app_page_loaded_uptime": ("/app page loaded in Chromium", "ui"),
    "first_web_loaded_uptime": ("First web app page loaded", "net"),
}


def _add_milestone(
    milestones: dict[str, dict],
    key: str,
    label: str,
    t_s: float,
    phase: str,
    source: str,
) -> None:
    if key in milestones or t_s < 0:
        return
    milestones[key] = {
        "key": key,
        "label": label,
        "t_s": round(t_s, 3),
        "phase": phase,
        "source": source,
    }


def _parse_boot_marks_lines(lines: list[str], milestones: dict[str, dict]) -> float | None:
    init_entry_s: float | None = None
    init_mounts_ms: float | None = None
    for raw in lines:
        ln = raw.strip()
        if not ln or "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        k = k.strip()
        v = v.strip()
        try:
            num = float(v)
        except ValueError:
            continue

        if k == "5s_init_entry_ms":
            init_entry_s = num / 1000.0
            _add_milestone(milestones, "5s_init_entry", "5s-init started (PID 1)", init_entry_s, "init", "marks")
        elif k == "5s_init_mounts_ms":
            init_mounts_ms = num
        elif k.startswith("cage_launch_") and k.endswith("_uptime"):
            tier = k[len("cage_launch_") : -len("_uptime")]
            _add_milestone(
                milestones,
                "cage_launch",
                f"Cage + Chromium launched ({tier})",
                num,
                "ui",
                "marks",
            )
        elif k in _BOOT_MARK_LABELS:
            lbl, phase = _BOOT_MARK_LABELS[k]
            t_val = num / 1000.0 if k.endswith("_ms") else num
            base_key = k[:-7] if k.endswith("_uptime") else (k[:-3] if k.endswith("_ms") else k)
            _add_milestone(milestones, base_key, lbl, t_val, phase, "marks")
        elif k.endswith("_uptime"):
            base_key = k[:-7]
            _add_milestone(milestones, base_key, base_key.replace("_", " "), num, "bg", "marks")

    if init_entry_s is not None and init_mounts_ms is not None:
        _add_milestone(
            milestones,
            "5s_init_mounts_ready",
            f"5s-init mounts ready ({int(round(init_mounts_ms))}ms)",
            init_entry_s + (init_mounts_ms / 1000.0),
            "init",
            "marks",
        )
    return init_entry_s


def read_firmware_boot_timing(
    fpdt_dir: str = "/sys/firmware/acpi/fpdt/boot",
    ev_dir: str = "/sys/firmware/efi/efivars",
    fpdt_table_path: str = "/sys/firmware/acpi/tables/FPDT",
) -> dict:
    """Read pre-kernel power-on timing from ACPI FPDT sysfs and systemd-boot efivars."""
    loader_guid = "4a67b082-0a4c-41cf-b6c7-440b29bb8c4f"
    lines: list[str] = []
    values: dict[str, float | int | str] = {}
    fw_to_kernel_s: float | None = None
    fw_source: str | None = None

    if os.path.isdir(fpdt_dir):
        for fn in sorted(os.listdir(fpdt_dir)):
            fp = os.path.join(fpdt_dir, fn)
            if not os.path.isfile(fp):
                continue
            try:
                with open(fp, "r", encoding="utf-8", errors="replace") as ff:
                    raw_v = ff.read().strip()
                if fn.endswith("_ns") and raw_v.isdigit():
                    sec = int(raw_v) / 1e9
                    lines.append(f"fpdt.{fn}: {raw_v} ({sec:.3f}s)")
                    values[f"fpdt.{fn}"] = round(sec, 4)
                    if fn in ("exitbootservice_end_ns", "exit_boot_services_exit_ns") and sec > 0:
                        fw_to_kernel_s = sec
                        fw_source = "ACPI FPDT"
                else:
                    lines.append(f"fpdt.{fn}: {raw_v}")
                    values[f"fpdt.{fn}"] = raw_v
            except OSError:
                pass
    else:
        lines.append("fpdt.sysfs: unavailable (needs CONFIG_ACPI_FPDT=y)")

    if os.path.isfile(fpdt_table_path):
        try:
            sz = os.path.getsize(fpdt_table_path)
            lines.append(f"fpdt.table_bytes: {sz}")
            values["fpdt.table_bytes"] = sz
        except OSError:
            pass

    for evn in ("LoaderInfo", "LoaderEntrySelected", "LoaderTimeInitUSec", "LoaderTimeExecUSec", "LoaderTimeMenuUSec"):
        evp = os.path.join(ev_dir, f"{evn}-{loader_guid}")
        if os.path.isfile(evp):
            try:
                with open(evp, "rb") as ef:
                    raw_b = ef.read()
                val_s = raw_b[4:].decode("utf-16-le", errors="ignore").replace("\x00", "").strip() if len(raw_b) > 4 else ""
                if evn.endswith("USec") and val_s.isdigit():
                    sec = int(val_s) / 1e6
                    lines.append(f"efi.{evn}: {val_s} ({sec:.3f}s)")
                    values[f"efi.{evn}"] = round(sec, 4)
                    if fw_to_kernel_s is None and evn == "LoaderTimeExecUSec" and sec > 0:
                        fw_to_kernel_s = sec
                        fw_source = "systemd-boot"
                elif val_s:
                    lines.append(f"efi.{evn}: {val_s}")
                    values[f"efi.{evn}"] = val_s
            except OSError:
                pass

    return {
        "firmware_to_kernel_s": round(fw_to_kernel_s, 3) if fw_to_kernel_s is not None else None,
        "firmware_source": fw_source,
        "details": values,
        "lines": lines,
    }


def collect_boot_timing(state: ProxyState) -> dict:
    milestones: dict[str, dict] = {}
    sources_used: list[str] = []
    init_entry_s: float | None = None

    # 1. Primary source: /run/5s-boot-marks (or BOOT_MARKS_PATH override)
    marks_path = state._boot_marks_path()
    if os.path.isfile(marks_path):
        try:
            with open(marks_path, "r", encoding="utf-8", errors="replace") as f:
                init_entry_s = _parse_boot_marks_lines(f.read().splitlines(), milestones)
            sources_used.append(marks_path)
        except OSError:
            pass
    else:
        pre_path = os.path.join(state.logs_dir, "pre-init-timing.log")
        if os.path.isfile(pre_path):
            try:
                with open(pre_path, "r", encoding="utf-8", errors="replace") as f:
                    raw_lines = f.read().splitlines()
                in_marks = False
                mark_lines: list[str] = []
                for ln in raw_lines:
                    if ln.strip() == "--- /run/5s-boot-marks ---":
                        in_marks = True
                        continue
                    if in_marks and ln.startswith("--- "):
                        break
                    if in_marks:
                        mark_lines.append(ln)
                if mark_lines:
                    init_entry_s = _parse_boot_marks_lines(mark_lines, milestones)
                    sources_used.append("pre-init-timing.log")
            except OSError:
                pass

    # 2. Enrich from logs/init.log ([+rel_s] [init] ...)
    init_log_path = os.path.join(state.logs_dir, "init.log")
    if os.path.isfile(init_log_path):
        try:
            with open(init_log_path, "r", encoding="utf-8", errors="replace") as f:
                init_lines = f.read().splitlines()
            if init_entry_s is None:
                for ln in init_lines[:5]:
                    m_pre = re.search(r"pre_init=([0-9]+(?:\.[0-9]+)?)s", ln)
                    if m_pre:
                        init_entry_s = float(m_pre.group(1))
                        _add_milestone(milestones, "5s_init_entry", "5s-init started (PID 1)", init_entry_s, "init", "init.log")
                        break
            if init_entry_s is not None:
                used_init = False
                for ln in init_lines:
                    m = re.match(r"^\[\+([0-9]+(?:\.[0-9]+)?)s\]\s*\[init\]\s*(.+)$", ln)
                    if not m:
                        continue
                    t_abs = init_entry_s + float(m.group(1))
                    msg = m.group(2)
                    if "root class=" in msg:
                        continue
                    if "spawned cache_proxy.py" in msg:
                        _add_milestone(milestones, "proxy_spawned", "cache_proxy.py spawned", t_abs, "init", "init.log")
                        used_init = True
                    elif "spawned 5s-browser-launch.sh" in msg:
                        _add_milestone(milestones, "browser_spawned", "5s-browser-launch.sh spawned", t_abs, "ui", "init.log")
                        used_init = True
                    elif "zram-setup.sh exited" in msg:
                        _add_milestone(milestones, "zram_ready", "zram swap ready", t_abs, "bg", "init.log")
                        used_init = True
                    elif "hardware watchdog armed" in msg:
                        _add_milestone(milestones, "watchdog_armed", "Hardware watchdog armed", t_abs, "bg", "init.log")
                        used_init = True
                    elif "5s-net-fast.sh exited" in msg:
                        _add_milestone(milestones, "net_exit", "Network boot script exited", t_abs, "net", "init.log")
                        used_init = True
                if used_init:
                    sources_used.append("init.log")
        except OSError:
            pass

    # 3. Enrich from logs/boot-timeline.log ([uptime_s] [iso] [comp] msg)
    tl_path = os.path.join(state.logs_dir, "boot-timeline.log")
    if os.path.isfile(tl_path):
        try:
            with open(tl_path, "r", encoding="utf-8", errors="replace") as f:
                tl_lines = f.read().splitlines()
            used_tl = False
            for ln in tl_lines:
                m = re.match(r"^\[([0-9]+(?:\.[0-9]+)?)s\]\s*\[[^\]]+\]\s*\[([^\]]+)\]\s*(.+)$", ln)
                if not m:
                    continue
                t_abs = float(m.group(1))
                comp = m.group(2).strip().lower()
                msg = m.group(3).strip()
                if comp == "apps" and "proxy_ready=" in msg:
                    _add_milestone(milestones, "browser_prep_start", "Browser launch script started", t_abs, "ui", "timeline")
                    used_tl = True
                elif comp == "apps" and "starting Cage + Chromium" in msg:
                    _add_milestone(milestones, "cage_prep_done", "DRM & seatd ready", t_abs, "ui", "timeline")
                    used_tl = True
                elif comp == "apps" and "launching tier '" in msg:
                    mt = re.search(r"launching tier '([^']+)'", msg)
                    tier = mt.group(1) if mt else "unknown"
                    _add_milestone(milestones, "cage_launch", f"Cage + Chromium launched ({tier})", t_abs, "ui", "timeline")
                    used_tl = True
                elif comp == "network" and "boot network sequence started" in msg:
                    _add_milestone(milestones, "net_start", "Network init started", t_abs, "net", "timeline")
                    used_tl = True
                elif comp == "network" and "wireless interface detected:" in msg:
                    _add_milestone(milestones, "wlan_detected", "Wi-Fi interface detected", t_abs, "net", "timeline")
                    used_tl = True
                elif comp == "network" and "WIFI_ASSOCIATED=yes" in msg:
                    _add_milestone(milestones, "wifi_associated", "Wi-Fi associated", t_abs, "net", "timeline")
                    used_tl = True
                elif comp == "network" and "CONNECTION_ESTABLISHED=yes" in msg:
                    _add_milestone(milestones, "net_online", "IP & gateway ready", t_abs, "net", "timeline")
                    used_tl = True
                elif comp == "network" and "mDNS resolved " in msg:
                    _add_milestone(milestones, "mdns_resolved", "mDNS host resolved", t_abs, "net", "timeline")
                    used_tl = True
                elif comp == "audio" and "unmuted mixer controls" in msg:
                    _add_milestone(milestones, "audio_ready", "Audio unmuted & ready", t_abs, "bg", "timeline")
                    used_tl = True
                elif comp == "optical" and "modprobe ahci started" in msg:
                    _add_milestone(milestones, "optical_probe_start", "Optical AHCI probe started", t_abs, "bg", "timeline")
                    used_tl = True
                elif comp == "optical" and ("no optical device detected" in msg or "optical device present:" in msg):
                    _add_milestone(milestones, "optical_done", "Optical probe finished", t_abs, "bg", "timeline")
                    used_tl = True
                elif comp == "bluetooth" and "Bluetooth controller ready" in msg:
                    _add_milestone(milestones, "bluetooth_ready", "Bluetooth controller ready", t_abs, "bg", "timeline")
                    used_tl = True
                elif comp == "bluetooth" and "no bluetooth adapter detected" in msg:
                    _add_milestone(milestones, "bluetooth_done", "Bluetooth probe finished (no adapter)", t_abs, "bg", "timeline")
                    used_tl = True
            if used_tl:
                sources_used.append("boot-timeline.log")
        except OSError:
            pass

    if os.environ.get("MOCK_MODE", "0") != "1" and "5s_init_entry" in milestones:
        try:
            dres = subprocess.run(["dmesg"], capture_output=True, text=True, timeout=1.5, check=False)
            if dres.returncode == 0 and dres.stdout:
                used_dmesg = False
                init_t = milestones["5s_init_entry"]["t_s"]
                for dln in dres.stdout.splitlines():
                    dm = re.match(r"^\[\s*([0-9]+\.[0-9]+)\]\s+(.*)$", dln)
                    if not dm:
                        continue
                    dt = float(dm.group(1))
                    if dt > init_t + 0.05:
                        break
                    dmsg = dm.group(2)
                    if "ACPI: Interpreter enabled" in dmsg:
                        _add_milestone(milestones, "kernel_acpi", "Kernel ACPI initialized", dt, "kernel", "dmesg")
                        used_dmesg = True
                    elif "SATA link up" in dmsg:
                        _add_milestone(milestones, "kernel_sata_link", "SATA SSD link up", dt, "kernel", "dmesg")
                        used_dmesg = True
                    elif "VFS: Mounted root" in dmsg:
                        _add_milestone(milestones, "kernel_rootfs", "Rootfs mounted", dt, "kernel", "dmesg")
                        used_dmesg = True
                if used_dmesg:
                    sources_used.append("dmesg")
        except Exception:
            pass

    ordered = sorted(milestones.values(), key=lambda x: (x["t_s"], x["key"]))
    prev_t = 0.0
    prev_crit_t = 0.0
    prev_crit_label = "Kernel start (t=0)"
    largest_crit_gap: dict | None = None
    total_to_app_s: float | None = None
    total_to_online_s: float | None = None
    total_to_web_s: float | None = None
    first_app_seen = False

    for item in ordered:
        delta = max(0.0, item["t_s"] - prev_t)
        item["delta_s"] = round(delta, 3)
        prev_t = item["t_s"]

        is_post_interactive = (
            first_app_seen and item["key"] == "app_page_loaded"
        )
        if item["phase"] in ("kernel", "init", "ui") and not is_post_interactive:
            crit_delta = max(0.0, item["t_s"] - prev_crit_t)
            item["crit_delta_s"] = round(crit_delta, 3)
            if largest_crit_gap is None or crit_delta > largest_crit_gap["delta_s"]:
                largest_crit_gap = {
                    "from_label": prev_crit_label,
                    "to_label": item["label"],
                    "delta_s": round(crit_delta, 3),
                }
            prev_crit_t = item["t_s"]
            prev_crit_label = item["label"]
        else:
            item["crit_delta_s"] = None

        if item["key"] == "first_app_served":
            total_to_app_s = item["t_s"]
            first_app_seen = True
        elif item["key"] == "net_online":
            total_to_online_s = item["t_s"]
        elif item["key"] == "first_web_loaded":
            total_to_web_s = item["t_s"]

    fw_info = read_firmware_boot_timing() if os.environ.get("MOCK_MODE", "0") != "1" else {
        "firmware_to_kernel_s": None,
        "firmware_source": None,
        "details": {},
        "lines": [],
    }
    fw_s = fw_info["firmware_to_kernel_s"]
    if fw_s is not None and fw_info["firmware_source"]:
        sources_used.append(fw_info["firmware_source"])

    return {
        "available": len(ordered) > 0,
        "sources": sources_used,
        "milestones": ordered,
        "firmware_to_kernel_s": fw_s,
        "firmware_source": fw_info["firmware_source"],
        "firmware_timing": fw_info["details"],
        "total_to_app_s": total_to_app_s,
        "total_to_online_s": total_to_online_s,
        "total_to_web_s": total_to_web_s,
        "power_on_to_app_s": round(fw_s + total_to_app_s, 3) if (fw_s is not None and total_to_app_s is not None) else None,
        "power_on_to_online_s": round(fw_s + total_to_online_s, 3) if (fw_s is not None and total_to_online_s is not None) else None,
        "power_on_to_web_s": round(fw_s + total_to_web_s, 3) if (fw_s is not None and total_to_web_s is not None) else None,
        "largest_critical_gap": largest_crit_gap,
    }


def collect_diagnostics(state: ProxyState) -> dict:
    uptime_s = None
    try:
        with open("/proc/uptime", "r", encoding="utf-8") as f:
            uptime_s = float(f.read().split()[0])
    except Exception:
        pass

    uname = os.uname()
    log_files: list[dict] = []
    if os.path.isdir(state.logs_dir):
        for name in sorted(os.listdir(state.logs_dir)):
            full = os.path.join(state.logs_dir, name)
            if os.path.isfile(full):
                try:
                    log_files.append({"name": name, "bytes": os.path.getsize(full)})
                except OSError:
                    pass

    audio_cards: list[str] = []
    if os.path.isfile("/proc/asound/cards"):
        try:
            with open("/proc/asound/cards", "r", encoding="utf-8", errors="replace") as f:
                audio_cards = [ln.rstrip() for ln in f.read().splitlines() if ln.strip()]
        except OSError:
            pass

    resolv_conf: list[str] = []
    if os.path.isfile("/etc/resolv.conf"):
        try:
            with open("/etc/resolv.conf", "r", encoding="utf-8", errors="replace") as f:
                resolv_conf = [ln.strip() for ln in f.read().splitlines() if ln.strip() and not ln.strip().startswith("#")]
        except OSError:
            pass

    build_info = get_build_info()
    return {
        "version": build_info["version"],
        "build_tag": build_info["build_tag"],
        "build_commit": build_info["commit"],
        "built_at": build_info["built_at"],
        "uptime_s": uptime_s,
        "kernel": f"{uname.sysname} {uname.release} ({uname.machine})",
        "hostname": uname.nodename,
        "mock_mode": os.environ.get("MOCK_MODE", "0") == "1",
        "state_dir": state.state_dir,
        "audio_cards": audio_cards,
        "resolv_conf": resolv_conf,
        "features": state.get_features(),
        "boot_timing": collect_boot_timing(state),
        "network": {
            "online": state.online,
            "wifi_configured": state.is_wifi_configured(),
            "ssid": state.ssid,
            "ip": state.ip,
            "gw": state.gw,
            "internet_ok": state.internet_ok,
            "net_error": state.net_error,
            "last_sync": state.last_sync,
            "cached_items": state.cached_count(),
        },
        "disc": state.disc_manager.probe(),
        "logs": {
            "files": log_files,
            "network_tail": _tail_file(os.path.join(state.logs_dir, "network.log")),
            "apps_tail": _tail_file(os.path.join(state.logs_dir, "apps.log")),
            "audio_tail": _tail_file(os.path.join(state.logs_dir, "audio.log")),
            "mpv_tail": _tail_file(os.path.join(state.logs_dir, "mpv.log")),
            "init_tail": _tail_file(os.path.join(state.logs_dir, "init.log")),
            "proxy_tail": _tail_file(os.path.join(state.logs_dir, "proxy.log")),
            "timeline_tail": _tail_file(os.path.join(state.logs_dir, "boot-timeline.log")),
        },
    }


_USB_EXPORT_LOCK = threading.Lock()
_WRITABLE_USB_FSTYPES = {"vfat", "exfat", "ntfs", "ntfs3", "ext4", "ext3", "ext2", "btrfs"}
_BOOT_LABELS = {"5s-root", "5s-usb-root", "5s-usb-efi", "5s-ipxe-efi", "5s-efi"}


def _is_truthy_lsblk(val) -> bool:
    if isinstance(val, bool):
        return val
    return str(val or "").strip().lower() in ("1", "true", "yes")


def _active_root_labels() -> set[str]:
    labels = set(_BOOT_LABELS)
    try:
        with open("/proc/cmdline", "r", encoding="utf-8", errors="replace") as f:
            cmdline = f.read()
        for tok in cmdline.split():
            if tok.startswith("root=LABEL="):
                lbl = tok.split("=", 2)[2].strip().strip('"').lower()
                if lbl:
                    labels.add(lbl)
    except OSError:
        pass
    return labels


def _is_system_mountpoint(mp: str) -> bool:
    if not mp:
        return False
    if mp == "/":
        return True
    for prefix in ("/mnt/5s-backing", "/boot/efi", "/run/live", "/lib/live", "/cdrom"):
        if mp == prefix or mp.startswith(prefix + "/"):
            return True
    return False


def _node_mountpoints(node: dict) -> list[str]:
    mps: list[str] = []
    mp = node.get("mountpoint")
    if isinstance(mp, str) and mp:
        mps.append(mp)
    mp_list = node.get("mountpoints")
    if isinstance(mp_list, list):
        for item in mp_list:
            if isinstance(item, str) and item and item not in mps:
                mps.append(item)
    return mps


def _tree_has_boot_marker(node: dict, boot_labels: set[str]) -> bool:
    lbl = str(node.get("label") or "").strip().lower()
    if lbl and lbl in boot_labels:
        return True
    for mp in _node_mountpoints(node):
        if _is_system_mountpoint(mp):
            return True
    for child in node.get("children") or []:
        if isinstance(child, dict) and _tree_has_boot_marker(child, boot_labels):
            return True
    return False


def _collect_usb_partitions(
    node: dict,
    parent_tran: str,
    parent_rm: bool,
    parent_hotplug: bool,
    parent_model: str,
    out: list[dict],
) -> None:
    ntype = str(node.get("type") or "").strip().lower()
    tran = str(node.get("tran") or parent_tran or "").strip().lower()
    rm = _is_truthy_lsblk(node.get("rm")) or parent_rm
    hotplug = _is_truthy_lsblk(node.get("hotplug")) or parent_hotplug
    model = str(node.get("model") or parent_model or "").strip()
    children = [c for c in (node.get("children") or []) if isinstance(c, dict)]

    if children:
        for child in children:
            _collect_usb_partitions(child, tran, rm, hotplug, model, out)
        return

    if ntype not in ("part", "disk"):
        return
    if not (tran == "usb" or rm or hotplug):
        return
    fstype = str(node.get("fstype") or "").strip().lower()
    if fstype not in _WRITABLE_USB_FSTYPES:
        return

    name = str(node.get("name") or "").strip()
    path = str(node.get("path") or (f"/dev/{name}" if name else "")).strip()
    if not path:
        return
    mps = _node_mountpoints(node)
    out.append(
        {
            "name": name or os.path.basename(path),
            "path": path,
            "label": str(node.get("label") or "").strip(),
            "model": model,
            "size": str(node.get("size") or "").strip(),
            "fstype": fstype,
            "mountpoint": mps[0] if mps else None,
        }
    )


def list_external_usb_devices() -> list[dict]:
    if os.environ.get("MOCK_MODE", "0") == "1":
        if os.environ.get("MOCK_USB_EMPTY", "0") == "1":
            return []
        return [
            {
                "name": "mock-usb1",
                "path": "/dev/mock-usb1",
                "label": "MOCK_USB",
                "model": "Mock USB Flash Drive",
                "size": "16G",
                "fstype": "vfat",
                "mountpoint": None,
            }
        ]

    if not shutil.which("lsblk"):
        return []
    try:
        res = subprocess.run(
            [
                "lsblk",
                "-J",
                "-o",
                "NAME,PATH,TYPE,TRAN,RM,HOTPLUG,FSTYPE,LABEL,SIZE,MOUNTPOINT,MODEL",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return []
        data = json.loads(res.stdout)
    except Exception:
        return []

    boot_labels = _active_root_labels()
    devices: list[dict] = []
    for top in data.get("blockdevices") or []:
        if not isinstance(top, dict):
            continue
        if str(top.get("type") or "").strip().lower() != "disk":
            continue
        if _tree_has_boot_marker(top, boot_labels):
            continue
        _collect_usb_partitions(
            top,
            str(top.get("tran") or ""),
            _is_truthy_lsblk(top.get("rm")),
            _is_truthy_lsblk(top.get("hotplug")),
            str(top.get("model") or ""),
            devices,
        )
    return devices


def _run_text_cmd(cmd: list[str], timeout_s: float = 3.0) -> str:
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        return (res.stdout or "") + (res.stderr or "")
    except Exception as exc:
        return f"(error running {cmd[0]}: {exc})\n"


def refresh_local_logs(state: ProxyState) -> None:
    os.makedirs(state.logs_dir, exist_ok=True)
    if os.environ.get("MOCK_MODE", "0") == "1":
        return

    # Copy active Cage/Chromium logs from /run into state.logs_dir
    if os.path.isdir("/run"):
        for name in os.listdir("/run"):
            if name.startswith("5s-cage-") and name.endswith(".log"):
                src = os.path.join("/run", name)
                dst = os.path.join(state.logs_dir, name[len("5s-") :])
                if os.path.isfile(src):
                    try:
                        shutil.copyfile(src, dst)
                    except OSError:
                        pass

    if shutil.which("dmesg"):
        try:
            dmesg_out = _run_text_cmd(["dmesg"], timeout_s=4.0)
            with open(os.path.join(state.logs_dir, "kernel-dmesg.log"), "w", encoding="utf-8") as f:
                f.write(dmesg_out)
        except OSError:
            pass

    if os.path.isfile("/run/5s-boot-marks"):
        try:
            fw_info = read_firmware_boot_timing()
            fw_lines = fw_info["lines"]
            fw_to_kernel_s = fw_info["firmware_to_kernel_s"]

            with open("/run/5s-boot-marks", "r", encoding="utf-8", errors="replace") as mf:
                marks_text = mf.read()

            with open(os.path.join(state.logs_dir, "pre-init-timing.log"), "w", encoding="utf-8") as f:
                f.write("=== 5s-browser pre-init timing (captured during USB export) ===\n")
                for label, path in (
                    ("captured_at_uptime", "/proc/uptime"),
                    ("cmdline", "/proc/cmdline"),
                ):
                    try:
                        with open(path, "r", encoding="utf-8", errors="replace") as sf:
                            f.write(f"{label}: {sf.read().strip()}\n")
                    except OSError:
                        f.write(f"{label}: unknown\n")
                f.write("--- firmware / power-on timing (ACPI FPDT & systemd-boot) ---\n")
                for fl in fw_lines:
                    f.write(fl + "\n")
                if fw_to_kernel_s is not None:
                    f.write(f"power_on_to_kernel_s: {fw_to_kernel_s:.3f}\n")
                f.write("--- /run/5s-boot-marks ---\n")
                f.write(marks_text)
                if fw_to_kernel_s is not None:
                    f.write("--- estimated power-on wall-clock totals ---\n")
                    for ln in marks_text.splitlines():
                        if "=" not in ln:
                            continue
                        k, v = ln.split("=", 1)
                        try:
                            fv = float(v.strip())
                            if k.endswith("_uptime"):
                                f.write(f"power_on_{k[:-7]}_s: {fw_to_kernel_s + fv:.3f}\n")
                            elif k == "5s_init_entry_ms":
                                f.write(f"power_on_5s_init_entry_s: {fw_to_kernel_s + fv / 1000.0:.3f}\n")
                        except ValueError:
                            pass
        except OSError:
            pass

    try:
        snap_ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        parts = [f"=== 5s-browser system snapshot ({snap_ts}) ===\n"]
        for label, path in (
            ("uptime", "/proc/uptime"),
            ("audio", "/proc/asound/cards"),
            ("/etc/resolv.conf", "/etc/resolv.conf"),
            ("/etc/hosts", "/etc/hosts"),
        ):
            parts.append(f"--- {label} ---\n")
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as sf:
                    txt = sf.read()
                parts.append(txt if txt.endswith("\n") else txt + "\n")
            except OSError as exc:
                parts.append(f"(unavailable: {exc})\n")
        if shutil.which("free"):
            parts.append("--- memory ---\n" + _run_text_cmd(["free", "-m"]))
        if shutil.which("ip"):
            parts.append("--- network interfaces ---\n" + _run_text_cmd(["ip", "-4", "-o", "addr"]))
            parts.append(_run_text_cmd(["ip", "-4", "route"]))
        if shutil.which("ps"):
            parts.append("--- processes ---\n" + _run_text_cmd(["ps", "-eo", "pid,ppid,stat,comm,args"]))
        with open(os.path.join(state.logs_dir, "system-snapshot.log"), "w", encoding="utf-8") as f:
            f.write("".join(parts))
    except OSError:
        pass

    try:
        bios_ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        bparts = [f"=== 5s-browser BIOS / UEFI snapshot ({bios_ts}) ===\n"]
        bparts.append("--- DMI / SMBIOS ---\n")
        dmi_fields = (
            "bios_vendor",
            "bios_version",
            "bios_date",
            "bios_release",
            "sys_vendor",
            "product_name",
            "product_version",
            "board_name",
            "board_version",
        )
        for field in dmi_fields:
            p = f"/sys/class/dmi/id/{field}"
            if os.path.isfile(p):
                try:
                    with open(p, "r", encoding="utf-8", errors="replace") as df:
                        bparts.append(f"{field}: {df.read().strip()}\n")
                except OSError:
                    pass

        efi_dir = "/sys/firmware/efi"
        efivars_dir = "/sys/firmware/efi/efivars"
        bparts.append(f"--- UEFI Firmware ---\nefi_present: {os.path.isdir(efi_dir)}\n")
        if os.path.isdir(efivars_dir):
            def _read_efivar_bytes(prefix: str) -> bytes | None:
                try:
                    for fn in os.listdir(efivars_dir):
                        if fn.startswith(prefix + "-"):
                            with open(os.path.join(efivars_dir, fn), "rb") as ef:
                                raw = ef.read()
                            return raw[4:] if len(raw) > 4 else b""
                except OSError:
                    pass
                return None

            for flag_name in ("SecureBoot", "SetupMode", "AuditMode", "DeployedMode"):
                val = _read_efivar_bytes(flag_name)
                if val:
                    bparts.append(f"{flag_name}: {val[0]}\n")
            bc = _read_efivar_bytes("BootCurrent")
            if bc and len(bc) >= 2:
                bparts.append(f"BootCurrent: {int.from_bytes(bc[:2], 'little'):04X}\n")
            to = _read_efivar_bytes("Timeout")
            if to and len(to) >= 2:
                bparts.append(f"BootTimeout: {int.from_bytes(to[:2], 'little')}s\n")
            bo = _read_efivar_bytes("BootOrder")
            if bo and len(bo) >= 2:
                order = [f"{int.from_bytes(bo[i:i+2], 'little'):04X}" for i in range(0, len(bo) - 1, 2)]
                bparts.append(f"BootOrder: {','.join(order)}\n")
            try:
                interesting = sorted(
                    fn for fn in os.listdir(efivars_dir)
                    if any(k in fn.lower() for k in ("fastboot", "secureboot", "boot0", "hp", "insyde", "legacy", "csm", "pxe", "tpm"))
                )
                if interesting:
                    bparts.append("efivars_matching: " + ", ".join(interesting[:60]) + "\n")
            except OSError:
                pass

        if shutil.which("efibootmgr"):
            bparts.append("--- efibootmgr -v ---\n" + _run_text_cmd(["efibootmgr", "-v"], timeout_s=3.0))

        fw_attr_root = "/sys/class/firmware-attributes"
        if os.path.isdir(fw_attr_root):
            bparts.append("--- firmware-attributes ---\n")
            for drv in sorted(os.listdir(fw_attr_root)):
                attrs_dir = os.path.join(fw_attr_root, drv, "attributes")
                if not os.path.isdir(attrs_dir):
                    continue
                for attr in sorted(os.listdir(attrs_dir)):
                    cur_p = os.path.join(attrs_dir, attr, "current_value")
                    if os.path.isfile(cur_p):
                        try:
                            with open(cur_p, "r", encoding="utf-8", errors="replace") as af:
                                bparts.append(f"{drv}/{attr} = {af.read().strip()}\n")
                        except OSError:
                            pass

        if shutil.which("dmidecode"):
            bparts.append("--- dmidecode -t bios ---\n" + _run_text_cmd(["dmidecode", "-t", "bios"], timeout_s=3.0))

        if shutil.which("lspci"):
            bparts.append("--- lspci ---\n" + _run_text_cmd(["lspci"], timeout_s=3.0))

        with open(os.path.join(state.logs_dir, "bios-uefi.log"), "w", encoding="utf-8") as f:
            f.write("".join(bparts))
    except OSError:
        pass


def _mount_usb_partition(path: str, fstype: str, mount_dir: str) -> tuple[bool, str]:
    attempts: list[list[str]] = []
    if fstype == "vfat":
        attempts.append(["mount", "-t", "vfat", "-o", "rw,utf8,flush", path, mount_dir])
        attempts.append(["mount", "-o", "rw", path, mount_dir])
    elif fstype == "ntfs":
        attempts.append(["mount", "-o", "rw", path, mount_dir])
        attempts.append(["mount", "-t", "ntfs3", "-o", "rw", path, mount_dir])
    else:
        attempts.append(["mount", "-o", "rw", path, mount_dir])

    last_err = "mount failed"
    for cmd in attempts:
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=8, check=False)
            if res.returncode == 0:
                return True, ""
            last_err = (res.stderr or res.stdout or f"mount exited with {res.returncode}").strip()
        except Exception as exc:
            last_err = str(exc)
    return False, last_err


def _copy_logs_to_dir(state: ProxyState, target_dir: str) -> tuple[list[str], int]:
    os.makedirs(target_dir, exist_ok=True)
    copied: list[str] = []
    total_bytes = 0
    if os.path.isdir(state.logs_dir):
        for name in sorted(os.listdir(state.logs_dir)):
            if name.startswith("."):
                continue
            src = os.path.join(state.logs_dir, name)
            if not os.path.isfile(src):
                continue
            dst = os.path.join(target_dir, name)
            shutil.copyfile(src, dst)
            size = os.path.getsize(dst)
            copied.append(name)
            total_bytes += size

    diag_path = os.path.join(target_dir, "diagnostics.json")
    diag_bytes = json.dumps(collect_diagnostics(state), indent=2).encode("utf-8")
    with open(diag_path, "wb") as f:
        f.write(diag_bytes)
    copied.append("diagnostics.json")
    total_bytes += len(diag_bytes)
    return copied, total_bytes


def export_logs_to_usb(state: ProxyState, requested_device: str | None = None) -> tuple[bool, int, dict]:
    if not _USB_EXPORT_LOCK.acquire(blocking=False):
        return False, 409, {"ok": False, "error": "USB log export already in progress."}
    try:
        devices = list_external_usb_devices()
        if not devices:
            return (
                False,
                400,
                {
                    "ok": False,
                    "error": "No external USB stick detected. Insert a FAT32/exFAT/ext4 USB drive and click Scan USB.",
                },
            )

        selected = None
        req = (requested_device or "").strip()
        if req:
            for dev in devices:
                if dev["path"] == req:
                    selected = dev
                    break
            if selected is None:
                return (
                    False,
                    400,
                    {"ok": False, "error": f"Selected device '{req}' is not an available external USB drive."},
                )
        else:
            selected = devices[0]

        refresh_local_logs(state)
        folder_name = f"5s-browser-logs-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}"

        if os.environ.get("MOCK_MODE", "0") == "1":
            usb_root = os.environ.get("MOCK_USB_DIR") or os.path.join(state.state_dir, "mock_usb")
            target_dir = os.path.join(usb_root, folder_name)
            copied, total_bytes = _copy_logs_to_dir(state, target_dir)
            state.log_proxy("info", f"USB log export (mock): saved {len(copied)} files to {target_dir}")
            return (
                True,
                200,
                {
                    "ok": True,
                    "device": selected["path"],
                    "label": selected.get("label") or "",
                    "folder": folder_name,
                    "target_dir": target_dir,
                    "file_count": len(copied),
                    "files": copied,
                    "bytes": total_bytes,
                    "unmounted": True,
                },
            )

        mounted_by_us = False
        temp_mount: str | None = None
        mount_root = selected.get("mountpoint")
        try:
            if not mount_root:
                temp_mount = tempfile.mkdtemp(prefix="5s-usb-export-")
                ok, err = _mount_usb_partition(selected["path"], selected["fstype"], temp_mount)
                if not ok:
                    return (
                        False,
                        500,
                        {"ok": False, "error": f"Failed to mount {selected['path']}: {err}"},
                    )
                mounted_by_us = True
                mount_root = temp_mount

            target_dir = os.path.join(mount_root, folder_name)
            copied, total_bytes = _copy_logs_to_dir(state, target_dir)
            try:
                os.sync()
            except OSError:
                pass
            if shutil.which("sync"):
                try:
                    subprocess.run(["sync"], timeout=10, check=False)
                except Exception:
                    pass
        except Exception as exc:
            state.log_proxy("warn", f"USB log export failed for {selected['path']}: {exc}")
            return False, 500, {"ok": False, "error": f"Failed to write logs to USB: {exc}"}
        finally:
            if mounted_by_us and temp_mount:
                unmounted = False
                for _ in range(3):
                    res = subprocess.run(
                        ["umount", temp_mount],
                        capture_output=True,
                        text=True,
                        timeout=5,
                        check=False,
                    )
                    if res.returncode == 0:
                        unmounted = True
                        break
                    time.sleep(0.15)
                if unmounted:
                    try:
                        os.rmdir(temp_mount)
                    except OSError:
                        pass
            elif temp_mount:
                try:
                    os.rmdir(temp_mount)
                except OSError:
                    pass

        state.log_proxy(
            "info",
            f"USB log export: saved {len(copied)} files ({total_bytes}B) to {selected['path']}:/{folder_name}",
        )
        return (
            True,
            200,
            {
                "ok": True,
                "device": selected["path"],
                "label": selected.get("label") or "",
                "folder": folder_name,
                "target_dir": f"/{folder_name}",
                "file_count": len(copied),
                "files": copied,
                "bytes": total_bytes,
                "unmounted": mounted_by_us,
            },
        )
    finally:
        _USB_EXPORT_LOCK.release()


def render_diag_html() -> bytes:
    html = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>5s-browser Diagnostics</title>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; padding: 16px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; background: #0b1220; color: #e2e8f0; font-size: 13px; }
  header { display: flex; align-items: center; justify-content: space-between; border-bottom: 1px solid #1e293b; padding-bottom: 10px; margin-bottom: 14px; }
  h1 { margin: 0; font-size: 16px; color: #38bdf8; }
  .actions { display: flex; gap: 8px; }
  button { background: #1e293b; color: #e2e8f0; border: 1px solid #334155; border-radius: 5px; padding: 6px 12px; cursor: pointer; font-family: inherit; font-size: 12px; }
  button:hover { background: #334155; }
  button:disabled { opacity: 0.5; cursor: not-allowed; }
  button.primary { background: #0284c7; border-color: #0ea5e9; color: #f8fafc; font-weight: bold; }
  button.primary:hover:not(:disabled) { background: #0369a1; }
  select { width: 100%; background: #070c16; color: #e2e8f0; border: 1px solid #334155; border-radius: 5px; padding: 6px 8px; font-family: inherit; font-size: 12px; margin-bottom: 8px; }
  .usb-actions { display: flex; gap: 8px; flex-wrap: wrap; }
  .usb-msg { margin-top: 8px; font-size: 12px; line-height: 1.4; color: #94a3b8; }
  .tab-toggles { display: grid; grid-template-columns: repeat(auto-fit, minmax(145px, 1fr)); gap: 6px; margin-bottom: 10px; }
  .tab-toggle { display: flex; align-items: center; gap: 7px; background: #070c16; border: 1px solid #1e293b; border-radius: 6px; padding: 6px 8px; font-size: 12px; cursor: pointer; user-select: none; }
  .tab-toggle:hover { border-color: #334155; }
  .tab-toggle input[type="checkbox"] { accent-color: #0ea5e9; margin: 0; }
  .tab-toggle kbd { margin-left: auto; font-size: 10px; color: #94a3b8; background: #1e293b; border-radius: 3px; padding: 1px 4px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 12px; margin-bottom: 12px; }
  .card { background: #111a2e; border: 1px solid #1e293b; border-radius: 8px; padding: 12px; }
  .card h2 { margin: 0 0 8px 0; font-size: 13px; color: #94a3b8; text-transform: uppercase; letter-spacing: 0.05em; }
  table { width: 100%; border-collapse: collapse; }
  td { padding: 3px 0; vertical-align: top; }
  td:first-child { color: #94a3b8; width: 42%; }
  .ok { color: #4ade80; font-weight: bold; }
  .warn { color: #fbbf24; font-weight: bold; }
  .err { color: #f87171; font-weight: bold; }
  .card-wide { grid-column: 1 / -1; margin-bottom: 12px; }
  .boot-summary { display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 10px; font-size: 12px; }
  .boot-pill { background: #070c16; border: 1px solid #1e293b; border-radius: 5px; padding: 4px 8px; }
  .boot-pill strong { color: #e2e8f0; }
  .boot-table { width: 100%; border-collapse: collapse; font-size: 12px; }
  .boot-table th { text-align: left; color: #64748b; font-weight: normal; font-size: 11px; text-transform: uppercase; border-bottom: 1px solid #1e293b; padding: 4px 6px 6px 0; }
  .boot-table td { padding: 4px 6px 4px 0; border-bottom: 1px solid rgba(30,41,59,0.55); width: auto; color: #e2e8f0; vertical-align: middle; }
  .boot-table td:first-child { width: auto; color: #e2e8f0; }
  .boot-num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .boot-bar-cell { width: 28%; min-width: 110px; }
  .boot-bar-track { background: #070c16; border: 1px solid #1e293b; border-radius: 3px; height: 10px; overflow: hidden; }
  .boot-bar-fill { height: 100%; border-radius: 2px; background: #38bdf8; }
  .boot-bar-fast { background: #4ade80; }
  .boot-bar-med { background: #38bdf8; }
  .boot-bar-slow { background: #fbbf24; }
  .boot-bar-crit { background: #f87171; }
  .phase-tag { display: inline-block; font-size: 10px; padding: 1px 5px; border-radius: 3px; text-transform: uppercase; letter-spacing: 0.04em; background: #1e293b; color: #94a3b8; }
  .phase-kernel { color: #c084fc; background: rgba(192,132,252,0.12); }
  .phase-init { color: #38bdf8; background: rgba(56,189,248,0.12); }
  .phase-ui { color: #4ade80; background: rgba(74,222,128,0.12); }
  .phase-net { color: #fbbf24; background: rgba(251,191,36,0.12); }
  .phase-bg { color: #94a3b8; background: rgba(148,163,184,0.12); }
  pre { margin: 6px 0 0 0; background: #070c16; border: 1px solid #1e293b; border-radius: 6px; padding: 8px; max-height: 180px; overflow: auto; white-space: pre-wrap; word-break: break-word; font-size: 11px; line-height: 1.4; }
</style>
</head>
<body>
  <header>
    <h1>5s-browser Diagnostics <span id="hdr-ver" style="color:#94a3b8;font-weight:normal;"></span></h1>
    <div class="actions">
      <button id="btn-refresh">Refresh</button>
      <button id="btn-back">Back to App (F1)</button>
    </div>
  </header>
  <div class="grid">
    <div class="card">
      <h2>System &amp; Image</h2>
      <table id="tbl-sys"></table>
    </div>
    <div class="card">
      <h2>Network Status</h2>
      <table id="tbl-net"></table>
    </div>
    <div class="card">
      <h2>CD / DVD / Blu-ray Drive</h2>
      <table id="tbl-disc"></table>
    </div>
    <div class="card">
      <h2>USB Log Backup</h2>
      <p style="margin:0 0 8px 0;color:#94a3b8;font-size:12px;">Save all current logs, dmesg, and a diagnostics snapshot to an external USB stick.</p>
      <select id="usb-device" aria-label="Target USB stick"></select>
      <div class="usb-actions">
        <button id="btn-export-logs" class="primary" disabled>Save Logs to USB</button>
        <button id="btn-scan-usb">Scan USB</button>
      </div>
      <div id="usb-export-msg" class="usb-msg">Checking for external USB sticks...</div>
    </div>
    <div class="card">
      <h2>Startup Tabs (Next Boot)</h2>
      <p style="margin:0 0 8px 0;color:#94a3b8;font-size:12px;">Choose which tabs load on the next boot. Changes are saved to <code>features.json</code> (and <code>wifi.txt</code> if present).</p>
      <div class="tab-toggles">
        <label class="tab-toggle"><input id="feat-media" type="checkbox"><span>Jellyfin</span><kbd>F1</kbd></label>
        <label class="tab-toggle"><input id="feat-discover" type="checkbox"><span>Jukebox</span><kbd>F6</kbd></label>
        <label class="tab-toggle"><input id="feat-gmail" type="checkbox"><span>Gmail</span><kbd>F2</kbd></label>
        <label class="tab-toggle"><input id="feat-youtube" type="checkbox"><span>YouTube</span><kbd>F3</kbd></label>
        <label class="tab-toggle"><input id="feat-disc" type="checkbox"><span>Disc</span><kbd>F5</kbd></label>
      </div>
      <div class="usb-actions">
        <button id="btn-save-features" class="primary">Save for Next Boot</button>
        <button id="btn-reboot-now">Reboot</button>
      </div>
      <div id="features-msg" class="usb-msg">Loading current tab settings...</div>
    </div>
  </div>
  <div class="card card-wide">
    <h2>Boot Milestones &amp; Timing Breakdown</h2>
    <div id="boot-summary" class="boot-summary"></div>
    <table class="boot-table" id="tbl-boot">
      <thead>
        <tr>
          <th>Milestone</th>
          <th>Phase</th>
          <th class="boot-num">Power-On</th>
          <th class="boot-num">Kernel</th>
          <th class="boot-num">Step (&#916;)</th>
          <th class="boot-num">Crit. &#916;</th>
          <th class="boot-bar-cell">Timeline</th>
        </tr>
      </thead>
      <tbody id="tbody-boot">
        <tr><td colspan="7" style="color:#64748b;">(loading...)</td></tr>
      </tbody>
    </table>
  </div>
  <div class="grid">
    <div class="card">
      <h2>network.log</h2>
      <pre id="log-net">(loading...)</pre>
    </div>
    <div class="card">
      <h2>apps.log</h2>
      <pre id="log-apps">(loading...)</pre>
    </div>
    <div class="card">
      <h2>init.log / proxy.log</h2>
      <pre id="log-init">(loading...)</pre>
    </div>
  </div>
  <script>
    function esc(s) {
      return String(s === undefined || s === null ? "" : s)
        .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    }
    function row(k, v, cls) {
      return "<tr><td>" + esc(k) + "</td><td class='" + (cls || "") + "'>" + esc(v) + "</td></tr>";
    }
    async function loadDiag() {
      try {
        const res = await fetch("/__5s__/diagnostics");
        const d = await res.json();
        document.getElementById("hdr-ver").textContent = d.build_tag || ("v" + d.version);
        const sysRows = [
          row("Build Tag", d.build_tag || ("v" + d.version), "ok"),
          row("Release Version", d.version, "ok")
        ];
        if (d.build_commit) sysRows.push(row("Build Commit", d.build_commit));
        if (d.built_at) sysRows.push(row("Built At", d.built_at));
        const bt = d.boot_timing || {};
        const fwS = (bt.firmware_to_kernel_s !== null && bt.firmware_to_kernel_s !== undefined) ? Number(bt.firmware_to_kernel_s) : null;
        if (fwS !== null) {
          sysRows.push(row("Firmware -> Kernel", fwS.toFixed(2) + " s" + (bt.firmware_source ? " (" + bt.firmware_source + ")" : ""), "ok"));
          if (d.uptime_s !== null) {
            sysRows.push(row("Power-On Time", (Number(d.uptime_s) + fwS).toFixed(1) + " s", "ok"));
          }
        }
        sysRows.push(
          row("Kernel", d.kernel),
          row("Hostname", d.hostname),
          row("Uptime", d.uptime_s !== null ? d.uptime_s.toFixed(1) + " s" : "n/a"),
          row("State Dir", d.state_dir),
          row("Audio Cards", (d.audio_cards || []).join(" | ") || "none"),
          row("Log Files", (d.logs.files || []).map(f => f.name + " (" + f.bytes + "B)").join(", ") || "none")
        );
        document.getElementById("tbl-sys").innerHTML = sysRows.join("");

        const n = d.network || {};
        document.getElementById("tbl-net").innerHTML = [
          row("Online", n.online ? "YES (Live)" : "NO (Offline)", n.online ? "ok" : "warn"),
          row("Wi-Fi Configured", n.wifi_configured ? "Yes" : "No"),
          row("SSID", n.ssid || "(none)"),
          row("IPv4 Address", n.ip || "(none)"),
          row("Gateway", n.gw || "(none)"),
          row("DNS (resolv.conf)", (d.resolv_conf || []).join(", ") || "(empty)"),
          row("Internet / HTTPS", n.internet_ok ? "Reachable" : "Unreachable", n.internet_ok ? "ok" : "warn"),
          row("Last Error", n.net_error || "none", n.net_error ? "err" : ""),
          row("Cached Items", n.cached_items)
        ].join("");

        const c = d.disc || {};
        document.getElementById("tbl-disc").innerHTML = [
          row("Drive Present", c.drive_present ? "Yes (" + (c.device || "/dev/sr0") + ")" : "No", c.drive_present ? "ok" : "warn"),
          row("Drive Model", c.model || "n/a"),
          row("Capabilities", "DVD=" + (c.supports_dvd ? "Yes" : "No") + ", Blu-ray=" + (c.supports_bluray ? "Yes" : "No")),
          row("DVD CSS (libdvdcss2)", c.libdvdcss_present ? "Installed" : "Missing (unencrypted DVDs only)", c.libdvdcss_present ? "ok" : "warn"),
          row("Disc Inserted", c.disc_present ? "Yes (" + c.media_type + ")" : "No"),
          row("Disc Label", c.label || "n/a"),
          row("AACS KEYDB.cfg", c.aacs_keydb_present ? "Present" : "Not found"),
          row("Playback", c.playing ? "Playing (" + c.playing_type + ")" : "Idle"),
          row("Last Error", c.last_error || "none", c.last_error ? "err" : "")
        ].join("");

        document.getElementById("log-net").textContent = (d.logs.network_tail || []).join("\\n") || "(empty)";
        document.getElementById("log-apps").textContent = (d.logs.apps_tail || []).join("\\n") || "(empty)";
        const combined = [].concat(
          d.logs.init_tail || [],
          ["--- proxy.log ---"],
          d.logs.proxy_tail || [],
          ["--- mpv.log ---"],
          d.logs.mpv_tail || []
        );
        document.getElementById("log-init").textContent = combined.join("\\n") || "(empty)";
        renderBootTiming(d.boot_timing || {});
        syncFeatureCheckboxes(d.features || null);
      } catch (err) {
        document.getElementById("log-apps").textContent = "Failed to load diagnostics: " + err;
      }
    }
    function fmtSec(v) {
      if (v === null || v === undefined || isNaN(v)) return "-";
      return Number(v).toFixed(2) + " s";
    }
    function barClassFor(delta) {
      if (delta >= 5.0) return "boot-bar-crit";
      if (delta >= 2.0) return "boot-bar-slow";
      if (delta >= 0.5) return "boot-bar-med";
      return "boot-bar-fast";
    }
    let bootDrillExpanded = false;
    function renderBootTiming(bt) {
      const sumEl = document.getElementById("boot-summary");
      const tbody = document.getElementById("tbody-boot");
      const list = (bt && Array.isArray(bt.milestones)) ? bt.milestones : [];
      const fwS = (bt && bt.firmware_to_kernel_s !== null && bt.firmware_to_kernel_s !== undefined) ? Number(bt.firmware_to_kernel_s) : null;
      if (list.length === 0) {
        sumEl.innerHTML = "<span class='boot-pill'>No boot timing marks recorded yet.</span>";
        tbody.innerHTML = "<tr><td colspan='7' style='color:#64748b;'>(no milestones found)</td></tr>";
        return;
      }
      const pills = [];
      if (fwS !== null) {
        const src = bt.firmware_source ? (" (" + esc(bt.firmware_source) + ")") : "";
        pills.push("<span class='boot-pill'>Power-On &rarr; Kernel: <strong>" + esc(fmtSec(fwS)) + "</strong>" + src + "</span>");
      } else {
        pills.push("<span class='boot-pill'>Power-On &rarr; Kernel: <span class='warn'>unavailable</span></span>");
      }
      if (bt.total_to_app_s !== null && bt.total_to_app_s !== undefined) {
        const val = fwS !== null ? (fwS + bt.total_to_app_s) : bt.total_to_app_s;
        const lbl = fwS !== null ? "Power-On &rarr; /app: " : "First /app: ";
        const cls = bt.total_to_app_s <= 5.5 ? "ok" : (bt.total_to_app_s <= 10.0 ? "warn" : "err");
        pills.push("<span class='boot-pill'>" + lbl + "<strong class='" + cls + "'>" + esc(fmtSec(val)) + "</strong></span>");
      }
      if (bt.total_to_online_s !== null && bt.total_to_online_s !== undefined) {
        const val = fwS !== null ? (fwS + bt.total_to_online_s) : bt.total_to_online_s;
        const lbl = fwS !== null ? "Power-On &rarr; Online: " : "Wi-Fi Online: ";
        pills.push("<span class='boot-pill'>" + lbl + "<strong>" + esc(fmtSec(val)) + "</strong></span>");
      }
      if (bt.total_to_web_s !== null && bt.total_to_web_s !== undefined) {
        const val = fwS !== null ? (fwS + bt.total_to_web_s) : bt.total_to_web_s;
        const lbl = fwS !== null ? "Power-On &rarr; Web App: " : "Web App: ";
        pills.push("<span class='boot-pill'>" + lbl + "<strong>" + esc(fmtSec(val)) + "</strong></span>");
      }
      if (bt.largest_critical_gap) {
        const g = bt.largest_critical_gap;
        const gCls = g.delta_s >= 5.0 ? "err" : (g.delta_s >= 2.0 ? "warn" : "ok");
        pills.push("<span class='boot-pill'>Largest critical gap: <strong class='" + gCls + "'>+" + esc(fmtSec(g.delta_s)) + "</strong> (" + esc(g.from_label) + " &rarr; " + esc(g.to_label) + ")</span>");
      }
      const kernelSubKeys = new Set(["kernel_acpi", "kernel_sata_link", "kernel_rootfs"]);
      const kernelSubs = list.filter(function (m) { return kernelSubKeys.has(m.key); });
      const mainList = list.filter(function (m) { return !kernelSubKeys.has(m.key); });
      const hasDrill = (fwS !== null) || (kernelSubs.length > 0);
      if (hasDrill) {
        const btnTxt = bootDrillExpanded ? "[-] Hide Pre-Init Details" : "[+] Pre-Init Details (UEFI + Kernel)";
        pills.push("<button type='button' id='btn-boot-drill' class='boot-pill' style='cursor:pointer;background:#1e293b;color:#93c5fd;border-color:#3b82f6;'>" + btnTxt + "</button>");
      }
      sumEl.innerHTML = pills.join("");
      const drillBtn = document.getElementById("btn-boot-drill");
      if (drillBtn) {
        drillBtn.addEventListener("click", function () {
          bootDrillExpanded = !bootDrillExpanded;
          renderBootTiming(bt);
        });
      }

      const activeList = bootDrillExpanded ? list : mainList;
      const maxLinuxT = Math.max(1.0, (activeList.length ? activeList[activeList.length - 1].t_s : 1.0) || 1.0);
      const offsetS = (bootDrillExpanded && fwS !== null) ? fwS : 0;
      const totalSpan = Math.max(1.0, offsetS + maxLinuxT);
      const rows = [];
      if (bootDrillExpanded && fwS !== null) {
        const ft = bt.firmware_timing || {};
        const blLoad = typeof ft["fpdt.bootloader_load_ns"] === "number"
          ? ft["fpdt.bootloader_load_ns"]
          : (typeof ft["efi.LoaderTimeInitUSec"] === "number" ? ft["efi.LoaderTimeInitUSec"] : null);
        if (blLoad !== null && blLoad > 0 && blLoad < fwS) {
          const postW = Math.max(1.2, Math.min(100, (blLoad / totalSpan) * 100));
          const ldrD = Math.max(0, fwS - blLoad);
          const ldrStart = Math.max(0, Math.min(100, (blLoad / totalSpan) * 100));
          const ldrW = Math.max(1.2, Math.min(100 - ldrStart, (ldrD / totalSpan) * 100));
          rows.push("<tr style='background:rgba(30,41,59,0.55);'>"
            + "<td style='padding-left:18px;'>&#8627; UEFI BIOS POST (firmware)</td>"
            + "<td><span class='phase-tag phase-kernel'>fw</span></td>"
            + "<td class='boot-num'>" + esc(fmtSec(blLoad)) + "</td>"
            + "<td class='boot-num'>-</td>"
            + "<td class='boot-num'>+" + esc(fmtSec(blLoad)) + "</td>"
            + "<td class='boot-num " + (blLoad >= 2.0 ? "warn" : "") + "'>+" + esc(fmtSec(blLoad)) + "</td>"
            + "<td class='boot-bar-cell'><div class='boot-bar-track' title='ACPI FPDT'><div class='boot-bar-fill " + barClassFor(blLoad) + "' style='margin-left:0.0%;width:" + postW.toFixed(1) + "%;'></div></div></td>"
            + "</tr>");
          rows.push("<tr style='background:rgba(30,41,59,0.55);'>"
            + "<td style='padding-left:18px;'>&#8627; Bootloader (systemd-boot &rarr; Kernel)</td>"
            + "<td><span class='phase-tag phase-kernel'>fw</span></td>"
            + "<td class='boot-num'>" + esc(fmtSec(fwS)) + "</td>"
            + "<td class='boot-num'>0.00 s</td>"
            + "<td class='boot-num'>+" + esc(fmtSec(ldrD)) + "</td>"
            + "<td class='boot-num'>+" + esc(fmtSec(ldrD)) + "</td>"
            + "<td class='boot-bar-cell'><div class='boot-bar-track' title='ACPI FPDT'><div class='boot-bar-fill " + barClassFor(ldrD) + "' style='margin-left:" + ldrStart.toFixed(1) + "%;width:" + ldrW.toFixed(1) + "%;'></div></div></td>"
            + "</tr>");
        } else {
          const fwW = Math.max(1.2, Math.min(100, (fwS / totalSpan) * 100));
          rows.push("<tr style='background:rgba(30,41,59,0.55);'>"
            + "<td style='padding-left:18px;'>&#8627; Firmware + Bootloader &rarr; Kernel</td>"
            + "<td><span class='phase-tag phase-kernel'>fw</span></td>"
            + "<td class='boot-num'>" + esc(fmtSec(fwS)) + "</td>"
            + "<td class='boot-num'>0.00 s</td>"
            + "<td class='boot-num'>+" + esc(fmtSec(fwS)) + "</td>"
            + "<td class='boot-num " + (fwS >= 2.0 ? "warn" : "") + "'>+" + esc(fmtSec(fwS)) + "</td>"
            + "<td class='boot-bar-cell'><div class='boot-bar-track' title='" + esc(bt.firmware_source || "") + "'><div class='boot-bar-fill " + barClassFor(fwS) + "' style='margin-left:0.0%;width:" + fwW.toFixed(1) + "%;'></div></div></td>"
            + "</tr>");
        }
      }
      activeList.forEach(function (m) {
        const phase = m.phase || "bg";
        const isSub = kernelSubKeys.has(m.key);
        const refDelta = m.crit_delta_s !== null && m.crit_delta_s !== undefined ? m.crit_delta_s : m.delta_s;
        const absEnd = offsetS + m.t_s;
        const startPct = Math.max(0, Math.min(100, ((absEnd - (refDelta || 0)) / totalSpan) * 100));
        const widthPct = Math.max(1.2, Math.min(100 - startPct, ((refDelta || 0) / totalSpan) * 100));
        const dCls = refDelta >= 5.0 ? "err" : (refDelta >= 2.0 ? "warn" : "");
        const critText = (m.crit_delta_s !== null && m.crit_delta_s !== undefined) ? ("+" + fmtSec(m.crit_delta_s)) : "-";
        const poText = fwS !== null ? fmtSec(fwS + m.t_s) : "-";
        const trStyle = isSub ? " style='background:rgba(30,41,59,0.55);'" : "";
        const tdLabel = isSub ? ("<td style='padding-left:18px;'>&#8627; " + esc(m.label) + "</td>") : ("<td>" + esc(m.label) + "</td>");
        rows.push("<tr" + trStyle + ">"
          + tdLabel
          + "<td><span class='phase-tag phase-" + esc(phase) + "'>" + esc(phase) + "</span></td>"
          + "<td class='boot-num'>" + esc(poText) + "</td>"
          + "<td class='boot-num'>" + esc(fmtSec(m.t_s)) + "</td>"
          + "<td class='boot-num'>+" + esc(fmtSec(m.delta_s)) + "</td>"
          + "<td class='boot-num " + dCls + "'>" + esc(critText) + "</td>"
          + "<td class='boot-bar-cell'><div class='boot-bar-track' title='" + esc(m.source || "") + "'><div class='boot-bar-fill " + barClassFor(refDelta) + "' style='margin-left:" + startPct.toFixed(1) + "%;width:" + widthPct.toFixed(1) + "%;'></div></div></td>"
          + "</tr>");
      });
      tbody.innerHTML = rows.join("");
    }
    let lastUsbSignature = "";
    let usbExportInFlight = false;
    function formatUsbLabel(dev) {
      const parts = [];
      parts.push(dev.label || dev.name || dev.path);
      if (dev.model) parts.push(dev.model);
      const meta = [dev.size, dev.fstype].filter(Boolean).join(", ");
      return parts.join(" — ") + (meta ? " (" + meta + ")" : "") + " [" + dev.path + "]";
    }
    async function loadUsbDevices(preserveMsg) {
      const sel = document.getElementById("usb-device");
      const btn = document.getElementById("btn-export-logs");
      const msg = document.getElementById("usb-export-msg");
      if (usbExportInFlight) return;
      try {
        const res = await fetch("/__5s__/logs/usb-devices");
        const data = await res.json();
        const devs = data.devices || [];
        const sig = JSON.stringify(devs.map(d => [d.path, d.label, d.size, d.fstype, d.mountpoint]));
        if (sig !== lastUsbSignature) {
          const prev = sel.value;
          sel.innerHTML = "";
          if (devs.length === 0) {
            const opt = document.createElement("option");
            opt.value = "";
            opt.textContent = "(no external USB stick detected)";
            sel.appendChild(opt);
          } else {
            devs.forEach(function (d) {
              const opt = document.createElement("option");
              opt.value = d.path;
              opt.textContent = formatUsbLabel(d);
              sel.appendChild(opt);
            });
            if (prev && devs.some(d => d.path === prev)) {
              sel.value = prev;
            }
          }
          lastUsbSignature = sig;
        }
        btn.disabled = devs.length === 0;
        if (!preserveMsg) {
          if (devs.length === 0) {
            msg.className = "usb-msg warn";
            msg.textContent = "No external USB stick detected. Insert a FAT32/exFAT/ext4 drive and click Scan USB.";
          } else {
            msg.className = "usb-msg";
            msg.textContent = devs.length + " external USB drive(s) ready.";
          }
        }
      } catch (err) {
        btn.disabled = true;
        msg.className = "usb-msg err";
        msg.textContent = "Failed to scan USB devices: " + err;
      }
    }
    async function exportLogsToUsb() {
      const sel = document.getElementById("usb-device");
      const btn = document.getElementById("btn-export-logs");
      const scanBtn = document.getElementById("btn-scan-usb");
      const msg = document.getElementById("usb-export-msg");
      if (!sel.value || usbExportInFlight) return;
      usbExportInFlight = true;
      btn.disabled = true;
      scanBtn.disabled = true;
      msg.className = "usb-msg";
      msg.textContent = "Saving logs and syncing USB stick...";
      try {
        const res = await fetch("/__5s__/logs/export-usb", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ device: sel.value })
        });
        const data = await res.json();
        if (res.ok && data.ok) {
          const kb = (data.bytes / 1024).toFixed(1);
          const safeNote = data.unmounted ? " Safe to unplug." : "";
          msg.className = "usb-msg ok";
          msg.textContent = "Saved " + data.file_count + " file(s) (" + kb + " KB) to " + data.target_dir + " on " + (data.label || data.device) + "." + safeNote;
        } else {
          msg.className = "usb-msg err";
          msg.textContent = data.error || "USB log export failed.";
        }
      } catch (err) {
        msg.className = "usb-msg err";
        msg.textContent = "Export error: " + err;
      } finally {
        usbExportInFlight = false;
        scanBtn.disabled = false;
        loadUsbDevices(true);
      }
    }
    document.getElementById("btn-scan-usb").addEventListener("click", function () {
      loadUsbDevices(false);
    });
    document.getElementById("btn-export-logs").addEventListener("click", exportLogsToUsb);

    const FEAT_KEYS = ["media", "discover", "gmail", "youtube", "disc"];
    let featuresDirty = false;
    let featuresLoaded = false;
    function syncFeatureCheckboxes(feats) {
      if (!feats || featuresDirty) return;
      FEAT_KEYS.forEach(function (k) {
        const el = document.getElementById("feat-" + k);
        if (el) el.checked = feats[k] === true;
      });
      if (!featuresLoaded) {
        featuresLoaded = true;
        const msg = document.getElementById("features-msg");
        if (msg) {
          msg.className = "usb-msg";
          msg.textContent = "Changes apply on the next boot.";
        }
      }
    }
    FEAT_KEYS.forEach(function (k) {
      const el = document.getElementById("feat-" + k);
      if (el) {
        el.addEventListener("change", function () {
          featuresDirty = true;
          const msg = document.getElementById("features-msg");
          if (msg) {
            msg.className = "usb-msg warn";
            msg.textContent = "Unsaved changes. Click 'Save for Next Boot'.";
          }
        });
      }
    });
    async function saveFeaturesForNextBoot() {
      const btn = document.getElementById("btn-save-features");
      const msg = document.getElementById("features-msg");
      const payload = {};
      let anyChecked = false;
      FEAT_KEYS.forEach(function (k) {
        const el = document.getElementById("feat-" + k);
        const val = !!(el && el.checked);
        payload[k] = val;
        if (val) anyChecked = true;
      });
      if (!anyChecked) {
        msg.className = "usb-msg err";
        msg.textContent = "At least one tab must remain enabled.";
        return;
      }
      btn.disabled = true;
      msg.className = "usb-msg";
      msg.textContent = "Saving tab settings...";
      try {
        const res = await fetch("/__5s__/features", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload)
        });
        const data = await res.json();
        if (res.ok && data.ok) {
          featuresDirty = false;
          syncFeatureCheckboxes(data.features || payload);
          msg.className = "usb-msg ok";
          msg.textContent = "Saved! Changes will take effect on the next boot.";
        } else {
          msg.className = "usb-msg err";
          msg.textContent = data.error || "Failed to save tab settings.";
        }
      } catch (err) {
        msg.className = "usb-msg err";
        msg.textContent = "Save error: " + err;
      } finally {
        btn.disabled = false;
      }
    }
    async function rebootFromDiag() {
      if (!window.confirm("Reboot now to apply startup tab changes?")) return;
      const msg = document.getElementById("features-msg");
      msg.className = "usb-msg";
      msg.textContent = "Rebooting...";
      try {
        const res = await fetch("/__5s__/hw/power", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: "reboot" })
        });
        if (!res.ok) {
          msg.className = "usb-msg err";
          msg.textContent = "Reboot request failed.";
        }
      } catch (err) {
        msg.className = "usb-msg err";
        msg.textContent = "Reboot error: " + err;
      }
    }
    document.getElementById("btn-save-features").addEventListener("click", saveFeaturesForNextBoot);
    document.getElementById("btn-reboot-now").addEventListener("click", rebootFromDiag);
    document.getElementById("btn-refresh").addEventListener("click", function () {
      loadDiag();
      loadUsbDevices(true);
    });
    document.getElementById("btn-back").addEventListener("click", function () {
      window.location.href = "/app";
    });
    window.addEventListener("keydown", function (e) {
      if (e.key === "Escape" || e.key === "F1") {
        e.preventDefault();
        window.location.href = "/app";
      } else if (e.key === "F5") {
        e.preventDefault();
        loadDiag();
        loadUsbDevices(true);
      }
    });
    loadDiag();
    loadUsbDevices(false);
    setInterval(loadDiag, 4000);
  </script>
</body>
</html>
"""
    return html.encode("utf-8")


def make_handler(state: ProxyState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            return

        def _send(self, code: int, ctype: str, body: bytes, cache_hdr: str | None = None):
            try:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                if cache_hdr:
                    self.send_header("X-5S-Cache", cache_hdr)
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                return

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/app":
                qs = urllib.parse.parse_qs(parsed.query)
                tab = qs.get("tab", [""])[0]
                noredirect = qs.get("noredirect", [""])[0] == "1"
                is_mock = os.environ.get("MOCK_MODE", "0") == "1"
                if state.online and not is_mock and not tab and not noredirect:
                    feats = state.get_features()
                    redirect_url = ""
                    needs_mdns = False
                    if feats.get("media"):
                        redirect_url = "http://debian.local:8096/web/#/home"
                        needs_mdns = True
                    elif feats.get("discover"):
                        redirect_url = "http://debian.local:8095/#/discover"
                        needs_mdns = True
                    elif feats.get("gmail"):
                        redirect_url = "https://mail.google.com/mail/u/0/#inbox"
                    elif feats.get("youtube"):
                        redirect_url = "https://www.youtube.com/feed/subscriptions"
                    if redirect_url and needs_mdns:
                        try:
                            with open("/etc/hosts", "r", encoding="utf-8", errors="ignore") as hf:
                                if "debian.local" not in hf.read():
                                    redirect_url = ""
                        except OSError:
                            redirect_url = ""
                    if redirect_url:
                        state.mark_first_app_served()
                        self.send_response(302)
                        self.send_header("Location", redirect_url)
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                self._send(200, "text/html; charset=utf-8", render_app_html(state, requested_tab=tab), "HIT")
                state.mark_first_app_served()
                return

            if parsed.path in ("/diag", "/__5s__/diag"):
                self._send(200, "text/html; charset=utf-8", render_diag_html())
                return

            if parsed.path == "/__5s__/diagnostics":
                payload = json.dumps(collect_diagnostics(state)).encode("utf-8")
                self._send(200, "application/json", payload)
                return

            if parsed.path == "/__5s__/logs/usb-devices":
                payload = json.dumps({"devices": list_external_usb_devices()}).encode("utf-8")
                self._send(200, "application/json", payload)
                return

            if parsed.path == "/__5s__/wifi-scan":
                payload = json.dumps({"networks": state.scan_wifi()}).encode("utf-8")
                self._send(200, "application/json", payload)
                return

            if parsed.path == "/__5s__/disc/status":
                if not state.get_features()["disc"]:
                    payload = json.dumps(
                        {"enabled": False, "drive_present": False, "disc_present": False, "playing": False}
                    ).encode("utf-8")
                    self._send(200, "application/json", payload)
                    return
                state.ensure_disc_monitor()
                payload = json.dumps(state.disc_manager.probe()).encode("utf-8")
                self._send(200, "application/json", payload)
                return

            if parsed.path == "/__5s__/profiles":
                payload = json.dumps(state.get_profiles_public()).encode("utf-8")
                self._send(200, "application/json", payload)
                return

            if parsed.path == "/__5s__/hw/status":
                payload = json.dumps(state.get_hw_status()).encode("utf-8")
                self._send(200, "application/json", payload)
                return

            if parsed.path == "/__5s__/status":
                wifi = state.get_wifi_info(allow_subprocess=True)
                prof_info = state.get_profiles_public()
                with state.lock:
                    pending_tab = state._pending_tab
                    state._pending_tab = ""
                payload = json.dumps(
                    {
                        "online": state.online,
                        "pending_tab": pending_tab,
                        "cached_items": state.cached_count(),
                        "last_sync": state.last_sync,
                        "wifi_configured": state.is_wifi_configured(),
                        "ssid": wifi["ssid"],
                        "signal_percent": wifi["signal_percent"],
                        "signal_dbm": wifi["signal_dbm"],
                        "ip": state.ip,
                        "gw": state.gw,
                        "internet_ok": state.internet_ok,
                        "net_error": state.net_error,
                        "features": state.get_features(),
                        "active_profile": prof_info.get("active_profile"),
                        "battery": state.get_battery_info(),
                    }
                ).encode("utf-8")
                self._send(200, "application/json", payload)
                return

            if parsed.path == "/__5s__/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                q: queue.Queue = queue.Queue(maxsize=32)
                with state.lock:
                    state.sse_clients.append(q)
                try:
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                    while True:
                        try:
                            msg = q.get(timeout=15.0)
                            self.wfile.write(msg)
                            self.wfile.flush()
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                except Exception:
                    pass
                finally:
                    with state.lock:
                        if q in state.sse_clients:
                            state.sse_clients.remove(q)
                return

            if parsed.path == "/proxy":
                qs = urllib.parse.parse_qs(parsed.query)
                target = qs.get("url", [""])[0]
                if not target:
                    self._send(400, "text/plain", b"missing url")
                    return
                cached = state.get_cache(target)
                if cached is not None:
                    status, ctype, body = cached
                    self._send(status, ctype, body, "HIT")
                    if state.online:
                        threading.Thread(
                            target=state.fetch_and_cache, args=(target,), daemon=True
                        ).start()
                    return
                if state.online and state.fetch_and_cache(target):
                    row = state.get_cache(target)
                    if row is not None:
                        self._send(row[0], row[1], row[2], "MISS")
                        return
                self._send(503, "text/plain", b"offline cache miss", "MISS")
                return

            self._send(404, "text/plain", b"not found")

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            if self.path == "/__5s__/switch-tab":
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    data = {}
                tab = str(data.get("tab", "") or "").strip().lower()
                if tab == "jellyfin":
                    tab = "media"
                elif tab == "jukebox":
                    tab = "discover"
                if tab in ("gmail", "youtube", "disc", "media", "discover", "diag"):
                    with state.lock:
                        state._pending_tab = tab
                    self._send(200, "application/json", json.dumps({"ok": True, "tab": tab}).encode("utf-8"))
                else:
                    self._send(400, "application/json", b'{"ok":false,"error":"invalid tab"}')
                return
            if self.path == "/__5s__/features":
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    data = {}
                if not isinstance(data, dict):
                    data = {}
                ok, msg, feats = state.save_features(data)
                self._send(
                    200 if ok else 400,
                    "application/json",
                    json.dumps({"ok": ok, "error": None if ok else msg, "features": feats}).encode("utf-8"),
                )
                return
            if self.path == "/__5s__/net-online":
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    data = {}
                if not isinstance(data, dict):
                    data = {}
                state.update_network_state(data)
                self._send(200, "application/json", b'{"ok":true}')
                return
            if self.path == "/__5s__/app-log":
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    data = {}
                level = str(data.get("level", "info"))
                source = str(data.get("source", "app"))
                message = str(data.get("message", ""))
                extra = data.get("extra") if isinstance(data.get("extra"), dict) else None
                state.log_app(level, source, message, extra)
                self._send(200, "application/json", b'{"ok":true}')
                return
            if self.path == "/__5s__/logs/export-usb":
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    data = {}
                if not isinstance(data, dict):
                    data = {}
                req_dev = data.get("device")
                _, code, payload_obj = export_logs_to_usb(
                    state, str(req_dev) if req_dev is not None else None
                )
                self._send(code, "application/json", json.dumps(payload_obj).encode("utf-8"))
                return
            if self.path == "/__5s__/wifi-setup":
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    data = {}
                ok, msg = state.configure_wifi(
                    str(data.get("ssid", "")), str(data.get("password", ""))
                )
                code = 200 if ok else 400
                self._send(
                    code,
                    "application/json",
                    json.dumps({"ok": ok, "error": None if ok else msg, "redirect": "/app"}).encode("utf-8"),
                )
                return
            if self.path in ("/__5s__/disc/play", "/__5s__/disc/stop", "/__5s__/disc/eject") and not state.get_features()["disc"]:
                self._send(
                    403,
                    "application/json",
                    json.dumps({"ok": False, "message": "Disc feature is disabled"}).encode("utf-8"),
                )
                return
            if self.path == "/__5s__/disc/play":
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    data = {}
                disc_type = data.get("type")
                ok, msg = state.disc_manager.play(disc_type)
                code = 200 if ok else 400
                self._send(
                    code,
                    "application/json",
                    json.dumps({"ok": ok, "message": msg, "status": state.disc_manager.probe()}).encode("utf-8"),
                )
                return
            if self.path == "/__5s__/disc/stop":
                ok, msg = state.disc_manager.stop()
                self._send(
                    200 if ok else 400,
                    "application/json",
                    json.dumps({"ok": ok, "message": msg, "status": state.disc_manager.probe()}).encode("utf-8"),
                )
                return
            if self.path == "/__5s__/disc/eject":
                ok, msg = state.disc_manager.eject()
                self._send(
                    200 if ok else 400,
                    "application/json",
                    json.dumps({"ok": ok, "message": msg, "status": state.disc_manager.probe()}).encode("utf-8"),
                )
                return
            if self.path == "/__5s__/profiles/save":
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    data = {}
                ok, msg, prof = state.save_profile(
                    data.get("id"),
                    str(data.get("name", "")),
                    data.get("color"),
                    data.get("pin"),
                    bool(data.get("clear_pin", False)),
                    data.get("features") if isinstance(data.get("features"), dict) else None,
                )
                self._send(
                    200 if ok else 400,
                    "application/json",
                    json.dumps({"ok": ok, "error": None if ok else msg, "profile": prof, "state": state.get_profiles_public()}).encode("utf-8"),
                )
                return
            if self.path == "/__5s__/profiles/delete":
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    data = {}
                ok, msg = state.delete_profile(str(data.get("id", "")))
                self._send(
                    200 if ok else 400,
                    "application/json",
                    json.dumps({"ok": ok, "error": None if ok else msg, "state": state.get_profiles_public()}).encode("utf-8"),
                )
                return
            if self.path == "/__5s__/profiles/switch":
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    data = {}
                ok, msg = state.switch_profile(str(data.get("id", "")), str(data.get("pin", "")))
                self._send(
                    200 if ok else 403 if msg == "Invalid PIN" else 400,
                    "application/json",
                    json.dumps({"ok": ok, "error": None if ok else msg, "state": state.get_profiles_public()}).encode("utf-8"),
                )
                return
            if self.path == "/__5s__/profiles/reset":
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    data = {}
                ok, msg = state.reset_profile(str(data.get("id", "")))
                self._send(
                    200 if ok else 400,
                    "application/json",
                    json.dumps({"ok": ok, "error": None if ok else msg}).encode("utf-8"),
                )
                return
            if self.path == "/__5s__/hw/volume":
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    data = {}
                pct = data.get("percent")
                delta = data.get("delta")
                mute = data.get("mute")
                if pct is None and delta is None and mute is None:
                    pct = 80
                try:
                    pct_i = int(pct) if pct is not None else None
                except Exception:
                    pct_i = None
                try:
                    delta_i = int(delta) if delta is not None else None
                except Exception:
                    delta_i = None
                ok, val, muted = state.adjust_volume(percent=pct_i, delta=delta_i, mute=mute)
                self._send(
                    200 if ok else 500,
                    "application/json",
                    json.dumps({"ok": ok, "volume": val, "muted": muted}).encode("utf-8"),
                )
                return
            if self.path == "/__5s__/hw/brightness":
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                    pct = int(data.get("percent", 80))
                except Exception:
                    pct = 80
                ok, val = state.set_brightness(pct)
                self._send(200 if ok else 500, "application/json", json.dumps({"ok": ok, "brightness": val}).encode("utf-8"))
                return
            if self.path == "/__5s__/hw/power":
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    data = {}
                ok, msg = state.trigger_power(str(data.get("action", "")))
                self._send(200 if ok else 400, "application/json", json.dumps({"ok": ok, "action": msg}).encode("utf-8"))
                return
            if self.path == "/__5s__/snapshot":
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    data = {}
                state.save_snapshot(data.get("gmail_html"), data.get("youtube_html"))
                self._send(200, "application/json", b'{"saved":true}')
                return
            self._send(404, "text/plain", b"not found")

    return Handler


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError)):
            return
        if isinstance(exc, OSError) and exc.errno in (errno.EPIPE, errno.ECONNRESET, errno.ECONNABORTED, errno.EBADF):
            return
        super().handle_error(request, client_address)


def main():
    parser = argparse.ArgumentParser(description="5s-browser SQLite WAL cache proxy")
    parser.add_argument("--state-dir", default="/var/cache/5s")
    parser.add_argument("--host", default=os.environ.get("PROXY_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=8555)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()

    ui_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "injected_ui.js")
    with open(ui_path, "r", encoding="utf-8") as f:
        ui_js = f.read()

    bind_host = args.host
    if bind_host == "127.0.0.1" and os.environ.get("MOCK_MODE", "0") != "1":
        try:
            with open("/proc/cmdline", "r", encoding="utf-8") as cf:
                if " 5s.e2e=1 " in f" {cf.read().strip()} ":
                    bind_host = "0.0.0.0"
        except OSError:
            pass

    state = ProxyState(args.state_dir, online=not args.offline, ui_js=ui_js, port=args.port)
    server = QuietThreadingHTTPServer((bind_host, args.port), make_handler(state))
    stop_started = threading.Event()

    def _request_stop(_signum, _frame):
        if stop_started.is_set():
            return
        stop_started.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _request_stop)
            except (ValueError, OSError):
                pass

    try:
        server.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        try:
            state.disc_manager.stop_monitor()
        except Exception:
            pass
        try:
            state.disc_manager.stop()
        except Exception:
            pass
        try:
            server.server_close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
