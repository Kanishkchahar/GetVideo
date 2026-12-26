#!/usr/bin/env python3
"""Register the local GetVideo helper for an unpacked Chromium extension."""
import argparse
import json
import os
import re
import shlex
import shutil
import sys
from pathlib import Path

HOST = "net.getvideo.helper"
PROJECT = Path(__file__).resolve().parent
BROWSERS = {
    "linux": {"chrome": "google-chrome", "chromium": "chromium", "edge": "microsoft-edge",
              "brave": "BraveSoftware/Brave-Browser", "brave-origin": "BraveSoftware/Brave-Origin"},
    "darwin": {"chrome": "Google/Chrome", "chromium": "Chromium", "edge": "Microsoft Edge",
               "brave": "BraveSoftware/Brave-Browser"},
}


def main():
    platform = "linux" if sys.platform.startswith("linux") else sys.platform
    if platform not in BROWSERS:
        raise SystemExit("This installer supports Linux and macOS.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("extension_id", help="The ID shown on your browser's extensions page")
    parser.add_argument("--browser", choices=BROWSERS[platform], default="chrome")
    parser.add_argument("--config-root", type=Path, help="Override the browser configuration root")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-p]{32}", args.extension_id):
        parser.error("Enter the 32-letter ID shown on your browser's extensions page.")
    missing = [name for name in ("yt-dlp", "ffmpeg", "ffprobe") if not shutil.which(name)]
    if missing:
        parser.error("Install " + ", ".join(missing) + " and run this command again.")

    if platform == "linux":
        default_config = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    else:
        default_config = Path.home() / "Library/Application Support"
    config = (args.config_root or default_config).expanduser().resolve()
    browser = config / BROWSERS[platform][args.browser] / "NativeMessagingHosts"
    browser.mkdir(parents=True, exist_ok=True)
    launcher = browser / "getvideo-helper"
    launcher.write_text(
        "#!/bin/sh\n"
        f'export PATH={shlex.quote(os.environ.get("PATH", os.defpath))}\n'
        f'exec {shlex.quote(sys.executable)} {shlex.quote(str(PROJECT / "native/host.py"))} "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(0o700)
    manifest = browser / (HOST + ".json")
    manifest.write_text(json.dumps({
        "name": HOST, "description": "GetVideo local download helper", "path": str(launcher),
        "type": "stdio", "allowed_origins": [f"chrome-extension://{args.extension_id}/"],
    }, indent=2) + "\n", encoding="utf-8")
    print(f"Registered GetVideo in {manifest}")


if __name__ == "__main__":
    main()
