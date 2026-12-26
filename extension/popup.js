import {call, extensionApi, trackPicker} from "./tracks.js";

const permission = {origins: ["http://*/*", "https://*/*"]};
const [tab] = await extensionApi.tabs.query({active: true, currentWindow: true});
const key = `tab:${tab?.id}`;
const button = document.querySelector("#detection");
const status = document.querySelector("#detection-status");
const list = document.querySelector("#detected");
const panel = document.querySelector("#picker-panel");
const back = document.querySelector("#back");
const feedback = document.querySelector("#popup-feedback");
const form = document.querySelector("#popup-download");
const picker = trackPicker(form);

let enabled;
let current;

async function render() {
  enabled = await extensionApi.permissions.contains(permission);
  const entries = (await extensionApi.storage.session.get(key))[key] ?? [];
  button.textContent = enabled ? "Disable stream detection" : "Enable stream detection";
  status.textContent = entries.length ? "Streams on this tab" : enabled
    ? "Play a video to detect its media link."
    : "Allow site access to detect streams as you play them.";
  list.replaceChildren(...entries.map(entry => {
    const select = document.createElement("button");
    const url = new URL(entry.url);
    const label = url.pathname.split("/").at(-1);
    select.type = "button";
    select.className = "stream-button";
    const name = document.createElement("strong");
    name.textContent = label || url.hostname;
    const type = document.createElement("span");
    type.textContent = `${entry.kind} · Choose tracks`;
    select.append(name, type);
    select.addEventListener("click", () => inspectStream(entry.url));
    const row = document.createElement("li");
    row.append(select);
    return row;
  }));
}

async function inspectStream(url) {
  current = url;
  panel.hidden = false;
  list.hidden = status.hidden = button.hidden = true;
  picker.hide();
  feedback.textContent = "Inspecting stream…";
  back.focus();
  try {
    const plan = await call("inspect", {url});
    if (current !== url) return;
    picker.show(plan);
    feedback.textContent = "";
  } catch (error) {
    if (current === url) feedback.textContent = error.message;
  }
}

back.addEventListener("click", () => {
  current = null;
  panel.hidden = true;
  list.hidden = status.hidden = button.hidden = false;
  picker.hide();
  list.querySelector("button")?.focus();
});

form.addEventListener("submit", async event => {
  event.preventDefault();
  const source = current;
  const submit = form.querySelector('button[type="submit"]');
  submit.disabled = back.disabled = true;
  feedback.textContent = "";
  try {
    const job = await call("start", {url: source, ...picker.selection()});
    picker.hide();
    feedback.textContent = job.kind === "live" ? "Recording started. See the dashboard for progress." :
      "Download started. See the dashboard for progress.";
  } catch (error) {
    feedback.textContent = error.message;
  } finally {
    submit.disabled = back.disabled = false;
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
