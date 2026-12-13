// Printer list / empty state (DESIGN.md 3.1).

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import { store, unseenErrors, isOwner } from '../store.js';

export function logButton(href) {
  return ui.navIcon(unseenErrors() ? 'alert-bubble' : 'list-rect', 'Protokoll', null, { href });
}

export function printersView() {
  const nav = ui.navBar({
    title: 'Drucker', large: true,
    left: logButton('#/protokoll'),
    right: isOwner() ? ui.navIcon('plus', 'Drucker hinzufügen', null, { href: '#/neu' }) : null,
  });
  if (!store.printers.length) {
    return {
      nav,
      body: h('div', null,
        h('h2', { class: 'large-title t-large-title' }, 'Drucker'),
        ui.contentUnavailable({
          iconName: 'printer', title: 'Kein Drucker',
          text: 'Füge deinen Snapmaker U1, Anycubic Kobra S1, Bambu Lab P1S oder A1 hinzu. Der Drucker muss im selben Netz wie netzpi sein.',
          action: isOwner() ? h('a', { class: 'btn prominent', href: '#/neu' }, 'Drucker hinzufügen') : null,
        })),
    };
  }
  const rows = store.printers.map((p) => {
    const st = store.states[p.id];
    const s = st?.status;
    const online = st?.online && s;
    return h('a', { class: 'row printer-row', href: `#/drucker/${p.id}`, 'data-key': p.id },
      icon('printer-fill', 't-title2'),
      h('div', { class: 'grow' },
        h('div', { class: 't-headline ellipsis' }, p.name),
        h('div', { class: 't-caption secondary ellipsis' }, p.modelName)),
      h('div', { class: 'right' },
        online ? ui.badge(s.stateText, ui.toneFor(s.state)) : ui.badge('Offline', 'secondary'),
        online && s.state === 'printing' && h('span', { class: 't-caption num' }, `${Math.trunc((s.progress ?? 0) * 100)} %`)),
      icon('chev-r', 'chev'));
  });
  return {
    nav,
    body: h('div', null,
      h('h2', { class: 'large-title t-large-title' }, 'Drucker'),
      ui.group({}, ...rows)),
  };
}
