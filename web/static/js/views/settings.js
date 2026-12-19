// Settings subset (DESIGN.md 3.10) and the print banner (3.6) shown on the other tabs.
// 0.2: the sections "Slicen", "Modelle", "Meldungen" and "Livestream" come from the parts (settingsRows()).

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import * as fmt from '../format.js';
import { store, prefs } from '../store.js';
import { settingsRows as cloudRows } from './cloudsetup.js';
import { settingsRows as accountRows } from './account.js';
import { settingsRows as alertRows } from './alerts.js';
import { settingsRows as guestRows } from './guests.js';
import { settingsRows as userRows } from './users.js';
import { settingsRows as shareRows } from './share.js';
import { settingsRows as libraryRows } from './library.js';
import { settingsRows as energyRows } from './energy.js';
import { settingsRows as shopRows } from './shop.js';

function partRows(fn) {
  try { return fn() ?? []; } catch (err) { console.error(err); return []; }
}

export function settingsView() {
  const s = store.session;
  const owner = s.user?.role !== 'member';
  return {
    nav: ui.navBar({ title: 'Einstellungen', large: true }),
    body: h('div', null,
      h('h2', { class: 'large-title t-large-title' }, 'Einstellungen'),
      ui.group({ footer: 'Zeigt zusätzlich Gerätedetails (Adresse, Verbindung, Firmware, Lüfter) und das Vorheizen. Gilt nur für diesen Browser.' },
        h('label', { class: 'row' }, h('span', { class: 'grow' }, 'Expertenmodus'),
          ui.toggle({ checked: prefs.expert, label: 'Expertenmodus', onChange: (v) => { prefs.expert = v; } }))),
      // Members (shared via Tailscale) do not see what only the owner may change (the server refuses it anyway).
      owner && partRows(cloudRows),
      owner && partRows(accountRows),
      partRows(libraryRows),
      owner && partRows(alertRows),
      owner && partRows(energyRows),
      owner && partRows(userRows),
      owner && partRows(guestRows),
      owner && partRows(shareRows),
      owner && partRows(shopRows),
      ui.group({ header: 'Zugang', footer: 'Nur über Tailscale erreichbar. netzpi spricht im Heimnetz mit den Druckern – unterwegs muss nur Tailscale an sein.' },
        h('div', { class: 'row' }, h('span', null, 'Angemeldet als'), h('span', { class: 'value ellipsis' }, s.user?.login?.startsWith('zugang:') ? s.user.name : (s.user?.login ?? '–'))),
        // Guests over their public link (not Tailscale) can sign out here; the guest listener ends the session.
        s.user?.login?.startsWith('zugang:') && h('form', { method: 'post', action: '/logout', class: 'row' },
          h('button', { type: 'submit', class: 'plain destructive-text' }, 'Abmelden')),
        h('div', { class: 'row' }, h('span', null, 'Adresse'), h('span', { class: 'value ellipsis' }, location.host))),
      ui.group({ header: 'Home-Bildschirm' },
        h('div', { class: 'row multiline' }, h('span', { class: 't-body' }, 'In Safari: Teilen → „Zum Home-Bildschirm“. Dann startet MakerSlice wie eine App – ohne Ablaufdatum.'))),
      ui.group({ header: 'Über' },
        h('div', { class: 'row' }, h('span', null, 'Version'), h('span', { class: 'value' }, s.version)),
        h('div', { class: 'row multiline' }, h('span', { class: 't-footnote secondary' }, 'Kobra-S1-LAN-Protokoll nach den Community-Projekten anycubic-lan, anycubic_ha_local und Rinkhals.')),
        h('div', { class: 'row multiline' }, h('span', { class: 't-footnote secondary' }, 'Bambu-LAN-Protokoll nach OpenBambuAPI, bambulabs_api und ha-bambulab.')),
        h('div', { class: 'row multiline' }, h('span', { class: 't-footnote secondary' }, 'Modelle von MakerWorld (Bambu Lab) und Printables (Prusa Research). Bilder und Dateien laufen über netzpi.')),
        h('div', { class: 'row multiline' }, h('span', { class: 't-footnote secondary' }, '3D-Vorschau mit three.js (MIT-Lizenz).')))),
  };
}

// ActivePrintBanner: printers that print, pause or stopped with an error (not idle).
export function printBanner() {
  const active = store.printers
    .map((p) => ({ p, s: store.states[p.id]?.status, online: store.states[p.id]?.online }))
    .filter(({ s, online }) => online && s && ['printing', 'paused', 'error'].includes(s.state) && !s.isIdle);
  if (!active.length) return null;
  const { p, s } = active[0];
  const tone = ui.toneFor(s.state);
  const iconName = s.state === 'printing' ? 'printer-fill' : s.state === 'paused' ? 'pause-circle-fill' : 'warn-fill';
  const pct = `${Math.trunc((s.progress ?? 0) * 100)} %`;
  const detail = s.state === 'printing'
    ? (s.remainingSeconds != null ? `${pct} · noch ${fmt.duration(s.remainingSeconds)}` : pct)
    : s.state === 'paused' ? `pausiert · ${pct}` : 'gestoppt – bitte ansehen';
  return h('a', { class: `banner tone-${tone}`, href: `#/drucker/${p.id}`, 'aria-label': `${p.name}: ${detail}` },
    h('div', { class: 'banner-row' },
      icon(iconName),
      h('span', { class: 'w600 ellipsis' }, p.name),
      h('span', { class: 'secondary ellipsis num' }, detail),
      active.length > 1 && h('span', { class: 't-caption w600' }, `+${active.length - 1}`),
      icon('chev-r', 'chev')),
    ui.bar(s.progress, tone));
}
