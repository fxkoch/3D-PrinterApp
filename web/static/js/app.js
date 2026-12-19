// Boot and hash router (DESIGN.md 2). Routes:
//   #/                                 printers tab (one printer -> its detail directly)
//   #/drucker/<id>                     detail            views/detail.js
//   #/drucker/<id>/live                live, full screen views/live.js   (over the detail)
//   #/drucker/<id>/bearbeiten          edit sheet        views/edit.js   (over the detail)
//   #/drucker/<id>/teilen              share sheet       views/share.js  (over the detail)
//   #/drucker/<id>/wartung             filament, chamber, calibration    views/machine.js
//   #/neu                              add sheet         views/edit.js   (over the list)
//   #/protokoll, #/drucker/<id>/protokoll                views/log.js
//   #/entdecken                        discover tab      views/discover.js
//   #/entdecken/makerworld|printables/<id>   model sheet views/model.js  (over discover)
//   #/bibliothek                       library tab       views/library.js
//   #/bibliothek/<id>                  item sheet        views/item.js   (over the library)
//   #/bibliothek/<id>/slicen           slice sheet       views/slice.js  (over the library)
//   #/einstellungen[/profi-slicing|/makerworld|/meldungen|/energie|/freigaben|/gastzugang|/shop]   settings and its sub pages
//   (the tab bar is full: the test shop's owner page lives under settings, the customer page is /shop/ itself)
// Shared state comes from GET /api/session and the event stream (store.js).

import { h, icon, morph } from './dom.js';
import * as ui from './ui.js';
import { get } from './api.js';
import { careView } from './views/machine.js';
import { store, onChange, connect, reconnectIfNeeded, loadPrinters, loadLog, printerById, unseenErrors, reloadResource, isOwner } from './store.js';
import { printersView, logButton } from './views/printers.js';
import { detailBody } from './views/detail.js';
import { openLive } from './views/live.js';
import { openEdit } from './views/edit.js';
import { logView } from './views/log.js';
import { settingsView, printBanner } from './views/settings.js';
import { discoverView } from './views/discover.js';
import { openModel } from './views/model.js';
import { libraryView } from './views/library.js';
import { openItem } from './views/item.js';
import { openSlice } from './views/slice.js';
import { openShare, sharesView } from './views/share.js';
import { cloudSetupView, tokenBadge } from './views/cloudsetup.js';
import { accountView } from './views/account.js';
import { alertsView } from './views/alerts.js';
import { energyView } from './views/energy.js';
import { guestsView } from './views/guests.js';
import { usersView } from './views/users.js';
import { shopView } from './views/shop.js';

const app = document.getElementById('app');
const ID = /^[0-9A-F-]{36}$/;
const MODEL_ID = /^[0-9]{1,12}$/;
const ITEM_ID = /^l[0-9a-f]{16}$/;
const SOURCES = { makerworld: 'makerWorld', printables: 'printables' };
const SETTINGS_PAGES = { 'profi-slicing': 'cloud', makerworld: 'account', meldungen: 'alerts', energie: 'energy', freigaben: 'shares', gastzugang: 'guests', nutzer: 'users', shop: 'shop' };

function parse(hash = location.hash) {
  const parts = hash.replace(/^#\/?/, '').split('/').filter(Boolean).map(decodeURIComponent);
  const r = { tab: 'printers', base: { name: 'list' }, overlay: null };
  if (parts[0] === 'einstellungen') {
    r.tab = 'settings';
    r.base = SETTINGS_PAGES[parts[1]] ? { name: 'settingsPage', id: SETTINGS_PAGES[parts[1]] } : { name: 'settings' };
  } else if (parts[0] === 'entdecken') {
    r.tab = 'discover';
    r.base = { name: 'discover' };
    if (SOURCES[parts[1]] && MODEL_ID.test(parts[2] ?? '')) r.overlay = { name: 'model', source: SOURCES[parts[1]], id: parts[2] };
  } else if (parts[0] === 'bibliothek') {
    r.tab = 'library';
    r.base = { name: 'library' };
    if (ITEM_ID.test(parts[1] ?? '')) r.overlay = { name: parts[2] === 'slicen' ? 'slice' : 'item', id: parts[1] };
  } else if (parts[0] === 'protokoll') r.base = { name: 'log' };
  else if (parts[0] === 'neu') r.overlay = { name: 'new' };
  else if (parts[0] === 'drucker' && ID.test(parts[1] ?? '')) {
    const id = parts[1];
    r.base = { name: 'detail', id };
    if (parts[2] === 'live') r.overlay = { name: 'live', id };
    else if (parts[2] === 'bearbeiten') r.overlay = { name: 'edit', id };
    else if (parts[2] === 'teilen') r.overlay = { name: 'share', id };
    else if (parts[2] === 'protokoll') r.base = { name: 'log', id };
    else if (parts[2] === 'wartung') r.base = { name: 'care', id };
  }
  return r;
}

const baseKey = (b) => `${b.name}:${b.id ?? ''}`;
const overlayKey = (o) => (o ? `${o.name}:${o.source ?? ''}:${o.id ?? ''}` : null);
const depth = (b) => ({ list: 0, settings: 0, discover: 0, library: 0, detail: 1, settingsPage: 1, log: 2, care: 2 }[b.name] ?? 0);

// ---------- history: back goes back when the parent is the previous entry ----------

const trail = [location.hash || '#/'];
let replacing = false;
window.addEventListener('hashchange', () => {
  const cur = location.hash || '#/';
  if (replacing) { replacing = false; trail[trail.length - 1] = cur; }
  else if (trail.length >= 2 && trail[trail.length - 2] === cur) trail.pop();
  else trail.push(cur);
  if (trail.length > 50) trail.splice(0, trail.length - 50);
  render();
});

export function replaceRoute(hash) {
  if ((location.hash || '#/') === hash) return;
  replacing = true;
  location.replace(hash);
}

export function goBack(parent) {
  if (trail.length >= 2 && trail[trail.length - 2] === parent) history.back();
  else replaceRoute(parent);
}

// Sheets and the live view close back to wherever they were opened from (or to their parent, e.g. slice → item).
function closeOverlay(parent) {
  const prev = trail[trail.length - 2];
  if (prev && (prev === parent || !parse(prev).overlay)) history.back();
  else replaceRoute(parent);
}

// ---------- views ----------

function singlePrinter() {
  return store.printers.length === 1 ? store.printers[0] : null;
}

function detailView(printer, asRoot) {
  const owner = isOwner();
  const edit = owner ? ui.navText('Bearbeiten', null, { href: `#/drucker/${printer.id}/bearbeiten` }) : null;
  return {
    nav: ui.navBar({
      title: printer.name,
      left: asRoot ? logButton('#/protokoll') : ui.navBack('Drucker', () => goBack('#/')),
      right: asRoot && owner ? ui.navGroup(edit, ui.navIcon('plus', 'Drucker hinzufügen', null, { href: '#/neu' })) : edit,
    }),
    body: detailBody(printer),
  };
}

function settingsPage(id) {
  const back = ui.navBack('Einstellungen', () => goBack('#/einstellungen'));
  if (id === 'cloud') return cloudSetupView({ back });
  if (id === 'account') return accountView({ back });
  if (id === 'alerts') return alertsView({ back });
  if (id === 'energy') return energyView({ back });
  if (id === 'guests') return guestsView({ back });
  if (id === 'users') return usersView({ back });
  if (id === 'shop') return shopView({ back });
  return sharesView({ back });
}

function baseView(r) {
  const b = r.base;
  if (b.name === 'settings') return settingsView();
  if (b.name === 'settingsPage') return settingsPage(b.id);
  if (b.name === 'discover') return discoverView();
  if (b.name === 'library') return libraryView();
  if (b.name === 'log') {
    const parent = b.id ? `#/drucker/${b.id}` : '#/';
    return logView({ printerId: b.id, back: ui.navBack(b.id ? (printerById(b.id)?.name ?? 'Drucker') : 'Drucker', () => goBack(parent)) });
  }
  if (b.name === 'care') {
    const p = printerById(b.id);
    if (p) return careView(p, ui.navBack(p.name, () => goBack(`#/drucker/${b.id}`)));
  }
  if (b.name === 'detail') {
    const p = printerById(b.id);
    if (p) return detailView(p, store.printers.length === 1);
    if (store.printers.length) {
      return { nav: ui.navBar({ title: '', left: ui.navBack('Drucker', () => goBack('#/')) }), body: ui.contentUnavailable({ iconName: 'printer', title: 'Drucker nicht gefunden.' }) };
    }
  }
  const one = singlePrinter();
  if (one) return detailView(one, true);
  return printersView();
}

function tabBar(r) {
  const badge = unseenErrors();
  const tokenWarn = isOwner() && tokenBadge();
  const tab = (id, href, iconName, label, extra) => h('a', { class: 'tab', href, 'aria-current': r.tab === id ? 'page' : null },
    icon(iconName), h('span', null, label), extra);
  return h('nav', { class: 'tabbar glass', 'aria-label': 'Bereiche' },
    tab('discover', '#/entdecken', 'search', 'Entdecken'),
    tab('library', '#/bibliothek', 'stack', 'Bibliothek'),
    tab('printers', '#/', 'printer', 'Drucker', badge && h('span', { class: 'tab-badge', 'aria-label': 'Ungesehene Fehler' }, '!')),
    tab('settings', '#/einstellungen', 'gear', 'Einstellungen', tokenWarn && h('span', { class: 'tab-badge orange', 'aria-label': 'GitHub-Token läuft ab' }, '!')));
}

// ---------- render ----------

let screen = null;
let screenKey = null;
let screenDepth = 0;
let frame = null;
let overlay = null;
const scrollMemo = new Map();

function render() {
  if (!store.session) return;
  const r = parse();
  const key = baseKey(r.base);
  const view = baseView(r);
  const next = h('div', { class: 'screen' }, view.nav, h('main', { class: 'page' }, view.body));
  if (key !== screenKey) {
    if (screenKey) scrollMemo.set(screenKey, window.scrollY);
    const d = depth(r.base);
    if (screenKey) next.classList.add(d >= screenDepth ? 'push' : 'pop');
    if (screen) screen.replaceWith(next); else app.prepend(next);
    screen = next;
    screenKey = key;
    screenDepth = d;
    window.scrollTo(0, scrollMemo.get(key) ?? 0);
    setTimeout(() => screen?.classList.remove('push', 'pop'), 400);
  } else {
    const cls = screen.className;
    next.className = cls;
    screen = morph(screen, next);
  }
  // ActivePrintBanner: on every tab except "Drucker" (as in the app).
  const banner = r.tab !== 'printers' ? printBanner() : null;
  document.documentElement.classList.toggle('with-banner', !!banner);
  const chrome = h('div', { class: 'chrome' }, tabBar(r), banner);
  frame = frame ? morph(frame, chrome) : app.appendChild(chrome);
  updateOverlay(r);
  onScroll();
}

function overlayParent(o) {
  if (o.name === 'model') return '#/entdecken';
  if (o.name === 'item') return '#/bibliothek';
  if (o.name === 'slice') return `#/bibliothek/${o.id}`;
  return o.id ? `#/drucker/${o.id}` : '#/';
}

function updateOverlay(r) {
  const key = overlayKey(r.overlay);
  if (overlay && overlay.key !== key) { overlay.close(); overlay = null; }
  if (!key) return;
  if (overlay) { overlay.update(); return; }
  const o = r.overlay;
  const parent = overlayParent(o);
  const close = () => closeOverlay(parent);
  if (o.name === 'live') overlay = openLive(o.id, { onClose: close });
  else if (o.name === 'model') overlay = openModel(o.source, o.id, { onClose: close });
  else if (o.name === 'item') overlay = openItem(o.id, { onClose: close });
  else if (o.name === 'slice') overlay = openSlice(o.id, { onClose: close });
  else if (o.name === 'share') {
    if (!printerById(o.id)) { replaceRoute(parent); return; }
    overlay = openShare(o.id, { onClose: close });
  } else if (o.name === 'edit' || o.name === 'new') {
    if (o.name === 'edit' && !printerById(o.id)) { replaceRoute(parent); return; }
    overlay = openEdit(o.name === 'edit' ? o.id : null, {
      onClose: close,
      onSaved(printer) {
        if (!printer) { overlay?.close(); overlay = null; replaceRoute('#/'); return; }
        if (o.name === 'new') { overlay?.close(); overlay = null; replaceRoute(`#/drucker/${printer.id}`); }
        else close();
      },
    });
  }
  if (overlay) overlay.key = key;
}

function onScroll() {
  const y = window.scrollY;
  document.documentElement.classList.toggle('scrolled', y > 2);
  document.documentElement.classList.toggle('title-collapsed', y > 38);
}
window.addEventListener('scroll', onScroll, { passive: true });

document.addEventListener('visibilitychange', () => {
  if (document.hidden) return;
  reconnectIfNeeded();
});

// ---------- boot ----------

async function boot() {
  try {
    store.session = await get('/api/session');
  } catch (err) {
    app.replaceChildren(h('main', { class: 'page' }, ui.contentUnavailable({
      iconName: 'wifi-excl', title: 'Keine Verbindung',
      text: err.message,
      action: h('button', { type: 'button', class: 'btn prominent', onclick: () => location.reload() }, 'Erneut versuchen'),
    })));
    return;
  }
  onChange(render);
  try { await loadPrinters(); } catch (err) { console.warn(err); }
  render();
  connect();
  loadLog().catch(() => {});
  // Token expiry for the settings badge (DESIGN 2); an older server without cloud slicing just has none.
  if (store.session.features?.cloud) reloadResource('cloud', '/api/cloud');
}

boot();
