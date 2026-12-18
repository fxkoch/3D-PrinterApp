// "So liegt es auf dem Bett": 3D preview of a G-code in the library – after slicing and in the library item, before
// it goes to the printer. The Pi parses the file once (same parser and cache as the live preview, API.md 19.6); the
// shared renderer (/static/live/preview3d.js) shows it with a layer slider.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import { get } from '../api.js';
import { changed } from '../store.js';

const views = new Map();   // itemId → {host, viewer, state, key, layer, total, error, polling}
let mod = null;
const loadModule = () => (mod ??= import(new URL('../../live/preview3d.js', import.meta.url).href));
const dark = window.matchMedia?.('(prefers-color-scheme: dark)');
const theme = () => (dark?.matches
  ? { ghost: '#FFFFFF', ghostOpacity: 0.12, plate: '#EBEBF5', plateOpacity: 0.3, grid: '#545458', gridOpacity: 0.5 }
  : { ghost: '#000000', ghostOpacity: 0.12, plate: '#3C3C43', plateOpacity: 0.3, grid: '#3C3C43', gridOpacity: 0.12 });

function entry(id) {
  let v = views.get(id);
  if (!v) { v = { host: h('div', { class: 'pv-host' }), viewer: null, state: null, key: null, layer: null, total: 0, error: null, polling: false }; views.set(id, v); }
  return v;
}

async function poll(id) {
  const v = entry(id);
  if (v.polling) return;
  v.polling = true;
  try {
    for (let i = 0; i < 120; i++) {
      const r = await get(`/api/library/${id}/preview`);
      v.state = r.preview;
      changed();
      if (r.preview.state === 'ready') { await load(id, r.preview); return; }
      if (r.preview.state === 'failed') return;
      await new Promise((res) => setTimeout(res, 2000));
    }
  } catch (err) {
    v.error = err.message; changed();
  } finally {
    v.polling = false;
  }
}

async function load(id, p) {
  const v = entry(id);
  if (v.key === p.key) return;
  try {
    const [m, res] = await Promise.all([loadModule(), fetch(p.url, { credentials: 'same-origin' })]);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const buf = await res.arrayBuffer();
    if (!v.viewer) {
      try { v.viewer = m.createPreview(v.host); } catch { throw new Error('Die 3D-Ansicht braucht WebGL – dieser Browser kann es nicht.'); }
      v.viewer.setTheme(theme());
    }
    const info = v.viewer.load(buf);
    v.viewer.setColors('#0A84FF', null);
    v.total = info.layerCount;
    v.layer = info.layerCount;
    v.viewer.setProgress({ layer: v.layer });
    v.key = p.key;
  } catch (err) {
    v.error = err.message?.startsWith('Die 3D') ? err.message : `Vorschau fehlgeschlagen: ${err.message}`;
  }
  changed();
}

function mount(id) {
  const v = views.get(id);
  const stage = document.querySelector(`.pv-stage[data-lib="${id}"]`);
  if (v && stage && v.host.parentNode !== stage) stage.append(v.host);
}

// colors: per-head colours of the print (e.g. ['#222222', null, null, '#39FF14']) for multi-colour plates.
export function gcodePreviewPanel(itemId, { colors = null } = {}) {
  if (!itemId) return null;
  const v = entry(itemId);
  if (!v.state && !v.polling && !v.error) poll(itemId);
  const ready = !!v.key && v.viewer;
  if (ready && colors?.some(Boolean)) v.viewer.setColors(colors.find(Boolean), colors);
  queueMicrotask(() => mount(itemId));
  const text = v.error ?? (v.state?.state === 'failed' ? v.state.text : v.state?.text ?? 'Vorschau wird vorbereitet …');
  return ui.panel('So liegt es auf dem Bett', 'cube',
    h('div', { class: ['pv-wrap', !ready && 'waiting'] },
      h('div', { class: 'pv-stage', 'data-keep': '', 'data-lib': itemId, 'data-key': `lib-${itemId}` }),
      ready && h('button', { type: 'button', class: 'pv-reset glass', 'aria-label': 'Ansicht zurücksetzen', onclick: () => v.viewer?.home() }, icon('rotate3d')),
      ready && h('span', { class: 'pv-layer glass num' }, `Schicht ${v.layer} / ${v.total}`),
      !ready && h('div', { class: 'pv-wait' }, v.error || v.state?.state === 'failed' ? icon('warn', 'c-orange') : ui.spinnerIcon(), h('span', { class: 't-footnote' }, text))),
    ready && v.total > 1 && h('div', { class: 'pv-scrub' },
      h('input', { type: 'range', class: 'slider', min: '1', max: String(v.total), step: '1', value: String(v.layer),
        'aria-label': 'Schicht wählen', style: { '--p': ((v.layer - 1) / Math.max(1, v.total - 1)).toFixed(3) },
        oninput: (e) => { v.layer = Number(e.target.value); v.viewer.setProgress({ layer: v.layer }); changed(); } })));
}
