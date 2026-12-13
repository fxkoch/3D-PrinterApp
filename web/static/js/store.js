// Shared state of the page: session constants, printers, live states, upload jobs, event log, file lists, and (0.2)
// library, imports, cloud slice jobs, shares, funnel and 3D-preview states plus lazily loaded documents.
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
  // 0.2: live state of the new parts (hello.features + SSE, API.md 10). Constants stay in store.session.features.
  features: { imports: {}, sliceJobs: {}, shares: {}, funnel: null, previews: {} },
  library: null,       // {items, usedBytes, maxBytes} from GET /api/library and SSE "library"
  res: {},             // lazily loaded documents: key -> {data, error, loading, at}
};

const listeners = new Set();
let scheduled = false;
export function onChange(fn) { listeners.add(fn); return () => listeners.delete(fn); }
export function changed() {
  if (scheduled) return;
  scheduled = true;
  requestAnimationFrame(() => { scheduled = false; for (const fn of listeners) fn(); });
}

// Owner-only controls (server: users.OWNER_ONLY) are hidden from members and "full" guests instead of failing with 403.
export const isOwner = () => store.session?.user?.role !== 'member';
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

// ---------- lazily loaded documents (cloud config, account, alerts, shares …) ----------

// Returns the cached document for `key` (or null) and loads it in the background when it is missing or older than
// maxAge. A missing endpoint (older server) just leaves an error; views show "–" then.
export function resource(key, path, { maxAge = 60000 } = {}) {
  const cur = store.res[key];
  if (!cur || (!cur.loading && Date.now() - cur.at > maxAge)) queueMicrotask(() => reloadResource(key, path));
  return cur?.data ?? null;
}

// gen: setResource() (an answer of a change) wins over a GET that was already on its way – it is dropped.
export async function reloadResource(key, path) {
  const cur = store.res[key];
  if (cur?.loading) return cur.promise;
  const gen = cur?.gen ?? 0;
  const current = () => (store.res[key]?.gen ?? 0) === gen;
  const promise = get(path).then(
    (data) => { if (!current()) return store.res[key]?.data ?? null; store.res[key] = { data, error: null, loading: false, at: Date.now(), gen }; changed(); return data; },
    (err) => { if (!current()) return null; store.res[key] = { data: cur?.data ?? null, error: err, loading: false, at: Date.now(), gen }; changed(); return null; });
  store.res[key] = { data: cur?.data ?? null, error: null, loading: true, at: cur?.at ?? 0, promise, gen };
  return promise;
}

export function setResource(key, data) {
  store.res[key] = { data, error: null, loading: false, at: Date.now(), gen: (store.res[key]?.gen ?? 0) + 1 };
  changed();
}

export const resourceError = (key) => store.res[key]?.error ?? null;

// Library index (API.md 15.4); the SSE event "library" keeps it current.
export function library() {
  const r = store.res.library;
  if (!store.library && !r?.loading && !(r?.error && Date.now() - r.at < 15000)) {
    store.res.library = { loading: true, at: Date.now() };
    get('/api/library').then(
      (d) => { store.library = d; store.res.library = { loading: false, at: Date.now() }; changed(); },
      (err) => { store.res.library = { loading: false, error: err, at: Date.now() }; store.library = store.library ?? null; changed(); });
  }
  return store.library;
}
export const libraryItem = (id) => store.library?.items?.find((i) => i.id === id) ?? null;
export function putLibraryItem(item) {
  if (!item?.id) return;
  if (!store.library) store.library = { items: [], usedBytes: 0, maxBytes: store.session?.features?.library?.maxBytes ?? 0 };
  const list = store.library.items;
  const i = list.findIndex((x) => x.id === item.id);
  if (i >= 0) list[i] = item; else list.unshift(item);
  changed();
}

// ---------- event stream ----------

let es = null;
const uploadWatchers = new Set();
export function onUpload(fn) { uploadWatchers.add(fn); return () => uploadWatchers.delete(fn); }

// 0.2 events: onEvent('library' | 'import' | 'sliceJob' | 'share' | 'funnel' | 'preview', fn(data, prev)).
const eventWatchers = new Map();
export function onEvent(name, fn) {
  if (!eventWatchers.has(name)) eventWatchers.set(name, new Set());
  eventWatchers.get(name).add(fn);
  return () => eventWatchers.get(name).delete(fn);
}
function emit(name, data, prev) {
  for (const fn of eventWatchers.get(name) ?? []) {
    try { fn(data, prev); } catch (err) { console.error(name, err); }
  }
}

const byId = (list) => Object.fromEntries((list ?? []).filter((x) => x?.id).map((x) => [x.id, x]));

// Store an ImportJob / SliceJob / Share (also used for the answers of POST requests).
export function putFeature(kind, item) {
  const map = store.features[kind];
  if (!item?.id || !map) return;
  const prev = map[item.id];
  map[item.id] = item;
  emit({ imports: 'import', sliceJobs: 'sliceJob', shares: 'share' }[kind], item, prev);
  changed();
}

export function putPreview(p) {
  if (!p?.printerId) return;
  const prev = store.features.previews[p.printerId];
  store.features.previews[p.printerId] = p;
  emit('preview', p, prev);
  changed();
}

export function putFunnel(f) {
  const prev = store.features.funnel;
  store.features.funnel = f;
  emit('funnel', f, prev);
  changed();
}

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
      const f = d.features || {};
      store.features.imports = byId(f.imports);
      store.features.sliceJobs = byId(f.sliceJobs);
      store.features.shares = byId(f.shares);
      if ('funnel' in f) store.features.funnel = f.funnel;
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
    library(d) {
      const prev = store.library;
      store.library = d;
      emit('library', d, prev);
      changed();
    },
    import: (job) => putFeature('imports', job),
    sliceJob: (job) => putFeature('sliceJobs', job),
    share: (share) => putFeature('shares', share),
    funnel: putFunnel,
    preview: putPreview,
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
// A locked phone (iOS) freezes the page before that timer runs: the stream then looks OPEN but is dead, and slice
// progress stopped updating after unlocking. Back after more than 2 s hidden → always a fresh stream (full snapshot).
let hiddenTimer = null;
let hiddenAt = 0;
document.addEventListener('visibilitychange', () => {
  clearTimeout(hiddenTimer);
  if (!document.hidden) {
    if (hiddenAt && Date.now() - hiddenAt > 2000 && store.session) {
      es?.close();
      es = null;
      store.live = false;
      reconnectIfNeeded();
    }
    hiddenAt = 0;
    return;
  }
  hiddenAt = Date.now();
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
