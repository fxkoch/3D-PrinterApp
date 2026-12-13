// "Zerschneiden" (library item, STL/OBJ): up to three planar cuts chosen by direction and position, dowels printed
// along or none, pieces cut sideways turned so their cut face lies on the bed. Two small views show where the cuts
// go. Server: POST /api/library/{id}/split with "cuts" (cloud/meshcut.py manual_split), GET …/size for the model's size.

import { h, svg, icon } from '../dom.js';
import * as ui from '../ui.js';
import { get, post } from '../api.js';

const AXES = [['x', 'Länge (X)'], ['y', 'Breite (Y)'], ['z', 'Höhe (Z)']];
const IDX = { x: 0, y: 1, z: 2 };
const mm = (v) => `${String(Math.round(v * 10) / 10).replace('.', ',')} mm`;

export async function openCut(item) {
  const sheet = ui.presentSheet({ label: `${item.name} zerschneiden`, onDismiss: () => sheet.close() });
  sheet.setNav(ui.navBar({ title: 'Zerschneiden', left: ui.navText('Abbrechen', () => sheet.close()) }));
  sheet.body.replaceChildren(ui.spinner('Modell wird vermessen …', 'pad'));
  let size;
  try {
    size = (await get(`/api/library/${item.id}/size`)).size;
  } catch (err) {
    sheet.body.replaceChildren(h('p', { class: 'callout-line c-red pad' }, icon('xmark-octagon'), h('span', null, err.message)));
    return;
  }
  // the first cut across the longest side, in the middle
  const longest = ['x', 'y', 'z'][size.indexOf(Math.max(...size))];
  const S = { cuts: [{ axis: longest, at: Math.round(size[IDX[longest]] * 5) / 10 }], dowels: true, layFlat: true, busy: false };

  const preview = h('div', { class: 'cut-views' });
  const rowsBox = h('div', { class: 'stack' });
  const optsBox = h('div', { class: 'stack' });
  const goBox = h('div', { class: 'stack' });
  sheet.body.replaceChildren(
    h('p', { class: 'lead' }, h('b', null, item.name), h('br'), `${mm(size[0])} × ${mm(size[1])} × ${mm(size[2])} (Länge × Breite × Höhe)`),
    preview, rowsBox, optsBox, goBox);

  // two views: from the front (X across, Z up) and from above (X across, Y up); cut lines in the accent colour
  function drawPreview() {
    const view = (title, a, b) => {
      const W = 150, H = 110, pad = 8;
      const s = Math.min((W - 2 * pad) / Math.max(size[a], 1), (H - 2 * pad) / Math.max(size[b], 1));
      const w = size[a] * s, hgt = size[b] * s, x0 = (W - w) / 2, y0 = (H - hgt) / 2;
      const lines = S.cuts.map((c) => {
        const k = IDX[c.axis];
        if (k === a) { const x = x0 + c.at * s; return svg('line', { x1: x, y1: y0 - 4, x2: x, y2: y0 + hgt + 4, class: 'cut-line' }); }
        if (k === b) { const y = y0 + hgt - c.at * s; return svg('line', { x1: x0 - 4, y1: y, x2: x0 + w + 4, y2: y, class: 'cut-line' }); }
        return null;
      });
      return h('figure', { class: 'cut-view' },
        svg('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': title },
          svg('rect', { x: x0, y: y0, width: w, height: hgt, rx: 2, class: 'cut-box' }), ...lines),
        h('figcaption', null, title));
    };
    preview.replaceChildren(view('Von vorn', 0, 2), view('Von oben', 0, 1),
      h('p', { class: 't-caption secondary cut-count' }, `Ergibt bis zu ${axisPieces()} Teile`));
  }
  // pieces: per direction (cuts + 1), multiplied
  function axisPieces() {
    return ['x', 'y', 'z'].reduce((n, a) => n * (S.cuts.filter((c) => c.axis === a).length + 1), 1);
  }

  function cutRow(c, i) {
    const k = IDX[c.axis];
    const max = Math.max(2, size[k] - 1);
    const value = h('span', { class: 'value num' }, mm(c.at));
    const slider = h('input', { type: 'range', min: '1', max: String(max), step: '0.5', value: String(c.at), 'aria-label': `Schnitt ${i + 1}: Position`,
      oninput: (e) => { c.at = Number(e.target.value); value.textContent = mm(c.at); drawPreview(); } });
    const minus = (d) => { c.at = Math.min(max, Math.max(1, Math.round((c.at + d) * 2) / 2)); slider.value = String(c.at); value.textContent = mm(c.at); drawPreview(); };
    return h('div', { class: 'panel cut-row' },
      h('div', { class: 'prow' }, h('span', { class: 't-subheadline w600 grow' }, `Schnitt ${i + 1}`),
        S.cuts.length > 1 && ui.plain('Entfernen', { cls: 't-footnote destructive', onClick: () => { S.cuts.splice(i, 1); drawRows(); drawPreview(); } })),
      ui.segmented(AXES.map(([value, label]) => ({ value, label })), c.axis, (v) => {
        c.axis = v; c.at = Math.round(size[IDX[v]] * 5) / 10; drawRows(); drawPreview();
      }, { label: `Schnitt ${i + 1}: Richtung` }),
      h('div', { class: 'prow' }, h('span', { class: 't-caption secondary' }, c.axis === 'z' ? 'Höhe vom Boden' : 'Abstand vom Rand'), value),
      h('div', { class: 'cut-slider' },
        ui.button('−', { size: 'small', tone: 'gray', ariaLabel: '0,5 mm weniger', onClick: () => minus(-0.5) }),
        slider,
        ui.button('+', { size: 'small', tone: 'gray', ariaLabel: '0,5 mm mehr', onClick: () => minus(0.5) })));
  }
  function drawRows() {
    rowsBox.replaceChildren(...S.cuts.map(cutRow),
      S.cuts.length < 3 && h('div', null, ui.plain('Weiteren Schnitt hinzufügen', { iconName: 'plus', cls: 't-subheadline', onClick: () => {
        const free = ['x', 'y', 'z'].find((a) => !S.cuts.some((c) => c.axis === a)) ?? longest;
        S.cuts.push({ axis: free, at: Math.round(size[IDX[free]] * 5) / 10 }); drawRows(); drawPreview();
      } })));
  }
  function drawOpts() {
    optsBox.replaceChildren(ui.panel('Verbindung', 'link',
      ui.segmented([{ value: true, label: 'Passstifte' }, { value: false, label: 'Ohne' }], S.dowels, (v) => { S.dowels = v; drawOpts(); }, { label: 'Verbindung' }),
      h('p', { class: 't-caption secondary' }, S.dowels
        ? 'Passende Löcher in beiden Hälften, die Stifte (6 mm) werden mitgedruckt – 0,2 mm Spiel, zum Kleben oder Stecken.'
        : 'Glatte Schnittflächen, zum Verkleben.'),
      h('label', { class: 'row-toggle' }, h('span', null, 'Schnittflächen aufs Bett legen'),
        ui.toggle({ checked: S.layFlat, label: 'Schnittflächen aufs Bett legen', onChange: (v) => { S.layFlat = v; } })),
      h('p', { class: 't-caption secondary' }, 'Teile mit seitlichem Schnitt liegen dann auf der Schnittfläche: saubere, ebene Fuge ohne Stützen. Waagerecht geschnittene Teile bleiben stehen.')));
  }
  function drawGo() {
    goBox.replaceChildren(ui.button(S.busy ? 'Wird zerschnitten …' : 'Zerschneiden', { iconName: 'slice', prominent: true, wide: true, size: 'large', disabled: S.busy, onClick: go }),
      h('p', { class: 't-caption secondary' }, 'Die Teile landen als neues 3MF in der Bibliothek, das Original bleibt. Danach wie gewohnt slicen.'));
  }
  async function go() {
    S.busy = true; drawGo();
    try {
      const r = await post(`/api/library/${item.id}/split`, { cuts: S.cuts.map((c) => ({ axis: c.axis, at: c.at })), dowels: S.dowels, layFlat: S.layFlat });
      sheet.close();
      ui.toast(`${r.pieces} Teile${r.pins ? `, ${r.pins} Passstifte` : ''} – in der Bibliothek`, 4000);
      if (r.items?.[0]) location.hash = `#/bibliothek/${r.items[0].id}`;
    } catch (err) {
      S.busy = false; drawGo();
      ui.showError('Zerschneiden fehlgeschlagen', err.message);
    }
  }
  drawPreview(); drawRows(); drawOpts(); drawGo();
}
