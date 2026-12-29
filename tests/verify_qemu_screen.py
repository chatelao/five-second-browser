#!/usr/bin/env python3
"""Verify that a QEMU virtual display is showing a rendered browser UI (not a dark/blank screen).

Captures a PPM framebuffer dump via QEMU's HMP Unix monitor socket (``screendump``)
or reads an existing PPM file (``--ppm``), then checks pixel statistics to ensure
the screen is not black, solid-color, or text-console-only.
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import time


def parse_ppm_p6(path: str) -> tuple[int, int, bytes]:
    with open(path, "rb") as f:
        data = f.read()

    if len(data) < 12 or data[:2] != b"P6":
        raise ValueError("Not a binary P6 PPM image")

    idx = 2
    n = len(data)
    tokens: list[bytes] = []
    while len(tokens) < 3 and idx < n:
        ch = data[idx : idx + 1]
        if ch in b" \t\r\n":
            idx += 1
            continue
        if ch == b"#":
            nl = data.find(b"\n", idx)
            if nl == -1:
                raise ValueError("Unterminated comment in PPM header")
            idx = nl + 1
            continue
        start = idx
        while idx < n and data[idx : idx + 1] not in b" \t\r\n#":
            idx += 1
        tokens.append(data[start:idx])

    if len(tokens) < 3 or idx >= n:
        raise ValueError("Incomplete PPM header")

    width = int(tokens[0])
    height = int(tokens[1])
    maxval = int(tokens[2])
    if maxval != 255:
        raise ValueError(f"Unsupported PPM maxval={maxval} (expected 255)")

    # Exactly one whitespace byte separates maxval from raw RGB data.
    pixel_start = idx + 1
    expected = width * height * 3
    pixels = data[pixel_start:]
    if len(pixels) < expected:
        raise ValueError(f"Truncated PPM pixel data ({len(pixels)} < {expected})")
    return width, height, pixels[:expected]


def capture_screendump(monitor_sock: str, out_ppm: str, timeout: float = 5.0) -> None:
    try:
        os.unlink(out_ppm)
    except FileNotFoundError:
        pass

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(monitor_sock)
        # Drain initial QEMU monitor banner if present.
        sock.settimeout(0.2)
        try:
            sock.recv(4096)
        except (TimeoutError, BlockingIOError, OSError):
            pass

        sock.settimeout(timeout)
        cmd = f"screendump {out_ppm}\n".encode("utf-8")
        sock.sendall(cmd)

        deadline = time.monotonic() + timeout
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            if os.path.isfile(out_ppm) and os.path.getsize(out_ppm) > 32:
                try:
                    parse_ppm_p6(out_ppm)
                    return
                except Exception as exc:
                    last_err = exc
            time.sleep(0.05)
        raise RuntimeError(f"Timed out waiting for valid screendump at {out_ppm}: {last_err}")
    finally:
        sock.close()


def analyze_ppm(
    ppm_path: str,
    min_width: int = 320,
    min_height: int = 200,
    min_non_black_pct: float = 20.0,
    min_accent_pct: float = 0.5,
    min_colors: int = 4,
) -> tuple[bool, dict]:
    width, height, pixels = parse_ppm_p6(ppm_path)
    total_pixels = width * height
    if total_pixels == 0:
        return False, {"error": "empty image", "width": width, "height": height}

    # Stride by 2 pixels horizontally and vertically for fast pure-Python analysis (~20ms at 1024x768).
    step = 2 if width >= 640 and height >= 480 else 1
    sampled = 0
    non_black = 0
    accent = 0
    buckets: set[int] = set()
    mv = memoryview(pixels)
    row_stride = width * 3

    for y in range(0, height, step):
        row_off = y * row_stride
        for x in range(0, width, step):
            off = row_off + x * 3
            r = mv[off]
            g = mv[off + 1]
            b = mv[off + 2]
            sampled += 1
            if r > 12 or g > 12 or b > 12:
                non_black += 1
            if r >= 80 or g >= 80 or b >= 80:
                accent += 1
            buckets.add(((r >> 4) << 8) | ((g >> 4) << 4) | (b >> 4))

    non_black_pct = (non_black * 100.0) / sampled
    accent_pct = (accent * 100.0) / sampled
    distinct_colors = len(buckets)

    ok = (
        width >= min_width
        and height >= min_height
        and non_black_pct >= min_non_black_pct
        and accent_pct >= min_accent_pct
        and distinct_colors >= min_colors
    )
    stats = {
        "width": width,
        "height": height,
        "non_black_pct": round(non_black_pct, 2),
        "accent_pct": round(accent_pct, 2),
        "distinct_colors": distinct_colors,
    }
    return ok, stats


def send_monitor_key(monitor_sock: str, key: str, timeout: float = 5.0) -> None:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(monitor_sock)
        sock.settimeout(0.2)
        try:
            sock.recv(4096)
        except (TimeoutError, BlockingIOError, OSError):
            pass
        sock.settimeout(timeout)
        sock.sendall(f"sendkey {key}\n".encode("utf-8"))
        sock.settimeout(0.3)
        try:
            sock.recv(4096)
        except (TimeoutError, BlockingIOError, OSError):
            pass
    finally:
        sock.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify QEMU screendump renders browser UI")
    parser.add_argument("--monitor", help="Path to QEMU HMP Unix monitor socket")
    parser.add_argument("--out", help="Output path for captured PPM screendump")
    parser.add_argument("--ppm", help="Existing PPM file to analyze instead of capturing")
    parser.add_argument("--sendkey", help="Send a key via QEMU HMP monitor (e.g. f2) and exit")
    parser.add_argument("--min-non-black", type=float, default=20.0)
    parser.add_argument("--min-accent", type=float, default=0.5)
    parser.add_argument("--min-colors", type=int, default=4)
    args = parser.parse_args()

    if args.sendkey:
        if not args.monitor:
            parser.error("--sendkey requires --monitor")
        try:
            send_monitor_key(args.monitor, args.sendkey)
        except Exception as exc:
            print(f"sendkey failed: {exc}", file=sys.stderr)
            return 2
        print(f"sent key {args.sendkey}")
        return 0

    if args.ppm:
        ppm_path = args.ppm
    elif args.monitor and args.out:
        try:
            capture_screendump(args.monitor, args.out)
        except Exception as exc:
            print(f"screendump capture failed: {exc}", file=sys.stderr)
            return 2
        ppm_path = args.out
    else:
        parser.error("Provide --sendkey, --ppm, or both --monitor and --out")

    try:
        ok, stats = analyze_ppm(
            ppm_path,
            min_non_black_pct=args.min_non_black,
            min_accent_pct=args.min_accent,
            min_colors=args.min_colors,
        )
    except Exception as exc:
        print(f"screendump parse failed: {exc}", file=sys.stderr)
        return 2

    summary = (
        f"screen={stats['width']}x{stats['height']} "
        f"non_black={stats['non_black_pct']:.1f}% "
        f"accent={stats['accent_pct']:.1f}% "
        f"colors={stats['distinct_colors']}"
    )
    print(summary)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
