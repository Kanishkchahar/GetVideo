import io
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "native"))

import live
import media


class FixtureResponse(io.BytesIO):
    def __init__(self, url, data, content_type):
        super().__init__(data)
        self.url = url
        self.headers = Message()
        self.headers["Content-Type"] = content_type
        self.headers["Content-Length"] = str(len(data))


class NativeChecks(unittest.TestCase):
    def test_installer_and_native_message(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp)
            subprocess.run([sys.executable, str(PROJECT / "install.py"), "a" * 32,
                            "--config-root", temp], check=True, capture_output=True)
            manifest_path, = config.glob("**/net.getvideo.helper.json")
            manifest = json.loads(manifest_path.read_text())
            self.assertEqual(manifest["allowed_origins"], ["chrome-extension://" + "a" * 32 + "/"])
            request = b'{"action":"status"}'
            payload = struct.pack("=I", len(request)) + request
            result = subprocess.run([manifest["path"]], input=payload, check=True, capture_output=True)
            length, = struct.unpack("=I", result.stdout[:4])
            self.assertEqual(len(result.stdout[4:]), length)
            self.assertTrue(json.loads(result.stdout[4:])["ok"])

    def test_firefox_installer_uses_addon_id_from_manifest(self):
        manifest = json.loads((PROJECT / "extension/manifest.json").read_text())
        addon_id = manifest["browser_specific_settings"]["gecko"]["id"]
        with tempfile.TemporaryDirectory() as temp:
            subprocess.run([sys.executable, str(PROJECT / "install.py"), "--browser", "firefox",
                            "--config-root", temp], check=True, capture_output=True)
            registration = Path(temp) / "native-messaging-hosts/net.getvideo.helper.json"
            host = json.loads(registration.read_text())
            self.assertEqual(host["allowed_extensions"], [addon_id])
            self.assertNotIn("allowed_origins", host)

    def test_encrypted_inputs_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "unencrypted"):
            media.hls_rows('#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI="https://example.test/key"')
        url = "https://example.test/movie.mpd"
        response = FixtureResponse(url, b"<MPD><ContentProtection/></MPD>", "application/dash+xml")
        with patch.object(media, "fetch", return_value=response), self.assertRaisesRegex(ValueError, "unencrypted"):
            media.inspect(url)

    def test_single_hls_playlist_reports_dimensions_from_media_probe(self):
        url = "https://example.test/index.m3u8"
        playlist = b"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nsegment.ts\n#EXT-X-ENDLIST\n"
        response = FixtureResponse(url, playlist, "application/vnd.apple.mpegurl")
        extracted = {"formats": [{"format_id": "hls"}]}
        probed = {"streams": [
            {"codec_type": "video", "width": 3840, "height": 2160, "avg_frame_rate": "24/1"},
            {"codec_type": "audio", "tags": {"language": "eng"}},
        ]}
        results = [subprocess.CompletedProcess([], 0, json.dumps(value), "") for value in (extracted, probed)]
        with (
            patch.object(media, "fetch", return_value=response),
            patch.object(media.subprocess, "run", side_effect=results) as commands,
        ):
            plan = media.inspect(url)
        self.assertEqual(commands.call_args.args[0][0], "ffprobe")
        self.assertEqual([(item["id"], item["width"], item["height"]) for item in plan["video"]],
                         [("hls", 3840, 2160)])
        self.assertEqual(plan["embeddedAudio"], ["eng"])
        self.assertEqual(plan["duration"], 4)

    def test_parse_byte_ranges_and_gaps(self):
        playlist = """#EXTM3U
#EXT-X-MEDIA-SEQUENCE:20
#EXT-X-TARGETDURATION:5
#EXT-X-MAP:URI="media.mp4",BYTERANGE="64@0"
#EXTINF:4.2,
#EXT-X-BYTERANGE:100@64
media.mp4
#EXT-X-GAP
#EXTINF:4.2,
#EXT-X-BYTERANGE:200
media.mp4
#EXT-X-ENDLIST
"""
        segments, target, ended = live.media_segments("https://example.test/show/index.m3u8", media.hls_rows(playlist))
        self.assertEqual(target, 5)
        self.assertTrue(ended)
        self.assertEqual(segments[0]["map"], ("https://example.test/show/media.mp4", (0, 64)))
        self.assertEqual(segments[1]["span"], (164, 200))
        self.assertTrue(segments[1]["gap"])
        self.assertEqual(segments[1]["sequence"], 21)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class MediaChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        for kind in ("hls", "fmp4", "dash"):
            folder = cls.root / kind
            folder.mkdir()
            options = ["-f", "lavfi", "-i", "color=c=teal:s=160x90:r=12"]
            if kind == "dash":
                options.extend(["-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-c:a", "aac"])
            if kind == "dash":
                muxer = ["-f", "dash", "-seg_duration", "1", "index.mpd"]
            else:
                muxer = ["-f", "hls", "-hls_time", "1", "-hls_list_size", "0"]
                if kind == "fmp4":
                    muxer.extend(["-hls_segment_type", "fmp4"])
                muxer.append("index.m3u8")
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", *options,
                            "-t", "4", "-c:v", "libx264", "-g", "12", "-sc_threshold", "0",
                            *muxer], cwd=folder, check=True, capture_output=True)

        audio = cls.root / "audio"
        audio.mkdir()
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                        "anullsrc=r=48000:cl=mono", "-t", "4", "-c:a", "aac", "-f", "hls",
                        "-hls_time", "1", "-hls_list_size", "0", "index.m3u8"],
                       cwd=audio, check=True, capture_output=True)

    def fake_fetch(self, url, span=None):
        relative = urlsplit(url).path.lstrip("/")
        path = self.root / relative
        types = {".m3u8": "application/vnd.apple.mpegurl", ".mpd": "application/dash+xml"}
        data = path.read_bytes()
        if span:
            data = data[span[0]:span[0] + span[1]]
        return FixtureResponse(url, data, types.get(path.suffix, "application/octet-stream"))

    def probe(self, file):
        result = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
                                 "-of", "json", str(file)], check=True, capture_output=True)
        return {item["codec_type"] for item in json.loads(result.stdout)["streams"]}

    def test_live_recovery_preserves_segments_and_reports_gap(self):
        source = "https://fixtures.example.test/hls/index.m3u8"
        playlist = (self.root / "hls/index.m3u8").read_text()
        segments, _, _ = live.media_segments(source, media.hls_rows(playlist))
        with tempfile.TemporaryDirectory() as temp, patch.object(live, "fetch", self.fake_fetch):
            directory = Path(temp)
            track = live.Track(directory / "track-0")
            track.collect(segments[:1], lambda: False)
            with track.index.open("ab") as handle:
                handle.write(b'{"sequence":')
            track = live.Track(track.directory)
            track.collect(segments[2:], lambda: False)
            self.assertEqual(len(track.items), 3)
            self.assertEqual(sum(item["missed"] for item in track.items), 1)
            output = live.live_download({"url": source}, directory, lambda **_: None, finalize=True)
            self.assertEqual(self.probe(output), {"video"})

    def test_live_fmp4_segment_packaging(self):
        source = "https://fixtures.example.test/fmp4/index.m3u8"
        with tempfile.TemporaryDirectory() as temp, patch.object(live, "fetch", self.fake_fetch):
            directory = Path(temp)
            output = live.live_download({"url": source}, directory, lambda **_: None)
            self.assertEqual(output.suffix, ".mp4")
            self.assertEqual(self.probe(output), {"video"})

    def test_expired_live_link_can_be_replaced_without_losing_cached_segments(self):
        original = "https://fixtures.example.test/hls/index.m3u8?token=expired"
        refreshed = "https://fixtures.example.test/hls/index.m3u8?token=fresh"
        wrong = "https://fixtures.example.test/hls/index.m3u8?token=wrong-stream"
        playlist = (self.root / "hls/index.m3u8").read_text()
        segments, _, _ = live.media_segments(original, media.hls_rows(playlist))

        def fetch(url, span=None):
            if url == original:
                raise HTTPError(url, 403, "Expired", {}, None)
            if url == wrong:
                return FixtureResponse(url, playlist.replace("index0.ts", "index3.ts").encode(),
                                       "application/vnd.apple.mpegurl")
            return self.fake_fetch(url, span)

        with tempfile.TemporaryDirectory() as temp, patch.object(live, "fetch", fetch):
            directory = Path(temp)
            track = live.Track(directory / "track-0")
            track.collect(segments[:1], lambda: False)
            cached = track.index.read_bytes()
            track_file = directory / "tracks.json"
            live.atomic_json(track_file, [original])
            with self.assertRaisesRegex(ValueError, "fresh playlist URL"):
                live.live_download({"url": original}, directory, lambda **_: None)
            with self.assertRaisesRegex(ValueError, "different media"):
                live.replace_live_source({"url": original}, directory, wrong)
            self.assertEqual(json.loads(track_file.read_text()), [original])
            live.replace_live_source({"url": original}, directory, refreshed)
            self.assertEqual(json.loads(track_file.read_text()), [refreshed])
            self.assertEqual(track.index.read_bytes(), cached)
            output = live.live_download({"url": original}, directory, lambda **_: None)
            self.assertEqual(len(live.Track(track.directory).items), len(segments))
            self.assertEqual(self.probe(output), {"video"})

    def test_live_replacement_after_window_advances_requires_timestamps(self):
        source = "https://fixtures.example.test/hls/index.m3u8"
        playlist = (self.root / "hls/index.m3u8").read_text().replace(
            "#EXTINF:", "#EXT-X-PROGRAM-DATE-TIME:2026-01-01T00:00:00Z\n#EXTINF:", 1,
        )
        segments, _, _ = live.media_segments(source, media.hls_rows(playlist))
        with tempfile.TemporaryDirectory() as temp, patch.object(live, "fetch", self.fake_fetch):
            track = live.Track(Path(temp) / "track-0")
            track.collect(segments[:1], lambda: False)
            live.verify_track_continuity(track, segments[2:])
            with self.assertRaisesRegex(ValueError, "saved timeline"):
                live.verify_track_continuity(track, [{**segments[2], "programTime": None}])

    def test_live_alternate_audio_uses_program_timestamps(self):
        (self.root / "live.m3u8").write_text(
            '#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="English",'
            'DEFAULT=YES,URI="audio/timed.m3u8"\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=200000,RESOLUTION=160x90,AUDIO="audio"\n'
            'fmp4/timed.m3u8\n',
        )
        for folder, second in [("fmp4", 0), ("audio", 1)]:
            playlist = (self.root / folder / "index.m3u8").read_text()
            timed = playlist.replace("#EXTINF:", f"#EXT-X-PROGRAM-DATE-TIME:2026-01-01T00:00:0{second}Z\n#EXTINF:", 1)
            (self.root / folder / "timed.m3u8").write_text(timed)
        with tempfile.TemporaryDirectory() as temp, patch.object(live, "fetch", self.fake_fetch):
            output = live.live_download({"url": "https://fixtures.example.test/live.m3u8", "audio": "0"},
                                        Path(temp), lambda **_: None)
            result = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,start_time",
                                     "-of", "json", str(output)], check=True, capture_output=True)
            starts = {track["codec_type"]: float(track["start_time"])
                      for track in json.loads(result.stdout)["streams"]}
            self.assertAlmostEqual(starts["audio"] - starts["video"], 1, delta=0.15)

    def test_real_on_demand_downloader_with_offline_http_fixture(self):
        try:
            import yt_dlp
        except ImportError:
            self.skipTest("requires the importable yt-dlp package for the offline fixture")

        # The normal yt-dlp extractors and downloaders run against generated fixtures.
        # Only their HTTP transport is replaced so this also runs with sockets disabled.
        wrapper = self.root / "fixture_downloader.py"
        wrapper.write_text(
            """import io, re, sys
from pathlib import Path
from urllib.parse import urlsplit
import yt_dlp
from yt_dlp.networking import Response
from yt_dlp.networking.exceptions import HTTPError

root = Path(sys.argv.pop(1))
if "--fragment-retries" in sys.argv:
    sys.argv[sys.argv.index("--fragment-retries") + 1] = "0"
if (root / "drop-fragment").exists() and "--concurrent-fragments" in sys.argv:
    sys.argv[sys.argv.index("--concurrent-fragments") + 1] = "1"

def fixture(self, request):
    url = request if isinstance(request, str) else request.url
    file = root / urlsplit(url).path.lstrip("/")
    if not file.is_file() or (file.name == "index2.ts" and (root / "drop-fragment").exists()):
        raise HTTPError(Response(io.BytesIO(), url, {}, status=404))
    if file.suffix == ".ts":
        with (root / "requests.log").open("a") as log:
            print(file.name, file=log)
    data = file.read_bytes()
    mime = {".mpd": "application/dash+xml", ".m3u8": "application/vnd.apple.mpegurl"}
    headers = {"Content-Type": mime.get(file.suffix, "video/mp4")}
    status = 200
    value = None if isinstance(request, str) else request.headers.get("Range")
    if value:
        low, high = re.fullmatch(r"bytes=(\\d+)-(\\d*)", value).groups()
        start, end = int(low), min(int(high) if high else len(data) - 1, len(data) - 1)
        headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
        data = data[start:end + 1]
        status = 206
    headers["Content-Length"] = str(len(data))
    return Response(io.BytesIO(data), url, headers, status=status)

yt_dlp.YoutubeDL.urlopen = fixture
yt_dlp.main()
""", encoding="utf-8",
        )
        cli = [sys.executable, str(wrapper), str(self.root), *media.YTDLP[1:]]
        for kind in ("hls", "dash"):
            with (
                self.subTest(kind=kind), tempfile.TemporaryDirectory() as temp,
                patch.object(media, "fetch", self.fake_fetch), patch.object(media, "YTDLP", cli),
            ):
                source = f"https://fixtures.example.test/{kind}/index." + ("m3u8" if kind == "hls" else "mpd")
                plan = media.inspect(source)
                self.assertEqual(plan["kind"], kind)
                self.assertTrue(plan["video"])
                self.assertEqual(plan["mediaPlaylist"], kind == "hls")
                job = {"url": source, "video": plan["video"][0]["id"]}
                if kind == "dash":
                    self.assertTrue(plan["audio"])
                    job["audio"] = plan["audio"][0]["id"]
                if kind == "hls":
                    fail = self.root / "drop-fragment"
                    requests = self.root / "requests.log"
                    fail.touch()
                    try:
                        with self.assertRaises(ValueError):
                            media.vod_download(job, Path(temp), lambda **_: None)
                    finally:
                        fail.unlink()
                    journal, = Path(temp).glob("*.ytdl")
                    self.assertGreaterEqual(json.loads(journal.read_text())["downloader"]["current_fragment"]["index"], 2)
                    requests.unlink()
                output = media.vod_download(job, Path(temp), lambda **_: None)
                if kind == "hls":
                    self.assertNotIn("index1.ts", requests.read_text().splitlines())
                self.assertEqual(self.probe(output), {"video", "audio"} if kind == "dash" else {"video"})

        rich = self.root / "multitrack"
        rich.mkdir()
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                        "testsrc2=s=320x180:r=12", "-t", "4", "-c:v", "libx264", "-g", "12",
                        "-f", "hls", "-hls_time", "1", "-hls_list_size", "0", "high.m3u8"],
                       cwd=rich, check=True, capture_output=True)
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                        "anullsrc=r=44100:cl=mono", "-t", "4", "-c:a", "aac", "-f", "hls",
                        "-hls_time", "1", "-hls_list_size", "0", "spanish.m3u8"],
                       cwd=rich, check=True, capture_output=True)
        (rich / "captions.vtt").write_text("WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nTest caption\n")
        (rich / "master.m3u8").write_text(
            '#EXTM3U\n'
            '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="main",NAME="English",LANGUAGE="en",DEFAULT=YES,URI="../audio/index.m3u8"\n'
            '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="main",NAME="Spanish",LANGUAGE="es",DEFAULT=NO,URI="spanish.m3u8"\n'
            '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="captions",NAME="English captions",LANGUAGE="en",URI="captions.vtt"\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=60000,RESOLUTION=160x90,FRAME-RATE=12,CODECS="avc1.64000A,mp4a.40.2",AUDIO="main"\n'
            '../hls/index.m3u8\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=120000,RESOLUTION=320x180,FRAME-RATE=12,CODECS="avc1.64000A,mp4a.40.2",AUDIO="main",SUBTITLES="captions"\n'
            'high.m3u8\n',
        )
        source = "https://fixtures.example.test/multitrack/master.m3u8"
        with (
            tempfile.TemporaryDirectory() as temp, patch.object(media, "fetch", self.fake_fetch),
            patch.object(media, "YTDLP", cli),
        ):
            plan = media.inspect(source)
            self.assertFalse(plan["mediaPlaylist"])
            high, low = plan["video"]
            self.assertEqual((high["height"], high["fps"], low["height"]), (180, 12, 90))
            self.assertEqual(high["audioGroup"], "main")
            self.assertIsNone(low["subtitleGroup"])
            audio = next(track for track in plan["audio"] if track["language"] == "es")
            subtitle, = plan["subtitles"]
            self.assertEqual((subtitle["language"], subtitle["label"], subtitle["group"]),
                             ("en", "English captions", "captions"))
            result = media.vod_download({"url": source, "video": high["id"], "audio": audio["id"],
                                         "subtitle": subtitle["id"]}, Path(temp), lambda **_: None)
            probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=height,sample_rate",
                                    "-of", "json", str(result)], check=True, capture_output=True)
            self.assertEqual(json.loads(probe.stdout)["streams"], [{"height": 180}, {"sample_rate": "44100"}])
            self.assertIn("Test caption", (Path(temp) / "media.en.vtt").read_text())


if __name__ == "__main__":
    unittest.main()
