// Event log (DESIGN.md 3.9, API.md 9): filter, entries (alerts with a bell, 3.19), share/export, clear.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import * as fmt from '../format.js';
import { del } from '../api.js';
import { store, prefs, printerById } from '../store.js';

const LEVEL_ICON = { info: ['info', 'secondary'], warning: ['warn', 'c-orange'], error: ['xmark-octagon', 'c-red'] };

function entriesFor(printerId) {
  let list = store.log;
  if (printerId) list = list.filter((e) => e.printerId === printerId);
  if (prefs.logOnlyProblems) list = list.filter((e) => e.level !== 'info');
  return list;
}

async function share(printerId) {
  const list = (printerId ? store.log.filter((e) => e.printerId === printerId) : store.log);
  const text = list.map(fmt.logLine).join('\n');
  if (navigator.share) {
    try { await navigator.share({ title: 'MakerSlice-Protokoll', text }); return; } catch (err) { if (err?.name === 'AbortError') return; }
  }
  const a = h('a', { href: `/api/log.txt${printerId ? `?printer=${printerId}` : ''}`, download: 'makerslice-protokoll.txt' });
  document.body.append(a);
  a.click();
  a.remove();
}

async function clearAll() {
  const ok = await ui.actionSheet({ title: 'Protokoll leeren?', message: 'Alle Einträge werden für alle Geräte gelöscht.', actions: [{ label: 'Leeren', value: true, destructive: true }] });
  if (!ok) return;
  try { await del('/api/log'); store.log = []; } catch (err) { ui.showError('Leeren fehlgeschlagen', err.message); }
}

export function logView({ printerId, back }) {
  // Opening the log counts all errors as seen (badge goes away).
  const newest = store.log[0]?.time ?? 0;
  if (newest > prefs.logSeenUntil) prefs.logSeenUntil = newest;
  const printer = printerId ? printerById(printerId) : null;
  const list = entriesFor(printerId);
  const rows = list.map((e) => {
    const [ic0, cls] = LEVEL_ICON[e.level] ?? LEVEL_ICON.info;
    // Entries of the anomaly detection (API.md 9 "alert") carry a bell in the colour of their level (DESIGN 3.19).
    const ic = e.alert ? 'bell' : ic0;
    return h('div', { class: 'row log-row', 'data-key': String(e.id) },
      icon(ic, cls),
      h('div', { class: 'grow' },
        h('div', { class: 'msg' }, e.message),
        h('div', { class: 'meta' }, h('span', { class: 'ellipsis' }, e.source ?? ''), h('span', { class: 'num' }, fmt.logDate(e.time)))));
  });
  return {
    nav: ui.navBar({
      title: 'Protokoll', large: true,
      left: back,
      right: ui.navGroup(
        ui.navIcon('share', 'Protokoll teilen', () => share(printerId)),
        store.session.user?.role !== 'member' && ui.navIcon('trash', 'Protokoll leeren', clearAll)),
    }),
    body: h('div', null,
      h('h2', { class: 'large-title t-large-title' }, 'Protokoll'),
      printer && h('p', { class: 't-subheadline secondary large-sub' }, printer.name),
      ui.group({},
        h('label', { class: 'row' }, h('span', { class: 'grow' }, 'Nur Warnungen & Fehler'),
          ui.toggle({ checked: prefs.logOnlyProblems, label: 'Nur Warnungen & Fehler', onChange: (v) => { prefs.logOnlyProblems = v; } }))),
      !store.logLoaded ? ui.spinner(null, 'pad')
        : rows.length ? ui.group({}, ...rows) : h('p', { class: 'secondary empty-line' }, 'Keine Einträge.')),
  };
}
