// Shape tips on the slice sheet (the app's PrintAdvisor rules that need the model): the iPhone analyses the model in a
// worker (../analyze-worker.js), the tips that fit are applied to the form once and can be taken back one by one.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';

export const BED = { snapmakerU1: [270, 270, 270], kobraS1: [250, 250, 250] };
// Safe edge per printer: the U1 measures its bed from 3 to 267 mm and draws its purge line at y = 1 mm – 3 mm stay
// free (264 × 264 mm usable; 5 mm refused a 262 mm wide giveaway plate).
export const MARGIN = { snapmakerU1: 3, kobraS1: 3 };
const LINE = 0.42;

export function canAnalyze(item) {
  return ['stl', 'obj', '3mf'].includes(item?.format) && (item.size ?? 0) < 150 * 1024 * 1024;
}

export function startAnalysis(item, onDone, matrix = null, plate = null) {
  let worker;
  try {
    worker = new Worker(new URL('../analyze-worker.js', import.meta.url), { type: 'module' });
  } catch (err) {
    onDone({ ok: false, error: 'Dieser Browser kann das Modell nicht analysieren.' });
    return () => {};
  }
  worker.onmessage = (e) => { onDone(e.data); worker.terminate(); };
  worker.onerror = () => { onDone({ ok: false, error: 'Analyse abgebrochen.' }); worker.terminate(); };
  worker.postMessage({ url: `/api/library/${item.id}/file`, format: item.format, matrix, plate });
  return () => worker.terminate();
}

// Tips for the analysis and the current form. apply(F) changes the form, applied(F) says whether it already is so.
export function tipsFor(r, F, ctx = null) {
  const out = [];
  const full = BED[F.printerModel] ?? [250, 250, 250];
  const m = MARGIN[F.printerModel] ?? 3;
  const bed = [full[0] - 2 * m, full[1] - 2 * m, full[2] - m];
  const [sx, sy, sz] = r.size;
  const slender = r.footprint > 0 ? sz / Math.sqrt(r.footprint) : 99;
  if (sx > bed[0] || sy > bed[1] || sz > bed[2]) {
    out.push({ id: 'too-large', title: 'Modell ist größer als das Druckbett', info: true,
      detail: `${sx} × ${sy} × ${sz} mm, das Bett hat ${bed.join(' × ')} mm. Unter „Auf der Platte“ drehen oder hinlegen – passt es dann noch nicht: in Teile trennen. Die Teile bekommen Dübellöcher, die Dübel werden mitgedruckt, was nicht auf eine Platte passt, kommt auf weitere Platten. Es wird nichts verkleinert.`,
      action: ctx?.split ? { label: 'In Teile trennen', run: ctx.split } : null });
  }
  // Better lying face (the app's lyingFaces): much more bed contact and not more overhang than now → lay it down.
  const best = r.faces?.[0];
  if (ctx?.canLay && best && !ctx.laid() && best.contact > Math.max(2 * r.footprint, r.footprint + 300) && best.overhang <= Math.max(50, (r.critical ?? 0))) {
    out.push({ id: 'orient', title: 'Besser hingelegt',
      detail: `Auf der empfohlenen Fläche liegen ${best.contact} mm² statt ${r.footprint} mm² auf dem Bett (${String(best.height).replace('.', ',')} mm hoch) – haftet besser, steht stabiler und braucht ${best.overhang < 50 ? 'kaum Stützen' : 'nicht mehr Stützen'}.`,
      applied: () => false, apply: () => ctx.lay(best), undoFn: () => ctx.unlay() });
  } else if (ctx?.laid()) {
    out.push({ id: 'orient', title: 'Hingelegt auf die beste Fläche', detail: 'Mehr Auflage, weniger Überhang. Unter „Auf der Platte“ lässt sich die Lage ändern.',
      applied: () => true, apply: () => {}, undoFn: () => ctx.unlay() });
  }
  // Supports only where quality needs them: sloped overhangs steeper than 60° over a real area. Up to 60° and short
  // bridges the U1 prints cleanly; flat ceilings are usually bridges.
  const critical = r.critical ?? 0;
  if (critical > Math.max(150, r.surface * 0.03)) {
    out.push({ id: 'support', title: 'Stützen nötig',
      detail: `Etwa ${critical} mm² hängen steiler als 60° über – ohne Stützen werden sie unsauber oder sacken durch. Stützen nur dort (Baumstützen, ab 60°); „Nur vom Druckbett“ lässt sich am leichtesten entfernen.`,
      applied: (f) => f.support !== 'off', apply: (f) => { f.support = 'buildPlateOnly'; } });
  } else if (r.ceiling > Math.max(600, r.surface * 0.06)) {
    out.push({ id: 'support-ceiling', title: 'Große flache Decken – Stützen prüfen', manual: true,
      detail: `${r.ceiling} mm² flache Unterseiten. Spannen sie über eine Lücke (Brücke, bis ca. 20 mm), geht es ohne Stützen; hängen sie frei in der Luft, Stützen einschalten.`,
      applied: (f) => f.support !== 'off', apply: (f) => { f.support = 'buildPlateOnly'; } });
  } else {
    out.push({ id: 'support-off', title: 'Ohne Stützen',
      detail: critical > 0 ? `Nur ${critical} mm² hängen steiler als 60° über – das druckt der U1 ohne Stützen sauber. Spart Material, Zeit und Nacharbeit.`
        : 'Keine kritischen Überhänge (alles bis 60° oder kurze Brücken). Ohne Stützen spart es Material, Zeit und Nacharbeit.',
      applied: (f) => f.support === 'off', apply: (f) => { f.support = 'off'; } });
  }
  // Support contact layer of another material (app: "support-foot"): PLA under PETG and PETG under PLA do not bond.
  const part = F.filaments?.[F.head]?.type ?? '';
  const pair = (a, b) => (a.startsWith('PETG') && b.startsWith('PLA')) || (a.startsWith('PLA') && b.startsWith('PETG'));
  const partner = [0, 1, 2, 3].find((i) => i !== F.head && F.filaments?.[i] && pair(part, F.filaments[i].type));
  if (F.support !== 'off' && partner !== undefined) {
    out.push({ id: 'support-foot', title: `Kontaktschicht aus ${F.filaments[partner].type} (Kopf ${partner + 1})`, manual: true,
      detail: `${F.filaments[partner].type} haftet nicht an ${part}: Die Stützen lösen sich ohne Rückstände und die Unterseite wird glatt. Nur die Kontaktschicht wechselt das Material, der Rest bleibt ${part}.`,
      applied: (f) => f.supportHead === partner, apply: (f) => { f.supportHead = partner; } });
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
  // Materials (app: PrintAdvisor): abrasive fibres wear brass nozzles; PLA and PETG do not bond to each other.
  const types = (ctx?.types ?? [part]).filter(Boolean);
  const abrasive = (ctx?.headTypes ?? []).filter(([, t]) => /CF|GF|GLOW/i.test(t));
  const soft = abrasive.filter(([i]) => !(ctx?.hardened ?? []).includes(i));
  if (soft.length) {
    out.push({ id: 'abrasive', title: 'Schleifendes Filament auf normaler Düse', info: true,
      detail: `${soft.map(([i, t]) => `Kopf ${i + 1} (${t})`).join(', ')}: CF/GF- und Glow-Filament schleifen Messing- und Edelstahldüsen schnell aus – auf einen Kopf mit gehärteter Düse legen (auf der Druckerseite unter „Vor jedem Druck → Gehärtete Düse“ hinterlegt).` });
  } else if (abrasive.length) {
    out.push({ id: 'abrasive-ok', title: 'Gehärtete Düse für schleifendes Filament', info: true,
      detail: `${abrasive.map(([i, t]) => `${t} auf Kopf ${i + 1}`).join(', ')} – die Düse ist gehärtet.` });
  }
  if (types.some((t) => t.startsWith('PLA')) && types.some((t) => t.startsWith('PETG'))) {
    out.push({ id: 'pla-petg', title: 'PLA und PETG zusammen', info: true,
      detail: 'Die beiden verkleben kaum miteinander. Teile aus beiden Materialien formschlüssig verbinden (Hinterschnitt, Schwalbenschwanz) statt nur aufeinander zu drucken.' });
  }
  // Layer height for the shape: gentle slopes and domes show steps – finer layers; straight walls need no fine layers.
  const ratio = r.surface > 0 && r.shallow != null ? r.shallow / r.surface : null;
  const goal = F.purpose ?? 'balanced';
  if (ratio != null && ratio >= 0.2 && ['balanced', 'robust', 'strong', 'fine'].includes(goal) && F.quality !== 'fine') {
    out.push({ id: 'layer-shape', title: 'Feine Schichten für Schrägen und Rundungen',
      detail: `${Math.round(ratio * 100)} % der Oberfläche sind flache Schrägen oder Rundungen – mit 0,12 mm Schichten sieht man dort kaum Treppenstufen. Dauert länger.`,
      applied: (f) => f.quality === 'fine', apply: (f) => { f.quality = 'fine'; } });
  } else if (ratio != null && ratio < 0.04 && sz >= 30 && goal === 'balanced' && F.quality === 'standard') {
    out.push({ id: 'layer-straight', title: 'Gerade Wände: 0,24 mm reichen',
      detail: 'Fast nur senkrechte Wände und flache Deckel – dickere Schichten fallen dort nicht auf und sparen rund 15 % Zeit.',
      applied: (f) => f.quality === 'quick', apply: (f) => { f.quality = 'quick'; } });
  }
  // Thin flat parts (key rings, signs, coasters): the top over sparse infill sags into dents and glossy spots
  // (giveaway pendants 2026-12-13) – 25 % gyroid carries it, 6 top layers close it.
  if (sz <= 6 && (r.topFlat ?? 0) >= 300 && !['fast', 'saving', 'light'].includes(goal)) {
    out.push({ id: 'thin-flat', title: 'Dünnes, flaches Teil: Oberseite ohne Dellen',
      detail: `Nur ${sz} mm hoch mit ${r.topFlat} mm² flacher Oberseite: über dünner Füllung sackt sie ein (Dellen, Glanzflecken). 25 % Gyroid trägt sie, 6 Deckschichten schließen sie sauber.`,
      applied: (f) => f.infillDensity >= 25 && Number(f.options?.top_shell_layers ?? 0) >= 6,
      apply: (f) => { f.infillDensity = Math.max(25, f.infillDensity); f.infillPattern = 'gyroid'; f.options = { ...f.options, top_shell_layers: '6' }; } });
  }
  // Smooth flat tops: ironed with values for the filament (server: orcajob.IRONING); never TPU.
  const tpu = (ctx?.types ?? []).some((t) => /^TPU/i.test(t));
  if ((r.topFlat ?? 0) >= 250 && !tpu && !['fast', 'saving', 'light'].includes(goal)) {
    out.push({ id: 'ironing', title: 'Glatte Oberseite (Bügeln)',
      detail: `${r.topFlat} mm² flache Oberseite: die Düse fährt am Ende mit wenig Filament ein zweites Mal darüber – glatt und geschlossen. Fluss und Tempo passend zum Filament (PETG sanfter). Kostet etwas Zeit.`,
      applied: (f) => (f.options?.ironing_type ?? 'no ironing') !== 'no ironing',
      apply: (f) => { f.options = { ...f.options, ironing_type: 'topmost' }; } });
  }
  if (r.truncated) {
    out.push({ id: 'truncated', title: 'Sehr großes Modell', info: true,
      detail: `Analysiert wurden die ersten ${r.triangles.toLocaleString('de-DE')} Dreiecke.` });
  }
  return out;
}

const FIELDS = ['support', 'supportHead', 'brim', 'wallLoops', 'infillPattern', 'infillDensity', 'quality', 'options'];
const snapshot = (F) => Object.fromEntries(FIELDS.map((k) => [k, F[k]]));

// Applies every tip that fits once; returns {id: previous form values} for "Zurücknehmen".
export function autoApply(tips, F) {
  const undo = {};
  for (const t of tips) {
    if (t.info || t.manual || !t.apply || t.applied(F)) continue;
    undo[t.id] = t.undoFn ? { fn: t.undoFn } : snapshot(F);
    t.apply(F);
  }
  return undo;
}

export function tipsPanel(A, F, rerender, ctx = null) {
  if (!A || A.state === 'off') return null;
  if (A.state === 'running') {
    return ui.panel('Tipps zum Modell', 'info', h('div', { class: 'busy-line' }, ui.spinnerIcon(), h('span', null, 'Modell wird auf dem iPhone analysiert …')));
  }
  if (A.state === 'error') {
    return ui.panel('Tipps zum Modell', 'info', h('p', { class: 't-caption secondary' }, `Analyse nicht möglich: ${A.error}`));
  }
  const tips = tipsFor(A.result, F, ctx);
  const r = A.result;
  const rows = tips.map((t) => {
    const done = !t.info && t.applied(F);
    const auto = A.undo[t.id];
    return h('div', { class: 'tip-row' },
      h('p', { class: ['t-subheadline', 'w600', done ? 'c-green' : t.info ? null : 'c-orange'] }, done ? '✓ ' : t.info ? 'ℹ︎ ' : '• ', t.title),
      h('p', { class: 't-caption secondary' }, t.detail),
      !t.info && done && (auto || t.undoFn) && ui.plain('Zurücknehmen', { cls: 't-caption', onClick: () => {
        if (t.undoFn) t.undoFn(); else Object.assign(F, auto);
        delete A.undo[t.id]; A.declined.add(t.id); rerender();
      } }),
      t.action && ui.button(t.action.label, { size: 'small', prominent: true, onClick: t.action.run }),
      !t.info && !done && ui.plain('Übernehmen', { cls: 't-caption', onClick: () => { A.undo[t.id] = snapshot(F); A.declined.delete(t.id); t.apply(F); rerender(); } }));
  });
  return ui.panel('Tipps zum Modell', 'info',
    h('p', { class: 't-caption2 tertiary' }, `${r.size.join(' × ')} mm · ${r.triangles.toLocaleString('de-DE')} Dreiecke · ${r.footprint} mm² auf dem Bett`),
    rows.length ? rows : h('p', { class: 't-caption secondary' }, 'Keine Auffälligkeiten – die Einstellungen passen zum Modell.'));
}
