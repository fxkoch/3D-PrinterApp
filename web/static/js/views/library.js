// Tab "Bibliothek" (DESIGN.md 3.14, API.md 15): running imports and uploads, the models on the Pi (newest first),
// filter, space used, upload button. The settings section "Modelle" (3.10) is built here too.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import * as fmt from '../format.js';
import { del } from '../api.js';
import { store, changed, library, putFeature, libraryItem, isOwner } from '../store.js';
import { pickAndUpload, libUploads, dismiss as dismissUpload } from '../libupload.js';
import { accountNavRow } from './account.js';
import { namesPanel } from './namesplate.js';

const ACTIVE = ['queued', 'linking', 'downloading', 'saving'];
const L = { filter: '', dismissed: new Set() };

export const FORMAT = { stl: 'STL', obj: 'OBJ', '3mf': '3MF', gcode: 'G-Code' };
export const formatLine = (item) => [FORMAT[item.format] ?? item.format?.toUpperCase(), item.size != null ? fmt.size(item.size) : null].filter(Boolean).join(' · ');

export function estimateLine(e) {
  if (!e) return null;
  return [e.seconds != null ? fmt.duration(e.seconds) : null, e.grams != null ? fmt.grams(e.grams) : null,
    e.layers ? `${e.layers} Schichten` : null].filter(Boolean).join(' · ') || null;
}

export function usageText() {
  const lib = store.library;
  const max = lib?.maxBytes ?? store.session.features?.library?.maxBytes;
  if (!lib || !max) return null;
  return `${fmt.gb(lib.usedBytes ?? 0)} von ${fmt.gb(max)}`;
}

// The cover: the item's own picture, else the picture of plate 1 (3MF).
export function coverOf(item) {
  const own = item.cover || item.plates?.find((p) => p.thumbnail)?.thumbnail;
  if (own) return own;
  // Sliced G-code shows the picture of the model it came from; models without one get a rendered picture.
  const parent = item.parentId ? libraryItem(item.parentId) : null;
  if (parent && (parent.cover || parent.plates?.find((p) => p.thumbnail))) return coverOf(parent);
  if (!item.cover && ['stl', 'obj', '3mf'].includes(item.format) && (item.size ?? 0) < 80 * 1024 * 1024) queueThumbnail(item);
  if (parent && !parent.cover && ['stl', 'obj', '3mf'].includes(parent.format)) queueThumbnail(parent);
  return null;
}

// Pictures for models that have none (STL/OBJ, 3MF without plate image): rendered on this device one after the
// other in the analysis worker, then stored on the Pi for everyone (POST /api/library/<id>/cover).
const thumbTried = new Set();
const thumbQueue = [];
let thumbBusy = false;
function queueThumbnail(item) {
  if (thumbTried.has(item.id) || typeof Worker === 'undefined') return;
  thumbTried.add(item.id);
  thumbQueue.push(item);
  if (!thumbBusy) setTimeout(nextThumbnail, 500);
}
function nextThumbnail() {
  const item = thumbQueue.shift();
  if (!item) { thumbBusy = false; return; }
  thumbBusy = true;
  let worker;
  try { worker = new Worker(new URL('../analyze-worker.js', import.meta.url), { type: 'module' }); } catch { thumbBusy = false; return; }
  const done = () => { worker.terminate(); setTimeout(nextThumbnail, 200); };
  worker.onerror = done;
  worker.onmessage = async (e) => {
    if (e.data?.ok && e.data.png) {
      try {
        await fetch(`/api/library/${item.id}/cover`, { method: 'POST', body: e.data.png, credentials: 'same-origin',
          headers: { 'Content-Type': 'image/png', 'X-MakerSlice': '1' } });
      } catch { /* the list keeps the placeholder */ }
    }
    done();
  };
  worker.postMessage({ url: `/api/library/${item.id}/file`, format: item.format, mode: 'thumbnail' });
}

async function cancelImport(job) {
  try { const r = await del(`/api/library/imports/${job.id}`); if (r?.job) putFeature('imports', r.job); } catch (err) { ui.showError('Abbrechen fehlgeschlagen', err.message); }
}

function loadingSection() {
  const imports = Object.values(store.features.imports)
    .filter((j) => ACTIVE.includes(j.state) || (j.state === 'failed' && !L.dismissed.has(j.id)))
    .sort((a, b) => (a.createdAt ?? 0) - (b.createdAt ?? 0));
  const uploads = libUploads();
  if (!imports.length && !uploads.length) return null;
  const row = ({ key, name, failed, progress, text, onCancel, onOk }) => h('div', { class: 'row load-row', 'data-key': key },
    failed ? icon('xmark-octagon', 'c-red load-icon') : ui.spinnerIcon(),
    h('div', { class: 'grow' },
      h('div', { class: 't-body ellipsis' }, name),
      !failed && progress != null && ui.bar(progress),
      h('div', { class: ['t-footnote num', failed ? 'c-red' : 'secondary'] }, text)),
    failed ? ui.plain('OK', { onClick: onOk }) : onCancel && ui.plain('Abbrechen', { onClick: onCancel }));
  const rows = [
    ...imports.map((j) => row({
      key: j.id, name: j.title || j.fileName, failed: j.state === 'failed', progress: j.progress ?? null,
      text: j.state === 'failed' ? (j.error?.message || j.text) : j.text,
      onCancel: () => cancelImport(j), onOk: () => { L.dismissed.add(j.id); changed(); },
    })),
    ...uploads.map((u) => row({
      key: `u${u.id}`, name: u.name, failed: u.state === 'error', progress: u.progress, text: u.text,
      onCancel: u.cancel || (u.state === 'queued' ? () => dismissUpload(u.id) : null), onOk: () => dismissUpload(u.id),
    })),
  ];
  const uploading = uploads.some((u) => u.state === 'upload' || u.state === 'compress');
  return ui.group({ header: 'Wird geladen', footer: uploading ? 'Seite bitte offen lassen, bis der Pi die Datei hat.' : null }, ...rows);
}

// „Bereits gedruckt“ (API.md 15.1 printed): from the printers' job history – same file name and same slice.
export function printedLine(item) {
  const p = item.printed;
  if (!p) return null;
  const day = p.at ? fmt.shortDate(p.at) : null;
  const times = p.count > 1 ? ` · ${p.count}×` : '';
  if (p.state === 'done') return { text: `Gedruckt am ${day}${times}`, cls: 'c-green', icon: 'check-circle-fill' };
  if (p.state === 'printing') return { text: `Wird gerade gedruckt${p.printer ? ` (${p.printer})` : ''}`, cls: 'c-accent', icon: 'printer-fill' };
  if (p.state === 'cancelled') return { text: `Abgebrochen am ${day}`, cls: 'c-orange', icon: 'xmark-circle-fill' };
  if (p.state === 'child') return { text: `Daraus gedruckt am ${day}${times}`, cls: 'c-green', icon: 'check-circle-fill' };
  if (p.state === 'older') return { text: `Frühere Fassung gedruckt am ${day}`, cls: 'secondary', icon: 'clock' };
  return null;
}

function itemRow(item) {
  const sub = [item.sourceName, item.added ? fmt.shortDate(item.added) : null, FORMAT[item.format] ?? item.format, item.size != null ? fmt.size(item.size) : null].filter(Boolean).join(' · ');
  const isG = item.kind === 'gcode' || item.kind === 'slicedProject';
  const g = isG ? [item.printerModel ? `für ${item.printerModel}` : null, item.estimate?.seconds != null ? fmt.duration(item.estimate.seconds) : null,
    item.estimate?.grams != null ? fmt.grams(item.estimate.grams) : null].filter(Boolean).join(' · ') : '';
  return h('a', { class: 'row lib-row', href: `#/bibliothek/${item.id}`, 'data-key': item.id },
    ui.image(coverOf(item), { cls: 'thumb52' }),
    h('div', { class: 'grow' },
      h('div', { class: 't-body w500 clamp2 break' }, item.name),
      h('div', { class: 't-caption secondary ellipsis num' }, sub),
      g && h('div', { class: 't-caption2 secondary ellipsis num' }, g),
      item.busy && h('div', { class: 't-caption2 c-accent' }, `${item.busy} läuft …`),
      (() => { const pl = printedLine(item); return pl && h('div', { class: ['t-caption2', 'printed-line', pl.cls] }, icon(pl.icon), h('span', null, pl.text)); })()),
    icon('chev-r', 'chev'));
}

export function libraryView() {
  const lib = library();
  const nav = ui.navBar({
    title: 'Bibliothek', large: true,
    right: ui.navIcon('plus', 'Datei hochladen', pickAndUpload),
  });
  const head = h('h2', { class: 'large-title t-large-title' }, 'Bibliothek');
  const loading = loadingSection();
  if (!lib) {
    const err = store.res.library?.error;
    return { nav, body: h('div', null, head, loading,
      err ? ui.contentUnavailable({ iconName: 'stack', title: 'Bibliothek nicht lesbar', text: err.message, action: ui.button('Erneut versuchen', { prominent: true, onClick: () => { delete store.res.library; changed(); } }) })
        : ui.spinner(null, 'pad')) };
  }
  const items = [...(lib.items ?? [])].sort((a, b) => (b.added ?? 0) - (a.added ?? 0));
  const f = L.filter.trim().toLowerCase();
  const shown = f ? items.filter((i) => `${i.name} ${i.fileName ?? ''} ${i.author ?? ''}`.toLowerCase().includes(f)) : items;
  const usage = usageText();
  let list;
  if (!items.length) {
    list = ui.contentUnavailable({
      iconName: 'cube', title: 'Noch keine Modelle',
      text: 'Suche unter „Entdecken“ kostenlose Modelle oder lade 3MF-, STL-, OBJ- oder G-Code-Dateien hoch.',
      action: ui.button('Datei hochladen', { prominent: true, onClick: pickAndUpload }),
    });
  } else if (!shown.length) {
    list = h('p', { class: 'secondary empty-line' }, 'Keine Treffer.');
  } else {
    list = ui.group({ footer: usage ? `${usage} belegt. Ist der Platz voll, werden die ältesten Einträge automatisch gelöscht.` : null }, ...shown.map(itemRow));
  }
  return {
    nav,
    body: h('div', { class: 'library' }, head,
      items.length > 0 && h('div', { class: 'lib-search' }, ui.searchField({
        name: 'library-q', placeholder: 'Bibliothek durchsuchen', value: L.filter,
        onInput: (v) => { L.filter = v; changed(); }, onSubmit: (v) => { L.filter = v; changed(); },
      })),
      loading, namesPanel(), list),
  };
}

// Settings → section "Modelle": MakerWorld account and the space of the library.
export function settingsRows() {
  if (!store.session.features?.library && !store.session.features?.discover) return [];
  library();
  return [ui.group({ header: 'Modelle', footer: 'Ist der Platz voll, löscht netzpi die ältesten Einträge.' },
    isOwner() && accountNavRow(),
    h('div', { class: 'row navrow' }, icon('stack', 'navrow-icon'), h('span', { class: 'grow' }, 'Bibliothek'),
      h('span', { class: 'value' }, usageText() ?? '–')))];
}
