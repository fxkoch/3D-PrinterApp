// Settings → "Nutzer (Tailscale)": who besides the owner may use MakerSlice Web. Members can print with everything
// that belongs to it (library, discover, slicing, uploads, start, temperatures) but never manage printers, access
// codes, tokens, accounts, alerts, shares, guest links or users. Unknown logins get no access at all.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import { del, patch, post } from '../api.js';
import { changed, resource, resourceError, setResource } from '../store.js';

const U = { login: '', name: '', saving: false, busy: new Set(), rev: 0 };   // rev: fields set by code → inputs rebuilt
const data = () => resource('users', '/api/users', { maxAge: 10000 });

export function settingsRows() {
  const d = data();
  const n = d ? d.members.filter((m) => m.active).length : 0;
  return [ui.group({ header: 'Zugang für andere' },
    ui.navRow({ iconName: 'person', label: 'Nutzer (Tailscale)', value: d ? (n ? `${n} freigeschaltet` : 'Nur du') : (resourceError('users') ? '–' : ''), href: '#/einstellungen/nutzer' }))];
}

async function save(fn, key) {
  if (key) U.busy.add(key);
  U.saving = !key; changed();
  try { setResource('users', await fn()); } catch (err) { ui.toast(err.message); }
  U.saving = false; if (key) U.busy.delete(key); changed();
}

export function usersView({ back }) {
  const d = data();
  const nav = ui.navBar({ title: 'Nutzer', left: back });
  if (!d) {
    const err = resourceError('users');
    return { nav, body: err ? h('p', { class: 'callout-line c-red' }, icon('xmark-octagon'), h('span', null, err.message)) : ui.spinner(null, 'pad') };
  }
  const enc = encodeURIComponent;
  return {
    nav,
    body: h('div', { class: 'settings-page' },
      ui.group({}, h('div', { class: 'row multiline' }, h('p', { class: 't-callout' },
        'Wer netzpi über Tailscale geteilt bekommt, braucht hier zusätzlich eine Freischaltung. Freigeschaltete Nutzer dürfen alles rund ums Drucken: Bibliothek, Entdecken, Slicen, Hochladen, Starten, Temperaturen. Drucker-Verwaltung, Zugangscodes, Token, Konten, Meldungen, Livestream-Links, Gastzugänge und Nutzer bleiben bei dir. Jeder Druckstart durch sie kommt bei dir per Telegram an.'))),
      ui.group({ header: 'Besitzer' }, h('div', { class: 'row' }, h('span', { class: 'value ellipsis' }, d.owner ?? '– (nicht gesetzt)'))),
      d.members.length ? ui.group({ header: 'Freigeschaltet' }, ...d.members.map((m) => h('label', { class: 'row tall' },
        h('span', { class: 'grow' }, h('span', { class: 't-body' }, m.name), h('span', { class: 'row-sub' }, `${m.login} · ${m.devices} ${m.devices === 1 ? 'Gerät' : 'Geräte'}`)),
        ui.toggle({ checked: m.active, disabled: U.busy.has(m.login), label: m.name,
          onChange: (v) => save(() => patch(`/api/users/${enc(m.login)}`, { active: v }), m.login) }),
        ui.plain('Entfernen', { onClick: async () => {
          const ok = await ui.alertDialog({ title: `${m.name} entfernen?`, message: 'Sie hat danach keinen Zugriff mehr. Das Teilen in Tailscale bitte zusätzlich beenden.',
            buttons: [{ label: 'Abbrechen', value: false, cancel: true }, { label: 'Entfernen', value: true, destructive: true }] });
          if (ok) save(() => del(`/api/users/${enc(m.login)}`), m.login);
        } })))) : null,
      d.denied?.length ? ui.group({ header: 'Zuletzt abgewiesen', footer: 'Logins, die ohne Freischaltung zugreifen wollten. Antippen übernimmt den Login unten.' },
        ...d.denied.map((login) => h('button', { type: 'button', class: 'row', onclick: () => { U.login = login; U.rev += 1; changed(); } },
          h('span', { class: 'grow ellipsis' }, login), icon('plus', 'navrow-icon')))) : null,
      ui.group({ header: 'Nutzer freischalten', footer: 'Der Login ist meist die E-Mail-Adresse ihres Tailscale-Kontos. Er erscheint oben unter „Zuletzt abgewiesen“, sobald sie die Seite einmal geöffnet hat.' },
        h('div', { class: 'row' }, h('input', { class: 'field', type: 'text', placeholder: 'Tailscale-Login', 'aria-label': 'Tailscale-Login', value: U.login, 'data-key': `login-${U.rev}`, autocapitalize: 'off', autocorrect: 'off', spellcheck: 'false',
          oninput: (e) => { const had = !!U.login.trim(); U.login = e.target.value; if (had !== !!U.login.trim()) changed(); } })),
        h('div', { class: 'row' }, h('input', { class: 'field', type: 'text', placeholder: 'Name (z. B. Lena)', 'aria-label': 'Name', value: U.name, maxlength: '40', 'data-key': `name-${U.rev}`,
          oninput: (e) => { U.name = e.target.value; } })),
        h('button', { type: 'button', class: 'row accent', disabled: U.saving || !U.login.trim(),
          onclick: () => save(async () => { const r = await post('/api/users', { login: U.login.trim(), name: U.name.trim() }); U.login = ''; U.name = ''; U.rev += 1; return r; }) },
          icon('plus', 'navrow-icon'), h('span', { class: 'grow' }, 'Freischalten'), U.saving && ui.spinnerIcon()))),
  };
}
