// Tab "Entdecken" (DESIGN.md 3.11, API.md 14): search MakerWorld and Printables through the Pi, sort, source picker,
// result grid with endless loading, portal menu (3.13). The model sheet lives in model.js.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import * as fmt from '../format.js';
import { get } from '../api.js';
import { store, changed } from '../store.js';

const D = {
  started: false, q: '', input: '', source: 'all', order: null,
  results: [], notes: [], more: false, page: 0, loading: false, error: null, gen: 0,
};

const cfg = () => store.session.features?.discover ?? null;
const resultKey = (r) => `${r.source}:${r.id}`;
const ROUTE_SOURCE = { makerWorld: 'makerworld', printables: 'printables' };
const ID = /^[0-9]{1,12}$/;

export const modelHref = (source, id) => (ROUTE_SOURCE[source] && ID.test(String(id)) ? `#/entdecken/${ROUTE_SOURCE[source]}/${id}` : null);
export const sourceName = (id) => cfg()?.sources?.find((s) => s.id === id)?.name ?? (id === 'makerWorld' ? 'MakerWorld' : id === 'printables' ? 'Printables' : id);

async function search(page = 0) {
  const c = cfg();
  if (!c) return;
  if (page === 0) {
    D.gen += 1;
    D.results = [];
    D.notes = [];
    D.more = false;
    D.error = null;
  }
  const gen = D.gen;
  D.loading = true;
  changed();
  const qs = new URLSearchParams({ q: D.q, source: D.source, order: D.order ?? c.defaultOrder, page: String(page) });
  try {
    const r = await get(`/api/discover/search?${qs}`);
    if (gen !== D.gen) return;
    const seen = new Set(D.results.map(resultKey));
    for (const x of r.results ?? []) {
      if (!x || seen.has(resultKey(x))) continue;
      seen.add(resultKey(x));
      D.results.push(x);
    }
    if (page === 0) D.notes = r.notes ?? [];
    else for (const n of r.notes ?? []) if (!D.notes.includes(n)) D.notes.push(n);
    D.more = !!r.more;
    D.page = page;
  } catch (err) {
    if (gen !== D.gen) return;
    if (page === 0) D.error = err.message; else D.notes = [...D.notes, err.message];
    D.more = false;
  } finally {
    if (gen === D.gen) { D.loading = false; changed(); }
  }
}

const loadMore = () => { if (D.more && !D.loading) search(D.page + 1); };

// The sentinel below the grid loads the next page when it comes into view (re-attached after each render).
let io = null;
let watched = null;
function watchSentinel() {
  const el = document.querySelector('.disc-sentinel');
  if (el === watched) return;
  io?.disconnect();
  watched = el;
  if (!el) return;
  io ??= new IntersectionObserver((entries) => { if (entries.some((e) => e.isIntersecting)) loadMore(); }, { rootMargin: '600px 0px' });
  io.observe(el);
}

// ---------- sort and portals ----------

async function chooseOrder() {
  const c = cfg();
  const cur = D.order ?? c.defaultOrder;
  const pick = await ui.actionSheet({ title: 'Sortierung', actions: c.orders.map((o) => ({ label: o.name, value: o.id, checked: o.id === cur })) });
  if (pick && pick !== cur) { D.order = pick; search(0); }
}

// SF Symbol names of Portals.swift → own icons (unknown → globe).
const PORTAL_ICONS = {
  'cube.transparent': 'cube', printer: 'printer', magnifyingglass: 'search', 'text.magnifyingglass': 'search',
  'doc.text.magnifyingglass': 'search', cloud: 'cloud', 'gearshape.2': 'gear', 'square.stack.3d.up': 'stack',
  'rotate.3d': 'rotate3d', lightbulb: 'bulb', 'figure.stand': 'person',
};

const safeUrl = (u) => (typeof u === 'string' && /^https:\/\/[^\s]+$/.test(u) ? u : null);

export function openPortals() {
  const groups = cfg()?.portals ?? [];
  const models = new Set(store.printers.map((p) => p.model));
  const actions = [];
  for (const g of groups) {
    const items = [...(g.items ?? [])].filter((it) => safeUrl(it.url));
    items.sort((a, b) => Number(!!(b.forModel && models.has(b.forModel))) - Number(!!(a.forModel && models.has(a.forModel))));
    if (!items.length) continue;
    actions.push({ header: g.title });
    for (const it of items) actions.push({ label: it.name, note: it.note, href: safeUrl(it.url), iconName: PORTAL_ICONS[it.icon] ?? 'globe' });
  }
  return ui.actionSheet({
    title: 'Portale', actions,
    footer: 'Was du dort herunterlädst, landet auf dem iPhone. In der Bibliothek über „+“ → „Datei hochladen“ auf netzpi legen.',
  });
}

// ---------- view ----------

function card(r) {
  const href = modelHref(r.source, r.id);
  return h(href ? 'a' : 'div', { class: 'grid-card', href, 'data-key': resultKey(r) },
    ui.image(r.image, { alt: '' }),
    h('div', { class: 'card-name clamp2' }, r.title || '–'),
    h('div', { class: 'card-meta' },
      h('span', { class: 'ellipsis' }, sourceName(r.source)),
      r.likes != null && h('span', { class: 'num' }, icon('heart'), ' ', fmt.shortCount(r.likes))));
}

export function discoverView() {
  const c = cfg();
  const nav = ui.navBar({
    title: 'Entdecken', large: true,
    left: c && ui.navIcon('sort', 'Sortieren', chooseOrder),
    right: c && ui.navIcon('compass', 'Portale', openPortals),
  });
  if (!c) {
    return { nav, body: h('div', null, h('h2', { class: 'large-title t-large-title' }, 'Entdecken'),
      ui.contentUnavailable({ iconName: 'search', title: 'Kommt bald', text: 'netzpi kann noch nicht nach Modellen suchen. Bitte den Dienst aktualisieren.' })) };
  }
  if (!D.started) { D.started = true; queueMicrotask(() => search(0)); }
  queueMicrotask(watchSentinel);

  const sources = c.sources.map((s) => ({ value: s.id, label: s.name }));
  let content;
  if (D.error && !D.results.length) {
    content = ui.contentUnavailable({
      iconName: 'wifi-excl', title: 'Suche fehlgeschlagen', text: D.error,
      action: ui.button('Erneut versuchen', { prominent: true, onClick: () => search(0) }),
    });
  } else if (!D.results.length && D.loading) {
    content = ui.spinner(null, 'pad');
  } else if (!D.results.length) {
    content = ui.contentUnavailable({ iconName: 'search', title: 'Keine Treffer', text: 'Suche nach einem Begriff, z. B. „Kabelhalter“ oder „Vase“.' });
  } else {
    content = h('div', null,
      h('div', { class: 'card-grid' }, D.results.map(card)),
      h('div', { class: 'disc-sentinel', 'aria-hidden': 'true' }),
      D.loading && ui.spinner(null, 'more'));
  }
  return {
    nav,
    body: h('div', { class: 'discover' },
      h('h2', { class: 'large-title t-large-title' }, 'Entdecken'),
      h('div', { class: 'disc-controls' },
        ui.searchField({
          name: 'discover-q', placeholder: 'Kostenlose Modelle suchen', value: D.input,
          onInput: (v) => { const had = !!D.input; D.input = v; if (had !== !!v) changed(); },
          onSubmit: (v) => { D.input = v; D.q = v.trim().slice(0, 100); search(0); },
        }),
        ui.segmented(sources, D.source, (v) => { D.source = v; search(0); }, { label: 'Quelle' })),
      D.notes.length > 0 && h('div', { class: 'disc-notes' }, D.notes.map((n) => h('p', { class: 'note-line' }, icon('info'), h('span', null, n)))),
      content),
  };
}
