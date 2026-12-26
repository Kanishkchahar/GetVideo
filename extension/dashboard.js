import {call, trackPicker} from "./tracks.js";

const element = id => document.getElementById(id);
const inspectForm = element("inspect");
const downloadForm = element("download");
const feedback = element("feedback");
const url = element("url");
const picker = trackPicker(downloadForm);

url.addEventListener("input", () => picker.hide());
inspectForm.addEventListener("submit", async event => {
  event.preventDefault();
  const source = url.value.trim();
  const button = inspectForm.querySelector("button");
  picker.hide();
  feedback.textContent = "";
  button.disabled = true;
  button.textContent = "Inspecting…";
  try {
    const plan = await call("inspect", {url: source});
    if (url.value.trim() === source) picker.show(plan);
  } catch (error) {
    if (url.value.trim() === source) feedback.textContent = error.message;
  } finally {
    button.disabled = false;
    button.textContent = "Inspect source";
  }
});

downloadForm.addEventListener("submit", async event => {
  event.preventDefault();
  if (downloadForm.hidden) return;
  const button = element("start");
  button.disabled = true;
  feedback.textContent = "";
  try {
    await call("start", {url: url.value.trim(), ...picker.selection()});
    picker.hide();
    url.value = "";
    void refresh();
  } catch (error) {
    feedback.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

const statusLabels = {
  queued: "Queued", downloading: "Downloading", recording: "Recording", finalizing: "Finalizing",
  complete: "Saved", failed: "Failed", interrupted: "Paused",
};
const rows = new Map();
const runningActions = new Set();
let refreshing = false;
const replacementDialog = element("replace-source");
const replacementForm = replacementDialog.querySelector("form");
const replacementInput = element("replacement-url");
const replacementFeedback = replacementDialog.querySelector(".feedback");
const replacementSubmit = replacementDialog.querySelector("button[type=submit]");
const replacementCancel = replacementDialog.querySelector("button[type=button]");
let replacementJob;

replacementCancel.addEventListener("click", () => replacementDialog.close());
replacementDialog.addEventListener("cancel", event => {
  if (replacementSubmit.disabled) event.preventDefault();
});
replacementForm.addEventListener("submit", async event => {
  event.preventDefault();
  replacementFeedback.textContent = "";
  replacementSubmit.disabled = replacementCancel.disabled = true;
  replacementSubmit.textContent = "Checking playlist…";
  try {
    await call("replace-live-source", {id: replacementJob, url: replacementInput.value.trim()});
    replacementDialog.close();
    void refresh();
  } catch (error) {
    replacementFeedback.textContent = error.message;
  } finally {
    replacementSubmit.disabled = replacementCancel.disabled = false;
    replacementSubmit.textContent = "Resume recording";
  }
});

function actionButton(job, action, label) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "secondary";
  button.textContent = label;
  button.disabled = runningActions.has(job.id);
  button.addEventListener("click", async () => {
    if (action === "replace-live-source") {
      replacementJob = job.id;
      replacementForm.reset();
      replacementFeedback.textContent = "";
      replacementDialog.showModal();
      return;
    }
    runningActions.add(job.id);
    for (const control of button.parentElement.querySelectorAll("button")) control.disabled = true;
    element("job-error").textContent = "";
    try {
      await call(action, {id: job.id});
    } catch (error) {
      element("job-error").textContent = error.message;
    } finally {
      runningActions.delete(job.id);
      for (const control of button.parentElement.querySelectorAll("button")) control.disabled = false;
      void refresh();
    }
  });
  return button;
}

function renderJob(job) {
  let refs = rows.get(job.id);
  if (!refs) {
    const row = document.createElement("li");
    row.className = "job";
    const header = document.createElement("div");
    header.className = "job-header";
    const title = document.createElement("strong");
    const status = document.createElement("span");
    header.append(title, status);
    const progress = document.createElement("progress");
    progress.max = 100;
    progress.setAttribute("aria-label", "Download progress");
    const detail = document.createElement("p");
    const actions = document.createElement("div");
    actions.className = "job-actions";
    row.append(header, progress, detail, actions);
    refs = {row, title, status, progress, detail, actions};
    rows.set(job.id, refs);
  }
  refs.title.textContent = job.title;
  refs.status.textContent = statusLabels[job.status] ?? job.status;
  const percentage = parseFloat(job.progress);
  refs.progress.hidden = job.kind === "live" || !["downloading", "interrupted"].includes(job.status);
  if (Number.isFinite(percentage)) refs.progress.value = percentage;
  else refs.progress.removeAttribute("value");
  const details = [];
  if (job.kind === "live" && job.segments != null) details.push(`${job.segments} segments saved`);
  if (job.missed) details.push(`${job.missed} track segments missed`);
  if (job.detail) details.push(job.detail);
  if (job.output) details.push(job.output);
  refs.detail.textContent = details.join(" · ");
  refs.detail.hidden = !details.length;
  if (refs.lastStatus !== job.status) {
    const actions = [];
    if (job.status === "complete") actions.push(["open", "Open video"]);
    if (job.status === "recording") actions.push(["stop", "Stop and save"]);
    if (job.status === "downloading") actions.push(["pause", "Pause"]);
    if (["interrupted", "failed"].includes(job.status)) {
      actions.push(["resume", "Resume"]);
      if (job.kind === "live") {
        actions.push(["replace-live-source", "Use new link"], ["finalize", "Save recording"]);
      }
    }
    refs.actions.replaceChildren(...actions.map(([action, label]) => actionButton(job, action, label)));
    refs.actions.hidden = !actions.length;
    refs.lastStatus = job.status;
  }
  return refs.row;
}

async function refresh() {
  if (refreshing || document.hidden) return;
  refreshing = true;
  try {
    const list = await call("list");
    element("empty").hidden = list.length > 0;
    const container = element("jobs");
    // Preserve the position and keyboard focus of existing rows while progress updates.
    for (const job of [...list].reverse()) {
      const row = renderJob(job);
      if (!row.isConnected) container.prepend(row);
    }
    const visible = new Set(list.map(job => job.id));
    for (const [id, refs] of rows) {
      if (!visible.has(id)) {
        refs.row.remove();
        rows.delete(id);
      }
    }
  } catch {
    // The connection banner reports native helper failures.
  } finally {
    refreshing = false;
  }
}

async function initialize() {
  try {
    const status = await call("status");
    element("helper").textContent = status.missing.length ? "Missing " + status.missing.join(", ") : "Desktop helper connected";
    element("destination").textContent = status.output;
  } catch (error) {
    element("helper").textContent = "Desktop helper unavailable";
    feedback.textContent = error.message;
  }
  if (location.hash.length > 1) {
    try {
      url.value = decodeURIComponent(location.hash.slice(1));
      history.replaceState(null, "", location.pathname);
      inspectForm.requestSubmit();
    } catch {
      feedback.textContent = "The detected media address could not be read.";
    }
  }
  await refresh();
  setInterval(refresh, 2000);
  document.addEventListener("visibilitychange", refresh);
}

void initialize();
