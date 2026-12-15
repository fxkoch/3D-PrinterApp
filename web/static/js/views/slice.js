// Slice sheet (DESIGN.md 3.16, API.md 16.3/16.5): a subset of the app's PrepareView – printer, material per head
// (defaults from the filaments the printer reports), surface/walls/infill/supports/brim/plate type – then the real
// OrcaSlicer on GitHub with live progress, estimate, and sending the result like the library (3.15).

import { gcodePreviewPanel } from './gcodepreview.js';
import { h, icon, morph, safeColor } from '../dom.js';
import * as ui from '../ui.js';
import * as fmt from '../format.js';
import { get, post, del } from '../api.js';
import { store, changed, library, libraryItem, putFeature, resource } from '../store.js';
import { sendLocal, libSendCard, isLibSending } from '../send.js';
import { formatLine, coverOf } from './library.js';
import { canAnalyze, startAnalysis, tipsFor, autoApply, tipsPanel, BED, MARGIN } from './slicetips.js';
import { createPlacement, openPlacement, bedMap } from './placement.js';
import { openExpert, loadOptions, saveOptions, SLICER } from './expert.js';
import { pickFilament } from './filamentpick.js';

const ACTIVE = ['preparing', 'uploading', 'queued', 'slicing', 'downloading'];
const DEFAULT_COLOR = '#FCE94F';
const FIELDS_3MF = ['project'];

const cloud = () => store.session.features?.cloud ?? null;
const modelInfo = (id) => store.session.models.find((m) => m.id === id) ?? null;
const printersOf = (model) => store.printers.filter((p) => p.model === model);
const isOnline = (p) => !!(store.states[p.id]?.online && store.states[p.id]?.status);

// Printer types are free text ("PLA+", "PETG-HF") – map them onto the cloud materials.
// In the narrow head buttons: "PLA-Glow" → "Glow" (wrapped and overlapped the hint below on phones).
const shortType = (t) => String(t ?? '').replace(/^PLA-Glow$/i, 'Glow');

function normalizeType(t) {
  const mats = cloud()?.materials ?? ['PLA'];
  const u = String(t ?? '').trim().toUpperCase();
  if (!u) return mats[0];
  const exact = mats.find((m) => m.toUpperCase() === u);
  if (exact) return exact;
  const pre = mats.filter((m) => u.startsWith(m.toUpperCase())).sort((a, b) => b.length - a.length)[0];
  return pre ?? mats[0];
}

// Filaments loaded in the printer (heads of the U1, ACE slots of the Kobra S1), 4 entries. The brand filament chosen
// per head (server: filaments.py, in step with the touchscreen) comes first; an empty or run-out head is null.
function loadedOf(printerId) {
  const st = printerId ? store.states[printerId] : null;
  const s = st?.status;
  const out = [null, null, null, null];
  (s?.filaments ?? []).slice(0, 4).forEach((f, i) => {
    const L = st?.loaded?.[i];
    if (L) {
      if (!L.empty && L.material) out[i] = { type: normalizeType(L.material), color: safeColor(L.color) ?? DEFAULT_COLOR, id: L.id ?? null, vendor: L.vendor, product: L.product };
      return;
    }
    // sub-type "Glow" (Snapmaker PLA Glow) → its own material with the glow preset
    if (f?.present) out[i] = { type: normalizeType(/glow/i.test(f.subType ?? '') ? `${f.type}-Glow` : f.type), color: safeColor(f.color) ?? DEFAULT_COLOR };
  });
  return out;
}

const sameFil = (a, b) => (a?.type ?? null) === (b?.type ?? null) && (a?.color ?? null) === (b?.color ?? null) && (a?.id ?? null) === (b?.id ?? null);
const label = (f) => (f ? (f.vendor && f.vendor !== 'Generic' ? `${f.vendor} ${f.product}` : f.type) : 'leer');
const slotLabel = (f) => (f ? (f.vendor && f.vendor !== 'Generic' ? f.product : f.type) : '–');

export function openSlice(itemId, { onClose }) {
  const sheet = ui.presentSheet({ label: 'Slicen', onDismiss: onClose });
  sheet.sheet.classList.add('slice-sheet');
  let node = h('div');
  sheet.body.append(node);
  let barNode = h('div');
  const barWrap = h('div', { class: 'slice-bar' }, barNode);
  sheet.sheet.append(barWrap);
  let closed = false;
  let F = null;
  let fetched = null;
  let submitting = false;
  let slicedSig = null;
  let A = null;           // shape analysis on the phone: {state, result, error, undo, declined}
  let stopAnalysis = () => {};
  let PL = null;          // objects on the plate (views/placement.js), created when first opened
  let plSheet = null;   // settings of the job shown in the bar – changed settings offer a new slice
  // Attach to a job for this model that is still running (sheet opened again).
  let jobId = Object.values(store.features.sliceJobs).filter((j) => j.itemId === itemId && ACTIVE.includes(j.state))
    .sort((a, b) => (b.createdAt ?? 0) - (a.createdAt ?? 0))[0]?.id ?? null;

  if (!libraryItem(itemId)) get(`/api/library/${itemId}`).then((r) => { fetched = r.item; render(); }, () => {});
  const current = () => libraryItem(itemId) ?? fetched;
  const is3mf = (item) => FIELDS_3MF.includes(item.kind);

  function chooseModel() {
    const c = cloud();
    const online = store.printers.filter((p) => c.printers.includes(p.model)).sort((a, b) => Number(isOnline(b)) - Number(isOnline(a)));
    return online[0]?.model ?? c.printers[0];
  }

  function initForm(item) {
    const c = cloud();
    const d = c.defaults;
    const model = chooseModel();
    const printer = printersOf(model).sort((a, b) => Number(isOnline(b)) - Number(isOnline(a)))[0] ?? null;
    F = {
      printerModel: model, printerId: printer?.id ?? null,
      quality: d.quality, wallLoops: d.wallLoops, infillDensity: d.infillDensity, infillPattern: d.infillPattern,
      support: d.support, brim: !!d.brim, plateType: d.plateType, plate: 1, arrange: false, head: 0, supportHead: null,
      filaments: [null, null, null, null], options: expertFor(model), colorChanges: [], purpose: 'balanced',
    };
    applyLoaded(item, true);
    if (canAnalyze(item)) {
      A = { state: 'running', undo: {}, declined: new Set(), matrixKey: '' };
      analyse(item, null);
    }
  }

  // Expert values of this printer model, remembered in this browser (keys of the page's own controls left out).
  function expertFor(model) {
    const native = cloud()?.nativeKeys ?? [];
    return Object.fromEntries(Object.entries(loadOptions(model)).filter(([k]) => !native.includes(k)));
  }

  // Colours of a multi-colour project → heads. Default: the loaded filament closest in colour (same material first).
  function fmapOf(item) {
    const pf = item.projectFilaments ?? [];
    if (!pf.length) return [0];
    if (!F.fmap || F.fmap.length !== pf.length) F.fmap = suggestMap(pf, loadedOf(F.printerId));
    return F.fmap;
  }
  function suggestMap(pf, loaded) {
    const rgb = (c) => { const m = /^#?([0-9a-f]{6})/i.exec(c ?? ''); if (!m) return null; const n = parseInt(m[1], 16); return [n >> 16, (n >> 8) & 255, n & 255]; };
    const map = pf.map((x, i) => (i < 4 ? i : 0));
    if (!loaded.some(Boolean) || pf.length > 4) return map;
    const taken = new Set();
    // Material only (part named "Glow PLA", no colour): the first free head with that material.
    pf.forEach((x, i) => {
      if (x.unused || rgb(x.color) || !x.type) return;
      const k = loaded.findIndex((f, j) => f && !taken.has(j) && f.type === normalizeType(x.type));
      if (k >= 0) { map[i] = k; taken.add(k); }
    });
    // Material first (a white PETG part went to the white ASA head), then the closest colour among those heads;
    // only when no head has the material does the colour alone decide.
    pf.forEach((x, i) => {
      const c = rgb(x.color);
      if (!c || x.unused) return;
      const want = x.type ? normalizeType(x.type) : null;
      const pick = (sameOnly) => {
        let best = null, bestD = Infinity;
        loaded.forEach((f, k) => {
          if (!f || taken.has(k) || (sameOnly && f.type !== want)) return;
          const d = rgb(f.color); if (!d) return;
          const dist = Math.hypot(c[0] - d[0], c[1] - d[1], c[2] - d[2]);
          if (dist < bestD) { bestD = dist; best = k; }
        });
        return [best, bestD];
      };
      let [best, bestD] = want ? pick(true) : [null, Infinity];
      if (best == null) { [best, bestD] = pick(false); if (bestD >= 200) best = null; }
      if (best != null) { map[i] = best; taken.add(best); }
    });
    return map;
  }

  // Shape analysis (worker) – again whenever the model is turned on the plate, so the tips fit the printed position.
  function analyse(item, matrix) {
    stopAnalysis();
    A.state = 'running';
    A.matrixKey = matrix ? matrix.join(',') : '';
    stopAnalysis = startAnalysis(item, (msg) => {
      if (closed) return;
      if (!msg.ok) { A.state = 'error'; A.error = msg.error; render(); return; }
      A.state = 'done'; A.result = msg.result;
      const fresh = autoApply(tipsFor(A.result, F, tipCtx(item)).filter((t) => !A.declined.has(t.id) && !A.undo[t.id]), F);
      Object.assign(A.undo, fresh);
      render();
    }, matrix, is3mf(item) ? F.plate : null);
  }
  let reanalyseTimer = null;
  function reanalyse(item) {
    if (!A || !canAnalyze(item) || is3mf(item)) return;
    const o = PL?.P.objects.find((x) => x.itemId === item.id);
    const key = PL?.P.custom && o ? o.M.join(',') : '';
    if (key === A.matrixKey) return;
    clearTimeout(reanalyseTimer);
    reanalyseTimer = setTimeout(() => analyse(item, key ? o.M : null), 700);
  }
  // Too large: cut into pieces with dowels on as many plates as needed (server: cloud/meshcut.py), then slice plate 1.
  async function splitModel(item) {
    const o = PL?.P.custom ? PL.P.objects.find((x) => x.itemId === item.id) : null;
    const ok = await ui.alertDialog({ title: 'In Teile trennen?',
      message: 'Das Modell wird in möglichst wenige Teile geschnitten, die auf das Bett passen. Jede Schnittfläche bekommt Dübellöcher, die Dübel (Ø 6 mm) werden mitgedruckt. Die Platten landen als neue Dateien in der Bibliothek, das Original bleibt.',
      buttons: [{ label: 'Abbrechen', value: false, cancel: true }, { label: 'Teilen', value: true, primary: true }] });
    if (!ok) return;
    ui.toast('Wird geteilt …', 4000);
    try {
      const r = await post(`/api/library/${item.id}/split`, { printerModel: F.printerModel, head: F.head, matrix: o?.M ?? null });
      const n = r.items.length;
      ui.toast(`${r.pieces} Teile und ${r.pins} Dübel auf ${n} ${n === 1 ? 'Platte' : 'Platten'} – Platte 1 wird geöffnet.`, 5000);
      location.hash = `#/bibliothek/${r.items[0].id}/slicen`;
    } catch (err) { ui.showError(err.title || 'Teilen fehlgeschlagen', err.message); }
  }

  // What the tips may do with the plate: lay the model on its best face (placement) and undo that.
  function tipCtx(item) {
    return {
      canLay: !is3mf(item),
      laid: () => !!PL?.P.autoLaid && PL.P.custom,
      lay(face) {
        const pl = placementOf(item);
        pl.start();
        const o = pl.P.objects.find((x) => x.itemId === item.id) ?? pl.P.objects[0];
        pl.lay(o, face);
        pl.P.autoLaid = true;
      },
      unlay() { if (PL) { PL.reset(); PL.P.autoLaid = false; } },
      types: used(item).map((i) => F.filaments[i]?.type).filter(Boolean),
      headTypes: used(item).filter((i) => F.filaments[i]).map((i) => [i, F.filaments[i].type]),
      hardened: (F.printerId && store.states[F.printerId]?.startPrefs?.hardened) || [],
      split: is3mf(item) ? null : () => splitModel(item),
    };
  }

  function projectCount(item) { return Math.max(1, item.projectFilaments?.length ?? 1); }
  function needed(item) {
    const placed = !is3mf(item) && PL?.P.custom ? PL.heads() : [];
    const sh = F.support !== 'off' && F.supportHead != null ? F.supportHead : 0;
    const n = is3mf(item) ? Math.max(...liveMap(item), sh) + 1
      : Math.max(F.head, F.support !== 'off' && F.supportHead != null ? F.supportHead : 0, ...placed, ...colorHeads(item)) + 1;
    return [0, 1, 2, 3].filter((i) => i < n);
  }
  // Heads the file's colours print with – colour slots no part uses (marked by the server) do not count.
  function liveMap(item) {
    const pf = item.projectFilaments ?? [];
    const m = fmapOf(item).filter((_, i) => !pf[i]?.unused);
    return m.length ? m : fmapOf(item);
  }
  function used(item) {
    if (is3mf(item)) return [...new Set([...liveMap(item), ...(F.support !== 'off' && F.supportHead != null ? [F.supportHead] : [])])].sort();
    const heads = [...(PL?.P.custom ? PL.heads() : [F.head]), ...colorHeads(item)];
    return [...new Set([...heads, ...(F.support !== 'off' && F.supportHead != null ? [F.supportHead] : [])])].sort();
  }

  // Take what the printer reports; heads that must be set but are empty get PLA.
  function applyLoaded(item, chooseHead = false) {
    const loaded = loadedOf(F.printerId);
    F.filaments = loaded.map((f) => (f ? { ...f } : null));
    if (chooseHead && !is3mf(item)) F.head = preferredHead(item, loaded);
    fillNeeded(item);
  }
  // The head to print a model with: the material named in the model (e.g. "Halter ASA"), else the head used last on
  // this printer, else the first loaded one.
  function preferredHead(item, loaded) {
    const mats = cloud()?.materials ?? [];
    const words = String(item.name ?? '').toUpperCase().split(/[^A-Z0-9-]+/);
    const named = [...mats].sort((a, b) => b.length - a.length).find((m) => words.includes(m.toUpperCase()));
    if (named) { const i = loaded.findIndex((f) => f?.type === named); if (i >= 0) return i; }
    let last = null;
    try { last = Number(localStorage.getItem(`ms.sliceHead.${F.printerId}`)); } catch { /* private mode */ }
    if (Number.isInteger(last) && loaded[last]) return last;
    return Math.max(0, loaded.findIndex(Boolean));
  }

  function fillNeeded(item) {
    for (const i of needed(item)) if (!F.filaments[i]) F.filaments[i] = { type: normalizeType('PLA'), color: DEFAULT_COLOR };
  }

  // Another filament for one head, for this slice only (what is loaded is changed on the printer page).
  async function pickMaterial(item, i) {
    const word = F.printerModel === 'kobraS1' ? 'Fach' : 'Kopf';
    const cur = F.filaments[i];
    const r = await pickFilament({ model: F.printerModel, head: i, word, purpose: 'druckt',
      current: cur ? { id: cur.id ?? null, vendor: cur.vendor, product: cur.product, material: cur.type, color: cur.color } : null });
    if (!r) return;
    F.filaments[i] = { type: normalizeType(r.material), color: r.color, id: r.id ?? null, vendor: r.vendor, product: r.product };
    render();
  }

  function setModel(item, model) {
    F.printerModel = model;
    F.options = expertFor(model);
    F.printerId = printersOf(model).sort((a, b) => Number(isOnline(b)) - Number(isOnline(a)))[0]?.id ?? null;
    applyLoaded(item, true);
    render();
  }

  // Plates of the chosen printer (U1: textured / smooth / graphic effect); a plate the printer does not have → its first.
  function platesOf() {
    const list = cloud()?.platesByPrinter?.[F.printerModel] ?? cloud()?.plateTypes ?? [];
    if (list.length && !list.some((p) => p.id === F.plateType)) F.plateType = list[0].id;
    return list;
  }

  function settingsText() {
    const c = cloud();
    const q = c.qualities.find((x) => x.id === F.quality);
    const pat = c.infillPatterns.find((x) => x.id === F.infillPattern)?.name ?? F.infillPattern;
    return `${fmt.decimal(q?.layerHeight ?? 0.2, 2)} mm Schichten · ${F.wallLoops} ${F.wallLoops === 1 ? 'Wand' : 'Wände'} · ${F.infillDensity} % ${pat}`;
  }

  const sig = () => JSON.stringify([F.printerModel, F.quality, F.wallLoops, F.infillDensity, F.infillPattern, F.support,
    F.brim, F.plateType, F.plate, F.arrange, F.head, F.supportHead, F.filaments, F.options, F.fmap, F.colorChanges, F.purpose, PL?.signature() ?? '']);
  const matText = (item) => used(item).map((i) => `${F.printerModel === 'kobraS1' ? 'Fach' : 'Kopf'} ${i + 1}: ${F.filaments[i]?.type ?? '–'}`).join(' · ');

  async function submit(item) {
    if (submitting) return;
    submitting = true; slicedSig = sig(); render();
    try { if (!is3mf(item)) localStorage.setItem(`ms.sliceHead.${F.printerId}`, String(F.head)); } catch { /* private mode */ }
    const needs = new Set(needed(item));
    const body = {
      itemId, printerModel: F.printerModel, printerId: F.printerId, plate: is3mf(item) ? F.plate : 1,
      quality: F.quality, wallLoops: F.wallLoops, infillDensity: F.infillDensity, infillPattern: F.infillPattern,
      purpose: F.purpose ?? undefined,
      support: F.support, brim: F.brim, plateType: F.plateType, arrange: is3mf(item) ? F.arrange : null,
      head: is3mf(item) ? 0 : F.head,
      supportHead: F.support !== 'off' ? F.supportHead ?? null : null,
      colorChanges: colorHeads(item).length ? F.colorChanges.map((c) => ({ z: c.z, head: c.head })) : undefined,
      filaments: F.filaments.map((f, i) => (needs.has(i) && f ? { type: f.type, color: f.color, ...(f.id ? { id: f.id } : {}) } : null)),
      filamentMap: is3mf(item) && (item.projectFilaments?.length ?? 0) > 0 ? fmapOf(item) : undefined,
      options: Object.keys(F.options).length ? { ...F.options } : undefined,
      placement: !is3mf(item) ? PL?.body() ?? undefined : undefined,
    };
    try {
      const r = await post('/api/slice', body);
      jobId = r.job.id;
      const cur = store.features.sliceJobs[r.job.id];
      if (!cur || ACTIVE.includes(cur.state)) putFeature('sliceJobs', r.job);
    } catch (err) {
      await ui.showError(err.title || 'Slicen fehlgeschlagen', err.message);
    }
    submitting = false; render();
  }

  async function cancelJob(job) {
    try { const r = await del(`/api/slice/jobs/${job.id}`); if (r?.job) putFeature('sliceJobs', r.job); } catch (err) { ui.showError('Abbrechen fehlgeschlagen', err.message); }
  }

  // ---------- panels ----------

  function head(item) {
    return h('div', { class: 'slice-head' },
      ui.image(coverOf(item), { cls: 'thumb56' }),
      h('div', { class: 'grow' }, h('div', { class: 't-headline clamp2 break' }, item.name), h('div', { class: 't-caption secondary num' }, formatLine(item))));
  }

  // After slicing: the result as it will lie on the bed (3D, layer slider) above the settings.
  function resultPreview() {
    const job = jobId ? store.features.sliceJobs[jobId] : null;
    if (job?.state !== 'done' || !job.result?.itemId) return null;
    const heads = F.filaments.map((f) => (f?.color && /^#[0-9a-f]{6}$/i.test(f.color) ? f.color : null));
    return gcodePreviewPanel(job.result.itemId, { colors: heads });
  }

  // Print settings the 3MF brings along (MakerWorld / Bambu Studio project): take over or keep our own (app:
  // ProjectProfileView). Asked once per sheet; nothing changes before a tap.
  const OPT_NAMES = { ironing_type: 'Bügeln', top_shell_layers: 'Deckschichten', bottom_shell_layers: 'Bodenschichten',
    seam_position: 'Naht', fuzzy_skin: 'Fuzzy Skin', only_one_wall_top: 'Eine Wand oben', top_surface_pattern: 'Muster oben',
    wall_generator: 'Wandgenerator', support_type: 'Stützentyp', support_threshold_angle: 'Stützen ab Winkel' };
  function projectSummary(pp) {
    const c = cloud();
    const out = [];
    if (pp.layerHeight) out.push(`${String(pp.layerHeight).replace('.', ',')} mm Schichten`);
    if (pp.wallLoops) out.push(`${pp.wallLoops} Wände`);
    if (pp.infillDensity != null) out.push(`${pp.infillDensity} % ${c?.infillPatterns?.find((x) => x.id === pp.infillPattern)?.name ?? ''}`.trim());
    if (pp.support) out.push({ off: 'ohne Stützen', buildPlateOnly: 'Stützen vom Bett', everywhere: 'Stützen überall' }[pp.support]);
    for (const [k, v] of Object.entries(pp.options ?? {})) out.push(`${OPT_NAMES[k] ?? k}: ${v}`);
    return out.join(' · ');
  }
  function applyProject(pp) {
    const c = cloud();
    if (pp.layerHeight && c?.qualities?.length) {
      F.quality = c.qualities.reduce((best, q) => (Math.abs(q.layerHeight - pp.layerHeight) < Math.abs(best.layerHeight - pp.layerHeight) ? q : best)).id;
    }
    if (pp.wallLoops) F.wallLoops = pp.wallLoops;
    if (pp.infillDensity != null) F.infillDensity = pp.infillDensity;
    if (pp.infillPattern && c?.infillPatterns?.some((x) => x.id === pp.infillPattern)) F.infillPattern = pp.infillPattern;
    if (pp.support) F.support = pp.support;
    F.options = { ...F.options, ...(pp.options ?? {}) };
    F.project = 'applied';
    render();
  }
  function projectPanel(item) {
    const pp = item.projectProcess;
    if (!is3mf(item) || !pp || F.project === 'kept') return null;
    if (F.project === 'applied') {
      return h('p', { class: 'note-line' }, icon('check-circle-fill', 'c-green'), h('span', null, 'Druckeinstellungen der Datei übernommen – unten änderbar.'));
    }
    return ui.panel('Einstellungen der Datei', 'doc', [
      h('p', { class: 't-footnote' }, 'Das Projekt bringt eigene Druckeinstellungen mit: ', h('span', { class: 'w600' }, projectSummary(pp)), '.'),
      h('p', { class: 't-caption secondary' }, 'Sinnvoll bei Testmodellen und Profilen von MakerWorld/Printables. Schichthöhe wird auf die nächste Stufe gerundet; Drucker, Material und Temperaturen bleiben die des U1.'),
      h('div', { class: 'btn-row' },
        ui.button('Übernehmen', { prominent: true, size: 'sub', onClick: () => applyProject(pp) }),
        ui.button('Eigene behalten', { size: 'sub', tone: 'gray', onClick: () => { F.project = 'kept'; render(); } }))]);
  }

  function printerPanel(item) {
    const c = cloud();
    const opts = c.printers.map((id) => ({ value: id, label: modelInfo(id)?.shortName ?? id }));
    const list = printersOf(F.printerModel);
    const p = list.find((x) => x.id === F.printerId) ?? null;
    let row;
    if (!list.length) {
      row = h('p', { class: 't-caption secondary' }, `Kein ${modelInfo(F.printerModel)?.name ?? F.printerModel} eingerichtet – du kannst trotzdem slicen und den G-Code später senden.`);
    } else {
      const st = p ? store.states[p.id] : null;
      const inner = [h('i', { class: ['dot', p && isOnline(p) ? 'on' : null] }), h('span', { class: 't-subheadline grow ellipsis' }, p?.name ?? '–'),
        h('span', { class: 't-caption secondary' }, p && isOnline(p) ? st.status.stateText : 'Offline')];
      row = list.length > 1
        ? h('label', { class: 'prow picker' }, inner, icon('chev-ud', 'tertiary'),
          h('select', { 'aria-label': 'Drucker', 'data-key': 'printer', onchange: (e) => { F.printerId = e.target.value; applyLoaded(item, true); render(); } },
            list.map((x) => h('option', { value: x.id, selected: x.id === F.printerId }, x.name))))
        : h('div', { class: 'prow' }, inner);
    }
    return ui.panel('Drucker', 'printer', ui.segmented(opts, F.printerModel, (v) => setModel(item, v), { label: 'Druckermodell' }), row);
  }

  function materialPanel(item) {
    const word = F.printerModel === 'kobraS1' ? 'Fach' : 'Kopf';
    const loaded = loadedOf(F.printerId);
    const use = new Set(used(item));
    const differs = F.printerId && loaded.some(Boolean) && [0, 1, 2, 3].some((i) => !sameFil(F.filaments[i], loaded[i]) && (loaded[i] || F.filaments[i]));
    // One model file: tapping a head chooses the head it prints with (never changes a filament by accident).
    // A 3MF: the colours are mapped below, tapping a head changes its filament for this slice.
    const chooseHead = !is3mf(item);
    const parts = [h('div', { class: 'slots' }, [0, 1, 2, 3].map((i) => {
      const f = F.filaments[i];
      const brand = f?.vendor && f.vendor !== 'Generic' ? f.vendor : null;
      return h('button', { type: 'button', class: 'slot slot-btn',
        onclick: () => (chooseHead ? (F.head = i, fillNeeded(item), render()) : pickMaterial(item, i)),
        'aria-label': `${word} ${i + 1}: ${f ? label(f) : 'nicht genutzt'}${chooseHead ? ' – damit drucken' : ' – Filament ändern'}` },
        ui.swatch(i + 1, { color: f?.color, empty: !f, selected: use.has(i) }),
        brand && h('span', { class: 'slot-brand' }, brand),
        h('span', { class: 'slot-label' }, slotLabel(f)));
    }))];
    if (differs) {
      parts.push(h('div', null, ui.plain(`Eingelegtes Material übernehmen: ${loaded.map(label).join(' · ')}`, {
        iconName: 'download-circle', cls: 't-caption', onClick: () => { applyLoaded(item); render(); },
      })));
    }
    if (chooseHead) {
      const f = F.filaments[F.head];
      parts.push(h('div', { class: 'print-with' },
        h('div', { class: 't-subheadline' }, `Druckt mit ${word} ${F.head + 1}: `, h('b', null, f ? label(f) : '–')),
        ui.plain(`Anderes Filament für ${word} ${F.head + 1} …`, { iconName: 'pencil', cls: 't-footnote', onClick: () => pickMaterial(item, F.head) })),
      h('p', { class: 't-caption secondary' }, `Tippe auf einen ${word}, um damit zu drucken. Das Filament gilt nur für dieses Slicen – was eingelegt ist, änderst du auf der Druckerseite.`));
    } else {
      parts.push(h('p', { class: 't-caption secondary' }, `Tippe auf einen ${word}, um sein Filament für dieses Slicen zu ändern.`));
    }
    if (is3mf(item)) {
      const pf = item.projectFilaments ?? [];
      const max = 4;
      if (pf.length > 16) {
        parts.push(h('p', { class: 't-footnote c-red' }, `Das Projekt nutzt ${pf.length} Filamente, der ${modelInfo(F.printerModel)?.name ?? F.printerModel} hat ${max} Druckköpfe.`));
      } else {
        const map = fmapOf(item);
        parts.push(h('div', { class: 'pgroup' }, h('div', { class: 't-subheadline' }, 'Farben der Datei → Druckkopf'),
          pf.map((x, i) => x.unused ? null : h('div', { class: 'prow tight' },
            ui.swatch(null, { color: x.color, small: true }),
            h('span', { class: 't-body grow' }, `Farbe ${i + 1}${x.type ? ` (${x.type})` : ''}`),
            ui.segmented([0, 1, 2, 3].map((k) => ({ value: k, label: `${k + 1}${F.filaments[k] ? ` ${shortType(F.filaments[k].type)}` : ''}` })), map[i],
              (v) => { F.fmap = map.map((m, j) => (j === i ? v : m)); fillNeeded(item); render(); }, { label: `Kopf für Farbe ${i + 1}` }))),
          h('p', { class: 't-caption secondary' }, 'Vorgeschlagen nach Farbe und Material der eingelegten Filamente. Mehrere Farben dürfen sich einen Kopf teilen.')));
      }
    } else {
      parts.push(...colorChangeRows(item));
    }
    return ui.panel(F.printerModel === 'kobraS1' ? 'Material (ACE Pro)' : 'Material (Druckköpfe)', 'hexgrid', parts);
  }

  // Colour change at heights (app: ColorChangeView): from a height upwards another head – name plates, key rings, a
  // coloured top. Single STL/OBJ only; the server cuts the model there (meshcut.color_layers).
  function colorAllowed(item) { return !is3mf(item) && !(PL?.P.custom && PL.heads().length > 1); }
  function colorHeads(item) { return colorAllowed(item) ? (F.colorChanges ?? []).map((c) => c.head) : []; }
  function colorChangeRows(item) {
    if (!colorAllowed(item)) return [];
    const height = A?.result?.size?.[2] ?? null;
    const label = (i) => `${i + 1}${F.filaments[i] ? ` ${shortType(F.filaments[i].type)}` : ''}`;
    const rows = (F.colorChanges ?? []).map((c, k) => h('div', { class: 'prow tight cc-row' },
      h('span', { class: 't-body' }, 'Ab'),
      h('input', { class: 'num-input cc-z', type: 'number', inputmode: 'decimal', min: '0.2', step: '0.2', max: height ? String(height) : null,
        value: String(c.z), 'aria-label': `Farbwechsel ${k + 1}: Höhe in mm`, 'data-key': `cc-z-${k}`,
        onchange: (e) => { const z = Number(String(e.target.value).replace(',', '.')); if (z > 0) { c.z = Math.round(z * 100) / 100; F.colorChanges.sort((a, b) => a.z - b.z); render(); } } }),
      h('span', { class: 't-body' }, 'mm'),
      ui.segmented([0, 1, 2, 3].map((i) => ({ value: i, label: label(i) })), c.head, (v) => { c.head = v; fillNeeded(item); render(); }, { label: `Kopf ab ${c.z} mm` }),
      ui.plain('Entfernen', { cls: 't-footnote c-red', onClick: () => { F.colorChanges.splice(k, 1); render(); } })));
    const add = ui.plain('+ Farbwechsel ab Höhe', { cls: 't-footnote', onClick: () => {
      const last = F.colorChanges.at(-1);
      const z = last ? last.z + 1 : (height ? Math.max(0.4, Math.round(height * 0.5 * 5) / 5) : 2);
      const head = [0, 1, 2, 3].find((i) => i !== (last?.head ?? F.head) && F.filaments[i]) ?? ((F.head + 1) % 4);
      F.colorChanges.push({ z, head });
      fillNeeded(item); render();
    } });
    return [h('div', { class: 'subtitle' }, h('span', null, 'Farbwechsel nach Höhe')), ...rows, h('div', null, add),
      rows.length ? h('p', { class: 't-caption secondary' }, `Ab der Höhe druckt der gewählte Kopf weiter – z. B. Grundplatte schwarz, Schrift ab ${F.colorChanges[0].z} mm weiß.${height ? ` Modell ist ${height} mm hoch.` : ''}`) : null];
  }

  // Contact layer of the supports from another head (e.g. PLA under PETG): only with supports and another loaded head.
  function supportMaterial(item) {
    if (F.support === 'off') return null;
    // multi-colour 3MF: any loaded head (also one that prints a colour); single model: the other heads
    const others = [0, 1, 2, 3].filter((i) => (is3mf(item) || i !== F.head) && F.filaments[i]);
    if (!others.length) return null;
    const opts = [{ id: 'same', name: is3mf(item) ? 'Wie das jeweilige Teil' : `Gleiches Material (${F.filaments[F.head]?.type ?? '–'})` },
      ...others.map((i) => ({ id: String(i), name: `Kontaktschicht aus Kopf ${i + 1}: ${F.filaments[i].type}` }))];
    return picker('supportHead', 'Stütz-Material', F.supportHead == null ? 'same' : String(F.supportHead), opts,
      (v) => { F.supportHead = v === 'same' ? null : Number(v); render(); });
  }

  function picker(name, title, value, options, onPick) {
    const cur = options.find((o) => o.id === value);
    return h('label', { class: 'prow picker' },
      h('span', { class: 't-body grow' }, title),
      h('span', { class: 'value' }, cur?.name ?? value, icon('chev-ud')),
      h('select', { 'aria-label': title, 'data-key': name, onchange: (e) => onPick(e.target.value) },
        options.map((o) => h('option', { value: o.id, selected: o.id === value }, o.name))));
  }

  // Print goal (app: PrintPurpose): sets layer height, walls and infill here; the server adds shells, part cooling,
  // wall speed … for the filament. Everything stays adjustable below.
  function applyPurpose(x) {
    F.purpose = x.id;
    F.quality = x.quality;
    F.wallLoops = x.walls;
    F.infillDensity = x.infill;
    F.infillPattern = x.pattern;
    render();
  }
  function purposeNote(pu, item) {
    const mats = used(item).map((i) => F.filaments[i]?.type).filter(Boolean);
    if (mats.some((t) => /^TPU/i.test(t))) return ' TPU druckt immer mit Gyroid-Füllung und ohne Bügeln.';
    if (['robust', 'strong', 'fastStrong'].includes(pu.id) && mats.some((t) => /^(PETG|ASA|ABS)/i.test(t))) {
      return ' PETG/ASA: Bauteillüfter höchstens 30 % (ASA 20 %), damit die Schichten fest verbinden.';
    }
    if (pu.id === 'fine') return ' Außenwand langsamer, versteckte Naht, Oberseite angepasst ans Filament.';
    return '';
  }

  function printPanel(item) {
    const c = cloud();
    const q = c.qualities.find((x) => x.id === F.quality);
    const wl = c.wallLoops;
    const inf = c.infill;
    const plates = item.plates?.length || 1;
    const pat = c.infillPatterns.find((x) => x.id === F.infillPattern);
    const purposes = c.purposes ?? [];
    const pu = purposes.find((x) => x.id === F.purpose);
    return ui.panel('Druck', 'sliders',
      purposes.length > 0 && h('div', { class: 'pgroup' },
        h('div', { class: 't-subheadline' }, 'Druckziel'),
        h('div', { class: 'chips purpose-chips' }, purposes.map((x) => h('button', {
          type: 'button', class: ['chip', x.id === F.purpose && 'on'], 'aria-pressed': String(x.id === F.purpose),
          onclick: () => applyPurpose(x),
        }, x.name))),
        pu && h('p', { class: 't-caption secondary' }, pu.summary, purposeNote(pu, item))),
      purposes.length > 0 && ui.divider(),
      h('div', { class: 'pgroup' },
        h('div', { class: 't-subheadline' }, 'Oberfläche'),
        ui.segmented(c.qualities.map((x) => ({ value: x.id, label: x.name })), F.quality, (v) => { F.quality = v; render(); }, { label: 'Oberfläche' }),
        q?.hint && h('p', { class: 't-caption secondary' }, q.hint)),
      ui.divider(),
      h('div', { class: 'prow' },
        h('span', { class: 't-body grow num' }, `${F.wallLoops} ${F.wallLoops === 1 ? 'Wand' : 'Wände'}`),
        ui.stepper({
          label: 'Wände', minusDisabled: F.wallLoops <= wl.min, plusDisabled: F.wallLoops >= wl.max,
          onMinus: () => { F.wallLoops = Math.max(wl.min, F.wallLoops - 1); render(); },
          onPlus: () => { F.wallLoops = Math.min(wl.max, F.wallLoops + 1); render(); },
        })),
      ui.divider(),
      h('div', { class: 'pgroup' },
        h('div', { class: 'prow tight' },
          h('span', { class: 't-body grow' }, 'Füllung'),
          h('label', { class: 'inline-picker' }, h('span', { class: 'value' }, pat?.name ?? F.infillPattern, icon('chev-ud')),
            h('select', { 'aria-label': 'Füllmuster', 'data-key': 'pattern', onchange: (e) => { F.infillPattern = e.target.value; render(); } },
              c.infillPatterns.map((o) => h('option', { value: o.id, selected: o.id === F.infillPattern }, o.name)))),
          h('span', { class: 't-body num infill-val' }, `${F.infillDensity} %`)),
        h('input', {
          type: 'range', class: 'slider', min: String(inf.min), max: String(inf.max), step: String(inf.step), value: String(F.infillDensity), 'aria-label': 'Füllung in Prozent',
          'data-key': 'infill', style: { '--p': ((F.infillDensity - inf.min) / Math.max(1, inf.max - inf.min)).toFixed(3) },
          oninput: (e) => { F.infillDensity = Number(e.target.value); render(); },
        })),
      ui.divider(),
      picker('support', 'Stützen', F.support, c.supports, (v) => { F.support = v; render(); }),
      supportMaterial(item),
      ui.divider(),
      h('label', { class: 'prow' }, h('span', { class: 't-body grow' }, 'Brim (Haftrand)'),
        ui.toggle({ checked: F.brim, label: 'Brim (Haftrand)', onChange: (v) => { F.brim = v; render(); } })),
      ui.divider(),
      picker('plateType', 'Druckplatte', F.plateType, platesOf(), (v) => { F.plateType = v; render(); }),
      is3mf(item) && [
        ui.divider(),
        h('label', { class: 'prow picker' },
          h('span', { class: 't-body grow' }, 'Platte'),
          (() => { const p = item.plates?.find((x) => x.index === F.plate); return p?.thumbnail ? ui.image(p.thumbnail, { cls: 'thumb24 contain' }) : null; })(),
          h('span', { class: 'value' }, `Platte ${F.plate}`, icon('chev-ud')),
          h('select', { 'aria-label': 'Platte', 'data-key': 'plate', onchange: (e) => { F.plate = Number(e.target.value); analyse(item, null); render(); } },
            Array.from({ length: plates }, (_, i) => h('option', { value: String(i + 1), selected: i + 1 === F.plate }, `Platte ${i + 1}`)))),
        ui.divider(),
        h('label', { class: 'prow' }, h('span', { class: 't-body grow' }, 'Auf der Platte neu anordnen'),
          ui.toggle({ checked: F.arrange, label: 'Auf der Platte neu anordnen', onChange: (v) => { F.arrange = v; render(); } })),
        h('p', { class: 't-caption secondary' }, 'Nur nötig, wenn das Projekt für einen anderen Drucker angelegt wurde und Teile über den Rand ragen.'),
      ],
      h('p', { class: 't-caption2 tertiary num' }, settingsText()));
  }

  // Objects on the plate (the app's ObjectPlacementView): STL/OBJ only – a 3MF project brings its own layout.
  const bedOf = () => BED[F.printerModel] ?? [250, 250, 250];
  const placeColor = (o) => F.filaments[o?.head ?? F.head]?.color ?? '#8E8E93';
  function placementOf(item) {
    PL ??= createPlacement({ item, bed: bedOf, margin: () => MARGIN[F.printerModel] ?? 3, head: () => F.head, onChange: () => { fillNeeded(item); reanalyse(item); render(); plSheet?.render(); } });
    return PL;
  }
  function openPlate(item) {
    const pl = placementOf(item);
    plSheet = openPlacement(pl, {
      bed: bedOf, color: placeColor,
      heads: [0, 1, 2, 3].map((i) => ({ index: i, label: `${i + 1}${F.filaments[i] ? ` ${shortType(F.filaments[i].type)}` : ''}` })),
      models: () => (library()?.items ?? []).filter((x) => x.kind === 'model' && ['stl', 'obj'].includes(x.format)),
      onDone: () => { plSheet = null; render(); },
    });
  }
  function platePanel(item) {
    if (is3mf(item)) return null;
    const custom = PL?.P.custom;
    const n = PL?.P.objects.length ?? 1;
    const bad = custom ? PL.problems() : new Set();
    return ui.panel('Auf der Platte', 'grid',
      custom && h('div', { class: 'pm-mini' }, bedMap(PL, { bed: bedOf(), color: placeColor, margin: MARGIN[F.printerModel] ?? 3 })),
      h('button', { type: 'button', class: 'prow x-open', onclick: () => openPlate(item) },
        h('span', { class: 't-body grow' }, custom ? 'Anordnung bearbeiten' : 'Verschieben, drehen, hinlegen …'),
        h('span', { class: 't-body secondary' }, custom ? `${n} ${n === 1 ? 'Objekt' : 'Objekte'}` : ''),
        icon('chev-r', 'tertiary')),
      h('p', { class: ['t-caption', bad.size ? 'c-red' : 'secondary'] }, !custom
        ? 'Der Slicer legt das Modell automatisch in die Mitte. Hier kannst du es selbst platzieren, auf eine Fläche legen, skalieren, vervielfachen oder weitere Modelle dazulegen.'
        : bad.size ? 'Objekte überlappen oder ragen über den Rand – so kann nicht geslict werden.' : 'Wird genau so geslict, wie hier angeordnet.'),
      custom && h('div', null, ui.plain('Zurücksetzen – der Slicer ordnet selbst an', { cls: 't-footnote', onClick: () => PL.reset() && null })));
  }
  const plateBlocked = (item) => !is3mf(item) && PL?.P.custom && (!PL.ready() || PL.problems().size > 0);

  // Expert mode (the app's "Experte" → "Alle Slicer-Einstellungen").
  function expertPanel(item) {
    const n = Object.keys(F.options).length;
    const material = F.filaments[is3mf(item) ? 0 : F.head]?.type ?? 'PLA';
    const show = () => openExpert({
      model: F.printerModel, material, options: F.options, nativeKeys: cloud()?.nativeKeys ?? [],
      onChange: (o) => { F.options = o; saveOptions(F.printerModel, o); render(); },
    });
    return ui.panel('Experte', 'gear',
      h('button', { type: 'button', class: 'prow x-open', onclick: show },
        h('span', { class: 't-body grow' }, 'Alle Slicer-Einstellungen'),
        h('span', { class: ['t-body', n ? 'c-accent' : 'secondary'] }, n ? `${n} geändert` : ''),
        icon('chev-r', 'tertiary')),
      h('p', { class: 't-caption secondary' }, `Die komplette Einstellungsliste von ${SLICER[F.printerModel] ?? 'OrcaSlicer'} – mit Erklärung und `
        + `Empfehlung für den ${modelInfo(F.printerModel)?.shortName ?? F.printerModel} und dein Material. Geänderte Werte bleiben für diesen Drucker gespeichert.`),
      n > 0 && h('div', null, ui.plain('Alle zurücksetzen', { cls: 't-footnote', onClick: () => { F.options = {}; saveOptions(F.printerModel, {}); render(); } })));
  }

  function hints(cfg) {
    return h('div', { class: 'slice-hints' },
      h('p', { class: 'note-line' }, icon('cloud'), h('span', null, cfg?.worker?.online
        ? 'Wird mit dem echten OrcaSlicer auf deinem Mac geslict – meist in Sekunden bis wenigen Minuten. Die Seite darf dabei zu sein.'
        : 'Wird mit dem echten OrcaSlicer auf GitHub geslict – meist 1–3 Minuten. Die Seite darf dabei zu sein.')),
      cfg?.repoPrivate === false && h('p', { class: 'note-line c-orange' }, icon('warn'), h('span', null, 'Das Repository ist öffentlich: Modell, Einstellungen und G-Code sind dort drei Tage lang für alle sichtbar.')),
      cfg && !cfg.configured && !cfg.worker?.online && h('div', { class: 'note-line' }, icon('info'), h('span', null, 'Weder der Mac noch GitHub ist bereit. ',
        ui.plain('Profi-Slicing einrichten …', { cls: 't-footnote', onClick: () => { location.hash = '#/einstellungen/profi-slicing'; } }))));
  }

  // ---------- bottom bar ----------

  function bar(item, cfg) {
    const job = jobId ? store.features.sliceJobs[jobId] : null;
    if (job && ACTIVE.includes(job.state)) {
      const url = typeof job.runUrl === 'string' && job.runUrl.startsWith('https://github.com/') ? job.runUrl : null;
      return h('div', { class: 'bar-content' },
        h('div', { class: 'bar-run' },
          h('div', { class: 'grow' }, ui.bar(job.progress ?? 0.05), h('div', { class: 't-footnote secondary num bar-text' }, job.text)),
          ui.plain('Abbrechen', { onClick: () => cancelJob(job) })),
        url && h('a', { class: 'plain t-caption', href: url, target: '_blank', rel: 'noopener noreferrer' }, 'Lauf auf GitHub ansehen'));
    }
    const changed = job && !ACTIVE.includes(job.state) && slicedSig && slicedSig !== sig();
    if (changed) {
      return h('div', { class: 'bar-content' },
        h('p', { class: 'note-line' }, icon('info'), h('span', null, `Einstellungen geändert (${matText(item)}) – der fertige G-Code passt nicht mehr.`)),
        ui.button('Neu slicen', { iconName: 'slice', prominent: true, size: 'large', wide: true, disabled: submitting || !!item.busy || plateBlocked(item), onClick: () => submit(item) }));
    }
    if (job && job.state === 'failed') {
      return h('div', { class: 'bar-content' },
        h('p', { class: 'callout-line c-red' }, icon('xmark-octagon'), h('span', { class: 'prewrap' }, job.error?.message || job.text)),
        h('div', null, ui.button('Erneut versuchen', { disabled: submitting, onClick: () => submit(item) })));
    }
    if (job && job.state === 'done' && job.result) {
      const res = job.result;
      const resultItem = libraryItem(res.itemId);
      const printer = store.printers.find((p) => p.id === F.printerId) ?? null;
      const sending = res.itemId && isLibSending(res.itemId);
      const send = (mode) => {
        const it = resultItem ?? { id: res.itemId, name: res.fileName, kind: 'gcode', size: res.bytes };
        sendLocal({ printer, item: it, mode }).then((m) => { if (m === 'print') location.replace(`#/drucker/${printer.id}`); });
      };
      return h('div', { class: 'bar-content' },
        h('div', { class: 'grid3' },
          ui.metric('clock', 'Druckzeit', res.seconds != null ? fmt.duration(res.seconds) : null),
          ui.metric('scale', 'Filament', fmt.grams(res.grams)),
          ui.metric('layers', 'Schichten', res.layers != null ? String(res.layers) : null)),
        (res.printCost || res.cost != null) && h('p', { class: 't-caption secondary' }, `${fmt.printCost(res.printCost) ?? `Material ≈ ${fmt.euro(res.cost)}`}${['snapmakerU1', 'kobraS1'].includes(F.printerModel) ? ' · Preise unter „Filament & Kalibrierung“' : ''}`),
        h('p', { class: 't-caption2 secondary' }, `Gesliced mit OrcaSlicer (Cloud) · ${slicedSig ? `${matText(item)} · ` : ''}in der Bibliothek als „${res.fileName}“`),
        res.warnings?.length > 0 && h('div', null, ui.plain(`${res.warnings.length} ${res.warnings.length === 1 ? 'Hinweis' : 'Hinweise'} von OrcaSlicer`, {
          cls: 't-footnote', iconName: 'info',
          onClick: () => ui.alertDialog({ title: 'Hinweise von OrcaSlicer', build: () => h('ul', { class: 'warn-list t-footnote' }, res.warnings.map((w) => h('li', null, w))) }),
        })),
        (res.tips?.length || res.hints?.length) ? h('div', { class: 'slice-tips' },
          res.tips?.length ? h('p', { class: 't-caption w600' }, 'Automatisch berücksichtigt') : null,
          (res.tips ?? []).map((t) => h('p', { class: 't-caption secondary' }, '✓ ', t)),
          (res.hints ?? []).map((t) => h('p', { class: 't-caption c-orange' }, '• ', t))) : null,
        res.itemId && libSendCard(res.itemId),
        printer
          ? h('div', { class: 'btn-row' },
            ui.button('Drucken', { iconName: 'printer-fill', prominent: true, size: 'large', disabled: sending, onClick: () => send('print') }),
            ui.button('Nur hochladen', { iconName: 'doc-up', size: 'large', disabled: sending, onClick: () => send('upload') }))
          : ui.button('Zur Bibliothek', { prominent: true, size: 'large', wide: true, onClick: () => { location.hash = '#/bibliothek'; } }));
    }
    const other = Object.values(store.features.sliceJobs).some((j) => ACTIVE.includes(j.state) && j.id !== jobId);
    const tooMany = false;   // more colours than heads: several colours share a head (filament map)
    return h('div', { class: 'bar-content' },
      other && h('p', { class: 'note-line' }, icon('info'), h('span', null, 'Es wird schon ein Modell in der Cloud geslict. Bitte warten, bis es fertig ist.')),
      h('p', { class: 't-caption secondary' }, `Druckt mit ${matText(item)}`),
      ui.button('In der Cloud slicen', {
        iconName: 'slice', prominent: true, size: 'large', wide: true,
        disabled: submitting || !(cfg?.configured || cfg?.worker?.online) || tooMany || other || !!item.busy || plateBlocked(item), onClick: () => submit(item),
      }));
  }

  function render() {
    if (closed) return;
    library();
    const cfg = resource('cloud', '/api/cloud', { maxAge: 60000 });
    // Sliced: "Schließen" leaves for the library at once instead of stepping back through the item sheet.
    const doneJob = jobId && store.features.sliceJobs[jobId]?.state === 'done';
    sheet.setNav(ui.navBar({ title: 'Slicen', left: doneJob ? ui.navText('Schließen', () => location.replace('#/bibliothek')) : ui.navText('Abbrechen', onClose) }));
    const item = current();
    const c = cloud();
    if (!c) {
      node = morph(node, h('div', null, ui.contentUnavailable({ iconName: 'cloud', title: 'Kommt bald', text: 'netzpi kann noch nicht in der Cloud slicen.' })));
      barNode = morph(barNode, h('div'));
      return;
    }
    if (!item) {
      node = morph(node, h('div', null, ui.spinner(null, 'pad')));
      barNode = morph(barNode, h('div'));
      return;
    }
    if (!F) initForm(item);
    node = morph(node, h('div', { class: 'stack slice' },
      head(item), resultPreview(), projectPanel(item), printerPanel(item), materialPanel(item), tipsPanel(A, F, render, tipCtx(item)), platePanel(item), printPanel(item), expertPanel(item), hints(cfg)));
    barNode = morph(barNode, bar(item, cfg));
  }
  render();
  return { update: render, close() { closed = true; stopAnalysis(); plSheet?.close(); PL?.close(); sheet.close(); } };
}
