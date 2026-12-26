// Browser scripting serializes this function without its module scope.
export function readPlayerSources() {
  const sources = [];
  for (const video of document.querySelectorAll("video")) {
    const current = video.currentSrc;
    if (video.error || (!current && !video.hasAttribute("src"))) continue;
    const url = current || video.src;
    const http = /^https?:\/\//i.test(url);
    if (!http && !(current.startsWith("blob:") && video.videoWidth && video.videoHeight)) continue;
    const selected = Array.from(video.querySelectorAll("source[src]")).find(source => source.src === url);
    sources.push({
      url: http ? url : "",
      mime: selected?.type ?? "",
      title: video.getAttribute("title") || video.getAttribute("aria-label") || "",
      width: current ? video.videoWidth : 0,
      height: current ? video.videoHeight : 0,
      duration: Number.isFinite(video.duration) ? video.duration : null,
      playing: !video.paused && !video.ended,
      audioLanguage: Array.from(video.audioTracks ?? []).find(track => track.enabled)?.language ?? "",
    });
    if (sources.length >= 20) break;
  }
  // Recover manifest requests already made by this frame before detection was enabled.
  const hasPlayerMetadata = sources.some(source => source.height);
  const manifestRequests = performance.getEntriesByType("resource").filter(request => {
    if (!["fetch", "xmlhttprequest", "video"].includes(request.initiatorType)) return false;
    if (!/^https?:\/\/[^?#]+\.(?:m3u8|mpd)(?:[?#]|$)/i.test(request.name)) return false;
    const status = request.responseStatus;
    return [200, 206, 304].includes(status) || (!status && hasPlayerMetadata);
  });
  const seen = new Set();
  for (const request of manifestRequests.reverse()) {
    if (seen.has(request.name)) continue;
    seen.add(request.name);
    sources.push({url: request.name, mime: "", title: "", manifest: true, browserStatus: request.responseStatus || null});
    if (seen.size === 20) break;
  }
  return sources;
}

export function playerEntry(source) {
  if (!source.url) return;
  const parsed = new URL(source.url);
  if (!["http:", "https:"].includes(parsed.protocol) || parsed.username || parsed.password) return;
  parsed.hash = "";
  const mime = source.mime.split(";")[0].trim().toLowerCase();
  const subtype = mime.slice("video/".length);
  const ext = parsed.pathname.toLowerCase().split(".").at(-1);
  const types = {m3u8: "HLS", mpd: "DASH", mp4: "MP4", m4v: "MP4", webm: "WebM", mov: "MOV", ogv: "Ogg"};
  let kind = Object.hasOwn(types, ext) ? types[ext] : undefined;
  if (mime === "application/dash+xml") kind = "DASH";
  else if (mime.endsWith("/mpegurl") || mime.endsWith("/x-mpegurl") || mime.endsWith("/vnd.apple.mpegurl")) kind = "HLS";
  else if (!kind && mime.startsWith("video/")) kind = Object.hasOwn(types, subtype) ? types[subtype] : "Video";
  else if (!kind && source.height) kind = "Video";
  if (!kind) return;
  return {
    url: parsed.href, kind, player: !source.manifest, playing: Boolean(source.playing), name: source.title.trim().slice(0, 160),
    width: source.width || null, height: source.height || null,
    ...(source.browserStatus ? {browserStatus: source.browserStatus} : {}),
  };
}
