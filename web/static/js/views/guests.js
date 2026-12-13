// Settings → "Gastzugänge": a public link + password for one person, without Tailscale. Every new device waits for the
// owner's approval here (netzpi/Telegram tells him). Link and password are shown once; nothing readable is stored.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import { del, patch, post } from '../api.js';
import { changed, resource, resourceError } from '../store.js';

const G = { name: '', days: 90, rights: 'full', saving: false, fresh: null, busy: new Set(), rev: 0 };   // rev: see users.js
const data = () => resource('guests', '/api/guests', { maxAge: 5000 });
const reload = () => resource('guests', '/api/guests', { maxAge: 0 });
const date = (t) => new Date(t * 1000).toLocaleDateString('de-DE');
const when = (t) => (t ? new Date(t * 1000).toLocaleString('de-DE', { dateStyle: 'short', timeStyle: 'short' }) : 'noch nie');
const DAYS = [[7, '7 Tage'], [30, '30 Tage'], [90, '90 Tage']];
const RIGHTS = [['view', 'Ansehen'], ['control', 'Anhalten'], ['full', 'Voll drucken'], ['owner', 'Besitzer']];
const RIGHTS_TEXT = {
  view: 'Status und Kamera.',
  control: 'Status, Kamera, Pausieren, Fortsetzen, Abbrechen.',
  full: 'Die ganze Website zum Drucken: Bibliothek, Entdecken, Slicen, Hochladen, Starten, Temperaturen. Nie: Drucker-Verwaltung, Zugangscodes, Konten, Meldungen, Freigaben, Gastzugänge.',
  owner: 'Besitzer: alles wie du selbst – auch Einstellungen, Drucker-Verwaltung, Kalibrierung, Nutzer und Gastzugänge. Läuft nicht ab, solange du ihn nutzt (90 Tage ohne Nutzung: aus). Nur für dein eigenes Gerät unterwegs.',
};
const seg = (list) => list.map(([value, label]) => ({ value, label }));

export function settingsRows() {
  const d = data();
  const on = d ? d.guests.filter((g) => g.state === 'on').length : 0;
  const waiting = d ? d.guests.reduce((n, g) => n + (g.waiting || 0), 0) : 0;
  return [ui.group({ header: 'Zugang für andere' },
    ui.navRow({ iconName: 'person', label: 'Gastzugänge (Link + Passwort)', warn: waiting > 0,
      value: d ? (waiting ? `${waiting} ${waiting === 1 ? 'Gerät wartet' : 'Geräte warten'}` : on ? `${on} aktiv` : 'Aus') : (resourceError('guests') ? '–' : ''),
      href: '#/einstellungen/gastzugang' }))];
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
    G.fresh = { name: r.guest.name, link: r.link, password: r.password };
    G.name = '';
    G.rev += 1;
  } catch (err) { ui.toast(err.message); }
  G.saving = false; reload(); changed();
}

function freshBox() {
  const f = G.fresh;
  if (!f) return null;
  const done = h('button', { type: 'button', class: 'row', onclick: () => { G.fresh = null; changed(); } }, h('span', { class: 'grow' }, 'Fertig'));
  if (!f.link) {
    return ui.group({ header: `Neues Passwort für ${f.name}`, footer: 'Nur jetzt sichtbar. Alle Sitzungen wurden beendet; freigegebene Geräte bleiben freigegeben.' },
      h('div', { class: 'row' }, h('span', null, 'Passwort'), h('span', { class: 'value num' }, f.password)), done);
  }
  const text = `Zugang zu meinen 3D-Druckern:\n${f.link}\nPasswort: ${f.password}\n\nBeim ersten Öffnen muss ich dein Gerät einmal freigeben.`;
  return ui.group({ header: `Neu: ${f.name}`, footer: 'Link und Passwort werden nur jetzt angezeigt. Beim ersten Anmelden auf einem Gerät bekommst du eine Telegram-Meldung und gibst es hier frei.' },
    h('div', { class: 'row multiline' }, ui.copyField(f.link)),
    h('div', { class: 'row' }, h('span', null, 'Passwort'), h('span', { class: 'value num' }, f.password)),
    h('button', { type: 'button', class: 'row accent', onclick: async () => { ui.toast(await ui.copyText(text) ? 'Link und Passwort kopiert' : 'Kopieren fehlgeschlagen'); } },
      icon('copy', 'navrow-icon'), h('span', { class: 'grow' }, 'Link und Passwort kopieren')),
    navigator.share && h('button', { type: 'button', class: 'row accent', onclick: () => navigator.share({ text }).catch(() => {}) },
      icon('share', 'navrow-icon'), h('span', { class: 'grow' }, 'Teilen …')),
    done);
}

function deviceRows(g) {
  if (!g.devices?.length) return [h('div', { class: 'row' }, h('span', { class: 'secondary' }, 'Noch kein Gerät angemeldet.'))];
  return g.devices.map((d) => h('div', { class: 'row tall' },
    h('span', { class: 'grow' }, h('span', { class: 't-body' }, d.label || 'Gerät'),
      h('span', { class: ['row-sub', !d.approved && 'c-orange'] }, d.approved ? `Freigegeben · zuletzt ${when(d.lastSeen)}`
        : d.expired ? `Freigabe abgelaufen (90 Tage) · zuletzt ${when(d.lastSeen)}` : `Wartet auf Freigabe · Netz ${d.net || '?'} · ${when(d.createdAt)}`)),
    !d.approved && ui.plain('Freigeben', { onClick: () => run(g.id, () => post(`/api/guests/${g.id}/devices/${d.id}/approve`)) }),
    ui.plain(d.approved || d.expired ? 'Entfernen' : 'Ablehnen', { onClick: () => run(g.id, () => del(`/api/guests/${g.id}/devices/${d.id}`)) })));
}

function guestGroup(g) {
  const busy = G.busy.has(g.id);
  return [
    ui.group({ header: g.rights === 'owner' ? `${g.name} · Besitzer` : g.name, footer: g.state === 'off' && g.text !== 'Ausgeschaltet.' ? h('span', { class: 'c-red' }, g.text) : RIGHTS_TEXT[g.rights] },
      h('label', { class: 'row tall' },
        h('span', { class: 'grow' }, h('span', { class: 't-body' }, 'Aktiv'),
          h('span', { class: 'row-sub' }, g.state === 'on' ? g.text : g.state === 'expired' ? 'Abgelaufen' : 'Aus – der Link geht nicht')),
        ui.toggle({ checked: g.active && g.state !== 'expired', disabled: busy, label: `Zugang ${g.name}`,
          onChange: (v) => run(g.id, () => patch(`/api/guests/${g.id}`, v && g.state === 'expired' ? { active: true, days: 30 } : { active: v })) })),
      h('div', { class: 'row' }, h('span', null, 'Darf'), ui.segmented(seg(RIGHTS), g.rights,
        (v) => run(g.id, () => patch(`/api/guests/${g.id}`, { rights: v })), { disabled: busy, label: 'Rechte' })),
      h('div', { class: 'row' }, h('span', null, 'Gültig bis'), h('span', { class: 'value' }, g.rights === 'owner' ? `${date(g.expiresAt)} · verlängert sich bei Nutzung` : date(g.expiresAt))),
      h('div', { class: 'row' }, h('span', null, 'Verlängern'), ui.segmented(seg(DAYS), null,
        (v) => run(g.id, () => patch(`/api/guests/${g.id}`, { days: v })), { disabled: busy, label: 'Verlängern um' })),
      h('div', { class: 'row' }, h('span', null, 'Zuletzt angemeldet'), h('span', { class: 'value' }, when(g.lastLoginAt))),
      h('button', { type: 'button', class: 'row accent', disabled: busy, onclick: () => run(g.id, async () => {
        const r = await patch(`/api/guests/${g.id}`, { resetPassword: true });
        G.fresh = { name: g.name, link: null, password: r.password };
      }) }, icon('lock', 'navrow-icon'), h('span', { class: 'grow' }, 'Neues Passwort (meldet überall ab)')),
      h('button', { type: 'button', class: 'row destructive', disabled: busy, onclick: async () => {
        const ok = await ui.alertDialog({ title: `Zugang „${g.name}“ löschen?`, message: 'Der Link funktioniert danach nie wieder.',
          buttons: [{ label: 'Abbrechen', value: false, cancel: true }, { label: 'Löschen', value: true, destructive: true }] });
        if (ok) run(g.id, () => del(`/api/guests/${g.id}`));
      } }, icon('trash', 'navrow-icon'), h('span', { class: 'grow' }, 'Zugang löschen'))),
    ui.group({ header: `Geräte von ${g.name}`, footer: 'Freigegebene Geräte bleiben bis zu 90 Tage angemeldet. Entfernen meldet das Gerät sofort ab.' }, ...deviceRows(g)),
  ];
}

export function guestsView({ back }) {
  const d = data();
  const nav = ui.navBar({ title: 'Gastzugänge', left: back });
  if (!d) {
    const err = resourceError('guests');
    return { nav, body: err ? h('p', { class: 'callout-line c-red' }, icon('xmark-octagon'), h('span', null, err.message)) : ui.spinner(null, 'pad') };
  }
  return {
    nav,
    body: h('div', { class: 'settings-page' },
      ui.group({}, h('div', { class: 'row multiline' }, h('p', { class: 't-callout' },
        'Ein Link mit Passwort für eine Person – ohne Tailscale, direkt im Browser. Jedes neue Gerät muss du hier einmal freigeben (Telegram sagt dir Bescheid). Jede Anmeldung, jeder Druckstart und jede Aktion kommt bei dir an. Nach 5 falschen Passwörtern ist ihr Netz 15 Minuten gesperrt, nach 20 schaltet sich der Link selbst ab.'))),
      freshBox(),
      ...d.guests.flatMap(guestGroup),
      ui.group({ header: 'Neuer Zugang', footer: `${RIGHTS_TEXT[G.rights]} Höchstens 90 Tage. Das Passwort wird zufällig erzeugt (z. B. „Otter-Regen-Linde-4821“).` },
        h('div', { class: 'row' }, h('input', { class: 'field', type: 'text', placeholder: 'Name (z. B. Lena)', 'aria-label': 'Name', maxlength: '40', value: G.name, 'data-key': `name-${G.rev}`,
          oninput: (e) => { const had = !!G.name.trim(); G.name = e.target.value; if (had !== !!G.name.trim()) changed(); } })),
        h('div', { class: 'row' }, h('span', null, 'Gültig'), ui.segmented(seg(DAYS), G.days, (v) => { G.days = v; changed(); }, { label: 'Gültigkeit' })),
        h('div', { class: 'row' }, h('span', null, 'Darf'), ui.segmented(seg(RIGHTS), G.rights, (v) => { G.rights = v; changed(); }, { label: 'Rechte' })),
        h('button', { type: 'button', class: 'row accent', disabled: G.saving || !G.name.trim(), onclick: create },
          icon('plus', 'navrow-icon'), h('span', { class: 'grow' }, 'Zugang anlegen'), G.saving && ui.spinnerIcon())),
      ui.group({ header: 'Öffentliche Adresse' }, h('div', { class: 'row multiline' }, h('div', { class: 'result-line' },
        icon(d.funnel?.applied === 'on' ? 'globe' : 'lock', d.funnel?.applied === 'on' ? 'c-orange' : 'c-green'),
        h('span', null, d.funnel?.applied === 'on' ? 'Port 10000 ist öffentlich erreichbar (mindestens ein Zugang aktiv).'
          : (d.funnel?.message || 'Geschlossen – kein Zugang aktiv.')))))),
  };
}
