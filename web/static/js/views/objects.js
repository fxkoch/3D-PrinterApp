// "Teile auf dem Bett" on the printer page: the objects of the running print (Klipper exclude_object) on a bed map.
// Tap an object (or its row) and stop just that one – the rest goes on printing. Always with a confirmation.

import { h, svg, icon } from '../dom.js';
import * as ui from '../ui.js';
import * as act from '../actions.js';
import { changed } from '../store.js';

const BED = { snapmakerU1: 270, kobraS1: 250 };
const picked = new Map();   // printerId → selected object name
// Folded by default (a full giveaway plate is a list of 60); the choice stays in this browser.
const isOpen = () => { try { return localStorage.getItem('ms.objects.open') === '1'; } catch { return false; } };
const setOpen = (v) => { try { localStorage.setItem('ms.objects.open', v ? '1' : '0'); } catch { /* private mode */ } changed(); };

// "Plaetzchen_Stanze_1_id_3_copy_0" → "Plaetzchen Stanze 1 (3)"
export function objectLabel(name) {
  const m = /^(.*?)(?:_id_(\d+))?(?:_copy_(\d+))?$/.exec(name);
  const base = (m?.[1] || name).replace(/[_]+/g, ' ').trim();
  const n = m?.[2] != null ? Number(m[2]) + 1 + Number(m[3] ?? 0) : null;
  return n != null ? `${base} (${n})` : base;
}

export function objectsPanel(printer, st) {
  const s = st?.status;
  const objs = s?.objects ?? [];
  if (!s?.isActive || objs.length < 2) return null;
  const excluded = new Set(s.excludedObjects ?? []);
  const live = objs.filter((o) => !excluded.has(o.name));
  const bed = BED[printer.model] ?? 256;
  const sel = picked.get(printer.id);
  const select = (name) => { picked.set(printer.id, picked.get(printer.id) === name ? null : name); changed(); };
  const shapes = objs.map((o) => {
    const cls = ['po-obj', excluded.has(o.name) ? 'off' : '', o.name === s.currentObject ? 'now' : '', o.name === sel ? 'sel' : ''].join(' ').trim();
    const pts = (o.polygon?.length >= 3 ? o.polygon : o.center ? [[o.center[0] - 3, o.center[1] - 3], [o.center[0] + 3, o.center[1] - 3], [o.center[0] + 3, o.center[1] + 3], [o.center[0] - 3, o.center[1] + 3]] : [])
      .map(([x, y]) => `${x},${bed - y}`).join(' ');
    const el = svg('polygon', { points: pts, class: cls, 'data-obj': o.name });
    el.addEventListener('click', () => select(o.name));
    return el;
  });
  const map = svg('svg', { class: 'po-map', viewBox: `-2 -2 ${bed + 4} ${bed + 4}`, role: 'img', 'aria-label': 'Teile auf dem Bett', 'data-key': `po-${printer.id}-${sel ?? ''}-${excluded.size}` },
    svg('rect', { x: 0, y: 0, width: bed, height: bed, rx: 4, class: 'pm-bed' }), ...shapes);
  async function stop(o) {
    const ok = await ui.alertDialog({
      title: `„${objectLabel(o.name)}“ abbrechen?`,
      message: 'Nur dieses Teil wird ab der nächsten Schicht nicht mehr gedruckt, alle anderen laufen weiter. Das lässt sich nicht rückgängig machen. Liegt ein abgelöstes Teil lose auf dem Bett, es vorsichtig entfernen, wenn die Düse weit weg ist.',
      buttons: [{ label: 'Weiterdrucken', value: false, cancel: true }, { label: 'Teil abbrechen', value: true, destructive: true }],
    });
    if (ok) { await act.command(printer, { command: 'excludeObject', name: o.name, confirm: true }, 'Objekt abbrechen'); picked.delete(printer.id); }
  }
  const rows = objs.map((o) => {
    const off = excluded.has(o.name);
    return h('div', { class: ['prow', 'tight', 'po-row', o.name === sel && 'sel'] },
      h('button', { type: 'button', class: 'po-name grow', onclick: () => select(o.name) },
        h('span', { class: ['t-body', off && 'secondary'] }, objectLabel(o.name)),
        o.name === s.currentObject && !off && h('span', { class: 't-caption c-accent' }, ' · wird gerade gedruckt'),
        off && h('span', { class: 't-caption secondary' }, ' · abgebrochen')),
      !off && live.length > 1 && ui.button('Abbrechen', { size: 'small', tone: 'red', disabled: act.isBusy(printer.id), onClick: () => stop(o) }));
  });
  const summary = h('div', { class: 'prow tight' },
    h('span', { class: 't-footnote secondary grow' }, `${live.length} von ${objs.length} Teilen werden gedruckt${s.currentObject ? ` · gerade: ${objectLabel(s.currentObject)}` : ''}.`),
    ui.plain(isOpen() ? 'Ausblenden' : 'Anzeigen', { cls: 't-footnote', onClick: () => setOpen(!isOpen()) }));
  if (!isOpen()) return ui.panel('Teile auf dem Bett', 'grid', summary);
  return ui.panel('Teile auf dem Bett', 'grid', summary,
    h('div', { class: 'po-wrap' }, map),
    h('p', { class: 't-caption secondary' }, 'Geht ein Teil schief (abgelöst, Spaghetti), nur dieses abbrechen – der Rest druckt weiter. Teil auf der Karte antippen oder in der Liste.'),
    rows);
}
