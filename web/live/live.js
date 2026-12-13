// Public, read-only viewer of one shared print (DESIGN.md 3.21, API.md 17.3), modelled on tools/remote-access/u1-live.py.
// Everything is relative to /live/<token>/: status.json every 5 s, the camera picture about once a second (the next one
// only after the previous one arrived, at the earliest after 1.2 s, only while the page is visible) and, once the Pi has
// it, the 3D preview of the shared print (preview3d.js from this folder). No cookies, no storage, nothing from other
// servers; only GET requests.

const $ = (id) => document.getElementById(id);
const el = {
  cam: $('cam'), age: $('age'), card: $('card'), note: $('note'), state: $('state'), pct: $('pct'), bar: $('bar'),
  rem: $('rem'), eta: $('eta'), elapsed: $('el'), layer: $('layer'), noz: $('noz'), bed: $('bed'),
  pv: $('pv'), pvhost: $('pvhost'), pvreset: $('pvreset'), pvlayer: $('pvlayer'),
};

const STATES = { printing: 'Druckt', paused: 'Pausiert', complete: 'Fertig', cancelled: 'Abgebrochen', error: 'Fehler', standby: 'Wartet auf den Start' };
const STATUS_EVERY = 5000;
const PICTURE_GAP = 1200;
const FULL_RETRY = 30000;

let mode = 'ok';          // ok | full | gone | offline
let last = null;          // last LiveStatus
let picTimer = null;
let statTimer = null;
let picBusy = false;
let picUrl = null;

// ---------- formats (as in the app, DESIGN.md 1.7) ----------

function dur(s) {
  if (s == null || !Number.isFinite(s)) return '–';
  const t = Math.max(0, Math.round(s));
  const h = Math.floor(t / 3600);
  const m = Math.floor((t % 3600) / 60);
  return h ? `${h} h ${m} min` : `${m} min`;
}
const clock = new Intl.DateTimeFormat('de-DE', { hour: '2-digit', minute: '2-digit' });
const temp = (v) => (Array.isArray(v) && v[0] != null ? `${Math.round(v[0])} °C${v[1] ? ` / ${Math.round(v[1])} °C` : ''}` : '–');
const pct = (p) => `${(Math.round((p || 0) * 1000) / 10).toFixed(1).replace('.', ',')} %`;
const ageText = (a) => (a == null ? 'Kamera startet …' : a < 10 ? 'live' : a < 60 ? `Bild von vor ${Math.round(a)} s` : `Bild von vor ${Math.round(a / 60)} min`);

function showNote(text) {
  el.note.textContent = text;
  el.note.hidden = !text;
}

// ---------- status ----------

async function stat() {
  clearTimeout(statTimer);
  if (mode === 'gone') return;
  let res;
  try {
    res = await fetch(`status.json?t=${Date.now()}`, { cache: 'no-store', credentials: 'omit' });
  } catch {
    setMode('offline');
    statTimer = setTimeout(stat, STATUS_EVERY);
    return;
  }
  if (res.status === 404) { setMode('gone'); return; }
  if (res.status === 429) { setMode('full'); statTimer = setTimeout(stat, FULL_RETRY); return; }
  let s = null;
  try { s = res.ok ? await res.json() : null; } catch { s = null; }
  if (!s) { setMode('offline'); statTimer = setTimeout(stat, STATUS_EVERY); return; }
  const wasFull = mode === 'full';
  last = s;
  setMode('ok');
  render(s);
  if (wasFull || !picTimer) schedulePicture(0);
  statTimer = setTimeout(stat, STATUS_EVERY);
}

function setMode(m) {
  mode = m;
  if (m === 'gone') {
    showNote('Dieser Link gilt nicht mehr.');
    el.card.hidden = true;
    el.pv.hidden = true;
    el.cam.hidden = true;
    el.age.textContent = '';
    stopPictures();
    preview?.dispose();
    preview = null;
  } else if (m === 'full') {
    showNote('Gerade schauen schon drei Personen zu. Bitte später noch einmal versuchen.');
    el.card.hidden = true;
    stopPictures();
  } else if (m === 'offline') {
    showNote('Keine Verbindung');
  }
}

function render(s) {
  const ended = !!s.ended;
  if (ended) {
    const what = s.state === 'complete' ? 'fertig' : 'abgebrochen';
    const until = s.until ? ` Diese Seite ist noch bis ${clock.format(new Date(s.until * 1000))} erreichbar.` : '';
    showNote(`Der Druck ist ${what}.${until}`);
  } else {
    showNote('');
  }
  el.card.hidden = ended;
  el.state.textContent = STATES[s.state] ?? s.stateText ?? '…';
  el.pct.textContent = ['printing', 'paused', 'complete'].includes(s.state) ? pct(s.progress) : '';
  el.bar.style.width = `${Math.min(100, Math.max(0, (s.progress || 0) * 100))}%`;
  el.rem.textContent = dur(s.remaining);
  el.eta.textContent = s.remaining != null ? clock.format(new Date(Date.now() + s.remaining * 1000)) : '–';
  el.elapsed.textContent = s.elapsed ? dur(s.elapsed) : '–';
  el.layer.textContent = s.layer != null && s.layers ? `${s.layer} / ${s.layers}` : '–';
  el.noz.textContent = temp(s.nozzle);
  el.bed.textContent = temp(s.bed);
  if (s.camera === false) el.age.textContent = 'Keine Kamera';
  else if (!el.cam.hidden || s.pictureAge != null) el.age.textContent = ageText(s.pictureAge);
  updatePreview(s);
}

// ---------- camera picture ----------

function stopPictures() {
  clearTimeout(picTimer);
  picTimer = null;
}

function schedulePicture(delay) {
  clearTimeout(picTimer);
  if (mode !== 'ok' || last?.camera === false) { picTimer = null; return; }
  picTimer = setTimeout(picture, delay);
}

async function picture() {
  if (document.hidden || picBusy || mode !== 'ok') { picTimer = null; return; }
  picBusy = true;
  const started = performance.now();
  let wait = PICTURE_GAP;
  try {
    const res = await fetch(`bild.jpg?t=${Date.now()}`, { cache: 'no-store', credentials: 'omit' });
    if (res.status === 200) {
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      await new Promise((resolve) => {
        el.cam.onload = resolve;
        el.cam.onerror = resolve;
        el.cam.src = url;
      });
      el.cam.hidden = false;
      if (picUrl) URL.revokeObjectURL(picUrl);
      picUrl = url;
      el.age.textContent = 'live';
    } else if (res.status === 404) {
      setMode('gone');
    } else if (res.status === 429) {
      wait = 3000;
    }
  } catch {
    wait = 3000;
  } finally {
    picBusy = false;
  }
  schedulePicture(Math.max(0, wait - (performance.now() - started)));
}

document.addEventListener('visibilitychange', () => {
  if (document.hidden) { stopPictures(); return; }
  stat();
  schedulePicture(0);
});

// ---------- 3D preview ----------

let preview = null;
let previewKey = null;
let previewLoading = false;
let previewFailedAt = 0;

const THEME = { ghost: '#E8EAEC', ghostOpacity: 0.12, plate: '#9AA1A8', plateOpacity: 0.35, grid: '#9AA1A8', gridOpacity: 0.12 };
const ACCENT = '#4FB37A';
const hex = (c) => (typeof c === 'string' && /^#[0-9a-f]{6}$/i.test(c) ? c : null);

async function updatePreview(s) {
  const p = s.preview;
  if (!p?.ready || !p.key) {
    if (!preview) el.pv.hidden = true;
    return;
  }
  if (p.key !== previewKey && !previewLoading && Date.now() - previewFailedAt > 60000) {
    previewLoading = true;
    try {
      const [mod, res] = await Promise.all([import('./preview3d.js'), fetch(`preview.bin?k=${encodeURIComponent(p.key)}`, { credentials: 'omit' })]);
      if (res.status !== 200) throw new Error(`HTTP ${res.status}`);
      const buf = await res.arrayBuffer();
      el.pv.hidden = false;
      if (!preview) {
        preview = mod.createPreview(el.pvhost);
        preview.setTheme(THEME);
        el.pvreset.onclick = () => preview?.home();
      }
      preview.load(buf);
      previewKey = p.key;
    } catch {
      previewFailedAt = Date.now();
      if (!preview) el.pv.hidden = true;
    } finally {
      previewLoading = false;
    }
  }
  if (!preview || previewKey == null) return;
  const colors = Array.isArray(p.colors) ? p.colors.slice(0, 4).map(hex) : null;
  preview.setColors(hex(p.color) ?? ACCENT, colors && colors.some(Boolean) ? colors : null);
  const cur = preview.setProgress({ layer: s.layer, z: s.z, progress: s.progress });
  // the nozzle and the path it is printing (red marker, yellow: printed in this layer)
  preview.setNozzle?.(s.state === 'printing' && s.x != null ? { x: s.x, y: s.y, z: s.z } : null);
  const total = s.layers > 0 ? s.layers : preview.layerCount;
  const now = s.layer > 0 ? s.layer : cur + 1;
  el.pvlayer.textContent = `Schicht ${Math.max(0, now)} / ${total}`;
  el.pvlayer.hidden = !(total > 0);
}

stat();
