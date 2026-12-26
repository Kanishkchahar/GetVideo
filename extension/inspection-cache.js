const MAX_AGE_MS = 30_000;
const MAX_ENTRIES = 8;

export function cachedPlan(entries, url, now = Date.now()) {
  return entries.find(entry => entry.url === url && entry.expires > now)?.plan;
}

export function rememberPlan(entries, url, plan, now = Date.now()) {
  if (plan.kind === "live") return entries;
  return [{url, plan, expires: now + MAX_AGE_MS},
    ...entries.filter(entry => entry.expires > now && entry.url !== url)].slice(0, MAX_ENTRIES);
}
