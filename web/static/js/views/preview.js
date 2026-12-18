// Panel "So wird es fertig" in the printer detail (DESIGN.md 3.20, API.md 19.5): asks the Pi for the preview of the
// running print, loads the MSPV data once per key and hands it to the shared renderer (/static/live/preview3d.js,
// loaded only when needed). The layer comes from the live status. The canvas lives in a data-keep stage so the page
// patcher never touches it.

import { objectLabel } from './objects.js';
import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import { get } from '../api.js';
import { store, changed, putPreview, onChange } from '../store.js';

const views = new Map();   // printerId -> entry
let mod = null;
const loadModule = () => (mod ??= import(new URL('../../live/preview3d.js', import.meta.url).href));
const dark = window.matchMedia?.('(prefers-color-scheme: dark)');

function theme() {
  return dark?.matches
    ? { ghost: '#FFFFFF', ghostOpacity: 0.12, plate: '#EBEBF5', plateOpacity: 0.3, grid: '#545458', gridOpacity: 0.5, accent: '#0A84FF' }
    : { ghost: '#000000', ghostOpacity: 0.12, plate: '#3C3C43', plateOpacity: 0.3, grid: '#3C3C43', gridOpacity: 0.12, accent: '#007AFF' };
}
dark?.addEventListener?.('change', () => { for (const v of views.values()) v.viewer?.setTheme(theme()); changed(); });

function entry(printerId) {
  let v = views.get(printerId);
  if (!v) {
    v = { host: h('div', { class: 'pv-host' }), viewer: null, key: null, loadingKey: null, error: null, flags: 0, requestedFile: null, requestedAt: 0, misses: 0, pollAt: 0 };
    views.set(printerId, v);
  }
  return v;
}

function requestState(printerId, fileName, force = false) {
  const v = entry(printerId);
  if (!force && v.requestedFile === fileName && Date.now() - v.requestedAt < 60000) return;
  v.requestedFile = fileName;
  v.requestedAt = Date.now();
  get(`/api/printers/${printerId}/preview`).then((r) => { if (r?.preview) putPreview(r.preview); }, (err) => { v.error = err.message; changed(); });
}

async function loadData(printerId, p) {
  const v = entry(printerId);
  if (v.loadingKey === p.key || v.key === p.key) return;
  if (typeof p.url !== 'string' || !p.url.startsWith(`/api/printers/${printerId}/preview.bin`)) return;
  v.loadingKey = p.key;
  v.error = null;
  try {
    const [m, res] = await Promise.all([loadModule(), fetch(p.url, { credentials: 'same-origin' })]);
    if (res.status === 404) { v.loadingKey = null; requestState(printerId, p.file, true); return; }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const buf = await res.arrayBuffer();
    if (!v.viewer) {
      try { v.viewer = m.createPreview(v.host); } catch { throw new Error('Die 3D-Ansicht braucht WebGL – dieser Browser kann es nicht.'); }
      v.viewer.setTheme(theme());
    }
    const info = v.viewer.load(buf);
    v.flags = info.flags;
    v.key = p.key;
  } catch (err) {
    v.error = err.message?.startsWith('Die 3D') ? err.message : `Vorschau fehlgeschlagen: ${err.message}`;
  } finally {
    if (v.loadingKey === p.key) v.loadingKey = null;
    changed();
  }
}

function colorsFor(printer, s, accent) {
  const fil = s?.filaments ?? [];
  const slot = s?.activeTool ?? s?.filamentBox?.activeSlot ?? null;
  const pick = (f) => (f?.present && /^#[0-9a-f]{6}$/i.test(f.color ?? '') ? f.color : null);
  const primary = (slot != null ? pick(fil[slot]) : null) ?? accent;
  // Bambu maps G-code tools to AMS slots per print – only the active colour is reliable there.
  const heads = printer.kind === 'bambuLAN' ? null : fil.slice(0, 4).map(pick);
  return { primary, heads };
}

// Attach the persistent canvas host to the stage of the current render.
function mount(printerId) {
  const v = views.get(printerId);
  const stage = document.querySelector(`.pv-stage[data-pid="${printerId}"]`);
  if (v && stage && v.host.parentNode !== stage) stage.append(v.host);
}

// Viewers whose stage left the page (other screen, print over) give their WebGL context back.
onChange(() => setTimeout(() => {
  for (const [id, v] of views) {
    if (v.host.isConnected) { v.misses = 0; continue; }
    v.misses += 1;
    if (v.misses >= 3) { v.viewer?.dispose(); views.delete(id); }
  }
}, 0));

export function previewPanel(printer, st) {
  if (!store.session.features?.preview) return null;
  const s = st?.status;
  if (!s || !s.isActive || s.isIdle || !s.fileName) return null;
  const v = entry(printer.id);
  const p = store.features.previews[printer.id];
  if (!p || p.file !== s.fileName) requestState(printer.id, s.fileName);
  else if (p.state === 'loading' && !store.live && Date.now() - v.pollAt > 4000) { v.pollAt = Date.now(); requestState(printer.id, s.fileName, true); }
  if (p?.state === 'none') return null;
  const title = (...content) => ui.panel('So wird es fertig', 'cube', ...content);
  if (p?.state === 'unavailable') return title(h('p', { class: 't-caption secondary' }, p.text));
  if (p?.state === 'failed') return title(h('p', { class: 't-footnote c-orange' }, p.text));
  if (v.error && !v.viewer) return title(h('p', { class: 't-footnote c-orange' }, v.error));

  const ready = p?.state === 'ready' && p.file === s.fileName;
  if (ready) loadData(printer.id, p);
  const shown = ready && v.key === p.key && v.viewer;
  const { primary, heads } = colorsFor(printer, s, theme().accent);
  let layerText = null;
  if (shown) {
    v.viewer.setColors(primary, heads);
    const total = v.viewer.layerCount || (s.totalLayers > 0 ? s.totalLayers : 0);
    const liveNow = s.currentLayer > 0 ? s.currentLayer : null;
    let cur;
    if (v.scrub != null) cur = v.viewer.setProgress({ layer: Math.min(v.scrub, total) });
    else cur = v.viewer.setProgress({ layer: s.currentLayer, z: s.z, progress: s.progress });
    v.viewer.setOnly?.(!!v.only);
    // Live: the nozzle as a red marker, everything printed so far in this layer yellow (not while looking at other layers).
    const printing = v.scrub == null && s.state === 'printing' && s.x != null;
    const path = v.viewer.setNozzle?.(printing ? { x: s.x, y: s.y, z: s.z } : null);
    v.now = v.scrub ?? liveNow ?? cur + 1;
    v.total = total;
    layerText = `Schicht ${Math.max(0, v.now)} / ${total}${v.scrub != null ? '' : ' · live'}`;
    if (printing) {
      const obj = s.currentObject ? objectLabel(s.currentObject) : null;
      v.nozzleText = `Düse bei X ${Math.round(s.x)} / Y ${Math.round(s.y)} mm${obj ? ` · druckt ${obj}` : ''} · rot: Düse, gelb: in dieser Schicht schon gedruckt`;
    } else v.nozzleText = null;
  }
  queueMicrotask(() => mount(printer.id));
  const waitText = !p ? 'Vorschau wird vorbereitet …' : p.state === 'loading' ? p.text : ready ? 'Vorschau wird gezeichnet …' : p.text;
  return title(
    h('div', { class: ['pv-wrap', !shown && 'waiting'] },
      h('div', { class: 'pv-stage', 'data-keep': '', 'data-pid': printer.id, 'data-key': `pv-${printer.id}` }),
      shown && h('button', { type: 'button', class: 'pv-reset glass', 'aria-label': 'Ansicht zurücksetzen', title: 'Ansicht zurücksetzen', onclick: () => v.viewer?.home() }, icon('rotate3d')),
      shown && layerText && h('span', { class: 'pv-layer glass num' }, layerText),
      shown && v.nozzleText && h('p', { class: 'pv-nozzle t-caption secondary num' }, v.nozzleText),
      !shown && h('div', { class: 'pv-wait' }, ui.spinnerIcon(), waitText && h('span', { class: 't-footnote' }, waitText))),
    shown && v.total > 1 && h('div', { class: 'pv-scrub' },
      h('input', { type: 'range', class: 'slider', min: '1', max: String(v.total), step: '1', value: String(Math.max(1, v.now)),
        'aria-label': 'Schicht wählen', style: { '--p': ((Math.max(1, v.now) - 1) / Math.max(1, v.total - 1)).toFixed(3) },
        oninput: (e) => { v.scrub = Number(e.target.value); changed(); } }),
      h('div', { class: 'pv-scrub-row' },
        ui.button('‹', { size: 'small', ariaLabel: 'Vorherige Schicht', onClick: () => { v.scrub = Math.max(1, (v.scrub ?? v.now) - 1); changed(); } }),
        ui.button('›', { size: 'small', ariaLabel: 'Nächste Schicht', onClick: () => { v.scrub = Math.min(v.total, (v.scrub ?? v.now) + 1); changed(); } }),
        ui.button('Live', { size: 'small', prominent: v.scrub == null, onClick: () => { v.scrub = null; changed(); } }),
        h('label', { class: 'row-toggle grow' }, h('span', null, 'Nur diese Schicht'),
          ui.toggle({ checked: !!v.only, label: 'Nur diese Schicht', onChange: (on) => { v.only = on; changed(); } })))),
    v.error && h('p', { class: 't-footnote c-orange' }, v.error),
    h('p', { class: 't-caption secondary' }, 'Farbig: schon gedruckt · durchsichtig: kommt noch. Ziehen zum Drehen, mit zwei Fingern zoomen.',
      shown && (v.flags & 1) ? ' Vereinfacht: alle Bahnen, ausgedünnt.' : shown && (v.flags & 2) ? ' Vereinfacht: nur ein Teil der Schichten.' : ''));
}
