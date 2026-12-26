import {call, extensionApi, HelperConnectionError, languageName, SourceAccessError, timeLabel, trackPicker} from "./tracks.js";
import {playlistHints, playlistNameHint, sourcePriority} from "./playlist-hints.js";
import {playerEntry, readPlayerSources} from "./player.js";
import {cachedPlan, rememberPlan} from "./inspection-cache.js";

const permission = {origins: ["http://*/*", "https://*/*"]};
const source = new URLSearchParams(location.search).get("tab");
const expanded = source !== null;
document.body.classList.toggle("expanded", expanded);

async function sourceTab() {
  if (!expanded) {
    const [active] = await extensionApi.tabs.query({active: true, currentWindow: true});
    return active;
  }
  if (/^\d+$/.test(source)) return extensionApi.tabs.get(Number(source)).catch(() => null);
  return null;
}

const tab = await sourceTab();
const key = `tab:${tab?.id}`;
const cacheKey = `inspection:${tab?.id}`;
const detection = document.querySelector("#detection");
const status = document.querySelector("#detection-status");
const playerDetails = document.querySelector("#player-details");
const streams = document.querySelector("#streams");
const template = document.querySelector("#stream-card");
const expandView = document.querySelector("#expand-view");
const relatedButton = document.querySelector("#related");
const permissionFeedback = document.querySelector("#permission-feedback");
const helperSetup = document.querySelector("#helper-setup");
const helperStatus = document.querySelector("#helper-status");
const helperRetry = document.querySelector("#helper-retry");
const cards = new Map();
const playerSources = new Map();
const waiting = new Set();
const MAX_INSPECTIONS = 2;
const MAX_STREAMS = 20;
const PLAYER_SCAN_INTERVAL = 2000;

let enabled;
let renderRequest = 0;
let scanRequest = 0;
let scanning = false;
let inspecting = 0;
let showRelated = false;
let helperReady = false;
let playerPlayback = [];
let inspections = [];

if (!expanded && tab?.id != null) {
  expandView.href = `popup.html?tab=${tab.id}`;
  expandView.hidden = false;
}

function isManifest(entry) {
  return entry.kind === "HLS" || entry.kind === "DASH";
}

async function scanPlayer() {
  if (!enabled || tab?.id == null || document.hidden || scanning) return;
  const request = ++scanRequest;
  scanning = true;
  let frames;
  try {
    const scan = allFrames => extensionApi.scripting.executeScript({
      target: {tabId: tab.id, allFrames}, func: readPlayerSources,
    });
    frames = await scan(true).catch(() => scan(false));
  } catch {
    return;
  } finally {
    scanning = false;
  }
  if (!enabled || request !== scanRequest) return;
  playerSources.clear();
  const playback = new Set();
  const playing = new Set();
  for (const frame of frames) {
    for (const source of frame.result ?? []) {
      if (source.width && source.height) {
        const language = languageName(source.audioLanguage);
        const label = [`${source.width} × ${source.height}`, source.duration && timeLabel(source.duration),
          language && `${language} audio`].filter(Boolean).join(" · ");
        playback.add(label);
        if (source.playing) playing.add(label);
      }
      const entry = playerEntry(source);
      if (!entry) continue;
      const previous = playerSources.get(entry.url);
      if (!previous || sourcePriority(entry) < sourcePriority(previous)) playerSources.set(entry.url, entry);
    }
  }
  playerPlayback = [...(playing.size ? playing : playback)].slice(0, 3);
  await render();
}

function mergeSources(observed) {
  const combined = new Map(observed.map(entry => [entry.url, entry]));
  for (const player of playerSources.values()) {
    const network = combined.get(player.url);
    combined.set(player.url, {
      ...network, ...player,
      kind: network && (isManifest(network) || player.kind === "Video") ? network.kind : player.kind,
    });
  }
  return [...combined.values()].sort((a, b) => sourcePriority(a) - sourcePriority(b)).slice(0, MAX_STREAMS);
}

function directPreview(entry, title) {
  return {kind: "direct", title, video: [withPlayerResolution(entry, {id: "", label: "Original quality"})],
    audio: [], subtitles: []};
}

function withPlayerResolution(entry, video) {
  return {...video, width: video.width || entry.width, height: video.height || entry.height};
}

function streamKind(entry, plan) {
  if (plan.kind === "live") return "Live HLS";
  if (plan.kind === "hls") return plan.mediaPlaylist ? "HLS rendition" : "HLS master";
  return entry.kind;
}

function showHelperProblem(message, needsRegistration) {
  helperReady = false;
  helperStatus.textContent = message;
  helperSetup.hidden = false;
  document.querySelector("#helper-install").hidden = !needsRegistration;
  for (const card of cards.values()) {
    card.submit.disabled = true;
    if (waiting.has(card)) card.feedback.textContent = "";
  }
}

async function checkHelper() {
  helperRetry.disabled = true;
  try {
    const [result, cached] = await Promise.all([
      call("status", {}, 4000), extensionApi.storage.session.get(cacheKey).catch(() => ({})),
    ]);
    inspections = cached[cacheKey] ?? [];
    if (result.missing.length) {
      showHelperProblem(`Install ${result.missing.join(", ")} on this computer.`, false);
      return;
    }
    helperReady = true;
    helperSetup.hidden = true;
    for (const card of cards.values()) card.submit.disabled = Boolean(card.submitting);
    inspectVisible();
  } catch (error) {
    showHelperProblem(error.message, error instanceof HelperConnectionError);
  } finally {
    helperRetry.disabled = false;
  }
}

const runtime = extensionApi.runtime;
document.querySelector("#helper-commands").textContent = runtime.getURL("").startsWith("moz-extension:")
  ? "python3 install.py --browser firefox"
  : [`python3 install.py ${runtime.id} --browser codex`,
    `python3 install.py ${runtime.id} --browser chrome`].join("\n");
helperRetry.addEventListener("click", () => void checkHelper());

function inspectVisible() {
  while (helperReady && inspecting < MAX_INSPECTIONS && waiting.size) {
    const card = [...waiting].sort((a, b) => sourcePriority(a.entry) - sourcePriority(b.entry))[0];
    waiting.delete(card);
    if (card.node.hidden) observer.observe(card.node);
    else void inspect(card);
  }
}

function schedule(card) {
  waiting.add(card);
  inspectVisible();
}

async function inspect(card) {
  inspecting++;
  card.retry.hidden = true;
  card.fetchStatus.hidden = true;
  card.feedback.classList.remove("feedback-error");
  card.feedback.textContent = "Reading stream details…";
  try {
    const url = card.entry.url;
    const cached = cachedPlan(inspections, url);
    const plan = cached ?? await call("inspect", {url}, card.direct ? 25_000 : 100_000);
    if (cards.get(card.entry.url) !== card) return;
    if (!cached && plan.kind !== "live") {
      inspections = rememberPlan(inspections, url, plan);
      void extensionApi.storage.session.set({[cacheKey]: inspections}).catch(() => {});
    }
    card.related = (plan.related ?? []).map(url => new URL(url).href);
    card.type.textContent = streamKind(card.entry, plan);
    const displayPlan = card.direct && plan.kind === "direct" && plan.video.length
      ? {...plan, video: [withPlayerResolution(card.entry, plan.video[0]), ...plan.video.slice(1)]} : plan;
    card.inspected = true;
    card.picker.show(displayPlan, {keepTitle: card.direct});
    if (!card.submit.disabled) card.submit.textContent = plan.kind === "live" ? "Record live" : "Download";
    card.feedback.textContent = "";
    renderRelated();
  } catch (error) {
    if (cards.get(card.entry.url) !== card) return;
    if (error instanceof HelperConnectionError) {
      waiting.add(card);
      showHelperProblem(error.message, true);
    } else if (error instanceof SourceAccessError) {
      const browserResponse = card.entry.browserStatus ? `Captured in browser · HTTP ${card.entry.browserStatus}`
        : "Detected in browser";
      card.fetchStatus.textContent = browserResponse;
      card.fetchStatus.hidden = false;
      card.feedback.textContent = error.message;
      card.feedback.classList.add("feedback-error");
      card.retry.hidden = false;
    } else {
      card.feedback.textContent = error.message;
      card.feedback.classList.add("feedback-error");
      card.retry.hidden = false;
    }
  } finally {
    inspecting--;
    inspectVisible();
  }
}

function renderRelated() {
  const related = new Set();
  for (const card of cards.values()) {
    for (const url of card.related ?? card.hint?.related ?? []) related.add(url);
    const hint = card.node.querySelector("[data-playlist-hint]");
    const text = card.hint?.text || playlistNameHint(card.entry);
    hint.textContent = !card.inspected && text ? `From playlist name · ${text}` : "";
    hint.hidden = !hint.textContent;
  }
  let count = 0;
  for (const card of cards.values()) {
    const isRelated = !card.related?.length && !card.hint && related.has(card.entry.url);
    card.node.hidden = isRelated && !showRelated;
    if (isRelated) count++;
  }
  relatedButton.hidden = !count;
  if (!count) showRelated = false;
  relatedButton.setAttribute("aria-expanded", String(showRelated));
  relatedButton.textContent = showRelated ? "Hide related playlists" : `Show related playlists (${count})`;
}

relatedButton.addEventListener("click", () => {
  showRelated = !showRelated;
  renderRelated();
});

const observer = new IntersectionObserver(items => {
  for (const item of items) {
    if (!item.isIntersecting) continue;
    observer.unobserve(item.target);
    const card = cards.get(item.target.dataset.url);
    if (card?.node === item.target) schedule(card);
  }
}, {rootMargin: "90px 0px"});

function createCard(entry) {
  const node = template.content.firstElementChild.cloneNode(true);
  const url = new URL(entry.url);
  const name = node.querySelector("[data-name]");
  const host = node.querySelector("[data-host]");
  const form = node.querySelector("form");
  const card = {
    entry, node, form, picker: trackPicker(form, node.querySelector("[data-source-details]")), type: node.querySelector("[data-kind]"),
    feedback: node.querySelector("[data-status]"), retry: node.querySelector("[data-retry]"),
    fetchStatus: node.querySelector("[data-fetch-status]"),
    downloadStatus: node.querySelector("[data-download-status]"), direct: !isManifest(entry),
    submit: form.querySelector('button[type="submit"]'),
  };
  node.dataset.url = entry.url;
  name.title = name.textContent = entry.name || url.pathname.split("/").filter(Boolean).at(-1) || url.hostname;
  host.title = host.textContent = url.host;
  card.type.textContent = entry.kind;
  if (card.direct) {
    card.picker.show(directPreview(entry, entry.name || name.textContent.replace(/\.[^.]+$/, "")));
    card.submit.textContent = "Download";
  }
  card.submit.disabled = !helperReady;
  card.retry.addEventListener("click", () => {
    card.retry.hidden = true;
    schedule(card);
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (form.hidden || card.submit.disabled) return;
    card.submitting = true;
    card.submit.disabled = true;
    const label = card.submit.textContent;
    card.submit.textContent = "Starting…";
    card.downloadStatus.textContent = "";
    card.downloadStatus.classList.remove("feedback-error");
    try {
      const job = await call("start", {url: entry.url, ...card.picker.selection()});
      card.downloadStatus.textContent = job.kind === "live" ? "Recording started. See dashboard for progress."
        : "Download started. See dashboard for progress.";
    } catch (error) {
      if (error instanceof HelperConnectionError) showHelperProblem(error.message, true);
      else {
        card.downloadStatus.textContent = error.message;
        card.downloadStatus.classList.add("feedback-error");
      }
    } finally {
      card.submitting = false;
      card.submit.textContent = label;
      card.submit.disabled = !helperReady;
    }
  });
  return card;
}

async function render() {
  const request = ++renderRequest;
  const [permissionGranted, stored] = await Promise.all([
    extensionApi.permissions.contains(permission), extensionApi.storage.session.get(key),
  ]);
  if (request !== renderRequest) return;
  enabled = permissionGranted;
  const entries = enabled ? mergeSources(stored[key] ?? []) : [];
  const hints = playlistHints(entries);
  entries.sort((a, b) => Number(hints.has(b.url)) - Number(hints.has(a.url)));
  const visible = new Set(entries.map(entry => entry.url));
  for (const [url, card] of cards) {
    if (visible.has(url)) continue;
    observer.unobserve(card.node);
    waiting.delete(card);
    card.node.remove();
    cards.delete(url);
  }
  detection.textContent = enabled ? "Disable detection" : "Enable detection";
  detection.hidden = false;
  status.hidden = Boolean(entries.length);
  status.textContent = expanded && !tab ? "The source tab has closed."
    : enabled ? "Watching this tab for video. Results update as playback starts." : "Allow site access to detect playing videos.";
  playerDetails.hidden = !enabled || !playerPlayback.length;
  playerDetails.textContent = playerDetails.hidden ? "" : `Player reports · ${playerPlayback.join(" / ")}`;
  streams.hidden = !entries.length;
  let next = null;
  for (const entry of entries.reverse()) {
    let card = cards.get(entry.url);
    if (card && card.direct === isManifest(entry)) {
      observer.unobserve(card.node);
      waiting.delete(card);
      card.node.remove();
      cards.delete(entry.url);
      card = undefined;
    }
    if (!card) {
      card = createCard(entry);
      cards.set(entry.url, card);
      streams.insertBefore(card.node, next);
      observer.observe(card.node);
    } else {
      if (entry.name) {
        const name = card.node.querySelector("[data-name]");
        name.title = name.textContent = entry.name;
      }
      if (card.direct && !card.inspected && entry.height && entry.height !== card.entry.height) {
        card.picker.show(directPreview(entry), {keepTitle: true});
        if (!card.submit.disabled) card.submit.textContent = "Download";
      }
      card.entry = entry;
      if (card.node.nextElementSibling !== next) streams.insertBefore(card.node, next);
    }
    card.hint = hints.get(entry.url);
    next = card.node;
  }
  renderRelated();
}

detection.addEventListener("click", async () => {
  detection.disabled = true;
  permissionFeedback.textContent = "";
  try {
    if (enabled) {
      if (await extensionApi.permissions.remove(permission)) {
        scanRequest++;
        playerSources.clear();
        playerPlayback = [];
      }
    } else await extensionApi.permissions.request(permission);
    await render();
    if (enabled) void scanPlayer();
  } catch (error) {
    permissionFeedback.textContent = error.message;
  } finally {
    detection.disabled = false;
  }
});
extensionApi.permissions.onAdded.addListener(() => void render().then(scanPlayer));
extensionApi.permissions.onRemoved.addListener(() => {
  scanRequest++;
  playerSources.clear();
  playerPlayback = [];
  void render();
});
extensionApi.tabs.onUpdated.addListener((id, change) => {
  if (id !== tab?.id) return;
  if (change.status === "loading") {
    scanRequest++;
    playerSources.clear();
    playerPlayback = [];
    inspections = [];
    void render();
  } else if (change.status === "complete") void scanPlayer();
});
extensionApi.storage.onChanged.addListener((changes, area) => {
  if (area === "session" && key in changes) {
    if (!changes[key].newValue) {
      playerSources.clear();
      playerPlayback = [];
    }
    void render();
  }
  if (area === "session" && cacheKey in changes && !changes[cacheKey].newValue) inspections = [];
});
await render();
void checkHelper();
void scanPlayer();
document.addEventListener("visibilitychange", () => void scanPlayer());
setInterval(() => void scanPlayer(), PLAYER_SCAN_INTERVAL);
