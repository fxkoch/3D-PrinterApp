// "Letzte Drucke" on the printer page (API.md 5.4): the printer's job history with status, duration and filament,
// for aborted or failed jobs what MakerSlice logged around the end, and "Nochmal drucken" (with the usual confirmation).

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import * as fmt from '../format.js';
import { get } from '../api.js';
import { changed } from '../store.js';
import * as act from '../actions.js';

const state = new Map();   // printerId → {open, loading, jobs, error}
const STATUS = {
  completed: ['Fertig', 'c-green'], cancelled: ['Abgebrochen', 'c-red'], error: ['Fehler', 'c-red'],
  klippy_shutdown: ['Firmware angehalten', 'c-red'], klippy_disconnect: ['Verbindung verloren', 'c-red'],
  interrupted: ['Unterbrochen', 'c-orange'], in_progress: ['Läuft', 'c-accent'],
};

async function load(printer) {
  const s = state.get(printer.id);
  s.loading = true; changed();
  try { s.jobs = (await get(`/api/printers/${printer.id}/history`)).jobs; s.error = null; } catch (err) { s.error = err.message; }
  s.loading = false; changed();
}

const when = (t) => (t ? new Date(t * 1000).toLocaleString('de-DE', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' }) : '–');

export function historyPanel(printer, st) {
  if (!['snapmakerU1', 'kobraS1'].includes(printer.model) || !st?.status) return null;
  if (!state.has(printer.id)) state.set(printer.id, { open: false });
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
        h('span', { class: 't-caption secondary grow num' }, `${when(j.start)} · ${j.printSeconds ? fmt.duration(j.printSeconds) : '–'}${j.filamentMm ? ` · ${(j.filamentMm / 1000).toFixed(1).replace('.', ',')} m` : ''}`)),
      h('div', { class: 't-body ellipsis' }, name),
      (j.reasons ?? []).map((r) => h('p', { class: 't-caption c-orange' }, '• ', r)),
      j.status !== 'completed' && j.status !== 'in_progress' && !(j.reasons ?? []).length
        && h('p', { class: 't-caption secondary' }, 'MakerSlice hat dazu nichts protokolliert – abgebrochen am Drucker, in der Snapmaker-App oder bevor MakerSlice lief.'),
      idle && j.exists && j.status !== 'in_progress' && h('div', null, ui.plain('Nochmal drucken', { cls: 't-footnote', iconName: 'reload',
        onClick: () => act.confirmStartFile(printer, { name, path: j.file }) })));
  });
  return ui.panel('Verlauf', 'clock', head,
    s.loading && ui.spinner(null, 'pad'),
    s.error && h('p', { class: 't-footnote c-orange' }, s.error),
    rows.length ? rows : (!s.loading && !s.error && h('p', { class: 't-caption secondary' }, 'Noch keine Drucke.')),
    s.jobs && h('div', null, ui.plain('Aktualisieren', { cls: 't-footnote', onClick: () => load(printer) })));
}
