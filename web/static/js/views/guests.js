// Settings → "Gastzugänge": public link + PIN for one person (netzpi-approved rules, see server guest/). The link and
// the PIN are shown once, right after creating (the PIN again after "Neue PIN"); they are never stored readable.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import { del, patch, post } from '../api.js';
import { changed, resource, resourceError, setResource } from '../store.js';

const G = { name: '', days: 30, rights: 'view', saving: false, fresh: null, busy: new Set() };
const data = () => resource('guests', '/api/guests', { maxAge: 10000 });
const reload = () => resource('guests', '/api/guests', { maxAge: 0 });
const date = (t) => new Date(t * 1000).toLocaleDateString('de-DE');
const DAYS = [[7, '7 Tage'], [30, '30 Tage'], [90, '90 Tage']];
const RIGHTS = [['view', 'Nur ansehen'], ['control', 'Anhalten & Abbrechen']];

export function settingsRows() {
  const d = data();
  const on = d ? d.guests.filter((g) => g.state === 'on').length : 0;
  return [ui.group({ header: 'Zugang für andere' },
    ui.navRow({ iconName: 'person', label: 'Gastzugänge (Link + PIN)', value: d ? (on ? `${on} aktiv` : 'Aus') : (resourceError('guests') ? '–' : ''), href: '#/einstellungen/gastzugang' }))];
}

async function run(id, fn) {
  G.busy.add(id); changed();
  try { await fn(); } catch (err) { ui.toast(err.message); }
  G.busy.delete(id); reload(); changed();
}

async function create() {
  if (!G.name.trim()) return;
  G.saving = true; changed();
  try {
    const r = await post('/api/guests', { name: G.name.trim(), days: G.days, rights: G.rights });
    G.fresh = { name: r.guest.name, link: r.link, pin: r.pin };
    G.name = '';
  } catch (err) { ui.toast(err.message); }
  G.saving = false; reload(); changed();
}

function freshBox() {
  const f = G.fresh;
  if (!f) return null;
  const text = `Zugang zu meinen 3D-Druckern:\n${f.link}\nPIN: ${f.pin}`;
  return ui.group({ header: `Neu: ${f.name}`, footer: 'Link und PIN werden nur jetzt angezeigt. Am besten getrennt schicken (z. B. Link per Nachricht, PIN mündlich).' },
    h('div', { class: 'row multiline' }, ui.copyField(f.link)),
    h('div', { class: 'row' }, h('span', null, 'PIN'), h('span', { class: 'value num' }, f.pin)),
    h('button', { type: 'button', class: 'row accent', onclick: async () => { ui.toast(await ui.copyText(f.link) ? 'Link kopiert' : 'Kopieren fehlgeschlagen'); } },
      icon('copy', 'navrow-icon'), h('span', { class: 'grow' }, 'Link kopieren')),
    navigator.share && h('button', { type: 'button', class: 'row accent', onclick: () => navigator.share({ text }).catch(() => {}) },
      icon('share', 'navrow-icon'), h('span', { class: 'grow' }, 'Link und PIN teilen …')),
    h('button', { type: 'button', class: 'row', onclick: () => { G.fresh = null; changed(); } }, h('span', { class: 'grow' }, 'Fertig')));
}

function guestRow(g) {
  const busy = G.busy.has(g.id);
  return ui.group({ header: g.name, footer: g.state === 'off' && g.text !== 'Ausgeschaltet.' ? h('span', { class: 'c-red' }, g.text) : null },
    h('label', { class: 'row tall' },
      h('span', { class: 'grow' }, h('span', { class: 't-body' }, 'Aktiv'),
        h('span', { class: 'row-sub' }, g.state === 'on' ? g.text : g.state === 'expired' ? 'Abgelaufen' : 'Aus – Link geht nicht')),
      ui.toggle({ checked: g.active && g.state !== 'expired', disabled: busy, label: `Zugang ${g.name}`,
        onChange: (v) => run(g.id, () => patch(`/api/guests/${g.id}`, v && g.state === 'expired' ? { active: true, days: 30 } : { active: v })) })),
    h('div', { class: 'row' }, h('span', null, 'Darf'), ui.segmented(RIGHTS.map(([id, label]) => ({ value: id, label })), g.rights,
      (v) => run(g.id, () => patch(`/api/guests/${g.id}`, { rights: v })), { disabled: busy, label: 'Rechte' })),
    h('div', { class: 'row' }, h('span', null, 'Gültig bis'), h('span', { class: 'value' }, date(g.expiresAt))),
    h('div', { class: 'row' }, h('span', null, 'Verlängern'), ui.segmented(DAYS.map(([id, label]) => ({ value: id, label })), null,
      (v) => run(g.id, () => patch(`/api/guests/${g.id}`, { days: v })), { disabled: busy, label: 'Verlängern um' })),
    h('div', { class: 'row' }, h('span', null, 'Zuletzt angemeldet'), h('span', { class: 'value' }, g.lastLoginAt ? new Date(g.lastLoginAt * 1000).toLocaleString('de-DE') : 'noch nie')),
    h('button', { type: 'button', class: 'row accent', disabled: busy, onclick: () => run(g.id, async () => {
      const r = await patch(`/api/guests/${g.id}`, { resetPin: true });
      G.fresh = { name: g.name, link: null, pin: r.pin };
    }) }, icon('lock', 'navrow-icon'), h('span', { class: 'grow' }, 'Neue PIN (meldet alle ab)')),
    h('button', { type: 'button', class: 'row destructive', disabled: busy, onclick: async () => {
      const ok = await ui.alertDialog({ title: `Zugang „${g.name}“ löschen?`, message: 'Der Link funktioniert danach nie wieder.',
        buttons: [{ label: 'Abbrechen', value: false }, { label: 'Löschen', value: true, destructive: true }] });
      if (ok) run(g.id, () => del(`/api/guests/${g.id}`));
    } }, icon('trash', 'navrow-icon'), h('span', { class: 'grow' }, 'Löschen')));
}

export function guestsView({ back }) {
  const d = data();
  const nav = ui.navBar({ title: 'Gastzugänge', left: back });
  if (!d) {
    const err = resourceError('guests');
    return { nav, body: err ? h('p', { class: 'callout-line c-red' }, icon('xmark-octagon'), h('span', null, err.message)) : ui.spinner(null, 'pad') };
  }
  const fresh = G.fresh && G.fresh.link ? freshBox() : G.fresh && ui.group({ header: `Neue PIN für ${G.fresh.name}`, footer: 'Nur jetzt sichtbar. Alle Sitzungen wurden beendet.' },
    h('div', { class: 'row' }, h('span', null, 'PIN'), h('span', { class: 'value num' }, G.fresh.pin)),
    h('button', { type: 'button', class: 'row', onclick: () => { G.fresh = null; changed(); } }, h('span', { class: 'grow' }, 'Fertig')));
  return {
    nav,
    body: h('div', { class: 'settings-page' },
      ui.group({}, h('div', { class: 'row multiline' }, h('p', { class: 't-callout' },
        'Ein Link mit PIN für eine Person, der auch ohne Tailscale funktioniert. Sie sieht Status und Kamera; mit „Anhalten & Abbrechen“ darf sie zusätzlich pausieren, fortsetzen und abbrechen – nie starten, heizen oder Dateien schicken. Jede Anmeldung und Aktion meldet netzpi dir per Telegram. Nach 5 falschen PINs ist ihr Netz 15 Minuten gesperrt, nach 20 schaltet sich der Link selbst ab.'))),
      fresh,
      ...d.guests.map(guestRow),
      ui.group({ header: 'Neuer Zugang', footer: 'Höchstens 90 Tage. Die PIN (6 Ziffern) wird zufällig erzeugt.' },
        h('div', { class: 'row' }, h('input', { class: 'field', type: 'text', placeholder: 'Name (z. B. Lena)', 'aria-label': 'Name', maxlength: '40', value: G.name,
          oninput: (e) => { const had = !!G.name.trim(); G.name = e.target.value; if (had !== !!G.name.trim()) changed(); } })),
        h('div', { class: 'row' }, h('span', null, 'Gültig'), ui.segmented(DAYS.map(([id, label]) => ({ value: id, label })), G.days, (v) => { G.days = v; changed(); }, { label: 'Gültigkeit' })),
        h('div', { class: 'row' }, h('span', null, 'Darf'), ui.segmented(RIGHTS.map(([id, label]) => ({ value: id, label })), G.rights, (v) => { G.rights = v; changed(); }, { label: 'Rechte' })),
        h('button', { type: 'button', class: 'row accent', disabled: G.saving || !G.name.trim(), onclick: create },
          icon('plus', 'navrow-icon'), h('span', { class: 'grow' }, 'Zugang anlegen'), G.saving && ui.spinnerIcon())),
      ui.group({ header: 'Öffentliche Adresse' }, h('div', { class: 'row multiline' }, h('div', { class: 'result-line' },
        icon(d.funnel?.applied === 'on' ? 'globe' : 'lock', d.funnel?.applied === 'on' ? 'c-orange' : 'c-green'),
        h('span', null, d.funnel?.applied === 'on' ? 'Port 10000 ist öffentlich erreichbar (mindestens ein Zugang aktiv).'
          : (d.funnel?.message || 'Geschlossen – kein Zugang aktiv.')))))),
  };
}
