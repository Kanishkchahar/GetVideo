"""Inspect standard media and run disk-backed downloads."""
import concurrent.futures
import json
import re
import signal
import subprocess
import time
from threading import Event, Thread
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree

MAX_MANIFEST = 8 * 1024 * 1024
SUBTITLE_FORMATS = ("vtt", "srt", "ass", "ttml", "srv1", "srv2", "srv3", "json3", "lrc", "sami", "dfxp")
YTDLP = ["yt-dlp", "--ignore-config", "--no-playlist", "--no-warnings",
         "--no-colors", "--socket-timeout", "12"]


def http_url(url):
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Enter an HTTP or HTTPS media URL without embedded credentials.")
    return url


def fetch(url, byte_range=None, *, timeout=12):
    headers = {"Accept-Encoding": "identity"}
    if byte_range:
        offset, length = byte_range
        headers["Range"] = f"bytes={offset}-{offset + length - 1}"
    response = urlopen(Request(http_url(url), headers=headers), timeout=timeout)
    if byte_range and (
        response.status != 206
        or not response.headers.get("Content-Range", "").startswith(
            f"bytes {offset}-{offset + length - 1}/"
        )
    ):
        response.close()
        raise ValueError("The server did not return the requested byte range.")
    return response


def read_manifest(response):
    data = response.read(MAX_MANIFEST + 1)
    if len(data) > MAX_MANIFEST:
        raise ValueError("The manifest exceeds the supported size.")
    return response.url, data.decode("utf-8-sig")


def attributes(line):
    return {key: value.strip('"') for key, value in
            re.findall(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)', line.partition(":")[2])}


def hls_rows(body):
    rows = [line.strip() for line in body.splitlines() if line.strip()]
    if not rows or rows[0] != "#EXTM3U":
        raise ValueError("The source did not return an HLS playlist.")
    for line in rows:
        if line.startswith(("#EXT-X-KEY:", "#EXT-X-SESSION-KEY:")):
            if attributes(line).get("METHOD") != "NONE":
                raise ValueError("GetVideo supports unencrypted streams.")
    return rows


def hls_variants(base, rows):
    variants, renditions = [], []
    for index, line in enumerate(rows):
        if line.startswith("#EXT-X-STREAM-INF:") and index + 1 < len(rows):
            if rows[index + 1].startswith("#"):
                raise ValueError("The HLS variant has no playlist URL.")
            variant = attributes(line)
            variant["url"] = http_url(urljoin(base, rows[index + 1]))
            variants.append(variant)
        if line.startswith("#EXT-X-MEDIA:"):
            rendition = attributes(line)
            if rendition.get("URI"):
                rendition["url"] = http_url(urljoin(base, rendition["URI"]))
                renditions.append(rendition)
    return variants, renditions


def hls_master(url):
    try:
        with fetch(url, timeout=2) as response:
            _, body = read_manifest(response)
        return any(line.startswith("#EXT-X-STREAM-INF:") for line in hls_rows(body))
    except HTTPError as error:
        error.close()
    except (OSError, ValueError):
        pass
    return False


def inspect_detected(urls):
    candidates = list(dict.fromkeys(http_url(url) for url in urls[:4]))
    if not candidates:
        raise ValueError("No detected playlists are available.")
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(candidates)) as pool:
        masters = list(pool.map(hls_master, candidates))
    selected = next((url for url, master in zip(candidates, masters) if master), candidates[0])
    return {"url": selected, "plan": inspect(selected)}


def inspect(url):
    with fetch(url) as response:
        path = urlsplit(response.url).path.lower()
        mime = response.headers.get_content_type()
        hls = path.endswith(".m3u8") or mime in {
            "application/vnd.apple.mpegurl", "application/x-mpegurl", "audio/mpegurl", "audio/x-mpegurl",
        }
        dash = path.endswith(".mpd") or mime == "application/dash+xml"
        length = response.headers.get("Content-Length", "")
        if hls or dash:
            base, body = read_manifest(response)
    variants, renditions = [], []
    duration = None
    if hls:
        rows = hls_rows(body)
        variants, renditions = hls_variants(base, rows)
        target = variants[0]["url"] if variants else None
        if target:
            with fetch(target) as response:
                _, media = read_manifest(response)
            rows = hls_rows(media)
        if "#EXT-X-ENDLIST" not in rows:
            return {
                "kind": "live", "title": "Live HLS", "mediaPlaylist": not variants,
                "video": [format_choice({
                    "format_id": str(index), "resolution": variant.get("RESOLUTION"),
                    "fps": variant.get("FRAME-RATE"),
                }, "Source quality") | {"audioGroup": variant.get("AUDIO")}
                          for index, variant in enumerate(variants or [{}])],
                "audio": [rendition_choice(str(index), track)
                          for index, track in enumerate(renditions) if track.get("TYPE") == "AUDIO"],
                "subtitles": [],
            }
        duration = sum(number(row.partition(":")[2].split(",")[0]) or 0
                       for row in rows if row.startswith("#EXTINF:")) or None
        # Check each advertised media playlist before offering it to the downloader.
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(check_hls, dict.fromkeys(
                item["url"] for item in [*variants, *renditions] if item["url"] != target
                and (item.get("TYPE") != "SUBTITLES" or urlsplit(item["url"]).path.lower().endswith(".m3u8"))
            )))
    elif dash:
        document = ElementTree.fromstring(body)
        if document.tag.rsplit("}", 1)[-1] != "MPD":
            raise ValueError("The source did not return a DASH manifest.")
        if document.get("type") == "dynamic":
            raise ValueError("Live DASH is outside the supported formats. Use live HLS.")
        if any(node.tag.rsplit("}", 1)[-1] == "ContentProtection" for node in document.iter()):
            raise ValueError("GetVideo supports unencrypted streams.")
    else:
        if not (mime.startswith(("video/", "audio/")) or path.endswith((".mp4", ".webm", ".m4v", ".mov"))):
            raise ValueError("Use a direct HLS, DASH, MP4, or WebM media link.")
        return direct_plan(url, length)
    result = subprocess.run(
        [*YTDLP, "--dump-single-json", "--skip-download", "--", url],
        capture_output=True, text=True, timeout=75,
    )
    if result.returncode:
        raise ValueError(result.stderr.strip() or "Could not read the media formats.")
    info = json.loads(result.stdout)
    formats = [item for item in info.get("formats", []) if not item.get("has_drm")]
    video = [item for item in formats if item.get("vcodec") != "none"]
    audio = [item for item in formats if item.get("vcodec") == "none" and item.get("acodec") != "none"]
    video.sort(key=lambda item: item.get("height") or 0, reverse=True)
    variant_urls = {variant["url"]: variant for variant in variants}
    track_urls = {(track["TYPE"], track["url"]): track for track in renditions if track.get("TYPE")}
    video_choices = []
    for item in video:
        choice = format_choice(item, "Source quality")
        if item.get("url") in variant_urls:
            variant = variant_urls[item["url"]]
            choice.update(audioGroup=variant.get("AUDIO"), subtitleGroup=variant.get("SUBTITLES"))
        video_choices.append(choice)
    audio_choices = []
    for item in audio:
        choice = format_choice(item, "Audio")
        if track := track_urls.get(("AUDIO", item.get("url"))):
            choice.update(rendition_choice(item["format_id"], track))
        audio_choices.append(choice)
    subtitle_choices = []
    for language, entries in info.get("subtitles", {}).items():
        entry = next((candidate for ext in SUBTITLE_FORMATS for candidate in reversed(entries)
                      if candidate.get("ext") == ext), None)
        if entry:
            track = track_urls.get(("SUBTITLES", entry.get("url")))
            choice = rendition_choice(language, track) if track else {
                "id": language, "language": language, "label": entry.get("name"),
            }
            subtitle_choices.append({**choice, "ext": entry["ext"]})
    return {
        "kind": "hls" if hls else "dash", "title": info.get("title") or "Video",
        "mediaPlaylist": hls and not variants,
        "duration": number(info.get("duration")) or duration,
        "video": video_choices, "audio": audio_choices, "subtitles": subtitle_choices,
    }


def check_hls(url):
    with fetch(url) as response:
        _, body = read_manifest(response)
    hls_rows(body)


def number(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if 0 < value < float("inf") else None


def format_choice(item, fallback):
    resolution = item.get("resolution")
    width, height = item.get("width"), item.get("height")
    if match := re.fullmatch(r"(\d+)[xX](\d+)", resolution or ""):
        width, height = map(int, match.groups())
    return {
        "id": item["format_id"], "label": item.get("format_note") or fallback,
        "width": width, "height": height, "fps": number(item.get("fps")),
        "codec": next((value for value in (item.get("vcodec"), item.get("acodec"))
                       if value not in {None, "none", "unknown"}), None),
        "language": item.get("language"), "bitrate": number(item.get("tbr") or item.get("abr")),
        "bytes": number(item.get("filesize") or item.get("filesize_approx")),
        "audio": item.get("acodec") not in {None, "none"},
    }


def rendition_choice(identifier, track):
    return {"id": identifier, "label": track.get("NAME"), "language": track.get("LANGUAGE"),
            "group": track.get("GROUP-ID"), "default": track.get("DEFAULT") == "YES"}


def direct_plan(url, length):
    metadata = {}
    try:
        probe = subprocess.run([
            "ffprobe", "-v", "error", "-rw_timeout", "5000000", "-protocol_whitelist", "http,https,tcp,tls",
            "-show_entries", "stream=codec_type,codec_name,width,height,avg_frame_rate:stream_tags=language:format=duration",
            "-of", "json", url,
        ], capture_output=True, text=True, timeout=8)
        if not probe.returncode:
            metadata = json.loads(probe.stdout)
    except (OSError, subprocess.TimeoutExpired):
        pass
    streams = metadata.get("streams", [])
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), {})
    numerator, _, denominator = video.get("avg_frame_rate", "").partition("/")
    rate = number(denominator)
    choice = format_choice({
        "format_id": "", "width": video.get("width"), "height": video.get("height"),
        "fps": (number(numerator) or 0) / rate if rate else None, "vcodec": video.get("codec_name"),
        "filesize": length,
    }, "Original quality")
    return {
        "kind": "direct", "title": unquote(Path(urlsplit(url).path).stem) or "Video", "video": [choice],
        "duration": number(metadata.get("format", {}).get("duration")), "audio": [], "subtitles": [],
        "embeddedAudio": [stream.get("tags", {}).get("language") for stream in streams
                          if stream.get("codec_type") == "audio"],
        "embeddedSubtitles": [stream.get("tags", {}).get("language") for stream in streams
                              if stream.get("codec_type") == "subtitle"],
    }


def describe_error(error):
    if isinstance(error, HTTPError):
        if error.code in {401, 403, 404, 410}:
            return f"Source returned HTTP {error.code}. Check whether the media link is still accessible."
        return f"Source returned HTTP {error.code}."
    if isinstance(error, URLError):
        return f"Could not reach the source. {error.reason}"
    message = str(error)
    # Native logs can contain signed URLs. Show the failure without exposing them.
    return re.sub(r"https?://[^\s'\"]+", "[media URL]", message)[-700:]


def vod_download(job, directory, update):
    selector = "bestvideo*+bestaudio/best"
    video, audio, subtitle = (job.get(key) for key in ("video", "audio", "subtitle"))
    if video:
        selector = f"all[format_id={json.dumps(video)}]"
        if audio:
            selector += f"+all[format_id={json.dumps(audio)}]"
        else:
            selector += "+bestaudio/" + selector
    options = []
    if subtitle:
        options = ["--write-subs", "--sub-langs", "^" + re.escape(subtitle) + "$",
                   "--sub-format", "/".join(SUBTITLE_FORMATS)]
    command = [
        *YTDLP, "--continue", "--downloader", "native", "--hls-prefer-native",
        "--concurrent-fragments", "5", "--retries", "5", "--fragment-retries", "5",
        "--retry-sleep", "fragment:exp=1:8", "--abort-on-unavailable-fragments",
        "--merge-output-format", "mp4/mkv", "--newline", "--progress-delta", "0.5",
        "--progress-template", "download:GETVIDEO_PROGRESS %(progress._percent_str)s",
        "--print", "after_move:GETVIDEO_FILE %(filepath)s", "--no-simulate", "--progress",
        "--format", selector, "-P", str(directory), "-o", "media.%(ext)s", *options,
        "--", job["url"],
    ]
    result_path, last_message, last_update = None, "", 0
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding="utf-8", errors="replace") as process:
        finished = Event()

        def watch_pause():
            while not finished.wait(0.2):
                if (directory / "pause").exists():
                    process.send_signal(signal.SIGINT)
                    return

        watcher = Thread(target=watch_pause, daemon=True)
        watcher.start()
        try:
            for line in process.stdout:
                line = line.strip()
                if line.startswith("GETVIDEO_PROGRESS"):
                    if time.monotonic() - last_update >= 0.5:
                        update(progress=line.removeprefix("GETVIDEO_PROGRESS").strip())
                        last_update = time.monotonic()
                elif line.startswith("GETVIDEO_FILE "):
                    result_path = Path(line.removeprefix("GETVIDEO_FILE "))
                elif line:
                    last_message = line
            if process.wait():
                raise ValueError(last_message or "The download failed. Check the source and try again.")
        finally:
            finished.set()
            watcher.join()
    if result_path is None or not result_path.is_file() or result_path.resolve().parent != directory:
        raise ValueError("The downloader did not produce a video file.")
    return result_path
