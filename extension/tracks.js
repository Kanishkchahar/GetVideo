export const extensionApi = globalThis.browser ?? globalThis.chrome;

const labels = {live: "Live HLS", hls: "HLS on demand", dash: "DASH on demand", direct: "Direct download"};
const languages = new Intl.DisplayNames(undefined, {type: "language"});
const numerals = new Intl.NumberFormat(undefined, {maximumFractionDigits: 1});

export async function call(action, args = {}) {
  let reply;
  try {
    reply = await extensionApi.runtime.sendNativeMessage("net.getvideo.helper", {action, ...args});
  } catch (error) {
    if (/host|connection/i.test(error.message)) {
      throw new Error("Connect the desktop helper using the setup steps in the GetVideo README.");
    }
    throw error;
  }
  if (!reply?.ok) throw new Error(reply?.error || "The desktop helper did not respond.");
  return reply.data;
}

function languageName(code) {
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
    kind === "subtitle" ? choice.ext?.toUpperCase() : codecName(choice.codec),
    choice.channels, choice.default ? "Default" : "",
  ].filter(Boolean).join(" · ") || "Language not listed";
}

function byteSize(bytes) {
  if (bytes >= 1024 ** 3) return `${numerals.format(bytes / 1024 ** 3)} GB`;
  if (bytes >= 1024 ** 2) return `${numerals.format(bytes / 1024 ** 2)} MB`;
  return `${numerals.format(bytes / 1024)} KB`;
}

function timeLabel(seconds) {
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

function available(items, video, group) {
  if (!video || !(group in video)) return items;
  return items.filter(item => video[group] && item.group === video[group]);
}

export function trackPicker(form, details = form.querySelector("#source-details")) {
  const quality = form.querySelector('[name="video"]');
  const audio = form.querySelector('[name="audio"]');
  const subtitles = form.querySelector('[name="subtitle"]');
  const title = form.querySelector('[name="title"]');
  const format = form.querySelector("#format");
  const resolution = form.querySelector("[data-resolution-value]");
  let plan;

  function updateDetails() {
    const video = plan.video.find(item => item.id === quality.value);
    const audioTrack = plan.audio.find(item => item.id === audio.value);
    const embeddedAudio = audio.disabled && embeddedLabel(plan.embeddedAudio, "");
    const embeddedSubtitles = subtitles.disabled && embeddedLabel(plan.embeddedSubtitles, "");
    const pieces = [video?.width && video.height && `${video.width} × ${video.height}`,
      plan.duration && timeLabel(plan.duration),
      video?.bytes && `${plan.kind === "direct" ? "" : "Video "}${byteSize(video.bytes)}`,
      audioTrack?.bytes && `Audio ${byteSize(audioTrack.bytes)}`,
      embeddedAudio && `Audio: ${embeddedAudio}`,
      embeddedSubtitles && `Subtitles: ${embeddedSubtitles}`].filter(Boolean);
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
      options(audio, [], null, embeddedLabel(plan.embeddedAudio, "No track information"));
      options(subtitles, [], null, embeddedLabel(plan.embeddedSubtitles, "No selectable subtitles"));
    } else {
      const selectable = video?.audio ? [] : audioChoices;
      options(audio, selectable, item => trackLabel(item, "audio"),
        selectable.length ? "" : embeddedLabel(plan.embeddedAudio,
          video?.audio ? languageName(video.language) || "Included with video" : "No separate audio listed"));
      options(subtitles, subtitleChoices, item => trackLabel(item, "subtitle"),
        subtitleChoices.length ? "None" : embeddedLabel(plan.embeddedSubtitles,
          plan.kind === "live" ? "Unavailable for live recording" : "No subtitles listed"));
      audio.value = selectable.some(item => item.id === previousAudio)
        ? previousAudio : (selectable.find(item => item.default) ?? selectable[0])?.id ?? "";
      if (subtitleChoices.some(item => item.id === previousSubtitle)) subtitles.value = previousSubtitle;
    }
    if (resolution) {
      audio.closest("label").hidden = audio.disabled;
      subtitles.closest("label").hidden = subtitles.disabled;
    }
    updateDetails();
  }

  quality.addEventListener("change", updateTracks);
  audio.addEventListener("change", updateDetails);

  return {
    show(source) {
      plan = source;
      if (format) format.textContent = labels[plan.kind];
      options(quality, plan.video, resolution ? resolutionLabel : videoLabel, plan.video.length ? "" : "Original quality");
      quality.disabled = plan.video.length < 2;
      if (resolution) {
        quality.hidden = quality.disabled;
        resolution.hidden = !quality.disabled;
        resolution.textContent = quality.selectedOptions[0]?.text ?? "Original quality";
      }
      audio.value = subtitles.value = "";
      updateTracks();
      title.value = plan.title || "Video";
      form.querySelector('button[type="submit"]').textContent = plan.kind === "live" ? "Start recording" : "Start download";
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
