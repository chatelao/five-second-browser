#!/usr/bin/env python3
"""Render README.md and HOWTO.md into a static GitHub Pages site (_site/)."""

from __future__ import annotations

import html
import pathlib
import re
import sys

try:
    import markdown  # type: ignore[import-untyped]
except ImportError:
    print("ERROR: Python 'markdown' package is required (pip install markdown).", file=sys.stderr)
    raise SystemExit(1)

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "_site"

TEMPLATE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{title}</title>
  <style>
    :root {{
      --bg: #ffffff;
      --fg: #1f2328;
      --muted: #656d76;
      --border: #d0d7de;
      --surface: #f6f8fa;
      --accent: #0969da;
      --accent-soft: #ddf4ff;
      --code-bg: #eff1f3;
    }}
    @media (prefers-color-scheme: dark) {{
      :root {{
        --bg: #0d1117;
        --fg: #e6edf3;
        --muted: #8b949e;
        --border: #30363d;
        --surface: #161b22;
        --accent: #58a6ff;
        --accent-soft: #12263f;
        --code-bg: #1c2128;
      }}
    }}
    * {{ box-sizing: border-box; }}
    html {{ scroll-behavior: smooth; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      background: var(--bg);
      color: var(--fg);
      line-height: 1.6;
    }}
    header.topbar {{
      position: sticky;
      top: 0;
      z-index: 10;
      background: var(--surface);
      border-bottom: 1px solid var(--border);
      padding: 0.75rem 1.25rem;
    }}
    header.topbar .inner {{
      max-width: 1080px;
      margin: 0 auto;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 0.75rem;
    }}
    .brand {{
      font-weight: 700;
      font-size: 1rem;
      color: var(--fg);
      text-decoration: none;
    }}
    nav.links {{
      display: flex;
      flex-wrap: wrap;
      gap: 0.5rem 1rem;
      font-size: 0.9rem;
    }}
    nav.links a {{
      color: var(--muted);
      text-decoration: none;
      padding: 0.15rem 0.35rem;
      border-radius: 6px;
    }}
    nav.links a:hover,
    nav.links a.active {{
      color: var(--accent);
      background: var(--accent-soft);
    }}
    main {{
      max-width: 1080px;
      margin: 0 auto;
      padding: 2rem 1.25rem 4rem;
    }}
    h1, h2, h3, h4 {{
      margin-top: 1.8em;
      margin-bottom: 0.6em;
      line-height: 1.25;
      scroll-margin-top: 4.5rem;
    }}
    h1 {{
      margin-top: 0.2em;
      font-size: 2rem;
      border-bottom: 1px solid var(--border);
      padding-bottom: 0.35em;
    }}
    h2 {{
      font-size: 1.45rem;
      border-bottom: 1px solid var(--border);
      padding-bottom: 0.25em;
    }}
    a {{ color: var(--accent); }}
    p, ul, ol {{ margin: 0.75em 0; }}
    li {{ margin: 0.25em 0; }}
    hr {{
      border: 0;
      border-top: 1px solid var(--border);
      margin: 2rem 0;
    }}
    code {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.9em;
      background: var(--code-bg);
      padding: 0.15em 0.35em;
      border-radius: 5px;
    }}
    pre {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 1rem;
      overflow-x: auto;
    }}
    pre code {{
      background: transparent;
      padding: 0;
      font-size: 0.85em;
    }}
    .table-wrap {{
      overflow-x: auto;
      margin: 1rem 0;
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 0.92rem;
    }}
    th, td {{
      border: 1px solid var(--border);
      padding: 0.55rem 0.75rem;
      text-align: left;
      vertical-align: top;
    }}
    th {{
      background: var(--surface);
      font-weight: 600;
    }}
    blockquote {{
      margin: 1rem 0;
      padding: 0.5rem 1rem;
      border-left: 4px solid var(--border);
      color: var(--muted);
      background: var(--surface);
      border-radius: 0 6px 6px 0;
    }}
    .mermaid {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 1rem;
      margin: 1rem 0;
      overflow-x: auto;
      text-align: center;
    }}
    footer {{
      max-width: 1080px;
      margin: 0 auto;
      padding: 1.5rem 1.25rem 3rem;
      border-top: 1px solid var(--border);
      color: var(--muted);
      font-size: 0.85rem;
    }}
    img {{ max-width: 100%; height: auto; }}
  </style>
</head>
<body>
  <header class="topbar">
    <div class="inner">
      <a class="brand" href="index.html">5s-browser Docs</a>
      <nav class="links">
        <a href="index.html" class="{nav_home}">Overview &amp; Decisions</a>
        <a href="howto.html" class="{nav_howto}">Setup Guide</a>
        <a href="https://github.com/chatelao/five-second-browser/releases/latest">Releases</a>
        <a href="https://github.com/chatelao/five-second-browser">GitHub</a>
      </nav>
    </div>
  </header>
  <main>
    {body}
  </main>
  <footer>
    Built automatically from <code>README.md</code> and <code>HOWTO.md</code> on <code>main</code> &middot;
    <a href="https://github.com/chatelao/five-second-browser">chatelao/five-second-browser</a>
  </footer>
  <script type="module">
    import mermaid from "https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs";
    const dark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    mermaid.initialize({{ startOnLoad: true, theme: dark ? "dark" : "default" }});
  </script>
</body>
</html>
"""


def convert_markdown(md_text: str) -> str:
    # Convert fenced ```mermaid blocks into <div class="mermaid"> so mermaid.js renders them cleanly.
    def _replace_mermaid(match: re.Match[str]) -> str:
        return f'\n<div class="mermaid">\n{html.escape(match.group(1))}\n</div>\n'

    processed = re.sub(r"```mermaid\s*\n(.*?)```", _replace_mermaid, md_text, flags=re.DOTALL)
    # Rewrite relative links to HOWTO.md / README.md / PLAN.md for Pages.
    processed = processed.replace("](HOWTO.md)", "](howto.html)")
    processed = processed.replace("](README.md)", "](index.html)")
    processed = processed.replace("](PLAN.md)", "](https://github.com/chatelao/five-second-browser/blob/main/PLAN.md)")

    rendered = markdown.markdown(
        processed,
        extensions=["tables", "fenced_code", "toc", "sane_lists"],
        output_format="html5",
    )
    # Wrap tables for horizontal scrolling on narrow viewports.
    rendered = rendered.replace("<table>", '<div class="table-wrap"><table>').replace("</table>", "</table></div>")
    return rendered


def resolve_release_tag() -> str:
    import os
    import subprocess

    for env_key in ("RELEASE_TAG", "GITHUB_REF_NAME"):
        val = os.environ.get(env_key, "").strip()
        if val.startswith("v"):
            return val
    try:
        out = subprocess.check_output(
            ["git", "-C", str(ROOT), "tag", "--list", "v*.*.*", "--sort=-v:refname"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
        for line in out.splitlines():
            tag = line.strip()
            if tag:
                return tag
    except Exception:
        pass
    ver_file = ROOT / "VERSION"
    if ver_file.is_file():
        ver = ver_file.read_text(encoding="utf-8").strip()
        if ver:
            return ver if ver.startswith("v") else f"v{ver}"
    return "v0.21.0"


def apply_release_tag(md_text: str, tag: str) -> str:
    ver = tag.lstrip("v")
    md_text = re.sub(
        r"Download Latest Release \(`v[0-9]+\.[0-9]+\.[0-9]+`\)",
        f"Download Latest Release (`{tag}`)",
        md_text,
    )
    md_text = re.sub(r"5s-browser-[0-9]+\.[0-9]+\.[0-9]+", f"5s-browser-{ver}", md_text)
    md_text = re.sub(r"5s-browser_[0-9]+\.[0-9]+\.[0-9]+", f"5s-browser_{ver}", md_text)
    return md_text


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / ".nojekyll").write_text("", encoding="utf-8")
    release_tag = resolve_release_tag()

    pages = [
        ("README.md", "index.html", "5s-browser — Five-Second Browser Appliance", "active", ""),
        ("HOWTO.md", "howto.html", "5s-browser — 2-Step Setup Guide", "", "active"),
    ]
    for src_name, out_name, title, nav_home, nav_howto in pages:
        md_text = (ROOT / src_name).read_text(encoding="utf-8")
        md_text = apply_release_tag(md_text, release_tag)
        body = convert_markdown(md_text)
        page_html = TEMPLATE.format(
            title=html.escape(title),
            body=body,
            nav_home=nav_home,
            nav_howto=nav_howto,
        )
        (OUT / out_name).write_text(page_html, encoding="utf-8")
        print(f"Generated {OUT / out_name} ({len(page_html)} bytes, tag={release_tag})")

    netboot_dir = OUT / "netboot"
    netboot_dir.mkdir(parents=True, exist_ok=True)
    boot_ipxe = """#!ipxe
set base https://github.com/chatelao/five-second-browser/releases/latest/download

echo === 5s-browser netboot (latest effective image, non-installer) ===
echo Fetching vmlinuz, initrd.img, and rootfs.squashfs from:
echo   ${base}

imgfree
kernel ${base}/5s-browser-netboot-vmlinuz initrd=5s-browser-netboot-initrd.img initrd=rootfs.squashfs boot=5snet 5s_netboot=1 ro quiet loglevel=3 log_buf_len=4M rd.udev.log_level=3 mitigations=off initcall_blacklist=crb_acpi_driver_init usb-storage.delay_use=0 i915.fastboot=1 iwlwifi.enable_ini=0 vt.global_cursor_default=0 libata.force=1.00:disable random.trust_cpu=on modprobe.blacklist=r8169,ahci,btusb,bluetooth,uvcvideo,pcspkr,hp_accel,lis3lv02d,i2c_i801,at24,intel_rapl_common,intel_rapl_msr,hp_wmi init=/opt/5s-browser/bin/5s-init
initrd --name 5s-browser-netboot-initrd.img ${base}/5s-browser-netboot-initrd.img
initrd --name rootfs.squashfs ${base}/5s-browser-netboot-rootfs.squashfs
boot
"""
    (netboot_dir / "boot.ipxe").write_text(boot_ipxe, encoding="utf-8")
    print(f"Generated {netboot_dir / 'boot.ipxe'} ({len(boot_ipxe)} bytes)")


if __name__ == "__main__":
    main()
