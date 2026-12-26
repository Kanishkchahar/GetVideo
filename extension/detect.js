const extensionApi = globalThis.browser ?? globalThis.chrome;
const mediaPattern = /\.(m3u8|mpd|mp4|webm)(?:$|[?#])/i;
const extensionKinds = {m3u8: "HLS", mpd: "DASH", mp4: "MP4", webm: "WebM"};
const mimeKinds = {
  "application/vnd.apple.mpegurl": "HLS",
  "application/x-mpegurl": "HLS",
  "audio/mpegurl": "HLS",
  "audio/x-mpegurl": "HLS",
  "application/dash+xml": "DASH",
  "video/mp4": "MP4",
  "video/webm": "WebM",
};
let changes = Promise.resolve();

function enqueue(change) {
  changes = changes.then(change).catch(error => console.warn("GetVideo", error.message));
}

extensionApi.webRequest.onHeadersReceived.addListener(details => {
  if (details.tabId < 0 || details.method !== "GET" || details.statusCode >= 400) return;
  const type = details.responseHeaders?.find(header => header.name.toLowerCase() === "content-type");
  const extension = details.url.match(mediaPattern)?.[1].toLowerCase();
  const kind = mimeKinds[type?.value?.split(";")[0].trim().toLowerCase()] ?? extensionKinds[extension];
  // HLS and DASH media segments can themselves carry the video/mp4 MIME type.
  if (!kind || (kind === "MP4" || kind === "WebM") && details.type !== "media") return;
  enqueue(async () => {
    const key = `tab:${details.tabId}`;
    const entries = (await extensionApi.storage.session.get(key))[key] ?? [];
    if (entries.some(entry => entry.url === details.url)) return;
    entries.unshift({kind, url: details.url});
    await extensionApi.storage.session.set({[key]: entries.slice(0, 20)});
    await extensionApi.action.setBadgeText({tabId: details.tabId, text: String(Math.min(entries.length, 20))});
    await extensionApi.action.setBadgeBackgroundColor({tabId: details.tabId, color: "#15624a"});
  });
}, {urls: ["http://*/*", "https://*/*"]}, ["responseHeaders"]);

extensionApi.tabs.onUpdated.addListener((tabId, change) => {
  if (change.status === "loading") {
    enqueue(async () => {
      await extensionApi.storage.session.remove(`tab:${tabId}`);
      await extensionApi.action.setBadgeText({tabId, text: ""});
    });
  }
});
extensionApi.tabs.onRemoved.addListener(tabId => enqueue(() => extensionApi.storage.session.remove(`tab:${tabId}`)));
