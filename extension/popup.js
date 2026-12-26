import {call, extensionApi, trackPicker} from "./tracks.js";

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
const detection = document.querySelector("#detection");
const status = document.querySelector("#detection-status");
const streams = document.querySelector("#streams");
const template = document.querySelector("#stream-card");
const expandView = document.querySelector("#expand-view");
const cards = new Map();
const waiting = new Set();
const MAX_INSPECTIONS = 2;

let enabled;
let renderRequest = 0;
let inspecting = 0;

if (!expanded && tab?.id != null) {
  expandView.href = `popup.html?tab=${tab.id}`;
  expandView.hidden = false;
}

function priority(entry) {
  return entry.kind === "HLS" || entry.kind === "DASH" ? 0 : 1;
}

function streamKind(entry, plan) {
  if (plan.kind === "live") return "Live HLS";
  if (plan.kind === "hls") return plan.mediaPlaylist ? "HLS rendition" : "HLS master";
  return entry.kind;
}

function inspectVisible() {
  while (inspecting < MAX_INSPECTIONS && waiting.size) {
    const card = waiting.values().next().value;
    waiting.delete(card);
    void inspect(card);
  }
}

function schedule(card) {
  waiting.add(card);
  inspectVisible();
}

async function inspect(card) {
  inspecting++;
  card.retry.hidden = true;
  card.feedback.textContent = "Reading stream details…";
  try {
    const plan = await call("inspect", {url: card.entry.url});
    if (cards.get(card.entry.url) !== card) return;
    card.type.textContent = streamKind(card.entry, plan);
    card.picker.show(plan);
    card.submit.textContent = plan.kind === "live" ? "Record live" : "Download";
    card.feedback.textContent = plan.mediaPlaylist ? "Single HLS rendition" : "";
  } catch (error) {
    if (cards.get(card.entry.url) !== card) return;
    card.feedback.textContent = error.message;
    card.retry.hidden = false;
  } finally {
    inspecting--;
    inspectVisible();
  }
}

const observer = new IntersectionObserver(items => {
  for (const item of items) {
    if (!item.isIntersecting) continue;
    observer.unobserve(item.target);
    const card = cards.get(item.target.dataset.url);
    if (card?.node === item.target) schedule(card);
  }
}, {root: expanded ? null : streams, rootMargin: "90px 0px"});

function createCard(entry) {
  const node = template.content.firstElementChild.cloneNode(true);
  const url = new URL(entry.url);
  const name = node.querySelector("[data-name]");
  const host = node.querySelector("[data-host]");
  const form = node.querySelector("form");
  const card = {
    entry, node, form, picker: trackPicker(form), type: node.querySelector("[data-kind]"),
    feedback: node.querySelector("[data-status]"), retry: node.querySelector("[data-retry]"),
    submit: form.querySelector('button[type="submit"]'),
  };
  node.dataset.url = entry.url;
  name.title = name.textContent = url.pathname.split("/").filter(Boolean).at(-1) || url.hostname;
  host.title = host.textContent = url.host;
  card.type.textContent = entry.kind;
  card.feedback.textContent = "Waiting to read stream details…";
  card.retry.addEventListener("click", () => {
    card.retry.hidden = true;
    schedule(card);
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (card.submit.disabled) return;
    card.submit.disabled = true;
    card.feedback.textContent = "";
    try {
      const job = await call("start", {url: entry.url, ...card.picker.selection()});
      card.feedback.textContent = job.kind === "live" ? "Recording started. See dashboard for progress."
        : "Download started. See dashboard for progress.";
    } catch (error) {
      card.feedback.textContent = error.message;
    } finally {
      card.submit.disabled = false;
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
  const entries = stored[key] ?? [];
  const visible = new Set(entries.map(entry => entry.url));
  for (const [url, card] of cards) {
    if (visible.has(url)) continue;
    observer.unobserve(card.node);
    waiting.delete(card);
    card.node.remove();
    cards.delete(url);
  }
  detection.textContent = enabled ? "Disable stream detection" : "Enable stream detection";
  detection.hidden = false;
  status.hidden = Boolean(entries.length);
  status.textContent = expanded && !tab ? "The source tab has closed."
    : enabled ? "Play a video to detect its media link." : "Allow site access to detect playing videos.";
  streams.hidden = !entries.length;
  for (const entry of [...entries].sort((a, b) => priority(a) - priority(b))) {
    if (cards.has(entry.url)) continue;
    const card = createCard(entry);
    cards.set(entry.url, card);
    streams.append(card.node);
    observer.observe(card.node);
  }
}

detection.addEventListener("click", async () => {
  if (enabled) {
    await extensionApi.permissions.remove(permission);
    await extensionApi.storage.session.clear();
    if (tab?.id != null) await extensionApi.action.setBadgeText({tabId: tab.id, text: ""});
  } else {
    await extensionApi.permissions.request(permission);
  }
  await render();
});
extensionApi.storage.onChanged.addListener((changes, area) => {
  if (area === "session" && key in changes) void render();
});
await render();
