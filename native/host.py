"""Native messaging entry point and detached GetVideo job worker."""
import fcntl
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError

from live import atomic_json, live_download, replace_live_source
from media import SUBTITLE_FORMATS, add_probe_metadata, describe_error, http_url, inspect, select_direct_tracks, vod_download

ROOT = Path(os.environ.get("GETVIDEO_STATE", Path.home() / ".local/share/getvideo")).resolve()
OUTPUT = Path(os.environ.get("GETVIDEO_OUTPUT", Path.home() / "Downloads/GetVideo")).resolve()
HERE = Path(__file__).resolve()
ACTIVE = {"queued", "downloading", "recording", "finalizing"}
HEADER = struct.Struct("=I")


def job_path(identifier):
    if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier):
        raise ValueError("Invalid job ID.")
    directory = ROOT / "jobs" / identifier
    if not (directory / "job.json").is_file():
        raise ValueError("The job no longer exists.")
    return directory


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def state_for(directory):
    state = load(directory / "state.json")
    if state["status"] in ACTIVE:
        with (directory / "worker.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return state
            state = load(directory / "state.json")
            if state["status"] in ACTIVE:
                state.update(status="interrupted", detail="The worker stopped. Cached data is available.")
    return state


def start_worker(directory, mode="run", replacement=None):
    with (directory / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("This job is already running.") from None
        state = load(directory / "state.json")
        if state["status"] == "complete":
            raise ValueError("This job is already complete.")
        if replacement is not None:
            replace_live_source(load(directory / "job.json"), directory, replacement)
        for name in ("stop", "pause"):
            (directory / name).unlink(missing_ok=True)
        state.update(status="queued", detail="", updated=time.time())
        atomic_json(directory / "state.json", state)
        try:
            subprocess.Popen(
                [sys.executable, str(HERE), "--worker", directory.name, mode],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, pass_fds=(lock.fileno(),),
            )
        except OSError:
            state.update(status="failed", detail="Could not launch the download worker.")
            atomic_json(directory / "state.json", state)
            raise


def publish(source, destination):
    with tempfile.TemporaryDirectory(prefix=".getvideo-", dir=destination.parent) as staging:
        temp = Path(staging) / destination.name
        try:
            os.link(source, temp)
        except OSError:
            shutil.copyfile(source, temp)
        temp.replace(destination)


def publish_media(job, directory, result):
    name = re.sub(r'[^\w .()-]+', "_", job["title"]).strip(" ._")[:45] or "Video"
    name = f"{name}-{directory.name[:10]}"
    OUTPUT.mkdir(parents=True, exist_ok=True)
    destination = OUTPUT / (name + result.suffix)
    subtitle_saved = False
    if job.get("subtitle") and job["kind"] != "direct":
        for candidate in directory.glob("media.*"):
            if candidate.suffix.removeprefix(".") in SUBTITLE_FORMATS:
                publish(candidate, OUTPUT / (name + candidate.name.removeprefix("media")))
                subtitle_saved = True
    publish(result, destination)
    return destination, subtitle_saved


def work(identifier, mode):
    directory = job_path(identifier)
    job = load(directory / "job.json")
    state = load(directory / "state.json")

    def update(**changes):
        state.update(changes, updated=time.time())
        atomic_json(directory / "state.json", state)

    try:
        if job["kind"] == "live":
            update(status="recording")
            result = live_download(job, directory, update, finalize=mode == "finalize")
        else:
            update(status="downloading")
            result = vod_download(job, directory, update)
        update(status="finalizing")
        if job["kind"] == "direct":
            result = select_direct_tracks(job, result)
        destination, subtitle_saved = publish_media(job, directory, result)
        if job.get("subtitle") and job["kind"] != "direct" and not subtitle_saved:
            update(detail="The video was saved, but the requested subtitle could not be downloaded.")
        update(status="complete", progress="100%", output=str(destination))
    except Exception as error:
        if (directory / "pause").exists():
            update(status="interrupted", detail="Paused. Resume uses your cached data.")
        else:
            update(status="failed", detail=describe_error(error))
        return
    for item in directory.iterdir():
        if item.name in {"job.json", "state.json", "worker.lock"}:
            continue
        if item.is_dir():
            shutil.rmtree(item, ignore_errors=True)
        else:
            item.unlink(missing_ok=True)


def dependencies():
    return [tool for tool in ("yt-dlp", "ffmpeg", "ffprobe") if not shutil.which(tool)]


def handle(message):
    action = message.get("action")
    if action == "status":
        return {"missing": dependencies(), "output": str(OUTPUT)}
    if action == "list":
        root = ROOT / "jobs"
        entries = sorted(root.glob("*/state.json"), key=lambda file: file.stat().st_mtime, reverse=True)
        return [state_for(file.parent) for file in entries[:100]]
    if action == "inspect":
        if missing := dependencies():
            raise ValueError("Install " + ", ".join(missing) + " to inspect and download media.")
        return inspect(http_url(message["url"]))
    if action == "start":
        if missing := dependencies():
            raise ValueError("Install " + ", ".join(missing) + " to download media.")
        job = {"url": http_url(message["url"])}
        plan = inspect(job["url"], probe_tracks=False)
        if plan["kind"] == "direct" and (message.get("audio") or message.get("subtitle")):
            add_probe_metadata(plan, job["url"])
        job["title"] = str(message.get("title") or plan["title"])[:160]
        job["kind"] = plan["kind"]
        selected = {}
        for field, category in (("video", "video"), ("audio", "audio"), ("subtitle", "subtitles")):
            value = message.get(field)
            if value:
                choice = next((item for item in plan[category] if item["id"] == value), None)
                if choice is None:
                    raise ValueError("Available tracks changed. Inspect the source again.")
                selected[field] = choice
                job[field] = value
        video = selected.get("video", {})
        for field, category in (("audio", "audio"), ("subtitle", "subtitles")):
            group_field = field + "Group"
            compatible = plan[category]
            if group_field in video:
                compatible = [item for item in compatible
                              if video[group_field] and item.get("group") == video[group_field]]
            if field in selected and selected[field] not in compatible:
                raise ValueError("The selected track is unavailable at this resolution.")
            if field == "audio" and video and field not in selected and compatible and not video.get("audio"):
                default = next((item for item in compatible if item.get("default")), compatible[0])
                job[field] = default["id"]
        if plan["kind"] == "hls" and "audioGroup" in video and not job.get("audio"):
            job["exact_video"] = True
        directory = ROOT / "jobs" / uuid.uuid4().hex
        directory.mkdir(parents=True, mode=0o700)
        atomic_json(directory / "job.json", job)
        atomic_json(directory / "state.json", {
            "id": directory.name, "title": job["title"], "kind": job["kind"],
            "status": "queued", "detail": "", "updated": time.time(),
        })
        start_worker(directory)
        return state_for(directory)
    if action in {"resume", "stop", "pause", "finalize", "replace-live-source"}:
        directory = job_path(message.get("id"))
        state = state_for(directory)
        if action == "replace-live-source":
            if state["kind"] != "live" or state["status"] not in {"failed", "interrupted"}:
                raise ValueError("A new URL can be supplied for an interrupted live recording.")
            start_worker(directory, replacement=http_url(message["url"]))
        elif action in {"resume", "finalize"}:
            if action == "finalize" and state["kind"] != "live":
                raise ValueError("Only a live recording can be finalized from its cache.")
            start_worker(directory, action)
        elif action == "stop" and state["kind"] == "live" and state["status"] in {"recording", "queued"}:
            (directory / "stop").touch()
        elif action == "pause" and state["kind"] != "live" and state["status"] in {"downloading", "queued"}:
            (directory / "pause").touch()
        else:
            raise ValueError("This action is no longer available.")
        return state_for(directory)
    if action == "open":
        directory = job_path(message.get("id"))
        stored = state_for(directory)
        path = Path(stored.get("output", ""))
        if stored["status"] != "complete" or path.parent != OUTPUT or not path.is_file():
            raise ValueError("The saved file could not be found.")
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.Popen([opener, str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return None
    raise ValueError("Unknown GetVideo action.")


def native_message():
    header = sys.stdin.buffer.read(HEADER.size)
    if not header:
        return
    length, = HEADER.unpack(header)
    if length > 1024 * 1024:
        raise ValueError("Native message is too large.")
    try:
        request = json.loads(sys.stdin.buffer.read(length))
        result = {"ok": True, "data": handle(request)}
    except Exception as error:
        result = {"ok": False, "error": describe_error(error)}
        if isinstance(error, HTTPError):
            result["httpStatus"] = error.code
    payload = json.dumps(result).encode("utf-8")
    if len(payload) > 1024 * 1024:
        payload = b'{"ok":false,"error":"Native response exceeds the browser message limit."}'
    sys.stdout.buffer.write(HEADER.pack(len(payload)) + payload)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--worker":
        work(sys.argv[2], sys.argv[3])
    else:
        os.umask(0o077)
        native_message()
