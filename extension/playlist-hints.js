import {languageName} from "./tracks.js";

const childName = /^(video|audio|subtitles?)[_-]([a-z0-9_-]+)\.m3u8$/i;
const masterName = /^(?:index|master|manifest|playlist)\.m3u8$/i;
const variantName = /^(?:index|playlist)[_-]s(\d{3,4})p(?:[_-]v\d+)?(?:[_-]a\d+)?\.m3u8$/i;

export function sourcePriority(entry) {
  if (entry.kind === "DASH") return 0;
  if (entry.kind === "HLS") {
    const name = new URL(entry.url).pathname.split("/").at(-1);
    if (masterName.test(name)) return 0;
    return playlistTrack(name) ? 2 : 1;
  }
  return entry.playing ? 3 : entry.player ? 4 : 5;
}

function playlistTrack(name) {
  const child = name.match(childName);
  if (child) return {type: child[1].toLowerCase(), value: child[2].toLowerCase()};
  const variant = name.match(variantName);
  if (variant) return {type: "video", value: variant[1]};
}

function trackLabel(track) {
  if (!track) return "";
  if (track.type === "video") return /^\d{3,4}p?$/.test(track.value) ? `${track.value.replace(/p$/, "")}p` : "";
  const language = /^[a-z]{2,3}(?:[-_][a-z]{2})?$/.test(track.value) ? languageName(track.value) : track.value;
  return language ? `${language[0].toUpperCase()}${language.slice(1)} ${track.type === "audio" ? "audio" : "subtitles"}` : "";
}

export function playlistNameHint(entry) {
  if (entry.kind !== "HLS") return "";
  return trackLabel(playlistTrack(new URL(entry.url).pathname.split("/").at(-1)));
}

export function playlistHints(entries) {
  const directories = new Map();
  for (const entry of entries) {
    if (entry.kind !== "HLS") continue;
    const url = new URL(entry.url);
    const name = url.pathname.split("/").at(-1);
    const track = playlistTrack(name);
    if (!track && !masterName.test(name)) continue;
    const directory = new URL(".", url).href;
    if (!directories.has(directory)) directories.set(directory, {masters: [], tracks: []});
    const {masters, tracks} = directories.get(directory);
    if (track) tracks.push({url: entry.url, ...track});
    else masters.push(entry.url);
  }

  const hints = new Map();
  for (const {masters, tracks} of directories.values()) {
    if (masters.length !== 1 || !tracks.some(track => track.type === "video") || tracks.length < 2) continue;
    const labels = tracks.map(trackLabel).filter(Boolean);
    hints.set(masters[0], {related: tracks.map(track => track.url), text: [...new Set(labels)].join(" · ")});
  }
  return hints;
}
