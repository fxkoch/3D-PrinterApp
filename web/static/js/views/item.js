// Library item sheet (DESIGN.md 3.15, API.md 15.4): picture, facts, slice (models/projects) or send to a printer
// (G-code / sliced projects), download, rename, delete.

import { openCut } from './cut.js';
import { gcodePreviewPanel } from './gcodepreview.js';
import { h, icon, morph } from '../dom.js';
import * as ui from '../ui.js';
import * as fmt from '../format.js';
import { get, patch, del } from '../api.js';
import { store, changed, library, libraryItem, putLibraryItem, resource } from '../store.js';
import { sendLocal, libSendCard, isLibSending } from '../send.js';
import { FORMAT, formatLine, estimateLine, coverOf, printedLine } from './library.js';

const safeUrl = (u) => (typeof u === 'string' && /^https:\/\/[^\s]+$/.test(u) ? u : null);
export const isSliceable = (item) => item.kind === 'model' || item.kind === 'project';
export const isSendable = (item) => item.kind === 'gcode' || item.kind === 'slicedProject';

// Action sheet "An welchen Drucker?" (offline printers greyed out).
export async function choosePrinter(preferModel) {
  const list = [...store.printers].sort((a, b) => Number(b.model === preferModel) - Number(a.model === preferModel));
  if (!list.length) { await ui.showError('Kein Drucker', 'Unter „Drucker“ zuerst einen Drucker hinzufügen.'); return null; }
  return ui.actionSheet({
    title: 'An welchen Drucker?',
    actions: list.map((p) => {
      const st = store.states[p.id];
      const online = st?.online && st.status;
      return { label: `${p.name} · ${online ? st.status.stateText : 'Offline'}`, value: p.id, disabled: !online };
    }),
  }).then((id) => store.printers.find((p) => p.id === id) ?? null);
}

const modelIdOf = (name) => store.session.models.find((m) => m.name === name)?.id ?? null;

export async function sendItem(item, { printer = null, mode = null } = {}) {
  const target = printer ?? await choosePrinter(modelIdOf(item.printerModel));
  // Printing: straight to the printer (the Pi sends the file on its own) – no sheets left to close one by one.
  if (target && await sendLocal({ printer: target, item, mode }) === 'print') location.replace(`#/drucker/${target.id}`);
}

export function openItem(id, { onClose }) {
  const sheet = ui.presentSheet({ label: 'Bibliothek', onDismiss: onClose });
  let node = h('div');
  sheet.body.append(node);
  let closed = false;
  let fetched = null;
  let missing = false;
  let deleting = false;

  // Without the index (first open) ask for this one entry so the sheet does not wait for the whole list.
  if (!libraryItem(id)) {
    get(`/api/library/${id}`).then((r) => { fetched = r.item; render(); }, (err) => { if (err.status === 404) missing = true; render(); });
  }

  const current = () => libraryItem(id) ?? fetched;

  async function rename() {
    const item = current();
    if (!item) return;
    const name = await ui.promptDialog({ title: 'Umbenennen', value: item.name, maxLength: 120 });
    if (!name || name === item.name) return;
    try { const r = await patch(`/api/library/${id}`, { name }); putLibraryItem(r.item); fetched = r.item; render(); } catch (err) { ui.showError('Umbenennen fehlgeschlagen', err.message); }
  }

  async function remove() {
    const item = current();
    const ok = await ui.actionSheet({ title: `„${item.name}“ löschen?`, message: 'Die Datei wird auf netzpi gelöscht.', actions: [{ label: 'Löschen', value: true, destructive: true }] });
    if (!ok) return;
    deleting = true; render();
    try {
      await del(`/api/library/${id}`);
      if (store.library) store.library.items = store.library.items.filter((i) => i.id !== id);
      changed();
      onClose();
    } catch (err) {
      deleting = false; render();
      ui.showError(err.title || 'Löschen fehlgeschlagen', err.message);
    }
  }

  function facts(item) {
    const rows = [];
    const row = (label, value, extra) => h('div', { class: 'row' }, h('span', null, label), h('span', { class: 'value ellipsis' }, value ?? '–'), extra);
    const page = safeUrl(item.pageUrl);
    rows.push(h('div', { class: 'row' }, h('span', null, 'Quelle'),
      h('span', { class: 'value' }, h('span', { class: 'ellipsis' }, item.sourceName ?? '–'),
        page && h('a', { class: 'plain', href: page, target: '_blank', rel: 'noopener noreferrer' }, 'Seite öffnen'))));
    if (item.author) rows.push(row('Autor', item.author));
    if (item.license) rows.push(row('Lizenz', item.license));
    rows.push(row('Format', formatLine(item)));
    if (item.added) rows.push(row('Hinzugefügt', fmt.fileDate(item.added)));
    if (isSendable(item)) {
      if (item.printerModel) rows.push(row('Für', item.printerModel));
      const est = estimateLine(item.estimate);
      if (est) rows.push(row('Schätzung', est));
      const plates = (item.plates ?? []).filter((p) => p.hasGcode).length;
      if (item.kind === 'slicedProject' && plates > 1) rows.push(row('Platten', `${plates} geslict`));
    }
    if (item.parentId) rows.push(row('Geslict aus', libraryItem(item.parentId)?.name ?? '–'));
    const pl = printedLine(item);
    if (pl) rows.push(h('div', { class: 'row' }, h('span', null, 'Gedruckt'),
      h('span', { class: ['value', 'printed-line', pl.cls] }, icon(pl.icon), h('span', null, pl.text.replace(/^Gedruckt am /, 'am ')))));
    return ui.group({ header: 'Angaben' }, ...rows);
  }

  function actions(item) {
    const busy = !!item.busy || isLibSending(id) || deleting;
    const parts = [];
    if (isSliceable(item)) {
      const cloud = resource('cloud', '/api/cloud', { maxAge: 120000 });
      const ready = cloud?.configured === true || cloud?.worker?.online === true;
      parts.push(ui.button('Slicen', { iconName: 'slice', prominent: true, size: 'large', wide: true, disabled: busy || !ready, onClick: () => { location.hash = `#/bibliothek/${id}/slicen`; } }));
      parts.push(h('p', { class: 't-caption secondary' }, `Mit dem echten OrcaSlicer – ${cloud?.worker?.online ? 'auf deinem Mac' : 'in der Cloud (GitHub)'}. Für Bambu-Drucker in Bambu Studio slicen.`));
      if (cloud && !ready) parts.push(h('div', null, ui.plain('Profi-Slicing einrichten …', { cls: 't-subheadline', onClick: () => { location.hash = '#/einstellungen/profi-slicing'; } })));
      if (item.kind === 'model' && (item.format === 'stl' || item.format === 'obj')) {
        // in pieces with dowels, e.g. too large, or to print parts in other colours (views/cut.js)
        parts.push(h('div', null, ui.plain('Zerschneiden …', { iconName: 'grid', cls: 't-subheadline', disabled: busy, onClick: () => openCut(item) })));
      }
    } else if (isSendable(item)) {
      parts.push(ui.button('An Drucker senden', { iconName: 'printer-fill', prominent: true, size: 'large', wide: true, disabled: busy, onClick: () => sendItem(item) }));
    }
    parts.push(h('div', { class: 'item-links' },
      h('a', { class: ['plain', 't-body', busy && 'disabled'], href: `/api/library/${id}/file`, download: item.fileName || '' }, icon('doc-down'), h('span', null, 'Auf das iPhone laden')),
      ui.plain('Löschen', { iconName: 'trash', cls: 'destructive t-body', disabled: busy, onClick: remove })));
    if (item.busy || deleting) parts.push(h('div', { class: 'busy-line' }, ui.spinnerIcon(), h('span', null, deleting ? 'Löschen läuft …' : `${item.busy} läuft …`)));
    return h('div', { class: 'stack item-actions' }, parts);
  }

  let seenInLibrary = false;
  function content() {
    if (libraryItem(id)) seenInLibrary = true;
    else if (seenInLibrary) missing = true;   // deleted elsewhere (SSE "library")
    const item = missing ? null : current();
    if (!item) {
      if (missing) return ui.contentUnavailable({ iconName: 'cube', title: 'Nicht gefunden', text: 'Dieser Eintrag liegt nicht mehr in der Bibliothek.' });
      return ui.spinner(null, 'pad');
    }
    const cover = coverOf(item);
    return h('div', { class: 'stack item-detail' },
      // G-code: the plate as it will come out (3D, layer slider); other files: the cover picture
      item.kind === 'gcode' ? gcodePreviewPanel(item.id) : ui.image(cover, { cls: ['item-cover', !item.cover && 'contain'].filter(Boolean).join(' '), lazy: false }),
      libSendCard(id),
      facts(item),
      item.check && h('div', { class: 'item-check' }, ui.preflightBlock(item.check)),   // Vorab-Check (G-code)
      actions(item));
  }

  function render() {
    if (closed) return;
    library();
    const item = current();
    sheet.setNav(ui.navBar({
      title: item?.name ?? '',
      left: ui.navText('Fertig', onClose),
      right: item && ui.navIcon('pencil', 'Umbenennen', rename),
    }));
    node = morph(node, h('div', null, content()));
  }
  render();
  return { update: render, close() { closed = true; sheet.close(); } };
}

export { FORMAT };
