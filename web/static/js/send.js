// "Datei senden" (DESIGN.md 3.5, API.md 7): extension and model pre-check before anything is uploaded, plate sheet,
// confirm dialog, CompressionStream("gzip") into a Blob, XMLHttpRequest upload with progress, then the Pi → printer
// progress from the event stream (or polling while the stream is down).
// 0.2: sendLocal() sends a file that already lies on the Pi (library, cloud result; API.md 15.4) with the same
// checks, plate sheet, confirm dialog and progress card – but without the upload from the browser.

import { h, icon } from './dom.js';
import * as ui from './ui.js';
import * as fmt from './format.js';
import { ApiError, get, post, del } from './api.js';
import { store, changed, onUpload, putUpload, loadFiles } from './store.js';
import { read3mf, gcodeInfo, thumbnailUrl, entryStream, canStream, canGzip } from './zip3mf.js';
import { cheapOffered, plateCheck, uploadCheapBlock, uploadPlanned } from './actions.js';

const EXTENSIONS = ['gcode', 'gco', 'g', '3mf'];
const ACTIVE_JOB = ['needsPlate', 'queued', 'sending', 'starting'];
const IS_IOS = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);

const sends = new Map();   // printerId -> local send state

function setSend(printerId, patch) {
  const cur = sends.get(printerId) || {};
  sends.set(printerId, { ...cur, ...patch });
  changed();
}
const clearSend = (printerId) => { sends.delete(printerId); changed(); };

export const isSending = (printerId) => {
  const s = sends.get(printerId);
  return !!s && !['done', 'error'].includes(s.phase);
};

// Refresh the file list when a job for a printer finishes; keep the local card in step with the job.
onUpload((job, prev) => {
  // Only for a finish seen live (prev known) and a printer that still exists – not for every old job in the snapshot.
  if (job.state === 'done' && prev && prev.state !== 'done' && store.printers.some((p) => p.id === job.printerId)) {
    loadFiles(job.printerId, { force: true });
  }
  const s = sends.get(job.printerId);
  if (s?.jobId === job.id && !ACTIVE_JOB.includes(job.state)) {
    setSend(job.printerId, { phase: job.state === 'done' ? 'done' : 'error', ok: job.state === 'done', resultText: jobResult(job) });
  }
});

function jobResult(job) {
  if (job.state === 'done') return job.text;
  if (job.state === 'cancelled') return 'Senden abgebrochen.';
  return job.error?.message || job.text || 'Senden fehlgeschlagen.';
}

const ERROR_TITLES = {
  wrong_printer_model: 'Falscher Drucker', not_gcode: 'Datei nicht geeignet', no_gcode_in_3mf: 'Datei nicht geeignet',
  too_large: 'Datei zu groß', printer_busy: 'Drucker beschäftigt', upload_running: 'Senden läuft schon',
  unreachable: 'Nicht erreichbar',
};
export const errorTitle = (err) => err.title || ERROR_TITLES[err.code] || 'Senden fehlgeschlagen';

const notGcode = (name) => ui.showError('Datei nicht geeignet', `„${name}“ ist kein G-Code. Bitte im Slicer slicen und als G-Code oder geslictes 3MF exportieren.`);
const NO_GCODE_3MF = 'Die 3MF-Datei enthält keinen gesliceten Druck. Im Slicer erst slicen, dann „Druckplatte gesliced exportieren“ bzw. das Projekt nach dem Slicen sichern.';

// ---------- entry point ----------

let picker = null;
export function pickAndSend(printer) {
  if (isSending(printer.id)) return;
  if (!picker) {
    picker = h('input', { type: 'file', class: 'vh', tabindex: '-1', 'aria-hidden': 'true' });
    // iOS greys out files whose extension it does not know when `accept` lists them – check the extension ourselves.
    if (!IS_IOS) picker.setAttribute('accept', EXTENSIONS.map((e) => `.${e}`).join(','));
    document.body.append(picker);
  }
  picker.value = '';
  picker.onchange = () => {
    const file = picker.files?.[0];
    if (file) sendFile(printer, file).catch((err) => { clearSend(printer.id); ui.showError('Senden fehlgeschlagen', err.message); });
  };
  picker.click();
}

async function sendFile(printer, file) {
  const name = file.name;
  const ext = (name.match(/\.([^.]+)$/)?.[1] ?? '').toLowerCase();
  if (!EXTENSIONS.includes(ext)) return notGcode(name);
  const type = ext === '3mf' ? '3mf' : 'gcode';
  setSend(printer.id, { phase: 'prepare', fileName: name, text: 'Datei wird geprüft …', progress: null });

  let plate = null;       // chosen plate object (3MF read in the browser) or null
  let printerModel = null;
  let modelId = null;
  try {
    if (type === '3mf') {
      let plates = null;
      try { plates = await read3mf(file); } catch { plates = null; }   // unreadable here: the Pi extracts (plate_required)
      if (plates) {
        const sliced = plates.filter((p) => p.hasGcode);
        if (!sliced.length) { clearSend(printer.id); return ui.showError('Datei nicht geeignet', NO_GCODE_3MF); }
        if (sliced.length > 1) {
          await markProblems(printer, name, plates);
          plate = await choosePlate(plates.map((p) => ({ ...p, thumb: p.thumbEntry ? () => thumbnailUrl(file, p.thumbEntry) : null })));
          if (!plate) return clearSend(printer.id);
        } else {
          plate = sliced[0];
        }
        printerModel = plate.printerModel;
        modelId = plate.modelId;
      }
    } else {
      const info = await gcodeInfo(file);
      if (info.isZip) { clearSend(printer.id); return notGcode(name); }
      printerModel = info.printerModel;
    }

    const extract = type === '3mf' && plate?.entry && canStream(plate.entry);
    const contentSize = extract ? plate.entry.size : file.size;
    const plateAsk = plateCheck(printer);     // Kamera-Wächter: the last print still on the plate?
    const check = await post('/api/uploads/check', {
      printerId: printer.id, name, type, mode: 'upload', size: contentSize,
      plate: plate?.index ?? null, printerModel, modelId,
    });

    const st = store.states[printer.id];
    const caps = st?.capabilities ?? {};
    const canPrint = check.canPrint !== false && !!st?.online && !st?.status?.isActive;
    const buttons = [];
    if (canPrint) buttons.push({ label: 'Hochladen und drucken', key: 'print', value: 'print', primary: true });
    if (caps.uploadOnly !== false) buttons.push({ label: 'Nur hochladen', value: 'upload', primary: !canPrint });
    buttons.push({ label: 'Abbrechen', value: null, cancel: true });
    const nowText = `${fmt.size(contentSize)} an ${printer.name}. Beim Drucken heizt der Drucker auf und beginnt sofort – ist die Druckplatte leer?`;
    // „Stromgünstig – fertig bis ca. …“ (API.md 24.1): only uploaded, then planned once the file is on the printer
    const cheap = { on: false, time: '07:30' };
    const offerCheap = canPrint && caps.uploadOnly !== false && cheapOffered(st);
    const mode = await ui.alertDialog({
      title: `„${name}“ senden?`,
      message: canPrint ? nowText : 'Der Drucker ist gerade beschäftigt oder nicht erreichbar; die Datei kann nur hochgeladen werden.',
      build: offerCheap ? (ctx) => uploadCheapBlock(ctx, cheap, { go: 'print', nowLabel: 'Hochladen und drucken', nowText }) : undefined,
      buttons,
    });
    if (!mode) return clearSend(printer.id);
    const plateWarn = mode === 'print' ? await plateAsk : [];
    if (plateWarn.length) {
      const go = await ui.alertDialog({
        title: 'Platte noch belegt?',
        build: () => h('div', { class: 'stack-s' }, plateWarn.map((w) => h('p', { class: 't-footnote c-red' }, w))),
        buttons: [{ label: 'Nicht drucken', value: false, cancel: true, primary: true }, { label: 'Trotzdem drucken', value: true, destructive: true }],
      });
      if (!go) return clearSend(printer.id);
    }
    const plan = mode === 'print' && cheap.on ? { finishBy: cheap.time, headMap: null } : null;

    await packAndUpload(printer, file, { name, type, mode: plan ? 'upload' : mode, plate, extract, plan });
  } catch (err) {
    clearSend(printer.id);
    if (err instanceof ApiError || err?.message) await ui.showError(err instanceof ApiError ? errorTitle(err) : 'Senden fehlgeschlagen', err.message);
  }
}

// Check every sliced plate against the printer model (mode "upload" so a busy printer does not count).
async function markProblems(printer, name, plates) {
  await Promise.all(plates.filter((p) => p.hasGcode).map(async (p) => {
    try {
      await post('/api/uploads/check', {
        printerId: printer.id, name, type: '3mf', mode: 'upload', size: p.entry?.size ?? 0,
        plate: p.index, printerModel: p.printerModel, modelId: p.modelId,
      });
    } catch (err) {
      if (err.code === 'wrong_printer_model') p.problem = err.message;
      else throw err;
    }
  }));
}

// ---------- plate sheet ----------

export function choosePlate(plates) {
  return new Promise((resolve) => {
    const urls = [];
    let sheet;
    const finish = (p) => { sheet.close(); setTimeout(() => urls.forEach((u) => URL.revokeObjectURL(u)), 500); resolve(p); };
    sheet = ui.presentSheet({ label: 'Platte wählen', onDismiss: () => finish(null) });
    sheet.setNav(ui.navBar({ title: 'Platte wählen', left: ui.navText('Abbrechen', () => finish(null)) }));
    const rows = plates.map((p) => {
      const img = h('img', { class: 'thumb', alt: '' });
      const thumb = p.thumbnail ? (img.src = p.thumbnail, img) : (p.thumb ? img : h('div', { class: 'thumb' }));
      if (!p.thumbnail && p.thumb) p.thumb().then((u) => { urls.push(u); img.src = u; }).catch(() => {});
      const facts = [p.seconds ? fmt.duration(p.seconds) : null, p.filaments?.length ? p.filaments.join(', ') : null].filter(Boolean).join(' · ');
      const sub = !p.hasGcode ? 'nicht gesliced' : (p.problem || facts);
      return h('button', {
        type: 'button', class: ['row', 'plate-row', p.problem && 'bad'], disabled: !p.hasGcode || !!p.problem,
        onclick: () => finish(p),
      }, thumb,
      h('div', { class: 'grow' },
        h('div', { class: 't-body' }, `Platte ${p.index}`),
        sub && h('div', { class: ['t-caption', p.problem ? 'c-red' : 'secondary'] }, sub)),
      p.hasGcode && !p.problem && icon('chev-r', 'chev'));
    });
    sheet.body.append(
      h('p', { class: 'lead' }, `Das Projekt hat ${plates.length} Platten. Welche soll gedruckt werden?`),
      ui.group({}, ...rows));
  });
}

// ---------- packing and upload ----------

export async function collect(stream, total, gzip, onProgress, signal) {
  let done = 0;
  const counter = new TransformStream({
    transform(chunk, ctl) {
      if (signal.aborted) { ctl.error(new ApiError(0, { code: 'aborted', message: 'Senden abgebrochen.' })); return; }
      done += chunk.byteLength;
      onProgress(done, total);
      ctl.enqueue(chunk);
    },
  });
  let s = stream.pipeThrough(counter);
  if (gzip) s = s.pipeThrough(new CompressionStream('gzip'));
  return new Response(s).blob();
}

function xhrUpload(query, blob, onProgress, holder) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    holder.xhr = xhr;
    xhr.open('POST', `/api/uploads?${new URLSearchParams(query)}`);
    xhr.setRequestHeader('X-MakerSlice', '1');
    xhr.setRequestHeader('Content-Type', 'application/octet-stream');
    xhr.upload.onprogress = (e) => onProgress(e.loaded, e.lengthComputable ? e.total : blob.size);
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch { /* not JSON */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else reject(new ApiError(xhr.status, data?.error ?? { code: 'internal', message: `Fehler ${xhr.status}` }));
    };
    xhr.onerror = () => reject(new ApiError(0, { code: 'network', message: 'Die Verbindung zu netzpi ist abgebrochen. Bitte erneut senden.' }));
    xhr.onabort = () => reject(new ApiError(0, { code: 'aborted', message: 'Senden abgebrochen.' }));
    xhr.send(blob);
  });
}

// „Hochladen und einplanen“: fn(job) once the file is on the printer (job done). Failed or cancelled: nothing – the
// card says why, and nothing starts. Also a job the event stream finished before this was registered.
function whenUploaded(jobId, fn) {
  let off = null, fired = false;
  const check = (job) => {
    if (fired || !job || job.id !== jobId || ACTIVE_JOB.includes(job.state)) return;
    fired = true;
    off?.();
    if (job.state === 'done' && job.printerFileName) fn(job);
  };
  off = onUpload(check);
  check(store.uploads[jobId]);
}

async function packAndUpload(printer, file, { name, type, mode, plate, extract, plan = null }) {
  const id = printer.id;
  const abort = new AbortController();
  const holder = { xhr: null };
  const cancel = () => { abort.abort(); holder.xhr?.abort(); };
  const query = { printer: id, name, mode, confirm: '1' };
  let blob;
  try {
    const progress = (phase, label) => (done, total) => {
      const p = total ? done / total : 0;
      setSend(id, { phase, progress: p, text: label(p, done, total), cancel });
    };
    const compressLabel = (p) => `Komprimieren … ${Math.trunc(p * 100)} %`;
    if (extract) {
      setSend(id, { phase: 'compress', progress: 0, text: compressLabel(0), cancel });
      blob = await collect(await entryStream(file, plate.entry), plate.entry.size, canGzip, progress('compress', compressLabel), abort.signal);
      Object.assign(query, { type: 'gcode', source: '3mf', plate: plate.index, encoding: canGzip ? 'gzip' : 'identity', size: plate.entry.size });
    } else if (type === 'gcode' && canGzip) {
      setSend(id, { phase: 'compress', progress: 0, text: compressLabel(0), cancel });
      blob = await collect(file.stream(), file.size, true, progress('compress', compressLabel), abort.signal);
      Object.assign(query, { type: 'gcode', encoding: 'gzip', size: file.size });
    } else {
      blob = file;
      Object.assign(query, { type, encoding: 'identity', size: file.size });
      if (plate) query.plate = plate.index;
    }
    if (abort.signal.aborted) throw new ApiError(0, { code: 'aborted', message: 'Senden abgebrochen.' });

    const uploadLabel = (p, done, total) => `Zum Pi hochladen … ${Math.trunc(p * 100)} % · ${fmt.partOf(done, total)}`;
    setSend(id, { phase: 'upload', progress: 0, text: uploadLabel(0, 0, blob.size), cancel });
    let res;
    try {
      res = await xhrUpload(query, blob, progress('upload', uploadLabel), holder);
    } catch (err) {
      if (err.code !== 'plate_required') throw err;
      // The Pi read the 3MF itself and needs a plate (API.md 7.4).
      setSend(id, { phase: 'prepare', text: 'Platte wählen …', progress: null, cancel: null });
      const picked = await choosePlate(err.details?.plates ?? []);
      if (!picked) {
        del(`/api/uploads/${err.details?.jobId}`).catch(() => {});
        throw new ApiError(0, { code: 'aborted', message: 'Senden abgebrochen.' });
      }
      res = await post(`/api/uploads/${err.details.jobId}/plate`, { plate: picked.index, mode, confirm: true });
    }
    blob = null;
    const job = res.job;
    if (plan) whenUploaded(job.id, (j) => uploadPlanned(printer, j.printerFileName, plan));
    putUpload(job);
    setSend(id, { phase: 'job', jobId: job.id, cancel: null });
    if (!ACTIVE_JOB.includes(job.state)) setSend(id, { phase: job.state === 'done' ? 'done' : 'error', ok: job.state === 'done', resultText: jobResult(job) });
    else pollIfNeeded(id, job.id);
  } catch (err) {
    setSend(id, { phase: 'error', ok: false, resultText: err.message, cancel: null });
  }
}

// Without the event stream, ask every second (API.md 7.1 Nr. 7).
async function pollIfNeeded(printerId, jobId) {
  while (sends.get(printerId)?.jobId === jobId && sends.get(printerId)?.phase === 'job') {
    await new Promise((r) => setTimeout(r, 1000));
    if (store.live) continue;
    try { putUpload((await get(`/api/uploads/${jobId}`)).job); } catch { /* try again */ }
  }
}

// ---------- progress card (top of the "Druckdateien" panel) ----------

function cardShell(fileName, ...content) {
  return h('div', { class: 'send-card', 'aria-live': 'polite' },
    h('div', { class: 't-footnote w600 ellipsis' }, `Senden · ${fileName}`),
    ...content);
}

export function sendCard(printer) {
  const s = sends.get(printer.id);
  if (!s) {
    const job = Object.values(store.uploads).find((j) => j.printerId === printer.id && ACTIVE_JOB.includes(j.state));
    return job ? jobCard(job) : null;
  }
  if (s.phase === 'done' || s.phase === 'error') {
    return cardShell(s.fileName,
      h('div', { class: 'result t-footnote' },
        icon(s.ok ? 'check-circle-fill' : 'xmark-octagon', s.ok ? 'c-green' : 'c-red'),
        h('span', null, s.resultText)),
      h('div', null, ui.plain('Fertig', { onClick: () => clearSend(printer.id) })));
  }
  if (s.phase === 'job') {
    const job = store.uploads[s.jobId];
    return job ? jobCard(job, s.fileName) : cardShell(s.fileName, ui.spinner('Wartet …', 'start'));
  }
  return cardShell(s.fileName,
    h('div', { class: 't-footnote secondary num' }, s.text),
    s.progress != null ? ui.bar(s.progress) : null,
    s.phase === 'upload' && h('p', { class: 't-footnote secondary' }, 'Seite bitte offen lassen, bis der Pi die Datei hat.'),
    s.cancel && h('div', null, ui.plain('Abbrechen', { onClick: s.cancel })));
}

function jobCard(job, fileName = job.sourceName) {
  const cancellable = job.state === 'queued' || job.state === 'sending';
  return cardShell(fileName,
    h('div', { class: 't-footnote secondary num' }, job.text),
    ui.bar(job.state === 'starting' ? 1 : job.progress ?? 0),
    h('p', { class: 't-footnote secondary' }, 'Der Pi sendet die Datei selbst weiter – du kannst die Seite schließen.'),
    cancellable && h('div', null, ui.plain('Abbrechen', {
      onClick: async () => {
        try { putUpload((await del(`/api/uploads/${job.id}`)).job); } catch (err) { ui.showError('Abbrechen fehlgeschlagen', err.message); }
      },
    })));
}

// ---------- sending a file that is already on the Pi (library, cloud result) ----------

const libSends = new Map();   // itemId -> {phase, printerId, fileName, jobId, ok, resultText}

function setLib(itemId, patch) {
  libSends.set(itemId, { ...(libSends.get(itemId) || {}), ...patch });
  changed();
}
const clearLib = (itemId) => { libSends.delete(itemId); changed(); };

export const isLibSending = (itemId) => {
  const s = libSends.get(itemId);
  return !!s && !['done', 'error'].includes(s.phase);
};

onUpload((job) => {
  for (const [itemId, s] of libSends) {
    if (s.jobId === job.id && !ACTIVE_JOB.includes(job.state)) {
      setLib(itemId, { phase: job.state === 'done' ? 'done' : 'error', ok: job.state === 'done', resultText: jobResult(job) });
    }
  }
});

// mode: null = ask (dialog of 3.5 Nr. 3), "print" = ask with "Hochladen und drucken" first, "upload" = no dialog
// (uploading alone starts nothing on the printer).
export async function sendLocal({ printer, item, plate = null, mode: wanted = null }) {
  if (isLibSending(item.id)) return;
  setLib(item.id, { phase: 'prepare', fileName: item.name, printerId: printer.id });
  try {
    if (item.kind === 'slicedProject' && plate == null) {
      const plates = (item.plates ?? []).map((p) => ({ ...p }));
      const sliced = plates.filter((p) => p.hasGcode);
      if (!sliced.length) { clearLib(item.id); return ui.showError('Datei nicht geeignet', NO_GCODE_3MF); }
      if (sliced.length > 1) {
        await Promise.all(sliced.map(async (p) => {
          try { await post(`/api/library/${item.id}/check`, { printerId: printer.id, mode: 'upload', plate: p.index }); } catch (err) {
            if (err.code === 'wrong_printer_model') p.problem = err.message; else throw err;
          }
        }));
        const picked = await choosePlate(plates);
        if (!picked) return clearLib(item.id);
        plate = picked.index;
      } else plate = sliced[0].index;
    }
    const plateAsk = wanted !== 'upload' ? plateCheck(printer) : Promise.resolve([]);   // Kamera-Wächter
    const check = await post(`/api/library/${item.id}/check`, { printerId: printer.id, mode: 'upload', plate });
    const plateWarn = await plateAsk;
    const st = store.states[printer.id];
    const caps = st?.capabilities ?? {};
    const canPrint = check?.canPrint !== false && !!st?.online && !st?.status?.isActive;
    let mode = wanted;
    // Counted spools (Filament & Kalibrierung → Füllstand): warn before a print that would run a spool dry.
    // Objects lying on top of each other (inlays arranged away from their bodies): stop and say why.
    // Vorab-Check (preflight.py): rules learned on real prints, e.g. a bed too warm under PETG tops.
    if (wanted !== 'upload' && (check?.objectWarnings?.length || check?.calibrationWarnings?.length || check?.preflightWarnings?.length || plateWarn.length)) {
      const go = await ui.alertDialog({
        title: check?.objectWarnings?.length ? 'Objekte liegen übereinander' : plateWarn.length ? 'Platte noch belegt?' : 'Vor dem Druck prüfen',
        build: () => h('div', { class: 'stack-s' },
          (check?.objectWarnings ?? []).map((w) => h('p', { class: 't-footnote c-red' }, w)),
          plateWarn.map((w) => h('p', { class: 't-footnote c-red' }, w)),
          (check?.calibrationWarnings ?? []).map((w) => h('p', { class: 't-footnote c-orange' }, w)),
          (check?.preflightWarnings ?? []).map((w) => h('p', { class: 't-footnote c-orange' }, w))),
        buttons: [{ label: 'Nicht drucken', value: false, cancel: true, primary: true }, { label: 'Trotzdem drucken', value: true, destructive: true }],
      });
      if (!go) return clearLib(item.id);
    }
    if (wanted !== 'upload' && check?.spoolWarnings?.length) {
      const go = await ui.alertDialog({
        title: 'Reicht das Filament?',
        build: () => h('div', { class: 'stack-s' }, check.spoolWarnings.map((w) => h('p', { class: 't-footnote' }, w))),
        buttons: [{ label: 'Abbrechen', value: false, cancel: true }, { label: 'Trotzdem weiter', value: true, primary: true }],
      });
      if (!go) return clearLib(item.id);
    }
    // Which spool prints which head of the file (U1, e.g. PETG from spool 3 to empty it first): heads with the same
    // material are offered, the file's own head is preselected. Sent as headMap, set right before the start.
    const headMap = [0, 1, 2, 3];
    const loaded = st?.status?.filaments ?? [];
    const fam = (t) => (/^(PETG|PLA|ASA|ABS|TPU|PA|PC)/i.exec(String(t ?? '').trim())?.[1] ?? String(t ?? '')).toUpperCase();
    const choices = printer.model === 'snapmakerU1' && check?.filamentNeeds && check?.fileMaterials
      ? check.filamentNeeds.map((g, i) => ({ i, g, mat: check.fileMaterials[i],
        opts: loaded.map((f, k) => (f?.present && fam(f.type) === fam(check.fileMaterials[i]) ? k : null)).filter((k) => k != null) }))
        .filter((c) => c.g > 0 && c.opts.length > 0)
      : [];
    for (const c of choices) if (!c.opts.includes(c.i)) headMap[c.i] = c.opts[0];
    const pickable = choices.some((c) => c.opts.length > 1);
    const spoolRows = () => choices.map((c) => h('div', { class: 'prow tight' },
      h('span', { class: 't-footnote grow' }, `Kopf ${c.i + 1} der Datei · ${c.mat} · ${Math.round(c.g)} g`),
      h('select', { 'aria-label': `Spule für Kopf ${c.i + 1}`, onchange: (e) => { headMap[c.i] = Number(e.target.value); } },
        c.opts.map((k) => h('option', { value: String(k), selected: k === headMap[c.i] }, `Spule ${k + 1} · ${loaded[k]?.displayName || loaded[k]?.type}`)))));
    // „Stromgünstig – fertig bis ca. …“ (API.md 24.1): only uploaded, then planned once the file is on the printer
    const cheap = { on: false, time: '07:30' };
    if (wanted !== 'upload') {
      const buttons = [];
      if (canPrint) buttons.push({ label: 'Hochladen und drucken', key: 'print', value: 'print', primary: true });
      if (caps.uploadOnly !== false) buttons.push({ label: 'Nur hochladen', value: 'upload', primary: !canPrint });
      buttons.push({ label: 'Abbrechen', value: null, cancel: true });
      // "Druckkosten ≈ …" and below it "Selbstkosten ≈ … · Preisvorschlag ≈ …" (tap: the way there), API.md 5.6
      const cost = canPrint ? ui.printCostInfo(check?.printCost, { material: check?.cost, cls: 't-footnote secondary', remember: false }) : null;
      const nowText = `${fmt.size(item.size ?? 0)} an ${printer.name}. Beim Drucken heizt der Drucker auf und beginnt sofort – ist die Druckplatte leer?`;
      const offerCheap = canPrint && caps.uploadOnly !== false && cheapOffered(st);
      mode = await ui.alertDialog({
        title: `„${item.name}“ senden?`,
        message: canPrint ? nowText : 'Der Drucker ist gerade beschäftigt oder nicht erreichbar; die Datei kann nur hochgeladen werden.',
        build: cost || (canPrint && pickable) || offerCheap ? (ctx) => [cost, canPrint && pickable && h('div', { class: 'stack-s' },
          h('p', { class: 't-caption secondary' }, 'Mit welcher Spule drucken? (nur beim Drucken, nicht beim Hochladen)'), spoolRows()),
        offerCheap && uploadCheapBlock(ctx, cheap, { go: 'print', nowLabel: 'Hochladen und drucken', nowText })] : undefined,
        buttons,
      });
      if (!mode) return clearLib(item.id);
    }
    setLib(item.id, { phase: 'starting', text: 'Wird an den Pi-Auftrag übergeben …' });
    const changedMap = headMap.some((k, i) => k !== i);
    // planned: only uploaded now, the start plan (with the spools chosen above) follows once the file is there
    const plan = mode === 'print' && cheap.on ? { finishBy: cheap.time, headMap: changedMap ? headMap : null } : null;
    const res = await post(`/api/library/${item.id}/send`, { printerId: printer.id, mode: plan ? 'upload' : mode, plate, confirm: true,
      ...(mode === 'print' && !plan && changedMap ? { headMap } : {}) });
    const job = res.job;
    if (plan) whenUploaded(job.id, (j) => uploadPlanned(printer, j.printerFileName, plan));
    putUpload(job);
    setLib(item.id, { phase: 'job', jobId: job.id });
    if (!ACTIVE_JOB.includes(job.state)) setLib(item.id, { phase: job.state === 'done' ? 'done' : 'error', ok: job.state === 'done', resultText: jobResult(job) });
    else pollLib(item.id, job.id);
    return mode;   // 'print' / 'upload' – the caller may leave its sheet (the Pi job carries on)
  } catch (err) {
    clearLib(item.id);
    await ui.showError(err instanceof ApiError ? errorTitle(err) : 'Senden fehlgeschlagen', err.message);
  }
}

async function pollLib(itemId, jobId) {
  while (libSends.get(itemId)?.jobId === jobId && libSends.get(itemId)?.phase === 'job') {
    await new Promise((r) => setTimeout(r, 1000));
    if (store.live) continue;
    try { putUpload((await get(`/api/uploads/${jobId}`)).job); } catch { /* try again */ }
  }
}

// Progress card of a library send (in the item sheet and the slice sheet).
export function libSendCard(itemId) {
  const s = libSends.get(itemId);
  if (!s) return null;
  if (s.phase === 'done' || s.phase === 'error') {
    return cardShell(s.fileName,
      h('div', { class: 'result t-footnote' },
        icon(s.ok ? 'check-circle-fill' : 'xmark-octagon', s.ok ? 'c-green' : 'c-red'),
        h('span', null, s.resultText)),
      h('div', null, ui.plain('Fertig', { onClick: () => clearLib(itemId) })));
  }
  if (s.phase === 'job') {
    const job = store.uploads[s.jobId];
    return job ? jobCard(job, s.fileName) : cardShell(s.fileName, ui.spinner('Wartet …', 'start'));
  }
  return cardShell(s.fileName, ui.spinner(s.text || 'Wird geprüft …', 'start'));
}
