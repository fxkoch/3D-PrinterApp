// Guest page of MakerSlice (Gastzugang): status, camera and – with the "control" right – pause / resume / cancel.
// Served by the guest listener under /z/<token>/; the session cookie is limited to that path.

const app = document.getElementById('app');
const base = app.dataset.base;
const list = document.getElementById('list');
let state = null;
let busy = false;
const pictures = new Map();   // printer index -> object URL

const el = (tag, attrs = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') e.className = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) e.setAttribute(k, v === true ? '' : v);
  }
  for (const k of kids.flat()) if (k != null && k !== false) e.append(k.nodeType ? k : String(k));
  return e;
};

const dur = (s) => {
  if (s == null) return '–';
  s = Math.round(s); const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return h ? `${h} h ${m} min` : `${m} min`;
};
const temp = (t) => (t && t[0] != null ? `${Math.round(t[0])} °C${t[1] ? ` / ${Math.round(t[1])} °C` : ''}` : '–');

async function command(p, cmd) {
  const ask = { pause: `Druck auf „${p.name}“ pausieren?`, resume: `Druck auf „${p.name}“ fortsetzen?`,
    cancel: `Druck auf „${p.name}“ wirklich ABBRECHEN? Das lässt sich nicht rückgängig machen.` }[cmd];
  if (!window.confirm(ask)) return;
  busy = true; render();
  try {
    const r = await fetch(`${base}cmd`, { method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-MakerSlice': '1' },
      body: JSON.stringify({ printer: p.index, command: cmd, confirm: true }) });
    if (r.status === 404) { location.reload(); return; }
    const j = await r.json().catch(() => ({}));
    if (!r.ok) window.alert(j.error || 'Fehlgeschlagen.');
  } catch { window.alert('Keine Verbindung.'); }
  busy = false; await load();
}

function card(p) {
  const active = ['printing', 'paused'].includes(p.state);
  const pct = Math.round((p.progress || 0) * 100);
  const controls = state.rights === 'control' && (p.canPause || p.canResume || p.canCancel) && el('div', { class: 'actions' },
    p.canPause && el('button', { type: 'button', disabled: busy, onclick: () => command(p, 'pause') }, 'Pausieren'),
    p.canResume && el('button', { type: 'button', disabled: busy, onclick: () => command(p, 'resume') }, 'Fortsetzen'),
    p.canCancel && el('button', { type: 'button', class: 'danger', disabled: busy, onclick: () => command(p, 'cancel') }, 'Abbrechen'));
  const img = p.camera ? el('img', { class: 'cam', alt: `Kamera ${p.name}`, 'data-index': p.index }) : null;
  if (img && pictures.has(p.index)) img.src = pictures.get(p.index);
  return el('section', { class: 'card' },
    el('div', { class: 'head' }, el('h2', {}, p.name), el('span', { class: `badge s-${p.state}` }, p.stateText || p.state)),
    img,
    active && el('div', { class: 'progress' }, el('div', { class: 'bar' }, el('i', { style: false, 'data-w': pct })), el('b', {}, `${pct} %`)),
    el('dl', {},
      active && p.file && [el('dt', {}, 'Datei'), el('dd', {}, p.file)],
      active && [el('dt', {}, 'Restzeit'), el('dd', {}, dur(p.remaining))],
      active && p.layers && [el('dt', {}, 'Schicht'), el('dd', {}, `${p.layer ?? '–'} / ${p.layers}`)],
      [el('dt', {}, 'Düse'), el('dd', {}, temp(p.nozzle))],
      [el('dt', {}, 'Bett'), el('dd', {}, temp(p.bed))]),
    controls);
}

function render() {
  if (!state) return;
  list.replaceChildren(...state.printers.map(card));
  // Progress width via CSS custom property (the CSP forbids inline style attributes in markup).
  for (const i of list.querySelectorAll('.bar i')) i.style.setProperty('--w', `${i.dataset.w}%`);
  const until = new Date(state.expiresAt * 1000).toLocaleDateString('de-DE');
  document.querySelector('header h1').textContent = `Drucker · ${state.name}`;
  document.querySelector('.note').textContent =
    `Zugang gültig bis ${until}${state.rights === 'control' ? ' · darf pausieren und abbrechen' : ' · nur ansehen'}. ` +
    'Anmeldungen und Aktionen werden protokolliert und dem Besitzer gemeldet.';
}

async function load() {
  try {
    const r = await fetch(`${base}state.json`, { credentials: 'same-origin', cache: 'no-store' });
    if (r.status === 404) { location.reload(); return; }
    if (r.ok) { state = await r.json(); if (!busy) render(); }
  } catch { /* next round */ }
}

async function pictureLoop() {
  while (true) {
    if (!document.hidden && state) {
      for (const p of state.printers.filter((x) => x.camera)) {
        try {
          const r = await fetch(`${base}cam/${p.index}.jpg?t=${Date.now()}`, { credentials: 'same-origin', cache: 'no-store' });
          if (r.status === 200) {
            const url = URL.createObjectURL(await r.blob());
            const old = pictures.get(p.index); pictures.set(p.index, url);
            const img = list.querySelector(`img.cam[data-index="${p.index}"]`);
            if (img) img.src = url;
            if (old) setTimeout(() => URL.revokeObjectURL(old), 2000);
          }
        } catch { /* ignore */ }
      }
    }
    await new Promise((res) => setTimeout(res, 1500));
  }
}

load(); setInterval(load, 3000); pictureLoop();
