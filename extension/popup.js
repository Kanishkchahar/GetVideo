const extensionApi = globalThis.browser ?? globalThis.chrome;
const permission = {origins: ["http://*/*", "https://*/*"]};
const [tab] = await extensionApi.tabs.query({active: true, currentWindow: true});
const key = `tab:${tab?.id}`;
const button = document.querySelector("#detection");
const status = document.querySelector("#detection-status");
const list = document.querySelector("#detected");

let enabled;

async function render() {
  enabled = await extensionApi.permissions.contains(permission);
  const entries = enabled ? (await extensionApi.storage.session.get(key))[key] ?? [] : [];
  button.textContent = enabled ? "Disable stream detection" : "Enable stream detection";
  status.textContent = enabled
    ? entries.length ? "Streams on this tab" : "Play a video to detect its media link."
    : "Allow site access to detect streams as you play them.";
  list.replaceChildren(...entries.map(entry => {
    const link = document.createElement("a");
    const url = new URL(entry.url);
    const label = url.pathname.split("/").at(-1);
    link.textContent = `${entry.kind} · ${label || url.hostname}`;
    link.href = "dashboard.html#" + encodeURIComponent(entry.url);
    link.target = "_blank";
    const row = document.createElement("li");
    row.append(link);
    return row;
  }));
}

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
