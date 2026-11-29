// Shared state of the page: session constants, printers, live states, upload jobs, event log, file lists.
// Fed by GET requests at start and by the event stream (API.md 10); views re-render through onChange().

import { get, connectEvents } from './api.js';

export const store = {
  session: null,
  printers: [],
  states: {},          // printerId -> PrinterState
  uploads: {},         // jobId -> UploadJob
  log: [],             // newest first, at most 500 (all levels, all printers)
  logLoaded: false,
  files: {},           // printerId -> {loading, files, total, error, at}
  live: false,         // event stream connected
  sseFailures: 0,
};

const listeners = new Set();
let scheduled = false;
export function onChange(fn) { listeners.add(fn); return () => listeners.delete(fn); }
export function changed() {
  if (scheduled) return;
  scheduled = true;
  requestAnimationFrame(() => { scheduled = false; for (const fn of listeners) fn(); });
}

export const printerById = (id) => store.printers.find((p) => p.id === id) ?? null;
export const modelById = (id) => store.session?.models.find((m) => m.id === id) ?? null;
export const kindById = (id) => store.session?.kinds.find((k) => k.id === id) ?? null;

// ---------- local preferences (per browser) ----------

function readLocal(key, fallback) {
  try { const v = localStorage.getItem(key); return v == null ? fallback : JSON.parse(v); } catch { return fallback; }
}
function writeLocal(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* private mode */ }
}

export const prefs = {
  get expert() { return readLocal('expertMode', false) === true; },
  set expert(v) { writeLocal('expertMode', !!v); changed(); },
  get logSeenUntil() { return Number(readLocal('logSeenUntil', 0)) || 0; },
  set logSeenUntil(v) { writeLocal('logSeenUntil', v); changed(); },
  get logOnlyProblems() { return readLocal('logOnlyProblems', false) === true; },
  set logOnlyProblems(v) { writeLocal('logOnlyProblems', !!v); changed(); },
};

// Unseen errors of the last 24 h (badge "!").
export function unseenErrors(printerId) {
  const since = Math.max(Date.now() / 1000 - 86400, prefs.logSeenUntil);
  return store.log.some((e) => e.level === 'error' && e.time > since && (!printerId || e.printerId === printerId));
}

// ---------- loading ----------

function setPrinters(printers) {
  store.printers = printers;
  const ids = new Set(printers.map((p) => p.id));
  for (const id of Object.keys(store.states)) if (!ids.has(id)) delete store.states[id];
}

export async function loadPrinters() {
  const data = await get('/api/printers');
  setPrinters(data.printers);
  Object.assign(store.states, data.states);
  changed();
}

export async function loadLog() {
  const data = await get('/api/log?limit=500');
  store.log = data.entries;
  store.logLoaded = true;
  changed();
}

export async function loadFiles(printerId, { force } = {}) {
  const cur = store.files[printerId];
  if (cur?.loading) return;
  if (!force && cur && Date.now() - cur.at < 15000) return;
  store.files[printerId] = { ...(cur || { files: [], total: 0 }), loading: true, at: Date.now() };
  changed();
  try {
    const data = await get(`/api/printers/${printerId}/files`);
    store.files[printerId] = { loading: false, files: data.files, total: data.total, error: null, at: Date.now() };
  } catch (err) {
    store.files[printerId] = { loading: false, files: [], total: 0, error: err.message, at: Date.now() };
  }
  changed();
}

export function putState(state) {
  if (!state?.id) return;
  store.states[state.id] = state;
  changed();
}

// ---------- event stream ----------

let es = null;
const uploadWatchers = new Set();
export function onUpload(fn) { uploadWatchers.add(fn); return () => uploadWatchers.delete(fn); }

export function putUpload(job) {
  const prev = store.uploads[job.id];
  store.uploads[job.id] = job;
  for (const fn of uploadWatchers) fn(job, prev);
  changed();
}

export function connect() {
  if (es && es.readyState !== EventSource.CLOSED) return;
  es = connectEvents({
    hello(d) {
      setPrinters(d.printers);
      store.states = { ...d.states };
      for (const j of d.uploads || []) putUpload(j);
      const newest = store.log[0]?.id ?? 0;
      if (store.logLoaded && d.lastLogId !== newest) loadLog().catch(() => {});
      store.live = true;
      store.sseFailures = 0;
      changed();
    },
    state: putState,
    printers(d) { setPrinters(d.printers); changed(); },
    upload: putUpload,
    log(entry) {
      if (store.log.some((e) => e.id === entry.id)) return;
      store.log.unshift(entry);
      if (store.log.length > 500) store.log.length = 500;
      changed();
    },
    logCleared() { store.log = []; changed(); },
    error() {
      store.live = false;
      store.sseFailures += 1;
      changed();
    },
  });
}

// A page kept in the back/forward cache must not hold its event stream: browsers allow only 6 connections per host
// and the server at most 8 streams.
window.addEventListener('pagehide', () => {
  es?.close();
  es = null;
  store.live = false;
});
window.addEventListener('pageshow', (e) => { if (e.persisted) reconnectIfNeeded(); });

// Background tabs let go of their stream after a few seconds: it frees the connection for other tabs and lets the Pi
// fall back to its slow polling. Coming back reconnects and the server sends a full snapshot (hello).
let hiddenTimer = null;
document.addEventListener('visibilitychange', () => {
  clearTimeout(hiddenTimer);
  if (!document.hidden) return;
  hiddenTimer = setTimeout(() => {
    if (!document.hidden) return;
    es?.close();
    es = null;
    store.live = false;
  }, 3000);
});

// Fallback when the stream does not get through (e.g. a buffering proxy): poll the states while the page is visible.
setInterval(() => {
  if (store.session && !store.live && !document.hidden) loadPrinters().catch(() => {});
}, 5000);

export function reconnectIfNeeded() {
  if (!es || es.readyState === EventSource.CLOSED) {
    connect();
    loadPrinters().catch(() => {});
  }
}
