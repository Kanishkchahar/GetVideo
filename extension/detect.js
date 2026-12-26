const extensionApi = globalThis.browser ?? globalThis.chrome;
const permission = {origins: ["http://*/*", "https://*/*"]};
const limit = 20;
const extensionKinds = {m3u8: "HLS", mpd: "DASH", mp4: "MP4", m4v: "MP4", webm: "WebM", mov: "MOV", ogv: "Ogg"};
const mimeKinds = {
  "application/vnd.apple.mpegurl": "HLS",
  "application/x-mpegurl": "HLS",
  "application/mpegurl": "HLS",
  "audio/vnd.apple.mpegurl": "HLS",
  "audio/mpegurl": "HLS",
  "audio/x-mpegurl": "HLS",
  "application/dash+xml": "DASH",
  "video/mp4": "MP4",
  "video/x-m4v": "MP4",
  "video/webm": "WebM",
  "video/quicktime": "MOV",
  "video/ogg": "Ogg",
};
let changes = Promise.resolve();
const pendingByTab = new Map();

function enqueue(change) {
  changes = changes.then(change).catch(error => console.warn("GetVideo", error.message));
}

function mediaKind(details) {
  if (details.tabId < 0 || details.method !== "GET" || ![200, 206, 304].includes(details.statusCode)) return;
  const headers = new Map(details.responseHeaders?.map(header => [header.name.toLowerCase(), header.value]));
  const mime = headers.get("content-type")?.split(";")[0].trim().toLowerCase();
  if (["text/html", "application/json", "video/mp2t", "video/iso.segment", "audio/iso.segment"].includes(mime)
      || mime?.endsWith("+json")) return;
  const path = new URL(details.url).pathname;
  const ext = path.match(/\.([a-z0-9]+)$/i)?.[1].toLowerCase();
  if (["m4s", "cmfv", "cmfa", "ts"].includes(ext)) return;
  const disposition = headers.get("content-disposition") ?? "";
  const filename = disposition.match(/filename\*?\s*=\s*(?:UTF-8'')?"?([^";]+)/i)?.[1].trim();
  const fileExt = filename?.match(/\.([a-z0-9]+)$/i)?.[1].toLowerCase();
  const namedKind = Object.hasOwn(extensionKinds, fileExt) ? extensionKinds[fileExt] : null;
  const pathKind = Object.hasOwn(extensionKinds, ext) ? extensionKinds[ext] : null;
  const kind = (Object.hasOwn(mimeKinds, mime) ? mimeKinds[mime] : null) ?? pathKind ?? namedKind;
  if (kind === "HLS" || kind === "DASH") return kind;
  if (!kind) return;
  if (details.type === "media" && !mime?.startsWith("audio/")) return kind;
  if (["main_frame", "sub_frame"].includes(details.type) && mime?.startsWith("video/")) return kind;
  // A fetch can be a standalone download or a request for an adaptive media segment.
  // A file attachment gives stronger evidence than the video MIME type alone.
  if (/^attachment\b/i.test(disposition) && (mime?.startsWith("video/") || pathKind && !mime)) return kind;
}

function isManifest(entry) {
  return entry.kind === "HLS" || entry.kind === "DASH";
}

extensionApi.webRequest.onHeadersReceived.addListener(details => {
  const kind = mediaKind(details);
  if (!kind) return;
  const {tabId} = details;
  const url = new URL(details.url);
  url.hash = "";
  const pending = pendingByTab.get(tabId) ?? new Set();
  if (pending.has(url.href)) return;
  pending.add(url.href);
  pendingByTab.set(tabId, pending);
  enqueue(async () => {
    try {
      if (!await extensionApi.permissions.contains(permission)) return;
      const key = `tab:${tabId}`;
      const entries = (await extensionApi.storage.session.get(key))[key] ?? [];
      if (entries.some(entry => entry.url === url.href)) return;
      entries.unshift({kind, url: url.href, browserStatus: details.statusCode});
      entries.sort((a, b) => Number(isManifest(b)) - Number(isManifest(a)));
      const visible = entries.slice(0, limit);
      if (!visible.some(entry => entry.url === url.href)) return;
      await extensionApi.storage.session.set({[key]: visible});
      await extensionApi.action.setBadgeText({tabId, text: String(visible.length)});
      if (visible.length === 1) await extensionApi.action.setBadgeBackgroundColor({tabId, color: "#15624a"});
    } finally {
      pending.delete(url.href);
      if (!pending.size && pendingByTab.get(tabId) === pending) pendingByTab.delete(tabId);
    }
  });
}, {urls: permission.origins}, ["responseHeaders"]);

extensionApi.tabs.onUpdated.addListener((tabId, change) => {
  if (change.status === "loading") {
    pendingByTab.delete(tabId);
    enqueue(async () => {
      await extensionApi.storage.session.remove([`tab:${tabId}`, `inspection:${tabId}`]);
      await extensionApi.action.setBadgeText({tabId, text: ""});
    });
  }
});
extensionApi.tabs.onRemoved.addListener(tabId => {
  pendingByTab.delete(tabId);
  enqueue(() => extensionApi.storage.session.remove([`tab:${tabId}`, `inspection:${tabId}`]));
});

extensionApi.permissions.onRemoved.addListener(() => enqueue(async () => {
  if (await extensionApi.permissions.contains(permission)) return;
  await extensionApi.storage.session.clear();
  await extensionApi.action.setBadgeText({text: ""});
  const tabs = await extensionApi.tabs.query({});
  await Promise.allSettled(tabs.map(({id}) => extensionApi.action.setBadgeText({tabId: id, text: ""})));
}));
