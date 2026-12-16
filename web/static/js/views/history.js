// "Letzte Drucke" on the printer page (API.md 5.4): the printer's job history with status, duration, filament and cost
// (API.md 5.6), the cost of this and last month, for aborted or failed jobs what MakerSlice logged around the end,
// "Nochmal drucken" (with the usual confirmation), „Gut geworden“ (the comparison of the Vorab-Check) and the report
// after the print („Bericht“, API.md 25.4: electricity from grid, battery and sun, costs, CO₂) to fold open.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import * as fmt from '../format.js';
import { get, post } from '../api.js';
import { changed } from '../store.js';
import * as act from '../actions.js';

const state = new Map();   // printerId → {open, loading, jobs, summary, error, reports: Set of open „Bericht“ rows}
const STATUS = {
  completed: ['Fertig', 'c-green'], cancelled: ['Abgebrochen', 'c-red'], error: ['Fehler', 'c-red'],
  klippy_shutdown: ['Firmware angehalten', 'c-red'], klippy_disconnect: ['Verbindung verloren', 'c-red'],
  interrupted: ['Unterbrochen', 'c-orange'], in_progress: ['Läuft', 'c-accent'],
};

async function load(printer) {
  const s = state.get(printer.id);
  s.loading = true; changed();
  try {
    const res = await get(`/api/printers/${printer.id}/history`);
    s.jobs = res.jobs; s.summary = res.summary ?? null; s.error = null;
  } catch (err) { s.error = err.message; }
  s.loading = false; changed();
}

// „Gut geworden“ (Vorab-Check, API.md 21.3): its settings become the comparison for new G-codes of the same kind – one
// print per printer, plate and materials, so the list is loaded again.
async function markGood(printer, job, good) {
  const s = state.get(printer.id);
  try {
    await post(`/api/printers/${printer.id}/history/good`, { file: job.file, end: job.end, good });
    await load(printer);
  } catch (err) { s.error = err.message; changed(); }
}

const reportKey = (j) => `${j.file}|${j.end}`;

function actions(printer, j, name, idle) {
  const s = state.get(printer.id);
  const open = s.reports.has(reportKey(j));
  const buttons = [
    j.report && ui.plain(open ? 'Bericht ausblenden' : 'Bericht', { cls: 't-footnote', iconName: open ? 'chev-ud' : 'chev-r',
      onClick: () => { if (open) s.reports.delete(reportKey(j)); else s.reports.add(reportKey(j)); changed(); } }),
    idle && j.exists && j.status !== 'in_progress' && ui.plain('Nochmal drucken', { cls: 't-footnote', iconName: 'reload',
      onClick: () => act.confirmStartFile(printer, { name, path: j.file }) }),
    j.good ? ui.plain('Zurücknehmen', { cls: 't-footnote', onClick: () => markGood(printer, j, false) })
      : j.canMarkGood && ui.plain('Gut geworden', { cls: 't-footnote', iconName: 'check', onClick: () => markGood(printer, j, true) }),
  ].filter(Boolean);
  return buttons.length ? h('div', { class: 'prow tight' }, buttons) : null;
}

const when = (t) => (t ? new Date(t * 1000).toLocaleString('de-DE', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' }) : '–');
const prints = (n) => `${n} ${n === 1 ? 'Druck' : 'Drucke'}`;

// "Dezember: 20,44 € für 18 Drucke (Material 9,80 € + Strom 2,54 € + Maschine 8,10 €)", last month below in grey. Per
// print and per month: material + electricity + machine (Selbstkosten without failed prints, labour and markup).
const parts = (x) => [x.material != null && `Material ${fmt.euro(x.material)}`, x.electricity != null && `Strom ${fmt.euro(x.electricity)}`,
  x.machine != null && `Maschine ${fmt.euro(x.machine)}`].filter(Boolean).join(' + ');
const monthLine = (x) => `${x.label}: ${fmt.euro(x.total)} für ${prints(x.count)} (${parts(x)})`;
function costLines(sum) {
  if (!sum?.month) return null;
  const m = sum.month, p = sum.previous;
  return h('div', { class: 'hist-cost' },
    h('p', { class: 't-caption w600' }, m.count ? monthLine(m) : `${m.label}: noch keine Kosten erfasst`),
    p?.count > 0 && h('p', { class: 't-caption secondary' }, monthLine(p)),
    (m.count > 0 || p?.count > 0) && h('p', { class: 't-caption2 tertiary' }, 'Material + Strom + Maschine, ohne Fehldrucke, Arbeit und Aufschlag'));
}

export function historyPanel(printer, st) {
  if (!['snapmakerU1', 'kobraS1'].includes(printer.model) || !st?.status) return null;
  if (!state.has(printer.id)) state.set(printer.id, { open: false, reports: new Set() });
  const s = state.get(printer.id);
  const toggle = () => { s.open = !s.open; if (s.open && !s.jobs) load(printer); changed(); };
  const head = h('button', { type: 'button', class: 'prow x-open', onclick: toggle, 'aria-expanded': String(s.open) },
    h('span', { class: 't-body grow' }, 'Letzte Drucke'), h('span', { class: 't-caption secondary' }, s.open ? 'ausblenden' : 'anzeigen'), icon(s.open ? 'chev-ud' : 'chev-r', 'tertiary'));
  if (!s.open) return ui.panel('Verlauf', 'clock', head);
  const idle = !st.status.isActive;
  const rows = (s.jobs ?? []).slice(0, 15).map((j) => {
    const [label, cls] = STATUS[j.status] ?? [j.status || '?', 'secondary'];
    const name = j.file.split('/').pop();
    return h('div', { class: 'hist-row' },
      h('div', { class: 'prow tight' },
        h('span', { class: ['t-caption', 'w600', cls] }, label),
        h('span', { class: 't-caption secondary grow hist-meta', title: j.cost?.total != null ? parts(j.cost) : null }, `${when(j.start)} · ${j.printSeconds ? fmt.duration(j.printSeconds) : '–'}${j.filamentMm ? ` · ${(j.filamentMm / 1000).toFixed(1).replace('.', ',')} m` : ''}${j.cost?.total != null ? ` · ≈ ${fmt.euro(j.cost.total)}` : ''}`)),
      h('div', { class: 't-body ellipsis' }, name),
      (j.reasons ?? []).map((r) => h('p', { class: 't-caption c-orange' }, '• ', r)),
      j.status !== 'completed' && j.status !== 'in_progress' && !(j.reasons ?? []).length
        && h('p', { class: 't-caption secondary' }, 'MakerSlice hat dazu nichts protokolliert – abgebrochen am Drucker, in der Snapmaker-App oder bevor MakerSlice lief.'),
      j.good && h('p', { class: 't-caption c-green' }, '✓ Gut geworden – Vorbild für neue Drucke dieser Art'),
      // the report after the print: its lines without the title (the row shows status and name already)
      j.report && s.reports.has(reportKey(j)) && h('div', { class: 'hist-report t-caption' }, j.report.lines.slice(1).map((ln) => h('p', null, ln))),
      actions(printer, j, name, idle));
  });
  return ui.panel('Verlauf', 'clock', head,
    costLines(s.summary),
    s.loading && ui.spinner(null, 'pad'),
    s.error && h('p', { class: 't-footnote c-orange' }, s.error),
    rows.length ? rows : (!s.loading && !s.error && h('p', { class: 't-caption secondary' }, 'Noch keine Drucke.')),
    s.jobs && h('div', null, ui.plain('Aktualisieren', { cls: 't-footnote', onClick: () => load(printer) })));
}
