# GetVideo

GetVideo is a browser extension with a local download helper. It can detect media in a tab or inspect a direct media URL.

| Source | What you can do |
| --- | --- |
| HLS on demand (`.m3u8`) | Select an available quality, audio track, and subtitle track. Pause and resume using partial data on disk. |
| DASH on demand (`.mpd`) | Select video and audio representations, then save them together without re-encoding. Pause and resume using partial data on disk. |
| Live HLS (`.m3u8`) | Record complete segments while the playlist advances. Stop and save a playable file, or resume an interrupted recording and recover segments still in the source's playlist. |
| Direct video (MP4 or WebM) | Download at the original resolution and select from embedded audio or subtitle tracks when present. Resume when the source supports HTTP range requests. |

## Setup

Install Python 3.10 or newer, a current `yt-dlp`, and FFmpeg with `ffprobe`. Run the setup command from a shell where all three media commands are on your PATH.

### Automated test launch

On Linux, run the command for your Brave edition from the GetVideo project directory. It opens a fresh profile with GetVideo loaded for that session.

```sh
python3 install.py --browser brave --launch
python3 install.py --browser brave-origin --launch
```

For Firefox, install Mozilla's [web-ext tool](https://extensionworkshop.com/documentation/develop/getting-started-with-web-ext/) once. Then launch Firefox with GetVideo loaded.

```sh
npm install --global web-ext
python3 install.py --browser firefox --launch
```

Use the manual setup below to add GetVideo to an everyday browser profile.

### Chrome, Edge, and other Chromium browsers

1. Open your browser's extensions page, enable **Developer mode**, and choose **Load unpacked**. Select the `extension` directory inside GetVideo.
2. Copy GetVideo's extension ID. Run this command from the GetVideo project directory.

   ```sh
   python3 install.py YOUR_EXTENSION_ID --browser chrome
   ```

   On Linux, use `chromium`, `edge`, `brave`, or `brave-origin` if appropriate. For GetVideo installed in the Codex browser on Linux, use `--browser codex` with that installed copy's extension ID. On macOS, use `chromium`, `edge`, or `brave` as needed. The helper runs from this checkout. Rerun setup if you move the checkout or the browser assigns a new extension ID.

### Firefox

1. Register the native helper from the GetVideo project directory.

   ```sh
   python3 install.py --browser firefox
   ```

2. In Firefox, open `about:debugging#/runtime/this-firefox`, choose **Load Temporary Add-on**, and select `extension/manifest.json`. Reload the temporary add-on each time you restart Firefox.

### Use GetVideo

Select **Enable detection** in the toolbar popup to grant site access. GetVideo watches for media requests in the background. With the popup or expanded view open, GetVideo also checks the tab's video players and recent playlist requests every two seconds. Each stream card shows the resolution, audio, and subtitle options it found. Filename hints appear before the desktop helper verifies the tracks. Likely master playlists and DASH manifests appear first. If an HLS master contains other detected playlists, select **Show related playlists** to open those individually. Select **Expand view** to see the streams in a full browser page, or **Open dashboard** to inspect a media URL by hand.

Reopening the popup can reuse track details verified in the past 30 seconds for that tab and URL. GetVideo checks the source again when you start a download.

GetVideo shows detected choices on each stream card. For adaptive streams it preselects the highest reported resolution and remembers the last audio language you explicitly picked. If that language is unavailable, it uses the source's default audio. Changing resolution updates the compatible audio and subtitle options. Adaptive subtitles start at **None** and selected on-demand subtitles are saved beside the video. Direct files keep embedded tracks by default. Choosing an embedded track keeps it inside the downloaded video at its original quality.

The browser requests optional site access for automatic detection. Detected links are kept in browser session storage. The helper downloads media directly using the selected URL. It does not import browser cookies or authorization headers. Use media URLs the helper can access directly.

## Downloads and recovery

Completed files go to `~/Downloads/GetVideo`. The helper keeps partial downloads and job metadata under `~/.local/share/getvideo/jobs`. A detached worker can continue writing to disk while the browser is closed. After a failed or interrupted on-demand job, choose **Resume** to continue using the same media URL and cached content. If an on-demand link expires, inspect a fresh URL and start a new job.

For live HLS, **Stop and save** packages complete segments already on disk. **Resume** retries the latest verified playlists. If the live window has moved forward, GetVideo counts missing segments by track and packages the available footage. If the source cannot be reached, **Save recording** packages the footage already cached. Recording uses complete media segments, including byte ranges and fragmented MP4 initialization segments. Low-latency partial segments may become available once the server publishes complete segments. When the playlists provide program timestamps, the helper uses them to align the start of separately recorded video and audio.

If a live link expires, choose **Use new link** on the interrupted job. Paste a fresh URL for the same playlist host and path with the same tracks. GetVideo checks the replacement against a cached segment or, if that segment has left the live window, against the sequence numbers and program timestamps. If it cannot verify continuity, use **Save recording** to keep the footage already captured.

When separate video and audio streams need packaging, GetVideo tries MP4 with FFmpeg and can use Matroska where appropriate. Available on-demand subtitles can be saved as a separate file. Live subtitle capture, live DASH, encrypted media, and player-only recording are outside this version's supported formats. Clear streams that require cookies, custom headers, or a continuously refreshed signed URL may require a different source URL.

## Verification

Run `python3 -m unittest discover -s tests -v` to check the native helper, including downloads and FFmpeg packaging of generated media. Run `node tests/extension.test.mjs` to check how the extension detects sources and updates the track picker.

The browser extension uses Chromium's [native messaging interface](https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging). Media processing runs through the helper, `yt-dlp`, and FFmpeg.
