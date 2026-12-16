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

// ---------- 0.2 ----------

const integer = new Intl.NumberFormat('de-DE', { maximumFractionDigits: 0 });
export const thousands = (n) => integer.format(Math.round(n ?? 0));               // "20.446"

// Likes on result cards (DESIGN 3.11): ≥ 1000 → "4,0k", else the number.
export const shortCount = (n) => (n >= 1000 ? `${(n / 1000).toFixed(1).replace('.', ',')}k` : String(Math.round(n ?? 0)));

// Decimal with comma and a fixed number of digits: decimal(0.2, 2) → "0,20".
export const decimal = (v, digits = 1) => Number(v ?? 0).toFixed(digits).replace('.', ',');

// Library space (2 GB = 2^31 bytes): "1,2 GB", "2 GB"; below 0.1 GB the size in MB/KB.
export function gb(bytes) {
  const v = (bytes ?? 0) / 1073741824;
  if (v < 0.1) return size(bytes ?? 0);
  return `${v.toFixed(1).replace('.', ',').replace(/,0$/, '')} GB`;
}

const dayTime = new Intl.DateTimeFormat('de-DE', { day: '2-digit', month: '2-digit', year: '2-digit' });
export const shortDate = (unix) => dayTime.format(new Date(unix * 1000));        // "29.11.26"
export const clockTime = (unix) => clock.format(new Date(unix * 1000));         // "15:42"

// Money: "1,86 €" (no line break before the sign).
export const euro = (v) => `${decimal(v, 2)} €`;

// Print cost (server: costs.py, API.md 5.6): "Druckkosten ≈ 1,86 € (Material 1,49 € + Strom 0,37 €)", with more than one
// piece on the plate " · je Teil ≈ 0,08 €". null without a cost.
export function printCost(c) {
  if (c?.total == null) return null;
  const parts = [c.material != null && `Material ${euro(c.material)}`, c.electricity != null && `Strom ${euro(c.electricity)}`].filter(Boolean);
  return `Druckkosten ≈\u00a0${euro(c.total)}${parts.length === 2 ? ` (${parts.join(' + ')})` : c.material == null ? ' (nur Strom, Material unbekannt)' : ' (nur Material, Druckzeit unbekannt)'}`
    + (c.perPart != null ? ` · je Teil ≈\u00a0${euro(c.perPart)}` : '');
}

// The calculation on top (server: costs.calculation): "Selbstkosten ≈ 8,03 € · Preisvorschlag ≈ 10,44 €", with more than
// one piece " · je Teil ≈ 2,68 € / 3,48 €". null when material or print time is unknown (then there is no calculation).
export function priceLine(c) {
  if (c?.selbstkosten == null || c.preis == null) return null;
  return `Selbstkosten ≈\u00a0${euro(c.selbstkosten)} · Preisvorschlag ≈\u00a0${euro(c.preis)}`
    + (c.selbstkostenPerPart != null && c.preisPerPart != null ? ` · je Teil ≈\u00a0${euro(c.selbstkostenPerPart)} /\u00a0${euro(c.preisPerPart)}` : '');
}

// The way there as rows [label, amount, isSum] – the server rounds every part, so the rows add up.
const plainNum = (v) => Number(v ?? 0).toLocaleString('de-DE', { maximumFractionDigits: 2 });   // 0,5 · 10 · 11,5
// Print hours as the app shows a time, to the minute: 1.08 → "1 h 5 min", 7 → "7 h", 0.5 → "30 min".
const hoursMinutes = (hrs) => {
  const m = Math.round((hrs ?? 0) * 60);
  return m >= 60 ? `${Math.floor(m / 60)} h${m % 60 ? ` ${m % 60} min` : ''}` : `${m} min`;
};
// The machine rate with the digits the server uses (4): "0,2798 €" – rounded to 0,28 the row would not multiply out.
const rate = (v) => `${Number(v ?? 0).toLocaleString('de-DE', { minimumFractionDigits: 2, maximumFractionDigits: 4 })} €`;
export function priceSteps(c) {
  if (c?.selbstkosten == null) return [];
  const rows = [
    ['Material', euro(c.material)],
    ['Strom', euro(c.electricity)],
    [`Maschine (${hoursMinutes(c.hours)} × ${rate(c.machineRate)}/h)`, euro(c.machine)],
    [`Fehldrucke (+${plainNum(c.scrapPercent)} %)`, euro(c.scrap)],
    [`Arbeit (${plainNum(c.labourMinutes)} min × ${plainNum(c.labourPerHour)} €/h)`, euro(c.labour)],
    ['Selbstkosten', euro(c.selbstkosten), true],
    [`Aufschlag (+${plainNum(c.markupPercent)} %)`, euro(c.markup)],
    ['Preisvorschlag', euro(c.preis), true],
  ];
  if (c.selbstkostenPerPart != null) rows.push([`Selbstkosten je Teil (${c.parts} Stück)`, euro(c.selbstkostenPerPart)], ['Preisvorschlag je Teil', euro(c.preisPerPart)]);
  return rows;
}

// Grams: "12,4 g" (one digit below 100 g, else whole grams).
export const grams = (g) => (g == null ? null : g < 100 ? `${decimal(g, 1).replace(/,0$/, '')} g` : `${Math.round(g)} g`);
