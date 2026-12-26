import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import test from "node:test";
import {runInNewContext} from "node:vm";
import {playerEntry, readPlayerSources} from "../extension/player.js";
import {cachedPlan, rememberPlan} from "../extension/inspection-cache.js";

const detectionCode = await readFile(new URL("../extension/detect.js", import.meta.url), "utf8");

test("detects manifests and standalone media, preserves signed URLs, and clears tab results", async () => {
  const storage = new Map();
  const badges = new Map();
  let enabled = true;
  let permissionChecks = 0;
  const capture = callback => ({addListener: listener => callback(listener)});
  let observe, update, removePermission;
  const context = {
    URL, console,
    chrome: {
      permissions: {
        contains: async () => { permissionChecks++; return enabled; },
        onRemoved: capture(listener => { removePermission = listener; }),
      },
      webRequest: {onHeadersReceived: capture(listener => { observe = listener; })},
      storage: {session: {
        get: async key => ({[key]: storage.get(key)}),
        set: async values => { for (const [key, value] of Object.entries(values)) storage.set(key, value); },
        clear: async () => storage.clear(),
        remove: async keys => { for (const key of [keys].flat()) storage.delete(key); },
      }},
      action: {
        setBadgeText: async ({tabId, text}) => badges.set(tabId, text),
        setBadgeBackgroundColor: async () => {},
      },
      tabs: {
        query: async () => [{id: 4}],
        onUpdated: capture(listener => { update = listener; }),
        onRemoved: capture(() => {}),
      },
    },
  };
  runInNewContext(detectionCode, context);
  const response = (path, mime, overrides = {}) => observe({
    url: `https://example.test/${path}`, tabId: 4, type: "xmlhttprequest", method: "GET", statusCode: 200,
    responseHeaders: [{name: "Content-Type", value: mime}], ...overrides,
  });
  const flush = () => runInNewContext("changes", context);
  response("movie.mp4", "video/mp4", {type: "media", statusCode: 206});
  response("segment.m4s", "video/mp4");
  response("adaptive-part.mp4", "video/mp4");
  response("transport.mp4", "video/mp2t", {type: "media"});
  response("not-a-playlist.m3u8", "text/html");
  response("error.m3u8", "application/vnd.apple.mpegurl", {statusCode: 403});
  response("source?token=abc%2Fdef#one", "application/mpegurl; charset=utf-8");
  response("source?token=abc%2Fdef#two", "application/mpegurl");
  response("video.mpd?token=xyz", "text/plain");
  response("file", "video/webm", {responseHeaders: [
    {name: "Content-Type", value: "video/webm"}, {name: "Content-Disposition", value: 'attachment; filename="file.webm"'},
  ]});
  await flush();
  assert.deepEqual(Array.from(storage.get("tab:4"), ({kind, url}) => [kind, new URL(url).pathname + new URL(url).search]), [
    ["DASH", "/video.mpd?token=xyz"], ["HLS", "/source?token=abc%2Fdef"], ["WebM", "/file"], ["MP4", "/movie.mp4"],
  ]);
  assert.equal(badges.get(4), "4");
  assert.equal(permissionChecks, 4);
  storage.set("inspection:4", []);
  update(4, {status: "loading"});
  await flush();
  assert.equal(storage.has("tab:4"), false);
  assert.equal(storage.has("inspection:4"), false);
  assert.equal(badges.get(4), "");

  response("movie.webm", "video/webm", {type: "media"});
  await flush();
  enabled = false;
  removePermission();
  response("another.mpd", "application/dash+xml");
  await flush();
  assert.equal(storage.size, 0);
  assert.equal(badges.get(4), "");
});

test("reuses only recent results for the exact URL and leaves live streams uncached", () => {
  const url = "https://example.test/master.m3u8?token=current";
  const plan = {kind: "hls", video: [{id: "720p"}]};
  const entries = rememberPlan([], url, plan, 1000);
  assert.equal(cachedPlan(entries, url, 2000), plan);
  assert.equal(cachedPlan(entries, url.replace("current", "old"), 2000), undefined);
  assert.equal(cachedPlan(entries, url, 31_000), undefined);
  assert.equal(rememberPlan(entries, url, {kind: "live"}, 2000), entries);
});

test("reads dimensions from direct and blob players without treating a blob as a download URL", () => {
  const url = "https://example.test/video?signature=a%2Fb#part";
  const player = {
    currentSrc: url, videoWidth: 1280, videoHeight: 720, paused: false, ended: false,
    querySelectorAll: () => [{src: url, type: "video/mp4"}],
    getAttribute: name => name === "aria-label" ? "Practice video" : "",
  };
  const document = {querySelectorAll: () => [player, {...player, currentSrc: "blob:https://example.test/id"},
    {...player, error: true}]};
  const performance = {getEntriesByType: () => [
    {name: "https://example.test/hls/main.m3u8?token=1", initiatorType: "fetch", responseStatus: 200},
    {name: "https://example.test/dash/source.mpd", initiatorType: "xmlhttprequest", responseStatus: 0},
    ...Array.from({length: 25}, () => ({name: "https://example.test/live/index.m3u8",
      initiatorType: "fetch", responseStatus: 200})),
    {name: "https://example.test/rejected.m3u8", initiatorType: "fetch", responseStatus: 403},
    {name: "https://example.test/segment.m4s", initiatorType: "fetch", responseStatus: 200},
  ]};
  const sources = runInNewContext(`(${readPlayerSources.toString()})()`, {document, performance});
  assert.equal(sources.length, 5);
  assert.equal(sources[1].height, 720);
  assert.equal(playerEntry(sources[1]), undefined);
  assert.deepEqual(playerEntry(sources[0]), {
    url: "https://example.test/video?signature=a%2Fb", kind: "MP4", player: true, playing: true,
    name: "Practice video", width: 1280, height: 720,
  });
  assert.equal(playerEntry({...sources[0], mime: "application/x-mpegurl; charset=utf-8"}).kind, "HLS");
  assert.equal(playerEntry(sources[3]).kind, "DASH");
  assert.equal(playerEntry(sources[4]).browserStatus, 200);
});

test("groups clearly labeled renditions under one nearby playlist and keeps ambiguous results separate", async () => {
  const {playlistHints, playlistNameHint, sourcePriority} = await import("../extension/playlist-hints.js");
  const root = "https://example.test/movie/";
  const names = ["audio_hindi.m3u8", "video_2160.m3u8", "subtitles_en.m3u8", "index.m3u8"];
  const entries = names.map(name => ({url: root + name, kind: "HLS"}));
  const hints = playlistHints(entries);
  assert.deepEqual(hints.get(root + "index.m3u8"), {
    related: names.slice(0, 3).map(name => root + name),
    text: "Hindi audio · 2160p · English subtitles",
  });
  assert.equal(playlistHints([...entries, {url: root + "master.m3u8", kind: "HLS"}]).size, 0);
  assert.equal(playlistNameHint({url: root + "index-s2160p-v1-a1.m3u8", kind: "HLS"}), "2160p");
  assert.equal(playlistNameHint({url: root + "index-s1080p-v1-a1.m3u8", kind: "HLS"}), "1080p");
  assert.ok(sourcePriority(entries[3]) < sourcePriority(entries[0]));
  assert.ok(sourcePriority(entries[3]) < sourcePriority({url: root + "opaque.m3u8", kind: "HLS"}));
});

class Select extends EventTarget {
  value = "";
  replaceChildren(...options) {
    this.options = options;
    this.value = options[0]?.value ?? "";
  }
}

globalThis.chrome = {runtime: {}};
const {call, SourceAccessError, trackPicker} = await import("../extension/tracks.js");

test("slow metadata requests time out and a fresh inspection can succeed", async () => {
  globalThis.chrome.runtime.sendNativeMessage = () => new Promise(() => {});
  await assert.rejects(call("inspect", {url: "https://example.test/movie.mp4"}, 10), /took too long/);
  globalThis.chrome.runtime.sendNativeMessage = async () => ({ok: true, data: {kind: "direct"}});
  assert.deepEqual(await call("inspect", {}, 100), {kind: "direct"});
});

test("a helper HTTP denial carries its status to the popup", async () => {
  globalThis.chrome.runtime.sendNativeMessage = async () => ({
    ok: false, error: "Source denied access.", httpStatus: 403,
  });
  await assert.rejects(call("inspect"), error => error instanceof SourceAccessError && error.status === 403);
});

test("track picker keeps compatible selections and submits the selected track IDs", async () => {
  globalThis.Option = class {
    constructor(text, value) {
      this.text = text;
      this.value = value;
    }
  };
  const video = new Select();
  const audio = new Select();
  const subtitle = new Select();
  const title = {value: ""};
  const submit = {};
  const details = {};
  const fields = new Map([
    ['[name="video"]', video], ['[name="audio"]', audio], ['[name="subtitle"]', subtitle],
    ['[name="title"]', title], ['button[type="submit"]', submit],
  ]);
  const form = {querySelector: key => fields.get(key)};
  const picker = trackPicker(form, details);
  const prefs = new Map();
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true, value: {getItem: name => prefs.get(name), setItem: (name, value) => prefs.set(name, value)},
  });
  const hls = {
    kind: "hls", title: "Fixture", duration: 30,
    video: [
      {id: "high", width: 1920, height: 1080, fps: 60, audioGroup: "main", subtitleGroup: "captions"},
      {id: "same-resolution", width: 1920, height: 1080, fps: 24, audioGroup: "main", subtitleGroup: "captions"},
      {id: "low", width: 640, height: 360, audioGroup: null, subtitleGroup: null},
    ],
    audio: [
      {id: "es", language: "es"},
      {id: "en", language: "en", group: "main", default: true},
      {id: "fr", language: "fr", group: "main"},
    ],
    subtitles: [{id: "caption", language: "en", group: "captions", ext: "vtt"}],
  };
  picker.show(hls);
  assert.deepEqual(video.options.map(option => option.text), ["1080p · 60 fps", "1080p · 24 fps", "360p"]);
  assert.equal(audio.value, "en");
  assert.deepEqual(audio.options.map(option => option.value), ["en", "fr"]);
  assert.equal(subtitle.options[0].text, "None");
  audio.value = "fr";
  audio.dispatchEvent(new Event("change"));
  subtitle.value = "caption";
  video.value = "same-resolution";
  video.dispatchEvent(new Event("change"));
  assert.deepEqual(picker.selection(), {video: "same-resolution", audio: "fr", subtitle: "caption", title: "Fixture"});
  assert.match(details.textContent, /1920 × 1080 · 24 fps/);

  video.value = "low";
  video.dispatchEvent(new Event("change"));
  assert.equal(audio.disabled, true);
  assert.equal(subtitle.disabled, true);
  assert.deepEqual(picker.selection(), {video: "low", audio: "", subtitle: "", title: "Fixture"});
  assert.equal(form.hidden, false);
  assert.equal(submit.textContent, "Start download");
  picker.show({...hls, audio: [{id: "french", language: "fra", group: "main"}, hls.audio[1]]});
  assert.equal(audio.value, "french");
  picker.show({...hls, audio: [hls.audio[1]]});
  assert.equal(audio.value, "en");

  picker.show({kind: "direct", title: "Original", video: [], audio: [], subtitles: []});
  assert.equal(video.options[0].text, "Original quality");
  assert.equal(video.disabled, true);
  assert.deepEqual(picker.selection(), {video: "", audio: "", subtitle: "", title: "Original"});
  title.value = "Renamed";
  submit.disabled = true;
  submit.textContent = "Starting…";
  picker.show({kind: "direct", title: "Detected", video: [{id: "", height: 720}],
    audio: [{id: "0", language: "eng"}, {id: "1", language: "spa"}],
    subtitles: [{id: "0", language: "eng"}, {id: "1", language: "spa"}]}, {keepTitle: true});
  assert.equal(video.options[0].text, "720p");
  assert.equal(picker.selection().title, "Renamed");
  assert.equal(submit.textContent, "Starting…");
  assert.deepEqual(audio.options.map(option => option.text), ["Keep all", "English", "Spanish"]);
  assert.deepEqual(subtitle.options.map(option => option.text), ["Keep all", "English", "Spanish"]);
  audio.value = "1";
  subtitle.value = "0";
  assert.deepEqual(picker.selection(), {video: "", audio: "1", subtitle: "0", title: "Renamed"});
});
