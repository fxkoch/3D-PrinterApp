// Number and text formats as in the app (DESIGN.md 1.7).

export const percent = (p) => `${Math.trunc((p ?? 0) * 100)} %`;

export function duration(seconds) {
  const t = Math.round(seconds ?? 0);
  const h = Math.floor(t / 3600);
  const m = Math.floor((t % 3600) / 60);
  return h > 0 ? `${h} h ${m} min` : `${Math.max(m, 0)} min`;
}

export const tempPair = (h) => `${Math.trunc(h?.temperature ?? 0)}° / ${Math.trunc(h?.target ?? 0)}°`;
export const temp = (v) => `${Math.round(v ?? 0)} °C`;

const clock = new Intl.DateTimeFormat('de-DE', { hour: '2-digit', minute: '2-digit' });
export const finishAt = (remainingSeconds, now = Date.now()) => clock.format(new Date(now + remainingSeconds * 1000));

const logTime = new Intl.DateTimeFormat('de-DE', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit' });
export const logDate = (unix) => logTime.format(new Date(unix * 1000));

const fileTime = new Intl.DateTimeFormat('de-DE', { dateStyle: 'short', timeStyle: 'short' });
export const fileDate = (unix) => fileTime.format(new Date(unix * 1000));

export function size(bytes) {
  if (bytes >= 1_000_000) return `${(bytes / 1_000_000).toFixed(1).replace('.', ',')} MB`;
  if (bytes >= 1000) return `${Math.floor(bytes / 1000)} KB`;
  return `${bytes} B`;
}

// "2,1 von 6,3 MB" – loaded in the unit of the total (upload progress, DESIGN 3.5).
export function partOf(loaded, total) {
  if (total >= 1_000_000) return `${(loaded / 1_000_000).toFixed(1).replace('.', ',')} von ${size(total)}`;
  if (total >= 1000) return `${Math.floor(loaded / 1000)} von ${size(total)}`;
  return `${loaded} von ${size(total)}`;
}

// Log export line as the server writes it (API.md 9): "29.11.2026 14:05:09  Fehler  ‹Quelle›  ‹Meldung›".
const exportTime = new Intl.DateTimeFormat('de-DE', { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' });
const LEVELS = { info: 'Info', warning: 'Warnung', error: 'Fehler' };
export const logLine = (e) => `${exportTime.format(new Date(e.time * 1000)).replace(',', '')}  ${LEVELS[e.level] ?? e.level}  ${e.source ?? ''}  ${e.message}`;
