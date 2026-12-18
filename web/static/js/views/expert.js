// Expert mode (the app's SlicerOptionsView / SlicerOptionAdvisor): every setting of the vendor slicer with explanation
// (meaning, more/less, example) and a recommendation for the printer and the material. The values go to OrcaSlicer as
// overrides (API.md 16.3 `options`) and are remembered per printer model in this browser.

import { h, icon, morph } from '../dom.js';
import * as ui from '../ui.js';

let catalogPromise = null;
export function loadCatalog() {
  catalogPromise ??= fetch(new URL('../../data/slicer-options.json', import.meta.url), { credentials: 'same-origin' })
    .then((r) => { if (!r.ok) throw new Error(String(r.status)); return r.json(); })
    .catch((e) => { catalogPromise = null; throw e; });
  return catalogPromise;
}

const VENDOR = { snapmakerU1: 'Snapmaker', kobraS1: 'Anycubic' };
export const SLICER = { snapmakerU1: 'Snapmaker Orca', kobraS1: 'Anycubic Slicer Next' };

// SlicerOptionAdvisor.materialRules
const RULES = [
  [['TPU', 'TPE'], 'reduce_infill_retraction', '1', 'Weiche Filamente vertragen wenige Rückzüge – so wird der Filamentschub nicht gestaucht.'],
  [['TPU', 'TPE'], 'reduce_crossing_wall', '0', 'Bei TPU sind kurze Wege wichtiger als Umwege; Fäden fallen kaum auf.'],
  [['PETG', 'PETG-CF'], 'reduce_crossing_wall', '1', 'PETG zieht gern Fäden – Umwege um Wände vermeiden Klumpen auf der Oberfläche.'],
  [['PETG', 'PETG-CF'], 'wipe_on_loops', '1', 'PETG sondert an der Naht gern ein Tröpfchen ab; das Abwischen an der Schleife verdeckt es.'],
  [['ABS', 'ASA', 'PC', 'PA', 'PA-CF', 'PAHT-CF'], 'draft_shield', 'enabled', 'Zugluftschutz hält die Wärme um das Teil und verringert Verzug bei diesem Material.'],
];

export function recommendation(o, model, material) {
  const t = String(material ?? '').toUpperCase();
  const rule = RULES.find((r) => r[1] === o.key && r[0].includes(t));
  if (rule) return { value: rule[2], reason: rule[3] };
  const v = o.vendor?.[model];
  return v == null ? null : { value: v, reason: `Werksprofil von ${VENDOR[model] ?? model} (0,20 mm Standard).` };
}

const storeKey = (model) => `ms.expert.${model}`;
export function loadOptions(model) {
  try {
    const v = JSON.parse(localStorage.getItem(storeKey(model)) || '{}');
    return v && typeof v === 'object' && !Array.isArray(v) ? Object.fromEntries(Object.entries(v).filter(([, x]) => typeof x === 'string')) : {};
  } catch { return {}; }
}
export function saveOptions(model, options) {
  try {
    if (Object.keys(options).length) localStorage.setItem(storeKey(model), JSON.stringify(options));
    else localStorage.removeItem(storeKey(model));
  } catch { /* private mode */ }
}

function display(o, value) {
  if (value == null || value === '') return '–';
  if (o.kind === 'bool') return value === '1' ? 'an' : 'aus';
  if (o.kind === 'choice') return o.choices.find((c) => c[0] === value)?.[1] ?? value;
  return o.unit ? `${value} ${o.unit}` : value;
}

const fmtNum = (v) => String(v).replace('.', ',');

// Same rules as orcajob.expert_options – checked here so a typo shows at once, not after the upload.
function valid(o, raw) {
  const v = raw.trim().replace(',', '.');
  const num = /^-?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)$/;
  if (o.kind === 'text') return raw.trim().length <= 200;
  if (o.kind === 'int' && !/^-?[0-9]+$/.test(v)) return false;
  if (o.kind === 'float' && !num.test(v)) return false;
  if ((o.kind === 'floatOrPercent' || o.kind === 'percent') && !num.test(v.replace(/%$/, ''))) return false;
  if ((o.kind === 'int' || o.kind === 'float') && ((o.min != null && Number(v) < o.min) || (o.max != null && Number(v) > o.max))) return false;
  return true;
}

/** Opens the list over the slice sheet. `options` is changed in place; onChange(options) after every change. */
export function openExpert({ model, material, options, nativeKeys = [], onChange }) {
  let closed = false;
  const sheet = ui.presentSheet({ label: 'Slicer-Einstellungen', onDismiss: () => close() });
  sheet.sheet.classList.add('expert-sheet');
  let node = h('div');
  sheet.body.append(node);
  let cat = null;
  let failed = false;
  let search = '';
  let page = null;
  const open = new Set();

  function close() { if (!closed) { closed = true; sheet.close(); } }
  loadCatalog().then((c) => { cat = c; page = c.pages[0]; render(); }, () => { failed = true; render(); });

  function set(key, value) {
    if (value == null) delete options[key]; else options[key] = value;
    onChange(options);
    render();
  }

  function control(o, cur, rec) {
    const shown = cur ?? rec?.value ?? '';
    if (o.kind === 'bool') {
      return ui.toggle({ checked: shown === '1', label: o.title, onChange: (v) => set(o.key, v ? '1' : '0') });
    }
    if (o.kind === 'choice') {
      return h('label', { class: 'inline-picker' }, h('span', { class: 'value' }, display(o, shown), icon('chev-ud')),
        h('select', { 'aria-label': o.title, onchange: (e) => set(o.key, e.target.value) },
          !shown && h('option', { value: '', selected: true, disabled: true }, 'Standard'),
          o.choices.map(([v, l]) => h('option', { value: v, selected: v === shown }, l))));
    }
    return h('span', { class: 'x-input-wrap' },
      h('input', {
        class: ['field', 'x-input', cur != null && 'changed'], type: 'text', inputmode: o.kind === 'text' ? 'text' : 'decimal',
        value: cur ?? '', placeholder: rec?.value ?? 'Standard', 'aria-label': o.title, autocomplete: 'off', spellcheck: 'false',
        onchange: (e) => {
          const raw = e.target.value;
          if (!raw.trim()) { set(o.key, null); return; }
          if (!valid(o, raw)) {
            e.target.classList.add('invalid');
            ui.toast(`Ungültiger Wert für „${o.title}“${o.min != null || o.max != null ? ` (${fmtNum(o.min ?? '…')}–${fmtNum(o.max ?? '…')} ${o.unit})` : ''}`);
            return;
          }
          set(o.key, o.kind === 'text' ? raw.trim() : raw.trim().replace(',', '.'));
        },
      }),
      o.unit && h('span', { class: 't-caption secondary' }, o.unit));
  }

  function detail(o, cur, rec) {
    const d = o.detail ?? {};
    const line = (glyph, title, text, cls) => text && h('div', { class: 'x-effect' }, h('span', { class: ['x-glyph', cls], 'aria-hidden': 'true' }, glyph),
      h('div', null, h('div', { class: 't-caption w600 secondary' }, title), h('div', { class: 't-footnote' }, text)));
    const range = [o.min != null && o.max != null ? `Bereich ${fmtNum(o.min)} – ${fmtNum(o.max)}` : null, o.unit ? `Einheit: ${o.unit}` : null].filter(Boolean).join(' · ');
    return h('div', { class: 'x-detail' },
      d.meaning ? h('p', { class: 't-footnote' }, d.meaning) : h('p', { class: 't-footnote' }, o.summary),
      d.diagram && h('p', { class: 't-caption secondary' }, `Wenig: ${d.diagram[0]} · Viel: ${d.diagram[1]}`),
      line('▲', 'Mehr / an', d.more, 'c-green'),
      line('▼', 'Weniger / aus', d.less, 'c-orange'),
      line('●', 'Beispiel', d.example, 'c-accent'),
      d.meaning && h('p', { class: 't-caption secondary' }, `Aus dem Slicer: ${o.summary}`),
      range && h('p', { class: 't-caption secondary' }, range),
      rec && h('div', { class: 'x-effect' }, icon('bulb', 'c-yellow'),
        h('div', null, h('div', { class: 't-footnote w600' }, `Empfehlung: ${display(o, rec.value)}`), h('div', { class: 't-caption secondary' }, rec.reason))),
      h('div', { class: 'btn-row' },
        rec && cur !== rec.value && ui.button('Empfehlung übernehmen', { size: 'small', prominent: true, onClick: () => set(o.key, rec.value) }),
        cur != null && ui.button('Auf Standard zurücksetzen', { size: 'small', tone: 'red', onClick: () => set(o.key, null) })),
      h('p', { class: 't-caption2 tertiary' }, `Einstellung: ${o.key}`));
  }

  function row(o) {
    const cur = options[o.key] ?? null;
    const rec = recommendation(o, model, material);
    const isOpen = open.has(o.key);
    return h('div', { class: 'x-row-wrap', 'data-key': o.key },
      h('div', { class: 'prow x-row' },
        h('span', { class: ['t-body', 'grow', 'x-title', cur != null && 'changed'] }, o.title),
        control(o, cur, rec),
        h('button', { type: 'button', class: 'x-info', 'aria-label': `Erklärung: ${o.title}`, 'aria-expanded': String(isOpen),
          onclick: () => { if (isOpen) open.delete(o.key); else open.add(o.key); render(); } }, icon('info'))),
      isOpen && detail(o, cur, rec));
  }

  function render() {
    if (closed) return;
    const n = Object.keys(options).length;
    sheet.setNav(ui.navBar({ title: 'Slicer-Einstellungen', left: ui.navText('Fertig', close, { bold: true }) }));
    if (failed) {
      node = morph(node, h('div', null, ui.contentUnavailable({ iconName: 'warn', title: 'Liste nicht geladen', text: 'Die Einstellungsliste konnte nicht geladen werden. Bitte später noch einmal öffnen.' })));
      return;
    }
    if (!cat) { node = morph(node, h('div', null, ui.spinner(null, 'pad'))); return; }
    const all = cat.options.filter((o) => o.printers.includes(model) && !nativeKeys.includes(o.key));
    const q = search.trim().toLowerCase();
    const visible = q
      ? all.filter((o) => [o.title, o.summary, o.key, o.group, o.detail?.meaning ?? ''].some((t) => t.toLowerCase().includes(q)))
      : all.filter((o) => o.page === page);
    const groups = [];
    for (const o of visible) {
      const name = q ? `${o.page} · ${o.group}` : o.group;
      let g = groups.find((x) => x.name === name);
      if (!g) groups.push(g = { name, items: [] });
      g.items.push(o);
    }
    const changedOnPage = (p) => all.filter((o) => o.page === p && options[o.key] != null).length;
    node = morph(node, h('div', { class: 'stack expert' },
      ui.searchField({ name: 'expert-search', placeholder: 'Einstellung suchen', value: search, onInput: (v) => { search = v; render(); } }),
      !q && h('div', { class: 'x-pages' }, cat.pages.map((p) => h('button', {
        type: 'button', class: ['chip', 'x-page', p === page && 'active'], 'aria-pressed': String(p === page),
        onclick: () => { page = p; render(); sheet.body.scrollTop = 0; },
      }, p, changedOnPage(p) ? h('span', { class: 'x-count' }, String(changedOnPage(p))) : null))),
      h('p', { class: 't-caption secondary' }, `Alle Einstellungen aus ${SLICER[model] ?? 'dem Slicer'} mit Erklärung (ⓘ) und Empfehlung für dein Material. `
        + 'Blau markierte Werte weichen vom Standard ab und haben Vorrang vor den automatischen Material-Tipps. Leere Felder nehmen den Standard.'),
      groups.length ? groups.map((g) => ui.group({ header: g.name }, g.items.map(row)))
        : h('p', { class: 't-body secondary pad' }, 'Keine Einstellung gefunden.'),
      n > 0 && h('div', null, ui.button(`Alle ${n} Änderungen zurücksetzen`, { tone: 'red', wide: true, onClick: async () => {
        const ok = await ui.alertDialog({ title: 'Alle Änderungen zurücksetzen?', message: 'Alle Experten-Einstellungen für diesen Drucker gehen auf den Standard zurück.',
          buttons: [{ label: 'Abbrechen', value: false }, { label: 'Zurücksetzen', value: true, destructive: true }] });
        if (!ok) return;
        for (const k of Object.keys(options)) delete options[k];
        onChange(options); render();
      } }))));
  }
  render();
  return { close };
}
