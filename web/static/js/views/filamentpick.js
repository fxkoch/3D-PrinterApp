// One sheet to say what is in a head (printer page) or what a head prints with (slicing): search, recent choices,
// brands that open in place, or a material without brand – then colour and (on the printer page) a new roll. The head
// is shown big at the top, so the wrong head is not changed by accident. Brand list: /static/data/filaments.json
// (tools/profiles/build_web_filaments.py), server side filaments.py.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';

let catalogPromise = null;
export function loadCatalog() {
  catalogPromise ??= fetch(new URL('../../data/filaments.json', import.meta.url), { credentials: 'same-origin' })
    .then((r) => (r.ok ? r.json() : { filaments: [] })).then((d) => d.filaments ?? []).catch(() => { catalogPromise = null; return []; });
  return catalogPromise;
}

const MATERIALS = ['PLA', 'PETG', 'ASA', 'ABS', 'TPU', 'PLA-Glow', 'PLA-CF', 'PETG-CF', 'PA'];
const COLORS = [['#FFFFFF', 'Weiß'], ['#000000', 'Schwarz'], ['#8E8E93', 'Grau'], ['#E53935', 'Rot'], ['#FB8C00', 'Orange'],
  ['#FDD835', 'Gelb'], ['#43A047', 'Grün'], ['#1E88E5', 'Blau'], ['#8E24AA', 'Lila'], ['#EC407A', 'Pink'], ['#795548', 'Braun'],
  ['#F8F81C', 'Leuchtgelb']];
const SIZES = [[250, '250 g'], [500, '500 g'], [1000, '1 kg']];
const RECENT_KEY = 'ms.recentFilaments';

const recent = () => { try { return JSON.parse(localStorage.getItem(RECENT_KEY) || '[]').filter((x) => typeof x === 'string'); } catch { return []; } };
const remember = (id) => { try { localStorage.setItem(RECENT_KEY, JSON.stringify([id, ...recent().filter((x) => x !== id)].slice(0, 8))); } catch { /* private mode */ } };

// "Polymaker PolyTerra PLA", "PETG (ohne Marke)"
export function filamentName(f) {
  if (!f) return 'leer';
  if (!f.vendor || f.vendor === 'Generic') return `${f.material ?? f.product ?? '?'} (ohne Marke)`;
  return `${f.vendor} ${f.product}`;
}

/**
 * Resolves with { id|null, material, color, grams?, size?, name } or null (cancelled).
 * model: printer model (only brands made for it), word: "Kopf" | "Fach", roll: offer "neue Rolle".
 */
export async function pickFilament({ model, head, word = 'Kopf', current = null, roll = false, purpose = 'eingelegt' }) {
  const all = await loadCatalog();
  // brands only – a filament without brand is chosen under "Ohne Marke" (generic values)
  const cat = all.filter((x) => x.printers.includes(model) && x.vendor !== 'Generic');
  const byId = new Map(cat.map((x) => [x.id, x]));
  const vendors = [...new Set(cat.map((x) => x.vendor))].sort((a, b) => a.localeCompare(b, 'de'));
  return new Promise((resolve) => {
    const S = {
      q: '', open: current?.vendor && current.vendor !== 'Generic' ? current.vendor : null,
      sel: current?.id ? byId.get(current.id) ?? null : null,
      material: current?.id ? null : (current?.material ?? null),
      color: /^#[0-9A-F]{6}$/i.test(current?.color ?? '') ? current.color.toUpperCase() : '#FFFFFF',
      newRoll: false, size: 1000,
    };
    let finished = false;
    const sheet = ui.presentSheet({ label: `${word} ${head + 1}: Filament wählen`, onDismiss: () => done(null) });
    sheet.sheet.classList.add('fp-sheet');
    function done(v) { if (finished) return; finished = true; sheet.close(); resolve(v); }
    const chosen = () => Boolean(S.sel || S.material);
    const ok = () => {
      if (!chosen()) return;
      if (S.sel) remember(S.sel.id);
      done({ id: S.sel?.id ?? null, material: S.sel?.material ?? S.material, color: S.color,
        vendor: S.sel?.vendor ?? null, product: S.sel?.product ?? null,
        name: S.sel ? `${S.sel.vendor} ${S.sel.product}` : `${S.material} (ohne Marke)`,
        ...(roll && S.newRoll ? { grams: S.size, size: S.size } : {}) });
    };

    const headBox = h('div', { class: 'fp-head' });
    const list = h('div', { class: 'fp-list' });
    const foot = h('div', { class: 'fp-foot' });
    const search = ui.searchField({ name: 'filament', placeholder: 'Marke, Sorte oder Material suchen', onInput: (v) => { S.q = v.trim().toLowerCase(); drawList(); } });
    sheet.body.replaceChildren(headBox, search, list, foot);

    function setNav() {
      sheet.setNav(ui.navBar({ title: `${word} ${head + 1}`, left: ui.navText('Abbrechen', () => done(null)),
        right: ui.navText('Übernehmen', ok, { bold: true, disabled: !chosen() }) }));
    }
    function drawHead() {
      const name = S.sel ? `${S.sel.vendor} ${S.sel.product}` : S.material ? `${S.material} (ohne Marke)` : 'noch nichts gewählt';
      headBox.replaceChildren(ui.swatch(head + 1, { color: S.color }),
        h('div', { class: 'grow' },
          h('div', { class: 't-headline' }, purpose === 'eingelegt' ? `Was ist in ${word} ${head + 1} eingelegt?` : `Womit druckt ${word} ${head + 1}?`),
          h('div', { class: ['t-subheadline', chosen() ? null : 'secondary'] }, name)));
    }
    const prodRow = (x, showVendor) => h('button', { type: 'button', class: ['row', 'fp-prod', S.sel?.id === x.id && 'on'], 'data-key': x.id,
      onclick: () => { S.sel = x; S.material = null; if (x.color && !current?.color) S.color = x.color.toUpperCase().slice(0, 7); redraw(); } },
      h('span', { class: 'grow' }, h('span', { class: 't-body' }, showVendor ? `${x.vendor} ${x.product}` : x.product),
        h('span', { class: 'row-sub' }, `${x.material} · ${x.nozzle} °C · Bett ${x.bed} °C${String(x.source).startsWith('Herstellerangabe') ? ' · laut Datenblatt' : ''}`)),
      S.sel?.id === x.id && icon('check', 'c-accent'));
    function drawList() {
      const rows = [];
      if (S.q) {
        const words = S.q.split(/\s+/);
        const hits = cat.filter((x) => { const t = `${x.vendor} ${x.product} ${x.material}`.toLowerCase(); return words.every((w) => t.includes(w)); });
        const mats = MATERIALS.filter((m) => m.toLowerCase().includes(S.q));
        if (!hits.length && !mats.length) rows.push(h('p', { class: 't-footnote secondary pad' }, 'Nichts gefunden. Ohne Marke geht immer: Material unten wählen.'));
        rows.push(...hits.slice(0, 60).map((x) => prodRow(x, true)));
        if (hits.length > 60) rows.push(h('p', { class: 't-caption secondary pad' }, `… und ${hits.length - 60} weitere – genauer suchen.`));
      } else {
        const rec = recent().map((id) => byId.get(id)).filter(Boolean);
        if (rec.length) rows.push(h('div', { class: 'fp-sec' }, 'Zuletzt gewählt'), ...rec.map((x) => prodRow(x, true)));
        rows.push(h('div', { class: 'fp-sec' }, `Hersteller (${vendors.length})`));
        for (const v of vendors) {
          const items = cat.filter((x) => x.vendor === v);
          const open = S.open === v;
          rows.push(h('button', { type: 'button', class: ['row', 'fp-vendor', open && 'open'], 'data-key': `v:${v}`, 'aria-expanded': String(open),
            onclick: () => { S.open = open ? null : v; drawList(); } },
          h('span', { class: 'grow t-body w500' }, v), h('span', { class: 'value' }, String(items.length)), icon('chev-r', 'chev')));
          if (open) rows.push(h('div', { class: 'fp-prods' }, items.map((x) => prodRow(x, false))));
        }
      }
      rows.push(h('div', { class: 'fp-sec' }, 'Ohne Marke (allgemeine Werte)'),
        h('div', { class: 'fp-mats' }, MATERIALS.map((m) => h('button', { type: 'button', class: ['chip', !S.sel && S.material === m && 'on'],
          onclick: () => { S.material = m; S.sel = null; redraw(); } }, m))));
      list.replaceChildren(...rows);
    }
    function drawFoot() {
      const parts = [h('div', { class: 'fp-sec' }, 'Farbe'),
        h('div', { class: 'fp-colors' },
          COLORS.map(([c, n]) => h('button', { type: 'button', class: ['fp-color', S.color === c && 'on'], style: { '--c': c }, 'aria-label': n, title: n,
            onclick: () => { S.color = c; redraw(); } })),
          h('label', { class: ['fp-color', 'fp-custom', !COLORS.some(([c]) => c === S.color) && 'on'], title: 'Eigene Farbe' }, icon('plus'),
            h('input', { type: 'color', value: S.color.toLowerCase(), 'aria-label': 'Eigene Farbe', oninput: (e) => { S.color = e.target.value.toUpperCase(); redraw(); } })))];
      if (roll) {
        parts.push(h('label', { class: 'row-toggle' }, h('span', null, 'Neue, volle Rolle'), ui.toggle({ checked: S.newRoll, label: 'Neue, volle Rolle', onChange: (v) => { S.newRoll = v; drawFoot(); } })));
        if (S.newRoll) parts.push(ui.segmented(SIZES.map(([value, label]) => ({ value, label })), S.size, (v) => { S.size = v; drawFoot(); }, { label: 'Rollengröße' }));
      }
      parts.push(ui.button(chosen() ? `Für ${word} ${head + 1} übernehmen` : 'Erst ein Filament wählen', { prominent: true, wide: true, disabled: !chosen(), onClick: ok }));
      foot.replaceChildren(...parts);
    }
    function redraw() { setNav(); drawHead(); drawList(); drawFoot(); }
    redraw();
  });
}
