// Shape tips on the slice sheet (the app's PrintAdvisor rules that need the model): the iPhone analyses the model in a
// worker (../analyze-worker.js), the tips that fit are applied to the form once and can be taken back one by one.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';

const BED = { snapmakerU1: [270, 270, 270], kobraS1: [250, 250, 250] };
const LINE = 0.42;

export function canAnalyze(item) {
  return ['stl', 'obj', '3mf'].includes(item?.format) && (item.size ?? 0) < 150 * 1024 * 1024;
}

export function startAnalysis(item, onDone) {
  let worker;
  try {
    worker = new Worker(new URL('../analyze-worker.js', import.meta.url), { type: 'module' });
  } catch (err) {
    onDone({ ok: false, error: 'Dieser Browser kann das Modell nicht analysieren.' });
    return () => {};
  }
  worker.onmessage = (e) => { onDone(e.data); worker.terminate(); };
  worker.onerror = () => { onDone({ ok: false, error: 'Analyse abgebrochen.' }); worker.terminate(); };
  worker.postMessage({ url: `/api/library/${item.id}/file`, format: item.format });
  return () => worker.terminate();
}

// Tips for the analysis and the current form. apply(F) changes the form, applied(F) says whether it already is so.
export function tipsFor(r, F) {
  const out = [];
  const bed = BED[F.printerModel] ?? [250, 250, 250];
  const [sx, sy, sz] = r.size;
  const slender = r.footprint > 0 ? sz / Math.sqrt(r.footprint) : 99;
  if (sx > bed[0] || sy > bed[1] || sz > bed[2]) {
    out.push({ id: 'too-large', title: 'Modell ist größer als das Druckbett', info: true,
      detail: `${sx} × ${sy} × ${sz} mm, das Bett hat ${bed.join(' × ')} mm. Drehen oder verkleinern – sonst schlägt das Slicen fehl.` });
  }
  const sloped = r.overhang - r.ceiling;   // flat ceilings are usually bridges – OrcaSlicer prints those without support
  if (sloped > Math.max(80, r.surface * 0.02)) {
    out.push({ id: 'support', title: 'Stützen einschalten',
      detail: `Etwa ${sloped} mm² Fläche hängen schräg steiler als 55° über. Ohne Stützen sacken sie durch. „Nur vom Druckbett“ lässt sich am leichtesten entfernen.`,
      applied: (f) => f.support !== 'off', apply: (f) => { f.support = 'buildPlateOnly'; } });
  } else if (r.ceiling > Math.max(600, r.surface * 0.06)) {
    out.push({ id: 'support-ceiling', title: 'Große flache Decken – Stützen prüfen', manual: true,
      detail: `${r.ceiling} mm² flache Unterseiten. Spannen sie über eine Lücke (Brücke, bis ca. 20 mm), geht es ohne Stützen; hängen sie frei in der Luft, Stützen einschalten.`,
      applied: (f) => f.support !== 'off', apply: (f) => { f.support = 'buildPlateOnly'; } });
  } else if (r.overhang < 20) {
    out.push({ id: 'support-off', title: 'Stützen sind unnötig',
      detail: 'Das Modell hat kaum steile Überhänge. Ohne Stützen spart es Material und Nacharbeit.',
      applied: (f) => f.support === 'off', apply: (f) => { f.support = 'off'; } });
  }
  if (r.ceiling > 50 && r.ceiling <= Math.max(600, r.surface * 0.06)) {
    out.push({ id: 'bridges', title: 'Brücken erkannt', info: true,
      detail: `${r.ceiling} mm² flache Decken. OrcaSlicer druckt sie als Brücken mit eigenem Tempo und Lüfter – kurze Brücken (bis ca. 20 mm) brauchen keine Stützen.` });
  }
  if (r.footprint < 400 || slender > 2.5) {
    out.push({ id: 'brim', title: 'Brim für bessere Haftung',
      detail: r.footprint < 400 ? `Nur ${r.footprint} mm² liegen auf dem Bett. Ein Brim verhindert, dass sich das Teil löst.`
        : `Das Teil ist ${Math.round(sz)} mm hoch bei kleiner Standfläche. Ein Brim hält es am Bett.`,
      applied: (f) => f.brim, apply: (f) => { f.brim = true; } });
  }
  const col = [...(r.columns ?? [])].sort((a, b) => b.h / b.d - a.h / a.d)[0];
  if (col) {
    const walls = Math.min(6, Math.max(4, Math.ceil(col.d / 4 / LINE)));
    out.push({ id: 'thin-column', title: `Dünne Stange: ${walls} Wände`,
      detail: `Eine Stange mit ca. ${col.d} mm Breite ist ${col.h} mm hoch. Sie bricht am leichtesten zwischen den Schichten; mit ${walls} Wänden ist sie fast massiv. Zum Ablösen die Platte biegen.`,
      applied: (f) => f.wallLoops >= walls, apply: (f) => { f.wallLoops = Math.max(f.wallLoops, walls); } });
  }
  if (sz > 80 && slender > 3) {
    out.push({ id: 'infill-tall', title: 'Stabilere Füllung für hohe Teile',
      detail: 'Hohe, schlanke Teile wackeln bei Linien- oder Gitterfüllung. Gyroid mit 20 % ist in alle Richtungen steif.',
      applied: (f) => f.infillPattern === 'gyroid' && f.infillDensity >= 20,
      apply: (f) => { f.infillPattern = 'gyroid'; f.infillDensity = Math.max(f.infillDensity, 20); } });
  }
  if (r.parts > 1) {
    out.push({ id: 'parts', title: `${r.parts} getrennte Teile`, info: true,
      detail: 'Die Düse fährt in jeder Schicht von Teil zu Teil. Der Z-Hop („Normal“) hebt sie dabei an, damit sie die frischen Wände nicht streift.' });
  }
  if (r.truncated) {
    out.push({ id: 'truncated', title: 'Sehr großes Modell', info: true,
      detail: `Analysiert wurden die ersten ${r.triangles.toLocaleString('de-DE')} Dreiecke.` });
  }
  return out;
}

const FIELDS = ['support', 'brim', 'wallLoops', 'infillPattern', 'infillDensity'];
const snapshot = (F) => Object.fromEntries(FIELDS.map((k) => [k, F[k]]));

// Applies every tip that fits once; returns {id: previous form values} for "Zurücknehmen".
export function autoApply(tips, F) {
  const undo = {};
  for (const t of tips) {
    if (t.info || t.manual || !t.apply || t.applied(F)) continue;
    undo[t.id] = snapshot(F);
    t.apply(F);
  }
  return undo;
}

export function tipsPanel(A, F, rerender) {
  if (!A || A.state === 'off') return null;
  if (A.state === 'running') {
    return ui.panel('Tipps zum Modell', 'info', h('div', { class: 'busy-line' }, ui.spinnerIcon(), h('span', null, 'Modell wird auf dem iPhone analysiert …')));
  }
  if (A.state === 'error') {
    return ui.panel('Tipps zum Modell', 'info', h('p', { class: 't-caption secondary' }, `Analyse nicht möglich: ${A.error}`));
  }
  const tips = tipsFor(A.result, F);
  const r = A.result;
  const rows = tips.map((t) => {
    const done = !t.info && t.applied(F);
    const auto = A.undo[t.id];
    return h('div', { class: 'tip-row' },
      h('p', { class: ['t-subheadline', 'w600', done ? 'c-green' : t.info ? null : 'c-orange'] }, done ? '✓ ' : t.info ? 'ℹ︎ ' : '• ', t.title),
      h('p', { class: 't-caption secondary' }, t.detail),
      !t.info && done && auto && ui.plain('Zurücknehmen', { cls: 't-caption', onClick: () => { Object.assign(F, auto); delete A.undo[t.id]; A.declined.add(t.id); rerender(); } }),
      !t.info && !done && ui.plain('Übernehmen', { cls: 't-caption', onClick: () => { A.undo[t.id] = snapshot(F); A.declined.delete(t.id); t.apply(F); rerender(); } }));
  });
  return ui.panel('Tipps zum Modell', 'info',
    h('p', { class: 't-caption2 tertiary' }, `${r.size.join(' × ')} mm · ${r.triangles.toLocaleString('de-DE')} Dreiecke · ${r.footprint} mm² auf dem Bett`),
    rows.length ? rows : h('p', { class: 't-caption secondary' }, 'Keine Auffälligkeiten – die Einstellungen passen zum Modell.'));
}
