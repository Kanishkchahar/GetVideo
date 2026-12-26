# GetVideo

GetVideo is a browser extension with a local download helper. It can detect media in a tab or inspect a direct media URL.

| Source | What you can do |
| --- | --- |
| HLS on demand (`.m3u8`) | Select an available quality, audio track, and subtitle track. Pause and resume using partial data on disk. |
| DASH on demand (`.mpd`) | Select video and audio representations, then save them together without re-encoding. Pause and resume using partial data on disk. |
| Live HLS (`.m3u8`) | Record complete segments while the playlist advances. Stop and save a playable file, or resume an interrupted recording and recover segments still in the source's playlist. |
| Direct video (MP4 or WebM) | Download the original file. Resume when the source supports HTTP range requests. |

## Setup

Install Python 3.10 or newer, a current `yt-dlp`, and FFmpeg with `ffprobe`. Run the setup command from a shell where all three media commands are on your PATH.

### Chrome, Edge, and other Chromium browsers

1. Open your browser's extensions page, enable **Developer mode**, and choose **Load unpacked**. Select the `extension` directory inside GetVideo.
2. Copy GetVideo's extension ID. Run this command from the GetVideo project directory.

   ```sh
   python3 install.py YOUR_EXTENSION_ID --browser chrome
   ```

   On Linux, use `chromium`, `edge`, `brave`, or `brave-origin` if appropriate. On macOS, use `chromium`, `edge`, or `brave` as needed. The helper runs from this checkout. Rerun setup if you move the checkout or the browser assigns a new extension ID.

### Firefox

1. Register the native helper from the GetVideo project directory.

   ```sh
   python3 install.py --browser firefox
   ```

2. In Firefox, open `about:debugging#/runtime/this-firefox`, choose **Load Temporary Add-on**, and select `extension/manifest.json`. Reload the temporary add-on each time you restart Firefox.

### Use GetVideo

Enable stream detection in the toolbar popup, then play or reload a video. When you reopen the popup, GetVideo automatically inspects a detected stream and shows its resolution, audio language, and subtitle options. Use the **Stream** menu to switch links. To paste a URL, select **Open dashboard** and then **Inspect source**. Both views show details such as duration and video size when the source provides them.

One source may offer several choices through an HLS master playlist or a DASH manifest. A single HLS variant or direct video file has one source quality. The picker lists separate languages and subtitles when they are available. GetVideo saves selected on-demand subtitles beside the video.

The browser requests optional site access for automatic detection. Detected links are kept in browser session storage. The helper downloads media directly using the selected URL. It does not import browser cookies or authorization headers. Use media URLs the helper can access directly.

## Downloads and recovery

Completed files go to `~/Downloads/GetVideo`. The helper keeps partial downloads and job metadata under `~/.local/share/getvideo/jobs`. A detached worker can continue writing to disk while the browser is closed. After a failed or interrupted on-demand job, choose **Resume** to continue using the same media URL and cached content. If an on-demand link expires, inspect a fresh URL and start a new job.

For live HLS, **Stop and save** packages complete segments already on disk. **Resume** retries the latest verified playlists. If the live window has moved forward, GetVideo counts missing segments by track and packages the available footage. If the source cannot be reached, **Save recording** packages the footage already cached. Recording uses complete media segments, including byte ranges and fragmented MP4 initialization segments. Low-latency partial segments may become available once the server publishes complete segments. When the playlists provide program timestamps, the helper uses them to align the start of separately recorded video and audio.

If a live link expires, choose **Use new link** on the interrupted job. Paste a fresh URL for the same playlist host and path with the same tracks. GetVideo checks the replacement against a cached segment or, if that segment has left the live window, against the sequence numbers and program timestamps. If it cannot verify continuity, use **Save recording** to keep the footage already captured.

When separate video and audio streams need packaging, GetVideo tries MP4 with FFmpeg and can use Matroska where appropriate. Available on-demand subtitles can be saved as a separate file. Live subtitle capture, live DASH, encrypted media, and player-only recording are outside this version's supported formats. Clear streams that require cookies, custom headers, or a continuously refreshed signed URL may require a different source URL.

## Verification

Run the offline checks with `python3 -m unittest discover -s tests -v`. They exercise native messaging, the installer, live link replacement, HLS gap recovery, and FFmpeg packaging of generated silent media.

The browser extension uses Chromium's [native messaging interface](https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging). Media processing runs through the helper, `yt-dlp`, and FFmpeg.
