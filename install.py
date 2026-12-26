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
    parser.add_argument("extension_id", nargs="?", help="The ID shown on a Chromium browser's extensions page")
    parser.add_argument("--browser", choices=(*BROWSERS[platform], "firefox"), default="chrome")
    parser.add_argument("--config-root", type=Path, help="Override the browser configuration root")
    args = parser.parse_args()
    if args.browser == "firefox":
        extension = json.loads((PROJECT / "extension" / "manifest.json").read_text(encoding="utf-8"))
        addon_id = extension["browser_specific_settings"]["gecko"]["id"]
        if args.extension_id is not None and args.extension_id != addon_id:
            parser.error(f"Firefox uses the fixed add-on ID {addon_id}.")
        allowed = {"allowed_extensions": [addon_id]}
        config = (args.config_root or (
            Path.home() / ".mozilla" if platform == "linux" else Path.home() / "Library/Application Support/Mozilla"
        )).expanduser().resolve()
        browser = config / "native-messaging-hosts"
    elif not re.fullmatch(r"[a-p]{32}", args.extension_id or ""):
        parser.error("Enter the 32-letter ID shown on your browser's extensions page.")
    else:
        if platform == "linux":
            default_config = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        else:
            default_config = Path.home() / "Library/Application Support"
        config = (args.config_root or default_config).expanduser().resolve()
        browser = config / BROWSERS[platform][args.browser] / "NativeMessagingHosts"
        allowed = {"allowed_origins": [f"chrome-extension://{args.extension_id}/"]}
    missing = [name for name in ("yt-dlp", "ffmpeg", "ffprobe") if not shutil.which(name)]
    if missing:
        parser.error("Install " + ", ".join(missing) + " and run this command again.")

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
        "type": "stdio", **allowed,
    }, indent=2) + "\n", encoding="utf-8")
    print(f"Registered GetVideo in {manifest}")


if __name__ == "__main__":
    main()
