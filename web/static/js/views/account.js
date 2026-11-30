// Settings → "MakerWorld-Konto" (DESIGN.md 3.17, API.md 15.6): sign in with the Bambu Lab account (password, code by
// e-mail, two-factor code), show who is signed in, sign out. The token stays on the Pi.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import * as fmt from '../format.js';
import { post, del } from '../api.js';
import { store, changed, resource, setResource, resourceError } from '../store.js';

const A = { email: '', password: '', code: '', step: 'form', loginId: null, viaCode: false, busy: null, error: null, sent: false };

const account = () => resource('account', '/api/makerworld/account', { maxAge: 60000 });

export function accountNavRow() {
  const a = account();
  const value = a ? (a.signedIn && !a.expired ? 'Angemeldet' : 'Nicht angemeldet') : (resourceError('account') ? '–' : '');
  return ui.navRow({ iconName: 'person', label: 'MakerWorld-Konto', value, href: '#/einstellungen/makerworld' });
}

export function settingsRows() { return []; }   // the row lives in the section "Modelle" (library.js)

async function run(label, fn) {
  A.busy = label; A.error = null; changed();
  try { await fn(); } catch (err) { A.error = err.message; if (err.field === 'code') A.code = ''; }
  A.busy = null; changed();
}

function done(r) {
  if (r?.account) setResource('account', r.account);
  Object.assign(A, { password: '', code: '', step: 'form', loginId: null, viaCode: false, sent: false });
}

const login = () => run('login', async () => {
  const r = await post('/api/makerworld/login', { email: A.email.trim(), password: A.password });
  if (r.step === 'done') done(r);
  else if (r.step === 'emailCode') { A.step = 'code'; A.viaCode = true; A.sent = true; }
  else if (r.step === 'tfa') { A.step = 'code'; A.viaCode = false; A.loginId = r.loginId; }
});

const requestCode = () => run('code', async () => {
  await post('/api/makerworld/login/code', { email: A.email.trim() });
  A.step = 'code'; A.viaCode = true; A.sent = true; A.loginId = null;
});

const verify = () => run('verify', async () => {
  const body = A.loginId ? { loginId: A.loginId, code: A.code.trim() } : { email: A.email.trim(), code: A.code.trim() };
  done(await post('/api/makerworld/login/verify', body));
});

async function signOut() {
  const ok = await ui.actionSheet({ title: 'Von MakerWorld abmelden?', message: 'netzpi löscht den Zugangs-Token.', actions: [{ label: 'Abmelden', value: true, destructive: true }] });
  if (!ok) return;
  run('logout', async () => { await del('/api/makerworld/account'); setResource('account', { signedIn: false, email: null, expiresAt: null, expired: false }); });
}

// data-key: morph must replace (not reuse) an input when the step changes, or the typed text would move over.
const field = (name, attrs) => h('input', { class: 'field', name, 'data-key': name, autocapitalize: 'off', autocorrect: 'off', spellcheck: 'false', ...attrs });

function form() {
  const busy = !!A.busy;
  if (A.step === 'code') {
    return ui.group({ header: 'Bambu-Lab-Konto' },
      h('div', { class: 'row multiline' }, h('span', { class: 't-subheadline secondary' }, A.viaCode
        ? `Bambu Lab hat einen Code an ${A.email.trim()} geschickt.` : 'Code aus deiner Authenticator-App (Zwei-Faktor-Anmeldung).')),
      h('div', { class: 'row' }, field('mw-code', {
        type: 'text', inputmode: 'numeric', autocomplete: 'one-time-code', placeholder: 'Code', 'aria-label': 'Code', maxlength: '8', value: A.code,
        oninput: (e) => { const had = !!A.code.trim(); A.code = e.target.value.replace(/\D/g, '').slice(0, 8); if (e.target.value !== A.code) e.target.value = A.code; if (had !== !!A.code.trim()) changed(); },
        onkeydown: (e) => { if (e.key === 'Enter' && A.code.trim()) verify(); },
      })),
      h('button', { type: 'button', class: 'row accent w600', disabled: busy || !A.code.trim(), onclick: verify }, h('span', { class: 'grow' }, 'Bestätigen'), A.busy === 'verify' && ui.spinnerIcon()),
      A.viaCode && h('button', { type: 'button', class: 'row accent', disabled: busy, onclick: requestCode }, h('span', { class: 'grow' }, 'Neuen Code schicken'), A.busy === 'code' && ui.spinnerIcon()),
      h('button', { type: 'button', class: 'row', disabled: busy, onclick: () => { A.step = 'form'; A.code = ''; A.error = null; changed(); } }, h('span', { class: 'grow secondary' }, 'Zurück')));
  }
  const hasEmail = /.+@.+\..+/.test(A.email.trim());
  return ui.group({ header: 'Bambu-Lab-Konto', footer: 'MakerWorld gibt Modelle nur angemeldet heraus. Die Anmeldung läuft über dein Bambu-Lab-Konto; netzpi speichert nur den Zugangs-Token (nur für den Dienst lesbar), nie das Passwort.' },
    h('div', { class: 'row' }, field('mw-email', {
      type: 'email', autocomplete: 'username', inputmode: 'email', placeholder: 'E-Mail', 'aria-label': 'E-Mail', value: A.email,
      oninput: (e) => { const was = hasEmail; A.email = e.target.value; if (was !== /.+@.+\..+/.test(A.email.trim())) changed(); },
    })),
    h('div', { class: 'row' }, field('mw-password', {
      type: 'password', autocomplete: 'current-password', placeholder: 'Passwort', 'aria-label': 'Passwort', value: A.password,
      oninput: (e) => { const had = !!A.password; A.password = e.target.value; if (had !== !!A.password) changed(); },
      onkeydown: (e) => { if (e.key === 'Enter' && hasEmail && A.password) login(); },
    })),
    h('button', { type: 'button', class: 'row accent w600', disabled: busy || !hasEmail || !A.password, onclick: login }, h('span', { class: 'grow' }, 'Anmelden'), A.busy === 'login' && ui.spinnerIcon()),
    h('button', { type: 'button', class: 'row accent', disabled: busy || !hasEmail, onclick: requestCode }, h('span', { class: 'grow' }, 'Stattdessen Code per E-Mail'), A.busy === 'code' && ui.spinnerIcon()));
}

export function accountView({ back }) {
  const a = account();
  const nav = ui.navBar({ title: 'MakerWorld-Konto', left: back });
  let body;
  if (!a && !resourceError('account')) body = ui.spinner(null, 'pad');
  else if (!a) body = h('p', { class: 'callout-line c-red' }, icon('xmark-octagon'), h('span', null, resourceError('account').message));
  else if (a.signedIn) {
    const days = a.expiresAt ? (a.expiresAt - Date.now() / 1000) / 86400 : null;
    body = h('div', null,
      ui.group({ header: 'Bambu-Lab-Konto' },
        h('div', { class: 'row' }, h('span', null, 'Angemeldet als'), h('span', { class: 'value ellipsis' }, a.email ?? '–')),
        h('div', { class: 'row' }, h('span', null, 'Gültig bis'), h('span', { class: ['value', (a.expired || (days != null && days <= 7)) && 'c-orange'] },
          a.expiresAt ? fmt.shortDate(a.expiresAt) : '–', a.expired ? ' (abgelaufen)' : ''))),
      ui.group({}, h('button', { type: 'button', class: 'row destructive', disabled: !!A.busy, onclick: signOut }, h('span', { class: 'grow' }, 'Abmelden'), A.busy === 'logout' && ui.spinnerIcon())));
  } else {
    body = form();
  }
  return {
    nav,
    body: h('div', { class: 'settings-page' },
      body,
      A.error && h('p', { class: 'callout-line c-red form-error' }, icon('xmark-octagon'), h('span', null, A.error))),
  };
}

