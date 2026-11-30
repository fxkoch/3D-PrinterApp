// Upload own files from the phone into the library on the Pi (DESIGN.md 3.14, API.md 15.4): extension check,
// gzip for STL/OBJ/G-code (3MF goes as it is), one upload at a time with progress, cancel, errors stay until "OK".

import { h } from './dom.js';
import * as ui from './ui.js';
import * as fmt from './format.js';
import { ApiError } from './api.js';
import { store, changed, putLibraryItem } from './store.js';
import { collect } from './send.js';
import { canGzip } from './zip3mf.js';

const IS_IOS = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
const entries = [];   // {id, file, name, state: queued|compress|upload|error, progress, text, cancel}
let running = false;
let seq = 0;

export const libUploads = () => entries;
export const isUploading = () => entries.some((e) => e.state !== 'error');

const extensions = () => store.session.features?.library?.extensions ?? ['.stl', '.3mf', '.obj', '.gcode', '.gco', '.g'];
const extOf = (name) => (name.match(/(\.[^.]+)$/)?.[1] ?? '').toLowerCase();

let picker = null;
export function pickAndUpload() {
  if (!picker) {
    picker = h('input', { type: 'file', class: 'vh', tabindex: '-1', 'aria-hidden': 'true', multiple: true });
    // iOS greys out files whose extension it does not know when `accept` lists them – check the extension ourselves.
    if (!IS_IOS) picker.setAttribute('accept', extensions().join(','));
    document.body.append(picker);
  }
  picker.value = '';
  picker.onchange = () => { const files = [...(picker.files ?? [])]; if (files.length) enqueue(files); };
  picker.click();
}

export async function enqueue(files) {
  const allowed = extensions();
  const max = store.session.features?.library?.maxFileBytes ?? store.session.limits.maxUploadBytes;
  for (const file of files) {
    if (!allowed.includes(extOf(file.name))) {
      await ui.showError('Datei nicht geeignet', `„${file.name}“ ist kein Modell. Erlaubt sind STL, 3MF, OBJ und G-Code.`);
      continue;
    }
    if (file.size > max) {
      entries.push({ id: ++seq, file: null, name: file.name, state: 'error', text: `„${file.name}“ ist mit ${fmt.size(file.size)} zu groß (höchstens ${fmt.size(max)}).` });
      continue;
    }
    entries.push({ id: ++seq, file, name: file.name, state: 'queued', progress: null, text: 'Wartet …' });
  }
  changed();
  run();
}

export function dismiss(id) {
  const i = entries.findIndex((e) => e.id === id);
  if (i >= 0) entries.splice(i, 1);
  changed();
}

function set(entry, patch) { Object.assign(entry, patch); changed(); }

async function run() {
  if (running) return;
  running = true;
  try {
    for (;;) {
      const next = entries.find((e) => e.state === 'queued');
      if (!next) break;
      await upload(next);
    }
  } finally {
    running = false;
  }
}

function xhrUpload(query, blob, onProgress, holder) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    holder.xhr = xhr;
    xhr.open('POST', `/api/library/upload?${new URLSearchParams(query)}`);
    xhr.setRequestHeader('X-MakerSlice', '1');
    xhr.setRequestHeader('Content-Type', 'application/octet-stream');
    xhr.upload.onprogress = (e) => onProgress(e.loaded, e.lengthComputable ? e.total : blob.size);
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch { /* not JSON */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else reject(new ApiError(xhr.status, data?.error ?? { code: 'internal', message: `Fehler ${xhr.status}` }));
    };
    xhr.onerror = () => reject(new ApiError(0, { code: 'network', message: 'Die Verbindung zu netzpi ist abgebrochen. Bitte erneut hochladen.' }));
    xhr.onabort = () => reject(new ApiError(0, { code: 'aborted', message: 'Hochladen abgebrochen.' }));
    xhr.send(blob);
  });
}

async function upload(entry) {
  const abort = new AbortController();
  const holder = { xhr: null };
  let cancelled = false;
  const cancel = () => { cancelled = true; abort.abort(); holder.xhr?.abort(); };
  const file = entry.file;
  const gzip = extOf(file.name) !== '.3mf' && canGzip;
  try {
    let blob = file;
    if (gzip) {
      set(entry, { state: 'compress', progress: 0, text: 'Komprimieren … 0 %', cancel });
      blob = await collect(file.stream(), file.size, true, (done, total) => {
        const p = total ? done / total : 0;
        set(entry, { progress: p, text: `Komprimieren … ${Math.trunc(p * 100)} %` });
      }, abort.signal);
    }
    const label = (done, total) => `Zum Pi hochladen … ${Math.trunc((total ? done / total : 0) * 100)} % · ${fmt.partOf(done, total)}`;
    set(entry, { state: 'upload', progress: 0, text: label(0, blob.size), cancel });
    const res = await xhrUpload({ name: file.name, encoding: gzip ? 'gzip' : 'identity', size: String(file.size) }, blob,
      (done, total) => set(entry, { progress: total ? done / total : 0, text: label(done, total) }), holder);
    if (res?.item) putLibraryItem(res.item);
    dismiss(entry.id);
  } catch (err) {
    if (cancelled) dismiss(entry.id);
    else set(entry, { state: 'error', file: null, text: err.message, cancel: null });
  }
}
