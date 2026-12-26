export const extensionApi = globalThis.browser ?? globalThis.chrome;

const labels = {live: "Live HLS", hls: "HLS on demand", dash: "DASH on demand", direct: "Direct download"};
const languages = new Intl.DisplayNames(undefined, {type: "language"});
const numerals = new Intl.NumberFormat(undefined, {maximumFractionDigits: 1});

export class HelperConnectionError extends Error {}

export class SourceAccessError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

export async function call(action, args = {}, timeout) {
  if (!extensionApi.runtime.sendNativeMessage) {
    throw new HelperConnectionError("This browser does not expose native messaging to GetVideo.");
  }
  let reply;
  let timer;
  try {
    const request = extensionApi.runtime.sendNativeMessage("net.getvideo.helper", {action, ...args});
    reply = await (timeout ? Promise.race([request, new Promise((_, reject) => {
      const message = action === "status" ? "The desktop helper did not respond in time."
        : "Reading stream details took too long. Try again.";
      timer = setTimeout(() => reject(new Error(message)), timeout);
    })]) : request);
  } catch (error) {
    if (/host|connection|native messaging|message port|receiving end/i.test(error.message)) {
      throw new HelperConnectionError("Register the desktop helper for this browser using the GetVideo setup instructions.");
    }
    throw error;
  } finally {
    clearTimeout(timer);
  }
  if ([401, 403].includes(reply?.httpStatus)) throw new SourceAccessError(reply.error, reply.httpStatus);
  if (!reply?.ok) throw new Error(reply?.error || "The desktop helper did not respond.");
  return reply.data;
}

export function languageName(code) {
  if (!code || code === "und") return "";
  // Media containers often use ISO 639-2 bibliographic codes.
  const aliases = {fre: "fr", ger: "de", chi: "zh", dut: "nl", cze: "cs", gre: "el",
    rum: "ro", per: "fa", wel: "cy", baq: "eu", alb: "sq", arm: "hy", ice: "is",
    mac: "mk", mao: "mi", may: "ms", slo: "sk", tib: "bo", bur: "my"};
  try {
    return languages.of((aliases[code.toLowerCase()] ?? code).replaceAll("_", "-"));
  } catch {
    return code;
  }
}

function codecName(value) {
  const codecs = {h264: "H.264", avc1: "H.264", hevc: "HEVC", hvc1: "HEVC",
    hev1: "HEVC", vp09: "VP9", vp9: "VP9", av01: "AV1", av1: "AV1", mp4a: "AAC",
    aac: "AAC", opus: "Opus", ac3: "AC-3", "ac-3": "AC-3", ec3: "E-AC-3", "ec-3": "E-AC-3"};
  return value ? codecs[value.toLowerCase().split(".")[0]] ?? value : "";
}

function resolutionLabel(choice) {
  if (choice.height === 2160 && choice.width >= 3840) return "4K";
  if (choice.height === 4320 && choice.width >= 7680) return "8K";
  return choice.height ? `${choice.height}p` : choice.label;
}

function videoLabel(choice) {
  return [resolutionLabel(choice), choice.fps && `${numerals.format(choice.fps)} fps`, codecName(choice.codec),
    choice.bitrate && `${numerals.format(choice.bitrate)} kb/s`].filter(Boolean).join(" · ");
}

function trackLabel(choice, kind) {
  const language = languageName(choice.language);
  const name = choice.label === "Audio" || !choice.label ? "" : choice.label;
  return [
    language, name && name.toLowerCase() !== language.toLowerCase() ? name : "",
    kind === "subtitle" && choice.ext ? choice.ext.toUpperCase() : codecName(choice.codec),
    choice.channels && `${numerals.format(choice.channels)} ch`, choice.default ? "Default" : "",
  ].filter(Boolean).join(" · ") || "Language not listed";
}

function byteSize(bytes) {
  if (bytes >= 1024 ** 3) return `${numerals.format(bytes / 1024 ** 3)} GB`;
  if (bytes >= 1024 ** 2) return `${numerals.format(bytes / 1024 ** 2)} MB`;
  return `${numerals.format(bytes / 1024)} KB`;
}

export function timeLabel(seconds) {
  const whole = Math.round(seconds);
  const minutes = Math.floor(whole / 60);
  const remainder = String(whole % 60).padStart(2, "0");
  return minutes >= 60
    ? `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, "0")}:${remainder}`
    : `${minutes}:${remainder}`;
}

function embeddedLabel(tracks, fallback) {
  if (!tracks?.length) return fallback;
  const names = [...new Set(tracks.map(languageName).filter(Boolean))];
  return names.length ? names.join(", ") : `${tracks.length} embedded`;
}

function options(select, items, label, placeholder = "") {
  select.replaceChildren(
    ...(placeholder ? [new Option(placeholder, "")] : []),
    ...items.map(item => new Option(label(item), item.id)),
  );
  select.disabled = !items.length;
}

function showChoices(select) {
  const choices = select.nextElementSibling;
  if (!choices) return;
  choices.replaceChildren(...Array.from(select.options, option => {
    if (select.disabled) {
      const text = document.createElement("span");
      text.className = "track-value";
      text.textContent = option.text;
      return text;
    }
    const label = document.createElement("label");
    const radio = document.createElement("input");
    const text = document.createElement("span");
    radio.type = "radio";
    radio.name = `${select.name}-choice`;
    radio.value = option.value;
    radio.checked = option.value === select.value;
    text.textContent = option.text;
    radio.addEventListener("change", () => {
      select.value = radio.value;
      select.dispatchEvent(new Event("change"));
    });
    label.append(radio, text);
    return label;
  }));
}

function directOptions(select, tracks, kind, fallback) {
  const label = item => trackLabel(item, kind);
  if (tracks.length > 1) options(select, tracks, label, "Keep all");
  else options(select, [], null, tracks.length ? label(tracks[0]) : fallback);
}

function available(items, video, group) {
  if (!video || !(group in video)) return items;
  return items.filter(item => video[group] && item.group === video[group]);
}

function baseLanguage(code) {
  const tag = code?.replaceAll("_", "-");
  if (!tag || tag === "und") return "";
  try {
    return new Intl.Locale(tag).language;
  } catch {
    return "";
  }
}

export function trackPicker(form, details = form.querySelector("#source-details")) {
  const quality = form.querySelector('[name="video"]');
  const audio = form.querySelector('[name="audio"]');
  const subtitles = form.querySelector('[name="subtitle"]');
  const title = form.querySelector('[name="title"]');
  const submit = form.querySelector('button[type="submit"]');
  const format = form.querySelector("#format");
  let plan;

  function updateDetails() {
    const video = plan.video.find(item => item.id === quality.value);
    const audioTrack = plan.audio.find(item => item.id === audio.value);
    const pieces = [video?.width && video.height && `${video.width} × ${video.height}`,
      video?.fps && `${numerals.format(video.fps)} fps`,
      codecName(video?.codec),
      video?.bitrate && `${numerals.format(video.bitrate)} kb/s`,
      plan.duration && timeLabel(plan.duration),
      video?.bytes && `${plan.kind === "direct" ? "" : "Video "}${byteSize(video.bytes)}`,
      audioTrack?.bytes && `Audio ${byteSize(audioTrack.bytes)}`].filter(Boolean);
    details.textContent = pieces.join(" · ");
    details.hidden = !pieces.length;
  }

  function updateTracks() {
    const video = plan.video.find(item => item.id === quality.value);
    const previousAudio = audio.value;
    const previousSubtitle = subtitles.value;
    const audioChoices = available(plan.audio, video, "audioGroup");
    const subtitleChoices = available(plan.subtitles, video, "subtitleGroup");
    if (plan.kind === "direct") {
      directOptions(audio, plan.audio, "audio", plan.embeddedAudio ? "No audio detected" : "Audio details unavailable");
      directOptions(subtitles, plan.subtitles, "subtitle", plan.embeddedSubtitles ? "No subtitles detected" : "Subtitle details unavailable");
    } else {
      const selectable = video?.audio ? [] : audioChoices;
      options(audio, selectable, item => trackLabel(item, "audio"),
        selectable.length ? "" : embeddedLabel(plan.embeddedAudio,
          video?.audio ? languageName(video.language) || "Included with video" : "No separate audio listed"));
      options(subtitles, subtitleChoices, item => trackLabel(item, "subtitle"),
        subtitleChoices.length ? "None" : embeddedLabel(plan.embeddedSubtitles,
          plan.kind === "live" ? "Unavailable for live recording" : "No subtitles listed"));
      const preferredLanguage = globalThis.localStorage?.getItem("preferredAudioLanguage");
      audio.value = selectable.some(item => item.id === previousAudio)
        ? previousAudio : (selectable.find(item => preferredLanguage && baseLanguage(item.language) === preferredLanguage)
          ?? selectable.find(item => item.default) ?? selectable[0])?.id ?? "";
      if (subtitleChoices.some(item => item.id === previousSubtitle)) subtitles.value = previousSubtitle;
    }
    showChoices(audio);
    showChoices(subtitles);
    updateDetails();
  }

  quality.addEventListener("change", updateTracks);
  audio.addEventListener("change", () => {
    const language = baseLanguage(plan.audio.find(track => track.id === audio.value)?.language);
    if (language) globalThis.localStorage?.setItem("preferredAudioLanguage", language);
    updateDetails();
  });

  return {
    show(source, {keepTitle = false} = {}) {
      plan = source;
      if (format) format.textContent = labels[plan.kind];
      const counts = new Map();
      for (const item of plan.video) {
        const label = resolutionLabel(item);
        counts.set(label, (counts.get(label) ?? 0) + 1);
      }
      const used = new Map();
      options(quality, plan.video, item => {
        const resolution = resolutionLabel(item);
        const label = counts.get(resolution) > 1 ? videoLabel(item) : resolution;
        const count = (used.get(label) ?? 0) + 1;
        used.set(label, count);
        return count === 1 ? label : `${label} · Option ${count}`;
      }, plan.video.length ? "" : "Original quality");
      quality.disabled = plan.video.length < 2;
      showChoices(quality);
      audio.value = subtitles.value = "";
      updateTracks();
      if (!keepTitle) title.value = plan.title || "Video";
      if (!submit.disabled) submit.textContent = plan.kind === "live" ? "Start recording" : "Start download";
      form.hidden = false;
    },
    hide() {
      plan = null;
      form.hidden = true;
    },
    selection() {
      return {video: plan.kind === "direct" ? "" : quality.value, audio: audio.value,
        subtitle: subtitles.value, title: title.value.trim()};
    },
  };
}
