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


def fetch(url, byte_range=None):
    headers = {"Accept-Encoding": "identity"}
    if byte_range:
        offset, length = byte_range
        headers["Range"] = f"bytes={offset}-{offset + length - 1}"
    response = urlopen(Request(http_url(url), headers=headers), timeout=12)
    if byte_range and (
        response.status != 206
        or not response.headers.get("Content-Range", "").startswith(
            f"bytes {offset}-{offset + length - 1}/"
        )
    ):
        response.close()
        raise ValueError("The server did not return the requested byte range.")
    return response


def read_manifest(response, prefix=b""):
    data = prefix + response.read(MAX_MANIFEST + 1 - len(prefix))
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


def inspect(url, *, probe_tracks=True):
    with fetch(url) as response:
        path = urlsplit(response.url).path.lower()
        mime = response.headers.get_content_type()
        hls = path.endswith(".m3u8") or mime in {
            "application/vnd.apple.mpegurl", "application/x-mpegurl", "application/mpegurl",
            "audio/mpegurl", "audio/x-mpegurl", "audio/vnd.apple.mpegurl",
        }
        dash = path.endswith(".mpd") or mime == "application/dash+xml"
        length = response.headers.get("Content-Length", "")
        prefix = b""
        if not (hls or dash) and mime in {"application/octet-stream", "text/plain", "application/xml", "text/xml"}:
            prefix = response.read(2048)
            start = prefix.removeprefix(b"\xef\xbb\xbf").lstrip()
            hls = start.startswith(b"#EXTM3U")
            dash = bool(re.match(rb"(?:<\?xml[^>]*\?>\s*)?<(?:[\w.-]+:)?MPD(?:\s|>)", start))
        if hls or dash:
            base, body = read_manifest(response, prefix)
    variants, renditions = [], []
    duration = None
    if hls:
        rows = hls_rows(body)
        variants, renditions = hls_variants(base, rows)
        related = list(dict.fromkeys(item["url"] for item in [*variants, *renditions]))
        target = variants[0]["url"] if variants else None
        if target:
            with fetch(target) as response:
                _, media = read_manifest(response)
            rows = hls_rows(media)
        if "#EXT-X-ENDLIST" not in rows:
            video = [
                format_choice({
                    "format_id": str(index), "resolution": variant.get("RESOLUTION"),
                    "fps": variant.get("FRAME-RATE"), "vcodec": variant.get("CODECS", "").split(",")[0],
                    "tbr": (number(variant.get("AVERAGE-BANDWIDTH") or variant.get("BANDWIDTH")) or 0) / 1000,
                }, "Source quality") | {"audioGroup": variant.get("AUDIO")}
                for index, variant in enumerate(variants or [{}])
            ]
            plan = {
                "kind": "live", "title": "Live HLS", "mediaPlaylist": not variants, "related": related,
                "video": sorted(video, key=video_rank, reverse=True),
                "audio": [rendition_choice(str(index), track)
                          for index, track in enumerate(renditions) if track.get("TYPE") == "AUDIO"],
                "subtitles": [],
            }
            return add_probe_metadata(plan, url, hls=True) if probe_tracks and not variants else plan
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
        if not (mime.startswith(("video/", "audio/")) or path.endswith((".mp4", ".webm", ".m4v", ".mov", ".ogv"))):
            raise ValueError("Use a direct HLS, DASH, MP4, or WebM media link.")
        plan = {
            "kind": "direct", "title": unquote(Path(urlsplit(url).path).stem) or "Video",
            "video": [format_choice({"format_id": "", "filesize": length}, "Original quality")],
            "audio": [], "subtitles": [],
        }
        return add_probe_metadata(plan, url) if probe_tracks else plan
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
    variant_urls = {variant["url"]: variant for variant in variants}
    track_urls = {(track["TYPE"], track["url"]): track for track in renditions if track.get("TYPE")}
    video_choices = []
    for item in video:
        choice = format_choice(item, "Source quality")
        if item.get("url") in variant_urls:
            variant = variant_urls[item["url"]]
            choice.update(audioGroup=variant.get("AUDIO"), subtitleGroup=variant.get("SUBTITLES"))
        video_choices.append(choice)
    video_choices.sort(key=video_rank, reverse=True)
    audio_choices = []
    for item in audio:
        choice = format_choice(item, "Audio")
        if track := track_urls.get(("AUDIO", item.get("url"))):
            matched = rendition_choice(item["format_id"], track)
            matched["channels"] = matched["channels"] or choice["channels"]
            choice.update(matched)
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
    plan = {
        "kind": "hls" if hls else "dash", "title": info.get("title") or "Video",
        "mediaPlaylist": hls and not variants,
        "duration": number(info.get("duration")) or duration,
        "video": video_choices, "audio": audio_choices, "subtitles": subtitle_choices,
    }
    if hls:
        plan["related"] = related
    return add_probe_metadata(plan, url, hls=True) if probe_tracks and plan["mediaPlaylist"] else plan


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
                       if value and value not in {"none", "unknown"}), None),
        "language": item.get("language"), "bitrate": number(item.get("tbr") or item.get("abr")),
        "bytes": number(item.get("filesize") or item.get("filesize_approx")),
        "channels": number(item.get("audio_channels")),
        "audio": item.get("acodec") not in {None, "none"},
    }


def video_rank(choice):
    return tuple(choice.get(field) or 0 for field in ("height", "width", "fps", "bitrate"))


def rendition_choice(identifier, track):
    return {"id": identifier, "label": track.get("NAME"), "language": track.get("LANGUAGE"),
            "group": track.get("GROUP-ID"), "default": track.get("DEFAULT") == "YES",
            "channels": number(track.get("CHANNELS", "").split("/")[0])}


def add_probe_metadata(plan, url, *, hls=False):
    hls_options = ["-f", "hls", "-probesize", "1048576", "-analyzeduration", "1500000"] if hls else []
    try:
        probe = subprocess.run([
            "ffprobe", "-v", "error", "-rw_timeout", "5000000", "-protocol_whitelist", "http,https,tcp,tls",
            *hls_options,
            "-show_entries", "stream=codec_type,codec_name,width,height,avg_frame_rate,channels"
            ":stream_tags=language,title:stream_disposition=default:format=duration",
            "-of", "json", url,
        ], capture_output=True, text=True, timeout=8)
        if probe.returncode:
            return plan
        metadata = json.loads(probe.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return plan
    streams = metadata.get("streams", [])
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), {})
    numerator, _, denominator = video.get("avg_frame_rate", "").partition("/")
    rate = number(denominator)
    if plan["video"] and video:
        details = plan["video"][0]
        for name, value in (
            ("width", video.get("width")), ("height", video.get("height")),
            ("fps", (number(numerator) or 0) / rate if rate else None), ("codec", video.get("codec_name")),
        ):
            if not details.get(name) and value:
                details[name] = value
    for field, kind in (("embeddedAudio", "audio"), ("embeddedSubtitles", "subtitle")):
        tracks = [stream for stream in streams if stream.get("codec_type") == kind]
        plan[field] = [stream.get("tags", {}).get("language") for stream in tracks]
        if plan["kind"] == "direct":
            category = "audio" if kind == "audio" else "subtitles"
            plan[category] = [{
                "id": str(index),
                "label": stream.get("tags", {}).get("title") or f"Track {index + 1}",
                "language": stream.get("tags", {}).get("language"),
                "codec": stream.get("codec_name"),
                "channels": stream.get("channels"),
                "default": bool(stream.get("disposition", {}).get("default")),
            } for index, stream in enumerate(tracks)]
    if plan["kind"] != "live" and not plan.get("duration"):
        plan["duration"] = number(metadata.get("format", {}).get("duration"))
    return plan


def describe_error(error):
    if isinstance(error, HTTPError):
        if error.code in {401, 403}:
            return f"The source denied the desktop helper’s request (HTTP {error.code})."
        if error.code in {404, 410}:
            return f"Source returned HTTP {error.code}. Check whether the media link is still accessible."
        return f"Source returned HTTP {error.code}."
    if isinstance(error, URLError):
        return f"Could not reach the source. {error.reason}"
    message = str(error)
    # Native logs can contain signed URLs. Show the failure without exposing them.
    return re.sub(r"https?://[^\s'\"]+", "[media URL]", message)[-700:]


def select_direct_tracks(job, source):
    maps = ["-map", "0"]
    for field, kind in (("audio", "a"), ("subtitle", "s")):
        if field in job:
            maps.extend(["-map", f"-0:{kind}", "-map", f"0:{kind}:{job[field]}"])
    if len(maps) == 2:
        return source
    destination = source.with_name("selected" + source.suffix)
    result = subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(source),
        *maps, "-c", "copy", str(destination),
    ], capture_output=True, text=True)
    if result.returncode:
        raise ValueError(result.stderr.strip() or "Could not save the selected tracks.")
    return destination


def vod_download(job, directory, update):
    selector = "bestvideo*+bestaudio/best"
    video, audio, subtitle = (job.get(key) for key in ("video", "audio", "subtitle"))
    if video:
        selector = f"all[format_id={json.dumps(video)}]"
        if audio:
            selector += f"+all[format_id={json.dumps(audio)}]"
        elif not job.get("exact_video"):
            selector += "+bestaudio/" + selector
    options = []
    if subtitle and job.get("kind") != "direct":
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
