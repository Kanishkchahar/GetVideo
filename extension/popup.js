import {call, extensionApi, trackPicker} from "./tracks.js";

const permission = {origins: ["http://*/*", "https://*/*"]};
const [tab] = await extensionApi.tabs.query({active: true, currentWindow: true});
const key = `tab:${tab?.id}`;
const button = document.querySelector("#detection");
const status = document.querySelector("#detection-status");
const stream = document.querySelector("#stream");
const panel = document.querySelector("#picker-panel");
const feedback = document.querySelector("#popup-feedback");
const retry = document.querySelector("#retry");
const form = document.querySelector("#popup-download");
const submit = form.querySelector('button[type="submit"]');
const picker = trackPicker(form);

let enabled;
let current;
let inspection = 0;
let renderRequest = 0;
let starting = false;

function isPlaylist(entry) {
  return ["HLS", "DASH"].includes(entry.kind);
}

function streamLabel(entry) {
  const url = new URL(entry.url);
  const filename = url.pathname.split("/").at(-1);
  return `${entry.kind} · ${filename || url.hostname}`;
}

async function render() {
  const request = ++renderRequest;
  const [permissionGranted, stored] = await Promise.all([
    extensionApi.permissions.contains(permission), extensionApi.storage.session.get(key),
  ]);
  if (request !== renderRequest || starting) return;
  enabled = permissionGranted;
  const entries = stored[key] ?? [];
  const ordered = [...entries].sort((a, b) => Number(isPlaylist(b)) - Number(isPlaylist(a)));
  button.textContent = enabled ? "Disable stream detection" : "Enable stream detection";
  button.hidden = false;
  status.hidden = Boolean(entries.length);
  status.textContent = enabled ? "Play a video to detect its media link." : "Allow site access to detect playing videos.";
  panel.hidden = !entries.length;
  stream.replaceChildren(...ordered.map(entry => new Option(streamLabel(entry), entry.url)));
  stream.disabled = ordered.length < 2;
  const next = ordered.find(entry => entry.url === current)?.url ?? ordered[0]?.url;
  if (next) stream.value = next;
  if (next !== current) {
    const hls = ordered[0]?.kind === "HLS" ? ordered.filter(entry => entry.kind === "HLS") : [];
    void inspectStream(next, hls.slice(0, 4).map(entry => entry.url));
  }
}

async function inspectStream(url, alternatives = []) {
  current = url;
  const request = ++inspection;
  picker.hide();
  retry.hidden = true;
  if (!url) {
    feedback.textContent = "";
    return;
  }
  feedback.textContent = "Reading resolution, audio and subtitles…";
  try {
    const selected = alternatives.length > 1
      ? await call("inspect-detected", {urls: alternatives})
      : {url, plan: await call("inspect", {url})};
    if (request !== inspection) return;
    current = stream.value = selected.url;
    picker.show(selected.plan);
    feedback.textContent = selected.plan.mediaPlaylist
      ? "This link contains one HLS rendition. The master playlist lists any other available tracks."
      : "";
  } catch (error) {
    if (request !== inspection) return;
    feedback.textContent = error.message;
    retry.textContent = "Retry inspection";
    retry.hidden = false;
  }
}

stream.addEventListener("change", () => void inspectStream(stream.value));
retry.addEventListener("click", () => void inspectStream(current));

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (starting || form.hidden) return;
  starting = true;
  submit.disabled = stream.disabled = button.disabled = true;
  feedback.textContent = "";
  try {
    const job = await call("start", {url: current, ...picker.selection()});
    picker.hide();
    feedback.textContent = job.kind === "live" ? "Recording started. See the dashboard for progress." :
      "Download started. See the dashboard for progress.";
    retry.textContent = "Show track options";
    retry.hidden = false;
  } catch (error) {
    feedback.textContent = error.message;
  } finally {
    starting = false;
    submit.disabled = button.disabled = false;
    await render();
  }
});

button.addEventListener("click", async () => {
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
