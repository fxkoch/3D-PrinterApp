// Objects on the plate (the app's ObjectPlacementView): a bed map from above – tap an object to select it, drag it
// with the finger –, buttons to move, turn and tip it, lying faces (best first), size, copies and further models
// from the library. The layout goes to the cloud slicer as `placement` (API.md 16.3); without one OrcaSlicer
// arranges the single model itself. Footprints and faces are computed on the device (analyze-worker.js).

import { h, icon, morph, svg } from '../dom.js';
import * as ui from '../ui.js';

export const IDENTITY = [1, 0, 0, 0, 1, 0, 0, 0, 1];
const GAP = 6;   // mm between objects when arranging (room for a skirt / brim edge)

const mul = (A, B) => [0, 1, 2].flatMap((r) => [0, 1, 2].map((c) => A[r * 3] * B[c] + A[r * 3 + 1] * B[3 + c] + A[r * 3 + 2] * B[6 + c]));
const det = (m) => m[0] * (m[4] * m[8] - m[5] * m[7]) - m[1] * (m[3] * m[8] - m[5] * m[6]) + m[2] * (m[3] * m[7] - m[4] * m[6]);
const scaleOf = (M) => Math.cbrt(Math.abs(det(M)));
const clean = (M) => M.map((v) => (Math.abs(v) < 1e-12 ? 0 : Math.round(v * 1e6) / 1e6));
function rotZ(d) { const a = d * Math.PI / 180, c = Math.cos(a), s = Math.sin(a); return [c, -s, 0, s, c, 0, 0, 0, 1]; }
function rotX(d) { const a = d * Math.PI / 180, c = Math.cos(a), s = Math.sin(a); return [1, 0, 0, 0, c, -s, 0, s, c]; }
function rotY(d) { const a = d * Math.PI / 180, c = Math.cos(a), s = Math.sin(a); return [c, 0, s, 0, 1, 0, -s, 0, c]; }

// --- geometry on the bed ---
const abs = (o) => (o.hull ?? []).map(([x, y]) => [o.x + x, o.y + y]);
function separated(A, B, margin) {   // SAT for convex polygons
  for (const P of [A, B]) {
    for (let i = 0; i < P.length; i++) {
      const [ax, ay] = P[i], [bx, by] = P[(i + 1) % P.length];
      const nx = by - ay, ny = ax - bx, l = Math.hypot(nx, ny) || 1;
      let minA = Infinity, maxA = -Infinity, minB = Infinity, maxB = -Infinity;
      for (const [x, y] of A) { const d = (x * nx + y * ny) / l; minA = Math.min(minA, d); maxA = Math.max(maxA, d); }
      for (const [x, y] of B) { const d = (x * nx + y * ny) / l; minB = Math.min(minB, d); maxB = Math.max(maxB, d); }
      if (maxA + margin <= minB || maxB + margin <= minA) return true;
    }
  }
  return false;
}
function inside(pt, P) {
  let c = false;
  for (let i = 0, j = P.length - 1; i < P.length; j = i++) {
    const [xi, yi] = P[i], [xj, yj] = P[j];
    if ((yi > pt[1]) !== (yj > pt[1]) && pt[0] < (xj - xi) * (pt[1] - yi) / (yj - yi) + xi) c = !c;
  }
  return c;
}

/** Placement state of one slice sheet. `bed()` → [x, y], `item` the model of the sheet, `onChange()` after changes. */
export function createPlacement({ item, bed, margin = () => 0, supportAngle = 30, head = () => 0, onChange }) {
  let worker = null;
  let seq = 0;
  let nextKey = 1;
  const info = new Map();       // itemId → { state: 'loading'|'ready'|'error', faces, error }
  const P = { objects: [], selected: null, custom: false };

  function ensureWorker() {
    if (worker) return worker;
    worker = new Worker(new URL('../analyze-worker.js', import.meta.url), { type: 'module' });
    worker.onmessage = (e) => {
      const d = e.data;
      if (d.mode === 'place') {
        info.set(d.id, d.ok ? { state: 'ready', faces: d.faces } : { state: 'error', error: d.error });
        for (const o of P.objects) if (o.itemId === d.id) requestHull(o);
      } else if (d.mode === 'hull') {
        const o = P.objects.find((x) => x.req === d.req);
        if (o && d.ok) { o.hull = d.hull; o.size = d.size; keepOnBed(o); }
      }
      onChange();
    };
    worker.onerror = () => { for (const [k, v] of info) if (v.state === 'loading') info.set(k, { state: 'error', error: 'Analyse abgebrochen.' }); onChange(); };
    return worker;
  }

  function load(it) {
    if (info.has(it.id)) return;
    info.set(it.id, { state: 'loading' });
    ensureWorker().postMessage({ mode: 'place', id: it.id, url: `/api/library/${it.id}/file`, format: it.format, supportAngle });
  }
  function requestHull(o) {
    if (info.get(o.itemId)?.state !== 'ready') return;
    o.req = ++seq;
    ensureWorker().postMessage({ mode: 'hull', id: o.itemId, req: o.req, matrix: o.M });
  }
  function keepOnBed(o) {
    if (!o.hull?.length) return;
    const [bx, by] = bed(), m = margin();
    const xs = o.hull.map((p) => p[0]), ys = o.hull.map((p) => p[1]);
    const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys), maxY = Math.max(...ys);
    if (maxX - minX <= bx - 2 * m) o.x = Math.min(Math.max(o.x, m - minX), bx - m - maxX);
    if (maxY - minY <= by - 2 * m) o.y = Math.min(Math.max(o.y, m - minY), by - m - maxY);
  }

  function add(it, at = null) {
    load(it);
    const [bx, by] = bed();
    const o = { key: nextKey++, itemId: it.id, name: it.name, head: head(), M: [...IDENTITY], x: at?.[0] ?? bx / 2, y: at?.[1] ?? by / 2, hull: null, size: null, req: 0 };
    P.objects.push(o);
    P.selected = o.key;
    requestHull(o);
    return o;
  }

  const sel = () => P.objects.find((o) => o.key === P.selected) ?? null;
  function changed(o, hull = false) { P.custom = true; if (hull) requestHull(o); else keepOnBed(o); onChange(); }

  const api = {
    P, info,
    start() { if (!P.objects.length) add(item); },
    selected: sel,
    select(key) { P.selected = key; onChange(); },
    move(o, dx, dy) { o.x += dx; o.y += dy; changed(o); },
    setHead(o, hd) { o.head = hd; P.custom = true; onChange(); },
    heads() { return [...new Set(P.objects.map((o) => o.head ?? 0))]; },
    moveTo(o, x, y) { o.x = x; o.y = y; changed(o); },
    center(o) { const [bx, by] = bed(); o.x = bx / 2; o.y = by / 2; changed(o); },
    rotate(o, deg) { o.M = clean(mul(rotZ(deg), o.M)); changed(o, true); },
    tilt(o, axis, deg) { o.M = clean(mul(axis === 'x' ? rotX(deg) : rotY(deg), o.M)); changed(o, true); },
    lay(o, face) { const s = scaleOf(o.M); o.M = clean(face.R.map((v) => v * s)); changed(o, true); },
    scale(o, f) {
      const s = scaleOf(o.M);
      const t = Math.min(10, Math.max(0.1, s * f));
      o.M = clean(o.M.map((v) => v * t / s)); changed(o, true);
    },
    resetScale(o) { const s = scaleOf(o.M); o.M = clean(o.M.map((v) => v / s)); changed(o, true); },
    scaleOf,
    margin,
    duplicate(o) {
      const c = { ...o, key: nextKey++, M: [...o.M], x: o.x + (o.size?.[0] ?? 20) + GAP, req: 0 };
      P.objects.push(c); P.selected = c.key;
      c.req = o.req; requestHull(c); keepOnBed(c); P.custom = true;
      const spot = freeSpot(c); if (spot) { c.x = spot[0]; c.y = spot[1]; }
      onChange();
    },
    remove(o) {
      if (P.objects.length <= 1) return;
      P.objects = P.objects.filter((x) => x !== o); P.selected = P.objects[0]?.key ?? null; P.custom = true; onChange();
    },
    addItem(it) { const o = add(it); P.custom = true; const t = setInterval(() => { if (o.hull) { clearInterval(t); const s = freeSpot(o); if (s) { o.x = s[0]; o.y = s[1]; } onChange(); } }, 150); setTimeout(() => clearInterval(t), 30000); onChange(); },
    arrange() { arrange(); P.custom = true; onChange(); },
    reset() { P.objects = []; P.custom = false; add(item); onChange(); },
    problems() {
      const bad = new Set();
      const [bx, by] = bed(), m = margin();
      const polys = P.objects.map(abs);
      P.objects.forEach((o, i) => {
        const poly = polys[i];
        if (poly.some(([x, y]) => x < m - 0.01 || y < m - 0.01 || x > bx - m + 0.01 || y > by - m + 0.01)) bad.add(o.key);
        if (o.size && o.size[2] > (bed()[2] ?? 999)) bad.add(o.key);
        for (let j = i + 1; j < P.objects.length; j++) {
          if (poly.length >= 3 && polys[j].length >= 3 && !separated(poly, polys[j], 1)) { bad.add(o.key); bad.add(P.objects[j].key); }
        }
      });
      return bad;
    },
    ready() { return P.objects.every((o) => o.hull); },
    body() {
      if (!P.custom) return null;
      return { objects: P.objects.map((o) => ({ itemId: o.itemId, matrix: o.M, x: Math.round(o.x * 100) / 100, y: Math.round(o.y * 100) / 100, head: o.head ?? 0 })) };
    },
    signature() { return P.custom ? JSON.stringify(P.objects.map((o) => [o.itemId, o.M, Math.round(o.x * 10), Math.round(o.y * 10), o.head ?? 0])) : ''; },
    hit(pt) { for (let i = P.objects.length - 1; i >= 0; i--) { const poly = abs(P.objects[i]); if (poly.length >= 3 && inside(pt, poly)) return P.objects[i]; } return null; },
    close() { worker?.terminate(); worker = null; },
  };

  // A free place for o: scan the bed in 5 mm steps from the back left, first spot without overlap.
  function freeSpot(o) {
    if (!o.hull) return null;
    const [bx, by] = bed();
    const xs = o.hull.map((p) => p[0]), ys = o.hull.map((p) => p[1]);
    const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys), maxY = Math.max(...ys);
    const others = P.objects.filter((x) => x !== o && x.hull).map(abs);
    for (let y = by - maxY - 2; y >= -minY + 2; y -= 5) {
      for (let x = -minX + 2; x <= bx - maxX - 2; x += 5) {
        const poly = o.hull.map(([a, b]) => [x + a, y + b]);
        if (others.every((q) => separated(poly, q, GAP))) return [x, y];
      }
    }
    return null;
  }

  // Shelf packing of the boxes, rows centred, the whole block in the middle of the bed (like project.autoArrange).
  function arrange() {
    const [bx, by] = bed();
    const list = P.objects.filter((o) => o.size).sort((a, b) => b.size[1] - a.size[1]);
    const rows = [];
    let row = null;
    for (const o of list) {
      const w = o.size[0];
      if (!row || row.w + GAP + w > bx - 4) { row = { items: [], w: -GAP, h: 0 }; rows.push(row); }
      row.items.push(o); row.w += GAP + w; row.h = Math.max(row.h, o.size[1]);
    }
    const total = rows.reduce((s, r) => s + r.h, 0) + GAP * Math.max(0, rows.length - 1);
    let y = by / 2 + total / 2;
    for (const r of rows) {
      let x = bx / 2 - r.w / 2;
      for (const o of r.items) {
        const xs = o.hull.map((p) => p[0]), ys = o.hull.map((p) => p[1]);
        o.x = x - Math.min(...xs); o.y = y - Math.max(...ys);
        x += o.size[0] + GAP;
      }
      y -= r.h + GAP;
    }
  }

  return api;
}

// ---------- map ----------

/** SVG bed map. interactive: tap to select, drag to move (pointer events). */
export function bedMap(pl, { bed, color, margin = 0, interactive = false, onSelect, onDrop, cls }) {
  const [bx, by] = bed;
  const bad = pl.problems();
  const grid = [];
  for (let v = 25; v < Math.max(bx, by); v += 25) {
    if (v < bx) grid.push(svg('line', { x1: v, y1: 0, x2: v, y2: by }));
    if (v < by) grid.push(svg('line', { x1: 0, y1: v, x2: bx, y2: v }));
  }
  const shapes = pl.P.objects.map((o) => {
    const pts = abs(o);
    if (pts.length < 3) return svg('circle', { cx: o.x, cy: by - o.y, r: 6, class: 'pm-loading' });
    const selected = interactive && o.key === pl.P.selected;
    return svg('polygon', {
      points: pts.map(([x, y]) => `${x.toFixed(2)},${(by - y).toFixed(2)}`).join(' '),
      class: ['pm-obj', selected ? 'selected' : '', bad.has(o.key) ? 'bad' : ''].join(' ').trim(), 'data-obj': String(o.key),
      fill: typeof color === 'function' ? color(o) : color,
    });
  });
  const map = svg('svg', { class: `pm-map${interactive ? ' interactive' : ''}${cls ? ` ${cls}` : ''}`, viewBox: `-2 -2 ${bx + 4} ${by + 4}`,
    role: 'img', 'aria-label': 'Druckplatte von oben',
    // a new key every time: the page patcher replaces the map instead of keeping the old one without its handlers
    'data-key': interactive ? `map-${++mapCount}` : 'mini' },
  svg('rect', { x: 0, y: 0, width: bx, height: by, rx: 4, class: 'pm-bed' }),
  svg('g', { class: 'pm-grid' }, ...grid),
  margin > 0 && svg('rect', { x: margin, y: margin, width: bx - 2 * margin, height: by - 2 * margin, rx: 2, class: 'pm-safe' }),
  ...shapes);
  if (interactive) attachDrag(map, pl, { by, onSelect, onDrop });
  return map;
}
let mapCount = 0;

function attachDrag(svg, pl, { by, onSelect, onDrop }) {
  let drag = null;
  const toBed = (e) => {
    const r = svg.getBoundingClientRect();
    const vb = svg.viewBox.baseVal;
    const x = vb.x + (e.clientX - r.left) * vb.width / r.width, y = vb.y + (e.clientY - r.top) * vb.height / r.height;
    return [x, by - y];
  };
  svg.addEventListener('pointerdown', (e) => {
    const pt = toBed(e);
    const o = pl.hit(pt);
    if (!o) return;
    e.preventDefault();
    svg.setPointerCapture(e.pointerId);
    if (pl.P.selected !== o.key) onSelect(o.key);
    drag = { o, start: pt, x: o.x, y: o.y, moved: false };
  });
  svg.addEventListener('pointermove', (e) => {
    if (!drag) return;
    const pt = toBed(e);
    const dx = pt[0] - drag.start[0], dy = pt[1] - drag.start[1];
    if (!drag.moved && Math.hypot(dx, dy) < 1) return;
    drag.moved = true;
    const poly = svg.querySelector(`polygon[data-obj="${drag.o.key}"]`);
    poly?.setAttribute('transform', `translate(${dx.toFixed(2)} ${(-dy).toFixed(2)})`);
    drag.dx = dx; drag.dy = dy;
  });
  const end = () => {
    if (!drag) return;
    const d = drag; drag = null;
    if (d.moved) onDrop(d.o, d.x + d.dx, d.y + d.dy);
  };
  svg.addEventListener('pointerup', end);
  svg.addEventListener('pointercancel', end);
}

// ---------- sheet ----------

export function openPlacement(pl, { bed, color, models, heads = [], onDone }) {
  let closed = false;
  let step = 10;
  const sheet = ui.presentSheet({ label: 'Auf der Platte', onDismiss: () => close() });
  sheet.sheet.classList.add('placement-sheet');
  let node = h('div');
  sheet.body.append(node);
  function close() { if (!closed) { closed = true; sheet.close(); onDone?.(); } }
  pl.start();

  function btn(label, onClick, opts = {}) { return ui.button(label, { size: 'small', ...opts, onClick }); }

  function objectPanel(o) {
    const inf = pl.info.get(o.itemId);
    const s = pl.scaleOf(o.M);
    const parts = [
      h('div', { class: 'prow' }, h('span', { class: 't-headline grow ellipsis' }, o.name),
        h('span', { class: 't-caption secondary num' }, o.size ? `${o.size.map((v) => String(v).replace('.', ',')).join(' × ')} mm` : '…')),
      heads.length > 1 && h('div', { class: 'prow' }, h('span', { class: 't-body grow' }, 'Druckt mit'),
        ui.segmented(heads.map((x) => ({ value: x.index, label: x.label })), o.head ?? 0, (v) => pl.setHead(o, v), { label: 'Druckkopf' })),
      heads.length > 1 && h('p', { class: 't-caption secondary' }, 'Zweifarbig: z. B. Schrift-Einleger auf Kopf 3 (Glow), Körper auf Kopf 1 – an dieselbe Stelle legen.'),
      h('div', { class: 'pm-sub' }, 'Position'),
      h('div', { class: 'prow' }, h('span', { class: 't-body num grow' }, `X ${o.x.toFixed(1).replace('.', ',')} · Y ${o.y.toFixed(1).replace('.', ',')} mm`),
        ui.segmented([{ value: 1, label: '1 mm' }, { value: 10, label: '10 mm' }], step, (v) => { step = v; render(); }, { label: 'Schrittweite' })),
      h('div', { class: 'pm-pad' },
        btn('←', () => pl.move(o, -step, 0), { ariaLabel: 'Nach links' }),
        h('div', { class: 'pm-pad-col' }, btn('↑', () => pl.move(o, 0, step), { ariaLabel: 'Nach hinten' }), btn('↓', () => pl.move(o, 0, -step), { ariaLabel: 'Nach vorn' })),
        btn('→', () => pl.move(o, step, 0), { ariaLabel: 'Nach rechts' }),
        btn('Bettmitte', () => pl.center(o))),
      h('div', { class: 'pm-sub' }, 'Drehen auf dem Bett'),
      h('div', { class: 'pm-row' }, [-90, -15, -5, 5, 15, 90].map((d) => btn(`${d > 0 ? '+' : ''}${d}°`, () => pl.rotate(o, d)))),
      h('div', { class: 'pm-sub' }, 'Kippen (auf eine andere Seite legen)'),
      h('div', { class: 'pm-grid2' },
        btn('Nach vorn kippen', () => pl.tilt(o, 'x', 90)), btn('Nach hinten kippen', () => pl.tilt(o, 'x', -90)),
        btn('Nach links kippen', () => pl.tilt(o, 'y', -90)), btn('Nach rechts kippen', () => pl.tilt(o, 'y', 90)),
        btn('Umdrehen', () => pl.tilt(o, 'x', 180))),
      h('div', { class: 'pm-sub' }, 'Hinlegen auf'),
      inf?.state === 'loading' ? h('p', { class: 't-caption secondary' }, 'Flächen werden gesucht …')
        : inf?.state === 'error' ? h('p', { class: 't-caption c-red' }, inf.error)
          : !inf?.faces?.length ? h('p', { class: 't-caption secondary' }, 'Keine ebene Fläche gefunden – das Teil ist rund oder organisch geformt.')
            : h('div', { class: 'pm-faces' }, inf.faces.map((f, i) => h('button', { type: 'button', class: 'pm-face', onclick: () => pl.lay(o, f) },
              h('div', { class: 'grow' }, h('div', { class: ['t-subheadline', i === 0 && 'w600'] }, `Fläche ${i + 1}${i === 0 ? ' – empfohlen' : ''}`),
                h('div', { class: 't-caption secondary' }, `${f.contact} mm² auf dem Bett · ${String(f.height).replace('.', ',')} mm hoch · ${f.overhang < 50 ? 'kaum Stützen' : `${Math.round(f.overhang / 100)} cm² Überhang`}`)),
              icon('chev-r', 'tertiary')))),
      h('p', { class: 't-caption secondary' }, 'Empfohlen: viel Kontakt zum Bett und wenig Überhang. Für Festigkeit so legen, dass die Last entlang der Schichten läuft.'),
      h('div', { class: 'pm-sub' }, `Größe (${Math.round(s * 100)} %)`),
      h('div', { class: 'pm-row' }, [0.5, 0.9, 1.1, 2].map((f) => btn(`${Math.round(f * 100)} %`, () => pl.scale(o, f))),
        Math.abs(s - 1) > 0.001 && btn('100 %', () => pl.resetScale(o))),
      h('div', { class: 'pm-row' },
        btn('Duplizieren', () => pl.duplicate(o), { iconName: 'copy' }),
        pl.P.objects.length > 1 && btn('Entfernen', () => pl.remove(o), { iconName: 'trash', tone: 'red' })),
    ];
    return ui.panel('Ausgewählt', 'cube', parts);
  }

  async function addModel() {
    const list = models();
    if (!list.length) { ui.toast('Keine weiteren STL/OBJ-Modelle in der Bibliothek.'); return; }
    const pick = await ui.actionSheet({ title: 'Modell hinzufügen', actions: list.slice(0, 40).map((it) => ({ label: it.name, value: it.id })) });
    const it = list.find((x) => x.id === pick);
    if (it) pl.addItem(it);
  }

  function render() {
    if (closed) return;
    sheet.setNav(ui.navBar({ title: 'Auf der Platte', left: ui.navText('Fertig', close, { bold: true }) }));
    const b = bed();
    const o = pl.selected();
    const bad = pl.problems();
    node = morph(node, h('div', { class: 'stack placement' },
      h('div', { class: 'pm-map-wrap' }, bedMap(pl, { bed: b, color, margin: pl.margin(), interactive: true,
        onSelect: (key) => pl.select(key), onDrop: (obj, x, y) => pl.moveTo(obj, x, y) })),
      h('p', { class: ['t-caption', bad.size ? 'c-red' : 'secondary'] }, bad.size
        ? 'Rot umrandet: überlappt ein anderes Objekt oder ragt über den Rand – verschieben, drehen oder kleiner machen.'
        : 'Objekt antippen zum Auswählen, mit dem Finger verschieben.'),
      pl.P.objects.length > 1 && h('div', { class: 'x-pages' }, pl.P.objects.map((x, i) => h('button', {
        type: 'button', class: ['chip', 'x-page', x.key === pl.P.selected && 'active'], onclick: () => pl.select(x.key),
      }, `${i + 1}: ${x.name}`))),
      o && objectPanel(o),
      ui.panel('Platte', 'grid',
        h('div', { class: 'pm-row' },
          btn('Modell hinzufügen', addModel, { iconName: 'plus' }),
          btn('Alle anordnen', () => pl.arrange(), { iconName: 'grid' })),
        h('p', { class: 't-caption secondary' }, 'Weitere STL/OBJ-Modelle aus der Bibliothek kommen mit auf diese Platte. „Alle anordnen“ legt alles in Reihen in die Mitte.'),
        pl.P.custom && h('div', null, ui.plain('Zurücksetzen – der Slicer ordnet selbst an', { cls: 't-footnote', onClick: () => pl.reset() })))));
  }
  render();
  return { render, close, get closed() { return closed; } };
}
