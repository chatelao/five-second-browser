#!/usr/bin/env python3
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_port(port: int, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.02)
    raise RuntimeError(f"Port {port} did not open within {timeout}s")


def main() -> None:
    root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    proxy_script = os.path.join(root_dir, "src", "proxy", "cache_proxy.py")
    tmp_dir = tempfile.mkdtemp()

    try:
        upstream_port = free_port()
        proxy_port = free_port()
        upstream_payload = {"gmail": "Email #1", "yt": "Video #1"}

        class UpstreamHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                if self.path == "/gmail":
                    body = upstream_payload["gmail"].encode("utf-8")
                elif self.path == "/youtube":
                    body = upstream_payload["yt"].encode("utf-8")
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        upstream = HTTPServer(("127.0.0.1", upstream_port), UpstreamHandler)
        up_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        up_thread.start()

        # 1. Start proxy online: verify first-run Wi-Fi setup screen, offline disc shortcut, submit SSID+password, then seed cache
        mock_usb_dir = os.path.join(tmp_dir, "mock_usb")
        env = os.environ.copy()
        env["MOCK_MODE"] = "1"
        env["MOCK_USB_DIR"] = mock_usb_dir
        env["MOCK_DISC_DRIVE"] = "bluray"
        env["MOCK_DISC_MEDIA"] = "dvd"
        env["MOCK_DISC_LABEL"] = "TEST_DVD"
        proc = subprocess.Popen(
            [sys.executable, proxy_script, "--state-dir", tmp_dir, "--port", str(proxy_port)],
            env=env,
        )
        try:
            wait_port(proxy_port)

            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/app") as resp:
                setup_html = resp.read().decode("utf-8")
                assert resp.getcode() == 200
                assert "Connect to Wi-Fi" in setup_html
                assert "Scan Wi-Fi Networks" in setup_html
                assert 'id="btn-toggle-pw"' in setup_html
                assert "Watch DVD / Blu-ray Offline" in setup_html

            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/__5s__/wifi-scan") as resp:
                scan_data = json.loads(resp.read().decode("utf-8"))
                assert resp.getcode() == 200
                assert any(n.get("ssid") == "HomeWiFi-5G" for n in scan_data.get("networks", []))

            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/app?tab=disc") as resp:
                disc_app = resp.read().decode("utf-8")
                assert resp.getcode() == 200
                assert "tab-btn-media" in disc_app and "Jellyfin" in disc_app and "<kbd>F1</kbd>" in disc_app
                assert "tab-btn-disc" in disc_app and "<kbd>F5</kbd>" in disc_app
                assert "http://debian.local:8096/web/#/home" in disc_app
                assert disc_app.index('id="tab-btn-media"') < disc_app.index('id="tab-btn-gmail"')
                assert "&#128191;" not in disc_app
                assert "<svg " in disc_app and "disc-tab-dot" in disc_app

            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/__5s__/disc/status") as resp:
                disc_st = json.loads(resp.read().decode("utf-8"))
                assert disc_st["drive_present"] is True
                assert disc_st["supports_dvd"] is True
                assert disc_st["supports_bluray"] is True
                assert disc_st["media_type"] == "dvd"

            play_req = urllib.request.Request(
                f"http://127.0.0.1:{proxy_port}/__5s__/disc/play",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(play_req) as resp:
                play_res = json.loads(resp.read().decode("utf-8"))
                assert resp.getcode() == 200 and play_res["ok"] is True
                assert play_res["status"]["playing"] is True

            stop_req = urllib.request.Request(
                f"http://127.0.0.1:{proxy_port}/__5s__/disc/stop",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(stop_req) as resp:
                stop_res = json.loads(resp.read().decode("utf-8"))
                assert resp.getcode() == 200 and stop_res["ok"] is True
                assert stop_res["status"]["playing"] is False

            wifi_req = urllib.request.Request(
                f"http://127.0.0.1:{proxy_port}/__5s__/wifi-setup",
                data=json.dumps({"ssid": "TestNet", "password": "secret-pass"}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(wifi_req) as resp:
                wifi_res = json.loads(resp.read().decode("utf-8"))
                assert resp.getcode() == 200 and wifi_res.get("ok") is True

            assert os.path.exists(os.path.join(tmp_dir, "wifi_configured"))
            assert os.path.exists(os.path.join(tmp_dir, "iwd", "TestNet.psk"))

            # Verify USB log backup discovery, rejection of non-external devices, and export
            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/__5s__/logs/usb-devices") as resp:
                usb_data = json.loads(resp.read().decode("utf-8"))
                assert resp.getcode() == 200
                assert any(d.get("path") == "/dev/mock-usb1" for d in usb_data.get("devices", []))

            try:
                bad_usb_req = urllib.request.Request(
                    f"http://127.0.0.1:{proxy_port}/__5s__/logs/export-usb",
                    data=json.dumps({"device": "/dev/sda1"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                urllib.request.urlopen(bad_usb_req)
                raise AssertionError("Expected 400 when exporting to non-external device /dev/sda1")
            except urllib.error.HTTPError as err:
                assert err.code == 400

            exp_req = urllib.request.Request(
                f"http://127.0.0.1:{proxy_port}/__5s__/logs/export-usb",
                data=json.dumps({"device": "/dev/mock-usb1"}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(exp_req) as resp:
                exp_res = json.loads(resp.read().decode("utf-8"))
                assert resp.getcode() == 200 and exp_res.get("ok") is True
                assert exp_res.get("folder", "").startswith("5s-browser-logs-")
                assert "diagnostics.json" in exp_res.get("files", [])
                assert "proxy.log" in exp_res.get("files", [])
                exp_dir = exp_res["target_dir"]
                assert os.path.isdir(exp_dir)
                assert os.path.isfile(os.path.join(exp_dir, "proxy.log"))
                with open(os.path.join(exp_dir, "diagnostics.json"), "r", encoding="utf-8") as df:
                    diag_snap = json.load(df)
                assert "network" in diag_snap and "logs" in diag_snap

            gmail_url = f"http://127.0.0.1:{upstream_port}/gmail"
            yt_url = f"http://127.0.0.1:{upstream_port}/youtube"

            for u in (gmail_url, yt_url):
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{proxy_port}/proxy?url={urllib.parse.quote(u, safe='')}"
                ) as resp:
                    assert resp.getcode() == 200

            req = urllib.request.Request(
                f"http://127.0.0.1:{proxy_port}/__5s__/snapshot",
                data=json.dumps({"gmail_html": "<div>Inbox Cached</div>", "youtube_html": "<div>YT Cached</div>"}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req) as resp:
                assert resp.getcode() == 200
        finally:
            proc.terminate()
            proc.wait(timeout=3)

        # Stop upstream server to prove offline behavior
        upstream.shutdown()
        upstream.server_close()

        # 2. Restart proxy in --offline mode
        proc2 = subprocess.Popen(
            [sys.executable, proxy_script, "--state-dir", tmp_dir, "--port", str(proxy_port), "--offline"]
        )
        try:
            wait_port(proxy_port)

            # Warm up SQLite connection and HTTP handler thread
            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/__5s__/status") as warm:
                assert warm.getcode() == 200

            max_hit_ms = float(os.environ.get("MAX_CACHE_HIT_MS", "50.0"))

            # Assert /app < max_hit_ms and contains h264ify + F1/F2
            t0 = time.monotonic()
            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/app") as resp:
                app_ms = (time.monotonic() - t0) * 1000.0
                app_body = resp.read().decode("utf-8")
                assert resp.getcode() == 200
                assert resp.headers.get("X-5S-Cache") == "HIT"
                assert app_ms < max_hit_ms, f"/app took {app_ms:.2f}ms (>= {max_hit_ms}ms)"
                assert "vp0?9|av01" in app_body
                assert '"F1"' in app_body and '"F2"' in app_body
                assert 'id="wifi-status"' in app_body
                assert 'id="topbar-clock"' in app_body
                assert 'id="status-pill"' in app_body
                assert "TestNet" in app_body

            # Assert cached proxy hits < max_hit_ms
            for u, expected in ((gmail_url, "Email #1"), (yt_url, "Video #1")):
                t1 = time.monotonic()
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{proxy_port}/proxy?url={urllib.parse.quote(u, safe='')}"
                ) as resp:
                    hit_ms = (time.monotonic() - t1) * 1000.0
                    body = resp.read().decode("utf-8")
                    assert resp.getcode() == 200
                    assert resp.headers.get("X-5S-Cache") == "HIT"
                    assert body == expected
                    assert hit_ms < max_hit_ms, f"cache hit took {hit_ms:.2f}ms (>= {max_hit_ms}ms)"

            # 3. Bring upstream back with updated data and trigger /__5s__/net-online
            upstream_payload["gmail"] = "Email #2"
            upstream_payload["yt"] = "Video #2"
            upstream2 = HTTPServer(("127.0.0.1", upstream_port), UpstreamHandler)
            threading.Thread(target=upstream2.serve_forever, daemon=True).start()
            try:
                net_req = urllib.request.Request(
                    f"http://127.0.0.1:{proxy_port}/__5s__/net-online",
                    data=json.dumps({"online": True, "ssid": "TestNet", "signal_percent": 76, "signal_dbm": -62}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(net_req) as resp:
                    assert resp.getcode() == 200

                # Wait briefly for background sync thread
                deadline = time.monotonic() + 2.0
                synced = False
                while time.monotonic() < deadline:
                    with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/__5s__/status") as st:
                        status_data = json.loads(st.read().decode("utf-8"))
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{proxy_port}/proxy?url={urllib.parse.quote(gmail_url, safe='')}"
                    ) as g_resp:
                        if status_data.get("online") is True and g_resp.read().decode("utf-8") == "Email #2":
                            synced = True
                            break
                    time.sleep(0.05)
                assert synced, "Background delta sync did not update cache after net-online"
                assert status_data.get("ssid") == "TestNet"
                assert status_data.get("signal_percent") == 76
                assert status_data.get("signal_dbm") == -62
                with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/app") as resp:
                    online_app = resp.read().decode("utf-8")
                    assert "TestNet (76%)" in online_app
            finally:
                upstream2.shutdown()
                upstream2.server_close()

            # 4. Verify /__5s__/app-log persists application start & failure logs
            app_log_req = urllib.request.Request(
                f"http://127.0.0.1:{proxy_port}/__5s__/app-log",
                data=json.dumps({
                    "level": "error",
                    "source": "extension",
                    "message": "navigation failed: net::ERR_NAME_NOT_RESOLVED",
                    "extra": {"url": "https://mail.google.com/"},
                }).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(app_log_req) as resp:
                assert resp.getcode() == 200
            apps_log_path = os.path.join(tmp_dir, "logs", "apps.log")
            assert os.path.exists(apps_log_path), "logs/apps.log not created"
            with open(apps_log_path, "r", encoding="utf-8") as f:
                apps_log_txt = f.read()
            assert "ERR_NAME_NOT_RESOLVED" in apps_log_txt

            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/__5s__/status") as st:
                st_data = json.loads(st.read().decode("utf-8"))
                assert st_data.get("wifi_configured") is True

            # 5. Verify hidden /diag page and /__5s__/diagnostics JSON (including boot_timing milestones)
            logs_dir = os.path.join(tmp_dir, "logs")
            os.makedirs(logs_dir, exist_ok=True)
            with open(os.path.join(logs_dir, "pre-init-timing.log"), "w", encoding="utf-8") as pf:
                pf.write(
                    "=== 5s-browser pre-init & boot gap timing ===\n"
                    "--- /run/5s-boot-marks ---\n"
                    "initramfs_top_uptime=0.71\n"
                    "initramfs_overlay_start_uptime=1.83\n"
                    "initramfs_overlay_done_uptime=1.97\n"
                    "5s_init_entry_ms=2077\n"
                    "5s_init_mounts_ms=194\n"
                    "cage_launch_wayland-vaapi_uptime=2.65\n"
                    "first_app_served_uptime=14.76\n"
                    "ext_worker_ready_uptime=15.40\n"
                    "app_page_loaded_uptime=45.00\n"
                    "--- kernel dmesg gaps >= 0.20s (first 20s) ---\n"
                )
            with open(os.path.join(logs_dir, "init.log"), "w", encoding="utf-8") as inf:
                inf.write(
                    "[+0.194s] [init] 5s-init: starting (pid=1, pre_init=2.077s, mounts=194ms)\n"
                    "[+0.195s] [init] 5s-init: spawned cache_proxy.py --offline (pid=267)\n"
                    "[+0.211s] [init] 5s-init: spawned 5s-browser-launch.sh (pid=271)\n"
                    "[+5.555s] [init] 5s-init: zram-setup.sh exited (rc=0)\n"
                    "[+9.935s] [init] 5s-init: hardware watchdog armed (60s timeout)\n"
                )
            with open(os.path.join(logs_dir, "boot-timeline.log"), "w", encoding="utf-8") as bf:
                bf.write(
                    "[2.45s] [2026-12-30T12:42:19Z] [apps] 5s-browser: proxy_ready=async, preparing Wayland & DRM...\n"
                    "[2.64s] [2026-12-30T12:42:19Z] [apps] 5s-browser: starting Cage + Chromium\n"
                    "[3.61s] [2026-12-30T12:42:20Z] [network] boot network sequence started (mock=0)\n"
                    "[5.02s] [2026-12-30T12:42:22Z] [network] wireless interface detected: wlan0\n"
                    "[8.13s] [2026-12-30T12:42:25Z] [audio] unmuted mixer controls on card PCH\n"
                    "[42.13s] [2026-12-30T12:42:59Z] [network] WIFI_ASSOCIATED=yes (ssid='CGB' iface='wlan0')\n"
                    "[42.14s] [2026-12-30T12:42:59Z] [network] CONNECTION_ESTABLISHED=yes (ssid='CGB')\n"
                )

            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/diag") as diag_resp:
                diag_html = diag_resp.read().decode("utf-8")
                assert diag_resp.getcode() == 200
                assert "5s-browser Diagnostics" in diag_html
                assert "/__5s__/diagnostics" in diag_html
                assert 'id="btn-export-logs"' in diag_html
                assert 'id="btn-scan-usb"' in diag_html
                assert 'id="usb-device"' in diag_html
                assert "/__5s__/logs/usb-devices" in diag_html
                assert "/__5s__/logs/export-usb" in diag_html
                assert 'id="tbl-boot"' in diag_html
                assert 'id="boot-summary"' in diag_html
                assert 'id="btn-save-features"' in diag_html
                assert 'id="btn-reboot-now"' in diag_html
                for fk in ("media", "discover", "gmail", "youtube", "disc"):
                    assert f'id="feat-{fk}"' in diag_html

            sys.path.insert(0, os.path.join(root_dir, "src", "proxy"))
            import cache_proxy as cp_mod
            boot_labels = cp_mod._active_root_labels()
            boot_disk = {
                "name": "sda", "path": "/dev/sda", "type": "disk", "tran": "usb", "rm": True, "hotplug": True,
                "children": [
                    {"name": "sda1", "path": "/dev/sda1", "type": "part", "fstype": "vfat", "label": "5S-USB-EFI"},
                    {"name": "sda2", "path": "/dev/sda2", "type": "part", "fstype": "ext4", "label": "5s-usb-root"},
                ],
            }
            sata_disk = {
                "name": "sdb", "path": "/dev/sdb", "type": "disk", "tran": "sata", "rm": False, "hotplug": False,
                "children": [
                    {"name": "sdb1", "path": "/dev/sdb1", "type": "part", "fstype": "ext4", "label": "DATA"},
                ],
            }
            ext_usb = {
                "name": "sdc", "path": "/dev/sdc", "type": "disk", "tran": "usb", "rm": True, "hotplug": True,
                "model": "SanDisk Ultra",
                "children": [
                    {"name": "sdc1", "path": "/dev/sdc1", "type": "part", "fstype": "vfat", "label": "BACKUP", "size": "15G"},
                    {"name": "sdc2", "path": "/dev/sdc2", "type": "part", "fstype": "swap", "label": "SWAP", "size": "1G"},
                ],
            }
            assert cp_mod._tree_has_boot_marker(boot_disk, boot_labels) is True
            assert cp_mod._tree_has_boot_marker(ext_usb, boot_labels) is False
            found_usb = []
            for d in (sata_disk, ext_usb):
                if not cp_mod._tree_has_boot_marker(d, boot_labels):
                    cp_mod._collect_usb_partitions(d, d["tran"], d["rm"], d["hotplug"], d.get("model", ""), found_usb)
            assert [u["path"] for u in found_usb] == ["/dev/sdc1"], found_usb

            snap_tmp = tempfile.mkdtemp()
            old_mock = os.environ.get("MOCK_MODE")
            try:
                os.environ["MOCK_MODE"] = "0"
                snap_state = cp_mod.ProxyState(snap_tmp, False, "")
                cp_mod.refresh_local_logs(snap_state)
                bios_log_path = os.path.join(snap_state.logs_dir, "bios-uefi.log")
                assert os.path.isfile(bios_log_path), "bios-uefi.log not created"
                with open(bios_log_path, "r", encoding="utf-8") as bf:
                    bios_txt = bf.read()
                assert "=== 5s-browser BIOS / UEFI snapshot" in bios_txt
                assert "--- DMI / SMBIOS ---" in bios_txt
                assert "--- UEFI Firmware ---" in bios_txt
                assert "efi_present:" in bios_txt
            finally:
                if old_mock is None:
                    os.environ.pop("MOCK_MODE", None)
                else:
                    os.environ["MOCK_MODE"] = old_mock
                shutil.rmtree(snap_tmp, ignore_errors=True)

            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/__5s__/diagnostics") as djson_resp:
                djson = json.loads(djson_resp.read().decode("utf-8"))
                assert djson_resp.getcode() == 200
                assert djson.get("version")
                assert str(djson.get("build_tag", "")).startswith("v")
                assert "network" in djson and "disc" in djson and "logs" in djson
                assert "audio_cards" in djson and "resolv_conf" in djson
                assert any("ERR_NAME_NOT_RESOLVED" in ln for ln in djson["logs"].get("apps_tail", []))
                bt = djson.get("boot_timing", {})
                assert bt.get("available") is True, bt
                assert bt.get("total_to_app_s") == 14.76, bt
                assert bt.get("total_to_online_s") == 42.14, bt
                gap = bt.get("largest_critical_gap") or {}
                assert gap.get("delta_s") == 12.11, gap
                ms_keys = [m["key"] for m in bt.get("milestones", [])]
                assert "initramfs_top" in ms_keys and "first_app_served" in ms_keys and "net_online" in ms_keys
                assert "zram_ready" in ms_keys and "audio_ready" in ms_keys
                times = [m["t_s"] for m in bt.get("milestones", [])]
                assert times == sorted(times), times

            # 6. Verify feature toggles in wifi.txt control UI tabs, status API, and disc endpoints
            with open(os.path.join(tmp_dir, "wifi.txt"), "w", encoding="utf-8") as wf:
                wf.write("ENABLE_MEDIA=false\nENABLE_GMAIL=false\nENABLE_YOUTUBE=true\nENABLE_DISC=false\n")

            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/__5s__/status") as st:
                st_data = json.loads(st.read().decode("utf-8"))
                assert st_data.get("features") == {"media": False, "discover": False, "gmail": False, "youtube": True, "disc": False}, st_data

            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/app?noredirect=1") as resp:
                yt_only_html = resp.read().decode("utf-8")
                assert 'id="tab-btn-youtube"' in yt_only_html
                assert 'id="pane-youtube" class="pane active"' in yt_only_html
                assert 'id="tab-btn-media"' not in yt_only_html
                assert 'id="pane-media"' not in yt_only_html
                assert 'id="tab-btn-discover"' not in yt_only_html
                assert 'id="pane-discover"' not in yt_only_html
                assert 'id="tab-btn-gmail"' not in yt_only_html
                assert 'id="pane-gmail"' not in yt_only_html
                assert 'id="tab-btn-disc"' not in yt_only_html

            with open(os.path.join(tmp_dir, "wifi.txt"), "w", encoding="utf-8") as wf:
                wf.write("ENABLE_MEDIA=true\nENABLE_DISCOVER=true\nENABLE_GMAIL=false\nENABLE_YOUTUBE=false\nENABLE_DISC=false\n")
            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/__5s__/status") as st:
                st_data = json.loads(st.read().decode("utf-8"))
                assert st_data.get("features", {}).get("discover") is True, st_data
            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/app?tab=discover") as resp:
                discov_html = resp.read().decode("utf-8")
                assert 'id="tab-btn-discover"' in discov_html and "Jukebox" in discov_html and "<kbd>F6</kbd>" in discov_html
                assert 'id="pane-discover" class="pane active"' in discov_html
                assert "http://debian.local:8095/#/discover" in discov_html
            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/app?tab=jukebox") as resp:
                jb_html = resp.read().decode("utf-8")
                assert 'id="pane-discover" class="pane active"' in jb_html

            try:
                urllib.request.urlopen(
                    urllib.request.Request(
                        f"http://127.0.0.1:{proxy_port}/__5s__/disc/play",
                        data=b"{}",
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                )
                raise AssertionError("Expected 403 when disc feature is disabled")
            except urllib.error.HTTPError as err:
                assert err.code == 403

            # Disc-only mode bypasses Wi-Fi setup even if wifi_configured is removed
            os.remove(os.path.join(tmp_dir, "wifi_configured"))
            with open(os.path.join(tmp_dir, "wifi.txt"), "w", encoding="utf-8") as wf:
                wf.write("ENABLE_MEDIA=0\nENABLE_DISCOVER=0\nENABLE_GMAIL=0\nENABLE_YOUTUBE=0\nENABLE_DISC=1\n")
            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/app") as resp:
                disc_only_html = resp.read().decode("utf-8")
                assert "Connect to Wi-Fi" not in disc_only_html
                assert 'id="tab-btn-disc"' in disc_only_html
                assert 'id="pane-disc" class="pane active"' in disc_only_html
                assert 'id="tab-btn-media"' not in disc_only_html
                assert 'id="tab-btn-discover"' not in disc_only_html

            # Verify POST /__5s__/features validation and persistence (features.json + wifi.txt sync)
            try:
                all_off_req = urllib.request.Request(
                    f"http://127.0.0.1:{proxy_port}/__5s__/features",
                    data=json.dumps({"media": False, "discover": False, "gmail": False, "youtube": False, "disc": False}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                urllib.request.urlopen(all_off_req)
                raise AssertionError("Expected 400 when disabling all startup tabs")
            except urllib.error.HTTPError as err:
                assert err.code == 400

            save_feat_req = urllib.request.Request(
                f"http://127.0.0.1:{proxy_port}/__5s__/features",
                data=json.dumps({"media": True, "discover": True, "gmail": False, "youtube": True, "disc": False}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(save_feat_req) as resp:
                sf_res = json.loads(resp.read().decode("utf-8"))
                assert resp.getcode() == 200 and sf_res.get("ok") is True
                assert sf_res.get("features") == {"media": True, "discover": True, "gmail": False, "youtube": True, "disc": False}, sf_res

            with open(os.path.join(tmp_dir, "features.json"), "r", encoding="utf-8") as ff:
                assert json.load(ff) == {"media": True, "discover": True, "gmail": False, "youtube": True, "disc": False}
            with open(os.path.join(tmp_dir, "wifi.txt"), "r", encoding="utf-8") as wf:
                wf_txt = wf.read()
                assert "ENABLE_MEDIA=true" in wf_txt
                assert "ENABLE_DISCOVER=true" in wf_txt
                assert "ENABLE_GMAIL=false" in wf_txt
                assert "ENABLE_YOUTUBE=true" in wf_txt
                assert "ENABLE_DISC=false" in wf_txt
            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/__5s__/diagnostics") as djson_resp:
                djson2 = json.loads(djson_resp.read().decode("utf-8"))
                assert djson2.get("features") == {"media": True, "discover": True, "gmail": False, "youtube": True, "disc": False}

            # 3. Family profiles (up to 5 members, PIN check, switch, reset, delete) & hardware controls
            def post_json(path, payload):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{proxy_port}{path}",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req) as r:
                    return r.getcode(), json.loads(r.read().decode("utf-8"))

            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/__5s__/profiles") as resp:
                pdata = json.loads(resp.read().decode("utf-8"))
                assert pdata["max_profiles"] == 5
                assert len(pdata["profiles"]) == 1
                assert pdata["active_id"] == "p1"

            for idx, (nm, pin) in enumerate([("Mama", "1234"), ("Papa", ""), ("Kind1", ""), ("Kind2", "4321")], start=2):
                code, res = post_json("/__5s__/profiles/save", {"name": nm, "pin": pin})
                assert code == 200 and res["ok"] is True
                assert len(res["state"]["profiles"]) == idx

            # 6th profile must be rejected
            try:
                post_json("/__5s__/profiles/save", {"name": "Extra"})
                raise AssertionError("Expected 400 when exceeding 5 family profiles")
            except urllib.error.HTTPError as err:
                assert err.code == 400

            # Switch to PIN-protected profile p2 with wrong PIN -> 403
            try:
                post_json("/__5s__/profiles/switch", {"id": "p2", "pin": "9999"})
                raise AssertionError("Expected 403 for invalid PIN")
            except urllib.error.HTTPError as err:
                assert err.code == 403

            # Switch to p2 with correct PIN -> 200 and active_profile updated
            code, sw_res = post_json("/__5s__/profiles/switch", {"id": "p2", "pin": "1234"})
            assert code == 200 and sw_res["ok"] is True
            assert sw_res["state"]["active_id"] == "p2"
            assert open(os.path.join(tmp_dir, "active_profile"), "r").read().strip() == "p2"
            assert os.path.isfile(os.path.join(tmp_dir, "profile_switch_requested"))

            # Reset & delete profile
            code, rst_res = post_json("/__5s__/profiles/reset", {"id": "p2"})
            assert code == 200 and rst_res["ok"] is True
            code, del_res = post_json("/__5s__/profiles/delete", {"id": "p5"})
            assert code == 200 and len(del_res["state"]["profiles"]) == 4

            # Hardware status & controls
            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/__5s__/hw/status") as resp:
                hw = json.loads(resp.read().decode("utf-8"))
                assert "battery" in hw
                assert "volume" in hw and "muted" in hw and "brightness" in hw
            code, v_res = post_json("/__5s__/hw/volume", {"percent": 65})
            assert code == 200 and v_res["volume"] == 65 and v_res["muted"] is False
            code, v_up = post_json("/__5s__/hw/volume", {"delta": 5})
            assert code == 200 and v_up["volume"] == 70 and v_up["muted"] is False
            code, v_mute = post_json("/__5s__/hw/volume", {"mute": "toggle"})
            assert code == 200 and v_mute["volume"] == 70 and v_mute["muted"] is True
            code, v_unmute = post_json("/__5s__/hw/volume", {"mute": "toggle"})
            assert code == 200 and v_unmute["volume"] == 70 and v_unmute["muted"] is False
            code, b_res = post_json("/__5s__/hw/brightness", {"percent": 70})
            assert code == 200 and b_res["brightness"] == 70
            code, p_res = post_json("/__5s__/hw/power", {"action": "reboot"})
            assert code == 200 and p_res["ok"] is True

            print(f"test_cache_proxy: /app={app_ms:.2f}ms, offline HITs <15ms, live sync + app-log + /diag + feature toggles + 5 family profiles + HW controls verified")
        finally:
            proc2.terminate()
            proc2.wait(timeout=3)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
