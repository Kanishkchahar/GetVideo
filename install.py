#!/usr/bin/env python3
"""Register the local GetVideo helper for an unpacked browser extension."""
import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HOST = "net.getvideo.helper"
PROJECT = Path(__file__).resolve().parent
EXTENSION = PROJECT / "extension"
BROWSERS = {
    "linux": {"chrome": "google-chrome", "chromium": "chromium", "edge": "microsoft-edge",
              "brave": "BraveSoftware/Brave-Browser", "brave-origin": "BraveSoftware/Brave-Origin",
              "codex": "Codex"},
    "darwin": {"chrome": "Google/Chrome", "chromium": "Chromium", "edge": "Microsoft Edge",
               "brave": "BraveSoftware/Brave-Browser"},
}


def register(directory, allowed):
    directory.mkdir(parents=True, exist_ok=True)
    launcher = directory / "getvideo-helper"
    launcher.write_text(
        "#!/bin/sh\n"
        f'export PATH={shlex.quote(os.environ.get("PATH", os.defpath))}\n'
        f'exec {shlex.quote(sys.executable)} {shlex.quote(str(PROJECT / "native/host.py"))} "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(0o700)
    manifest = directory / (HOST + ".json")
    manifest.write_text(json.dumps({
        "name": HOST, "description": "GetVideo local download helper", "path": str(launcher),
        "type": "stdio", **allowed,
    }, indent=2) + "\n", encoding="utf-8")
    print(f"Registered GetVideo in {manifest}", flush=True)


def chromium_origin(identifier):
    return {"allowed_origins": [f"chrome-extension://{identifier}/"]}


def launch_brave(executable, config_path):
    # Chromium derives the ID of an unpacked extension without a manifest key from its path.
    digest = hashlib.sha256(os.fsencode(EXTENSION)).hexdigest()[:32]
    identifier = digest.translate(str.maketrans("0123456789abcdef", "abcdefghijklmnop"))
    with tempfile.TemporaryDirectory(prefix="getvideo-brave-") as temp:
        profile = Path(temp) / "profile"
        config = Path(temp) / "config"
        hosts = profile / "NativeMessagingHosts"
        register(hosts, chromium_origin(identifier))
        # On Linux the browser may look up user-level hosts under its product directory.
        product_hosts = config / config_path / "NativeMessagingHosts"
        product_hosts.parent.mkdir(parents=True)
        product_hosts.symlink_to(hosts, target_is_directory=True)
        return subprocess.run([
            executable, f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
            f"--disable-extensions-except={EXTENSION}", f"--load-extension={EXTENSION}", "about:blank",
        ], env={**os.environ, "XDG_CONFIG_HOME": str(config)}).returncode


def main():
    platform = "linux" if sys.platform.startswith("linux") else sys.platform
    if platform not in BROWSERS:
        raise SystemExit("This installer supports Linux and macOS.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("extension_id", nargs="?", help="The ID shown on a Chromium browser's extensions page")
    parser.add_argument("--browser", choices=(*BROWSERS[platform], "firefox"), default="chrome")
    parser.add_argument("--config-root", type=Path, help="Override the browser configuration root")
    parser.add_argument("--launch", action="store_true", help="Load GetVideo in a temporary Brave or Firefox profile")
    args = parser.parse_args()
    missing = [name for name in ("yt-dlp", "ffmpeg", "ffprobe") if not shutil.which(name)]
    if missing:
        parser.error("Install " + ", ".join(missing) + " and run this command again.")
    if args.launch:
        if args.extension_id or args.config_root:
            parser.error("--launch determines the extension ID and browser configuration automatically.")
        if args.browser in {"brave", "brave-origin"}:
            if platform != "linux":
                parser.error("Automated Brave launch is available on Linux. Use manual setup on macOS.")
            names = ("brave-origin",) if args.browser == "brave-origin" else ("brave-browser", "brave")
            binary = next((path for name in names if (path := shutil.which(name))), None)
            if not binary:
                parser.error(f"Could not find {args.browser}. Install it or add it to PATH.")
            return launch_brave(binary, BROWSERS[platform][args.browser])
        if args.browser != "firefox":
            parser.error("--launch supports Brave, Brave Origin, and Firefox.")
        web_ext = shutil.which("web-ext")
        if not web_ext:
            parser.error("Install Mozilla’s web-ext tool first with npm install --global web-ext.")

    if args.browser == "firefox":
        extension = json.loads((EXTENSION / "manifest.json").read_text(encoding="utf-8"))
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
        allowed = chromium_origin(args.extension_id)

    register(browser, allowed)
    if args.launch:
        return subprocess.run([web_ext, "run", "--source-dir", str(EXTENSION)]).returncode


if __name__ == "__main__":
    sys.exit(main())
