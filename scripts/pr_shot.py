#!/usr/bin/env python3
"""Take a PNG screenshot for a pull request, of a terminal command or of a web page.

scripts/pr_shot.py docs/screenshots/<branch>/tests.png --cmd "uv run pytest -q"
scripts/pr_shot.py docs/screenshots/<branch>/chat.png --url http://localhost:8080 --size 1280x900

Needs Chrome, Chromium or Edge on PATH, or its full path in BROWSER_BIN (on WSL, the Windows .exe works).
Look at the image before committing it. The repository is public.
"""

import argparse
import contextlib
import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BROWSERS = (
    "google-chrome",
    "chromium",
    "chromium-browser",
    "microsoft-edge",
)
PAGE = """<!doctype html><meta charset="utf-8"><style>
body{{margin:0;padding:18px 22px;background:#10171d;color:#dbe5ea;font:14px/20px Consolas,Menlo,monospace}}
pre{{margin:0;white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}}b{{color:#7fd1a8}}</style>
<pre>{body}</pre>"""
WIDTH, LINE, COLUMNS = 1100, 20, 130


def find_browser() -> str:
    for b in (os.environ.get("BROWSER_BIN"), *BROWSERS):
        if b and (found := shutil.which(b)):
            return found
    sys.exit("no browser found: set BROWSER_BIN")


def native(path: Path, browser: str) -> str:
    """A Windows browser started from WSL needs Windows paths."""
    if not browser.endswith(".exe"):
        return str(path)
    return subprocess.run(
        ["wslpath", "-w", str(path)], capture_output=True, text=True, check=True
    ).stdout.strip()


def terminal_page(commands: list[str]) -> tuple[str, int]:
    parts, lines = [], 0
    for cmd in commands:
        run = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True)
        text = re.sub(r"\x1b\[[0-9;]*m", "", run.stdout + run.stderr).rstrip()
        if run.returncode:
            text += f"\n(exit code {run.returncode})"
        parts.append(f"<b>$ {html.escape(cmd)}</b>\n{html.escape(text)}\n")
        lines += sum(1 + len(ln) // COLUMNS for ln in (f"$ {cmd}", *text.splitlines(), ""))
    return PAGE.format(body="\n".join(parts)), lines * LINE + 44


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("out", type=Path)
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--cmd", action="append", help="command to run and show (can be repeated)")
    what.add_argument("--url", help="page to open")
    ap.add_argument("--size", default="1280x900", help="window size for --url")
    args = ap.parse_args()
    browser = find_browser()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    out = args.out.resolve()
    out.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        url, size = args.url, args.size.replace("x", ",")
        if args.cmd:
            page, height = terminal_page(args.cmd)
            src = Path(tmp, "page.html")
            src.write_text(page, encoding="utf-8")
            url, size = native(src, browser), f"{WIDTH},{height}"
        cmd = [browser, "--headless=new", "--disable-gpu", "--no-first-run", "--hide-scrollbars"]
        cmd += [f"--user-data-dir={native(Path(tmp, 'profile'), browser)}", f"--window-size={size}"]
        cmd += ["--virtual-time-budget=3000", f"--screenshot={native(out, browser)}", url]
        with contextlib.suppress(subprocess.TimeoutExpired):  # some browsers write the image, then hang
            subprocess.run(cmd, capture_output=True, timeout=45)
    if not out.exists():
        print("the browser did not write an image", file=sys.stderr)
        return 1
    print(f"{args.out} ({out.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
