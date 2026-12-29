#!/usr/bin/env python3
"""Unit tests for tests/verify_qemu_screen.py (PPM parsing & browser UI detection)."""

from __future__ import annotations

import os
import socket
import tempfile
import threading

from verify_qemu_screen import analyze_ppm, capture_screendump, send_monitor_key


def write_ppm(path: str, width: int, height: int, rgb_bytes: bytes) -> None:
    with open(path, "wb") as f:
        f.write(f"P6\n# synthetic test frame\n{width} {height}\n255\n".encode("ascii"))
        f.write(rgb_bytes)


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        # 1. All-black screen must fail
        black = os.path.join(td, "black.ppm")
        write_ppm(black, 640, 480, bytes([0, 0, 0]) * (640 * 480))
        ok, stats = analyze_ppm(black)
        assert not ok, f"All-black screen should fail: {stats}"
        assert stats["non_black_pct"] == 0.0

        # 2. Solid slate screen (no UI text/buttons) must fail
        solid = os.path.join(td, "solid.ppm")
        write_ppm(solid, 640, 480, bytes([15, 23, 42]) * (640 * 480))
        ok, stats = analyze_ppm(solid)
        assert not ok, f"Solid single-color screen should fail: {stats}"

        # 3. Text-only black console (2 colors, ~2% white pixels) must fail
        console = os.path.join(td, "console.ppm")
        buf = bytearray(640 * 480 * 3)
        for i in range(0, 640 * 10):
            buf[i * 3 : i * 3 + 3] = b"\xcc\xcc\xcc"
        write_ppm(console, 640, 480, bytes(buf))
        ok, stats = analyze_ppm(console)
        assert not ok, f"Text-only console screen should fail: {stats}"

        # 4. Rendered Wi-Fi setup / app UI (slate bg + card + blue/teal buttons + white text) must pass
        ui = os.path.join(td, "ui.ppm")
        w, h = 640, 480
        ui_buf = bytearray(bytes([15, 23, 42]) * (w * h))  # #0f172a background
        # Card (#1e293b)
        for y in range(100, 380):
            for x in range(160, 480):
                off = (y * w + x) * 3
                ui_buf[off : off + 3] = bytes([30, 41, 59])
        # Teal scan button (#0f766e)
        for y in range(150, 185):
            for x in range(190, 450):
                off = (y * w + x) * 3
                ui_buf[off : off + 3] = bytes([15, 118, 110])
        # Blue connect button (#3b82f6)
        for y in range(300, 340):
            for x in range(190, 450):
                off = (y * w + x) * 3
                ui_buf[off : off + 3] = bytes([59, 130, 246])
        # White heading/text (#f8fafc)
        for y in range(115, 135):
            for x in range(190, 350):
                off = (y * w + x) * 3
                ui_buf[off : off + 3] = bytes([248, 250, 252])
        write_ppm(ui, w, h, bytes(ui_buf))
        ok, stats = analyze_ppm(ui)
        assert ok, f"Rendered UI screen should pass: {stats}"
        assert stats["non_black_pct"] >= 99.0
        assert stats["accent_pct"] >= 5.0
        assert stats["distinct_colors"] >= 5

        # 5. Mock QEMU HMP Unix monitor socket screendump round-trip
        sock_path = os.path.join(td, "mon.sock")
        out_ppm = os.path.join(td, "dumped.ppm")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(sock_path)
        srv.listen(1)

        def _fake_qemu_monitor() -> None:
            conn, _ = srv.accept()
            with conn:
                conn.sendall(b"QEMU 7.2.0 monitor - type 'help' for more information\n(qemu) ")
                cmd = conn.recv(4096).decode("utf-8", errors="replace").strip()
                if cmd.startswith("screendump "):
                    target = cmd.split(" ", 1)[1].strip()
                    write_ppm(target, w, h, bytes(ui_buf))
                conn.sendall(b"(qemu) ")

        t = threading.Thread(target=_fake_qemu_monitor, daemon=True)
        t.start()
        try:
            capture_screendump(sock_path, out_ppm, timeout=3.0)
        finally:
            t.join(timeout=2.0)
            srv.close()

        ok, stats = analyze_ppm(out_ppm)
        assert ok, f"Captured screendump should pass: {stats}"

        # 6. Mock QEMU HMP sendkey round-trip
        key_sock = os.path.join(td, "key.sock")
        seen_cmds: list[str] = []
        ksrv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        ksrv.bind(key_sock)
        ksrv.listen(1)

        def _fake_key_monitor() -> None:
            conn, _ = ksrv.accept()
            with conn:
                conn.sendall(b"(qemu) ")
                seen_cmds.append(conn.recv(4096).decode("utf-8", errors="replace").strip())
                conn.sendall(b"(qemu) ")

        kt = threading.Thread(target=_fake_key_monitor, daemon=True)
        kt.start()
        try:
            send_monitor_key(key_sock, "f2", timeout=3.0)
        finally:
            kt.join(timeout=2.0)
            ksrv.close()
        assert seen_cmds == ["sendkey f2"], f"Unexpected monitor commands: {seen_cmds}"

    print(
        f"test_verify_qemu_screen: dark/solid/console rejected, rendered UI + HMP screendump + sendkey verified ({stats})"
    )


if __name__ == "__main__":
    main()
