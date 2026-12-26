"""Record complete HLS segments and rebuild a local playlist for FFmpeg."""
import filecmp
import json
import math
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit

from media import attributes, describe_error, fetch, hls_rows, hls_variants, http_url, read_manifest


def read_hls(url):
    with fetch(url) as response:
        base, body = read_manifest(response)
    return base, hls_rows(body)


def atomic_json(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data), encoding="utf-8")
    temp.replace(path)


def byte_range(value, url, previous):
    size, separator, offset = value.partition("@")
    length = int(size)
    if not separator:
        if not previous or previous[0] != url:
            raise ValueError("HLS byte range has no starting offset.")
        offset = previous[1] + previous[2]
    offset = int(offset)
    if offset < 0 or length <= 0:
        raise ValueError("Invalid HLS byte range.")
    return offset, length


def media_segments(base, rows):
    sequence, target = 0, 6
    current_map = previous_map = previous_range = None
    duration = pending_range = program_time = None
    discontinuity = gap = False
    segments = []
    for line in rows:
        if line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            sequence = int(line.partition(":")[2])
        elif line.startswith("#EXT-X-TARGETDURATION:"):
            target = int(line.partition(":")[2])
        elif line.startswith("#EXTINF:"):
            duration = float(line.partition(":")[2].split(",")[0])
            if not math.isfinite(duration) or duration <= 0:
                raise ValueError("Invalid HLS segment duration.")
        elif line.startswith("#EXT-X-MAP:"):
            values = attributes(line)
            url = http_url(urljoin(base, values["URI"]))
            span = byte_range(values["BYTERANGE"], url, previous_map) if "BYTERANGE" in values else None
            current_map = (url, span)
            previous_map = (url, *span) if span else None
        elif line.startswith("#EXT-X-PROGRAM-DATE-TIME:"):
            clock = datetime.fromisoformat(line.partition(":")[2].replace("Z", "+00:00"))
            if clock.utcoffset() is not None:
                program_time = clock.timestamp()
        elif line.startswith("#EXT-X-BYTERANGE:"):
            pending_range = line.partition(":")[2]
        elif line == "#EXT-X-DISCONTINUITY":
            discontinuity = True
        elif line == "#EXT-X-GAP":
            gap = True
        elif not line.startswith("#") and duration is not None:
            url = http_url(urljoin(base, line))
            span = byte_range(pending_range, url, previous_range) if pending_range else None
            previous_range = (url, *span) if span else None
            segments.append({
                "sequence": sequence, "duration": duration, "url": url, "map": current_map,
                "span": span, "discontinuity": discontinuity, "gap": gap, "programTime": program_time,
            })
            if program_time is not None:
                program_time += duration
            sequence += 1
            duration = pending_range = None
            discontinuity = gap = False
    return segments, target, "#EXT-X-ENDLIST" in rows


def transfer(url, path, span):
    temp = path.with_suffix(".part")
    with fetch(url, span) as response, temp.open("wb") as sink:
        shutil.copyfileobj(response, sink)
        size = sink.tell()
        expected = span[1] if span else response.headers.get("Content-Length")
        if not size or (expected is not None and size != int(expected)):
            raise ValueError("The segment download was incomplete.")
    temp.replace(path)


class Track:
    def __init__(self, directory):
        self.directory = directory
        directory.mkdir(exist_ok=True)
        self.index = directory / "segments.jsonl"
        self.items = []
        if self.index.exists():
            with self.index.open("rb+") as journal:
                while line := journal.readline():
                    if not line.endswith(b"\n"):
                        journal.truncate(journal.tell() - len(line))
                        break
                    self.items.append(json.loads(line))
        self.maps = {}
        self.next_sequence = self.items[-1]["sequence"] + 1 if self.items else None

    def collect(self, segments, stopping):
        for segment in segments:
            sequence = segment["sequence"]
            if stopping():
                break
            if segment["gap"] or (self.next_sequence is not None and sequence < self.next_sequence):
                continue
            missed = max(0, sequence - self.next_sequence) if self.next_sequence is not None else 0
            # Count explicit leading gaps in the first playlist as well.
            if self.next_sequence is None:
                missed = sequence - segments[0]["sequence"]
            init = None
            if segment["map"]:
                url, span = segment["map"]
                key = (url, span)
                if key not in self.maps:
                    self.maps[key] = f"init-{sequence}.mp4"
                    try:
                        transfer(url, self.directory / self.maps[key], span)
                    except Exception:
                        self.maps.pop(key)
                        raise
                init = self.maps[key]
            extension = PurePosixPath(urlsplit(segment["url"]).path).suffix.lower()
            if extension not in {".ts", ".m4s", ".mp4", ".aac", ".ac3", ".ec3", ".mp3", ".m4a"}:
                extension = ".m4s" if init else ".ts"
            name = f"segment-{sequence}{extension}"
            transfer(segment["url"], self.directory / name, segment["span"])
            entry = {"sequence": sequence, "name": name, "duration": segment["duration"],
                     "init": init, "missed": missed, "break": bool(missed or segment["discontinuity"]),
                     "programTime": segment.get("programTime")}
            with self.index.open("a", encoding="utf-8") as journal:
                journal.write(json.dumps(entry) + "\n")
            self.items.append(entry)
            self.next_sequence = sequence + 1

    def playlist(self):
        path = self.directory / "local.m3u8"
        target = max(1, math.ceil(max(item["duration"] for item in self.items)))
        lines = ["#EXTM3U", "#EXT-X-VERSION:7", f"#EXT-X-TARGETDURATION:{target}",
                 "#EXT-X-PLAYLIST-TYPE:VOD"]
        last_init = None
        for item in self.items:
            if item["break"] and len(lines) > 4:
                lines.append("#EXT-X-DISCONTINUITY")
            if item["init"] and item["init"] != last_init:
                lines.append(f'#EXT-X-MAP:URI="{item["init"]}"')
                last_init = item["init"]
            lines.extend([f'#EXTINF:{item["duration"]},', item["name"]])
        lines.append("#EXT-X-ENDLIST")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path


def track_urls(job):
    base, rows = read_hls(job["url"])
    variants, renditions = hls_variants(base, rows)
    if not variants:
        if not any(line.startswith(("#EXTINF:", "#EXT-X-TARGETDURATION:")) for line in rows):
            raise ValueError("Use the media playlist or a master playlist with video variants.")
        return [base]
    variant_index = int(job.get("video") or "0")
    if not 0 <= variant_index < len(variants):
        raise ValueError("The selected quality is no longer offered by this source.")
    video = variants[variant_index]
    urls = [video["url"]]
    tracks = [(index, track) for index, track in enumerate(renditions)
              if track.get("TYPE") == "AUDIO" and track.get("GROUP-ID") == video.get("AUDIO")]
    audio = job.get("audio")
    if audio is not None:
        chosen = next((track for index, track in tracks if str(index) == audio), None)
        if chosen is None:
            raise ValueError("Choose an audio track offered by this video quality.")
    else:
        chosen = next((track for _, track in tracks if track.get("DEFAULT") == "YES"), None)
        if chosen is None and tracks:
            chosen = tracks[0][1]
    if chosen:
        urls.append(chosen["url"])
    return urls


def playlist_identity(url):
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return parts.scheme, parts.hostname, port, parts.path or "/"


def verify_track_continuity(track, segments):
    if not track.items:
        return
    available = {segment["sequence"]: segment for segment in segments if not segment["gap"]}
    for saved in reversed(track.items):
        segment = available.get(saved["sequence"])
        if segment is None:
            continue
        # A byte comparison also works with journals written before link replacement existed.
        with tempfile.TemporaryDirectory(dir=track.directory) as temporary:
            candidate = Path(temporary) / "candidate"
            transfer(segment["url"], candidate, segment["span"])
            if filecmp.cmp(track.directory / saved["name"], candidate, shallow=False):
                return
        raise ValueError("The replacement playlist returned different media for a saved segment.")
    previous = track.items[-1]
    first = next(iter(available.values()), None)
    # Without overlapping bytes, require a forward sequence and a consistent wall-clock boundary.
    if (first and first["sequence"] >= track.next_sequence
            and first["programTime"] is not None and previous.get("programTime") is not None
            and first["programTime"] >= previous["programTime"] + previous["duration"] - 0.1):
        return
    raise ValueError("The new playlist cannot be matched to the saved timeline. Save the cached recording.")


def replace_live_source(job, directory, new_url):
    if playlist_identity(job["url"]) != playlist_identity(new_url):
        raise ValueError("Use a fresh URL for the original playlist on the same host and path.")
    track_file = directory / "tracks.json"
    urls = track_urls({**job, "url": new_url})
    if track_file.exists():
        originals = json.loads(track_file.read_text())
        if [playlist_identity(url) for url in originals] != [playlist_identity(url) for url in urls]:
            raise ValueError("The new playlist must offer the same selected video and audio tracks.")
    for index, url in enumerate(urls):
        base, rows = read_hls(url)
        segments, _, _ = media_segments(base, rows)
        verify_track_continuity(Track(directory / f"track-{index}"), segments)
    atomic_json(track_file, urls)


def mux(directory, tracks, update):
    if not tracks[0].items:
        raise ValueError("No complete live video segments were recorded.")
    update(status="finalizing")
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    starts = [track.items[0].get("programTime") for track in tracks if track.items]
    earliest = min(starts) if all(start is not None for start in starts) else None
    for track in tracks:
        if track.items:
            if earliest is not None:
                offset = track.items[0]["programTime"] - earliest
                command.extend(["-itsoffset", f"{offset:.6f}"])
            command.extend(["-protocol_whitelist", "file",
                            "-allowed_extensions", "ALL", "-i", str(track.playlist())])
    command.extend(["-map", "0:v:0?", "-map", "1:a:0" if len(tracks) > 1 and tracks[1].items else "0:a:0?",
                    "-c", "copy"])
    for extension, options in [("mp4", ["-movflags", "+faststart"]), ("mkv", [])]:
        path = directory / f"recording.{extension}"
        result = subprocess.run([*command, *options, str(path)], capture_output=True, text=True)
        if not result.returncode and path.is_file() and path.stat().st_size:
            return path
        path.unlink(missing_ok=True)
    raise ValueError(result.stderr.strip() or "FFmpeg could not package the cached segments.")


def live_download(job, directory, update, finalize=False):
    track_file = directory / "tracks.json"
    tracks = [Track(directory / f"track-{index}") for index in range(2)]
    stopping = (directory / "stop").exists
    if not finalize and not stopping():
        # Keep the originally selected child playlists across retries.
        if track_file.exists():
            urls = json.loads(track_file.read_text())
        else:
            urls = track_urls(job)
            atomic_json(track_file, urls)
        last_progress = time.monotonic()
        last_count = sum(len(track.items) for track in tracks)
        while not stopping():
            ended, delay, errors = True, 6, []
            denied = False
            for url, track in zip(urls, tracks):
                if stopping():
                    break
                try:
                    base, rows = read_hls(url)
                    segments, target, finished = media_segments(base, rows)
                    ended = ended and finished
                    delay = min(delay, max(1, target / 2))
                    track.collect(segments, stopping)
                except (ValueError, OSError) as error:
                    ended = False
                    errors.append(describe_error(error))
                    if isinstance(error, HTTPError):
                        denied = denied or error.code in {401, 403}
                        error.close()
            count = sum(len(track.items) for track in tracks)
            missed = sum(entry["missed"] for track in tracks for entry in track.items)
            update(segments=count, missed=missed, detail=errors[0] if errors else "")
            if denied and not stopping():
                raise ValueError("The server rejected the media link. Use a fresh playlist URL to continue.")
            if count != last_count:
                last_count, last_progress = count, time.monotonic()
            if ended:
                break
            if time.monotonic() - last_progress > 90:
                raise ValueError(errors[0] if errors else "No new complete segments for 90 seconds.")
            for _ in range(math.ceil(delay * 4)):
                if stopping():
                    break
                time.sleep(0.25)
    update(segments=sum(len(track.items) for track in tracks),
           missed=sum(entry["missed"] for track in tracks for entry in track.items))
    result = mux(directory, tracks, update)
    if track_file.exists() and len(json.loads(track_file.read_text())) == 2 and not tracks[1].items:
        update(detail="The selected audio track had no complete segments.")
    return result
