// Settings → "Energie" (API.md 24.3, 25.1, 26): first the owner's tariff – „Dein Strompreis = Börsenpreis × 1,19 + 15,3 ct“,
// both numbers editable (cost settings, PUT /api/costs) –, then Tibber: the owner enters the access token and the hub
// gets the exact price per quarter hour (the formula is then only the estimate for a slot without one). Then the EcoFlow
// STREAM: the owner enters the Access Key, the Secret Key (EcoFlow developer console) and the serial of the STREAM
// Ultra. Keys and token stay on the Pi – the page only learns „hinterlegt“. Below: what the STREAM reports right now
// and how many days of solar the hub has learned.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import * as fmt from '../format.js';
import { put, del } from '../api.js';
import { store, changed, resource, setResource, resourceError } from '../store.js';

const E = { accessKey: '', secretKey: '', serial: '', token: '', busy: null, last: null, error: null, saved: false, gen: 0 };
const energyDoc = () => resource('energy', '/api/energy', { maxAge: 30000 });
const energy = () => energyDoc()?.ecoflow ?? null;
const NO_TIBBER = { configured: false, token: null, now: null, until: null, fetchedAt: null, error: null, paused: false };
const tibber = () => energyDoc()?.tibber ?? NO_TIBBER;      // an older server: no Tibber yet

export function settingsRows() {
  const e = energy();
  const t = tibber();
  const on = e?.configured || t.configured;
  const error = (e?.configured && e.error) || (t.configured && t.error);
  const value = e ? (on ? (error ? 'Fehler' : 'Eingerichtet') : 'Nicht eingerichtet') : (resourceError('energy') ? '–' : '');
  return [ui.group({ header: 'Energie', footer: 'Dein Strompreis (genau von Tibber, sonst aus der Börse mit Abgaben geschätzt), Solarstrom und Akku: für „Stromgünstig drucken“, das Trocknen und den Bericht nach jedem Druck.' },
    ui.navRow({ iconName: 'bulb', label: 'Strompreis, Tibber & EcoFlow', value, href: '#/einstellungen/energie', warn: !!error }))];
}

async function run(label, fn) {
  E.busy = label; E.last = label; E.error = null; E.saved = false; changed();
  try { await fn(); } catch (err) { E.error = err.message; }
  E.busy = null; changed();
}

const save = () => run('save', async () => {
  const body = {};
  for (const k of ['accessKey', 'secretKey', 'serial']) if (E[k].trim()) body[k] = E[k].trim();
  const r = await put('/api/energy', body);
  setResource('energy', r);
  Object.assign(E, { accessKey: '', secretKey: '', serial: '', saved: true, gen: E.gen + 1 });   // new, empty inputs
});

// The owner's switch: while paused netzpi sends EcoFlow not a single request (API.md 24.3)
const setPaused = (paused) => run('pause', async () => {
  setResource('energy', await put('/api/energy/pause', { paused }));
});

async function remove() {
  const ok = await ui.actionSheet({ title: 'EcoFlow-Zugang löschen?', message: 'netzpi löscht die Schlüssel. Geplant wird dann wieder nur mit dem Börsenpreis.',
    actions: [{ label: 'Löschen', value: true, destructive: true }] });
  if (!ok) return;
  run('delete', async () => {
    await del('/api/energy');
    setResource('energy', { ...energyDoc(), ecoflow: { configured: false, accessKey: null, secretKey: null, serial: null, live: null, error: null, paused: false, profileDays: energy()?.profileDays ?? 0 } });
  });
}

// ---------- Tibber: the exact price per quarter hour (API.md 26) ----------
const saveTibber = () => run('tibber-save', async () => {
  setResource('energy', await put('/api/energy/tibber', { token: E.token.trim() }));
  Object.assign(E, { token: '', saved: true, gen: E.gen + 1 });   // a new, empty input
});

const setTibberPaused = (paused) => run('tibber-pause', async () => {
  setResource('energy', await put('/api/energy/tibber/pause', { paused }));
});

async function removeTibber() {
  const ok = await ui.actionSheet({ title: 'Tibber-Schlüssel entfernen?', message: 'netzpi löscht den Schlüssel und die Tibber-Preise. Dein Strompreis wird dann wieder aus dem Börsenpreis geschätzt.',
    actions: [{ label: 'Entfernen', value: true, destructive: true }] });
  if (!ok) return;
  run('tibber-delete', async () => {
    await del('/api/energy/tibber');
    setResource('energy', { ...energyDoc(), tibber: NO_TIBBER });
  });
}

// „morgen 23:45“: the start of the last quarter hour Tibber has a price for
function untilText(unix) {
  const d = new Date(unix * 1000);
  const n = new Date();
  const days = Math.round((new Date(d.getFullYear(), d.getMonth(), d.getDate()) - new Date(n.getFullYear(), n.getMonth(), n.getDate())) / 86400000);
  return `${days === 0 ? 'heute' : days === 1 ? 'morgen' : fmt.shortDate(unix)} ${fmt.clockTime(unix)}`;
}

// „Gesichert“ or the error of the last action, right below the block it belongs to (Tibber or EcoFlow)
const notes = (mine, savedText) => [
  mine && E.saved && h('p', { class: 'callout-line c-green' }, icon('check-circle-fill'), h('span', null, savedText)),
  mine && E.error && h('p', { class: 'callout-line c-red form-error' }, icon('xmark-octagon'), h('span', null, E.error))];

function tibberGroup(t, busy) {
  const owner = store.session?.user?.role !== 'member';
  const footer = 'Den Schlüssel („Access Token“) legst du unter developer.tibber.com an und trägst ihn hier selbst ein.'
    + (!t.configured ? '' : t.paused
      ? ' Pausiert: MakerSlice schickt Tibber gerade keine einzige Anfrage. Die schon geholten Preise gelten weiter, danach wird aus dem Börsenpreis geschätzt.'
      : ' MakerSlice fragt sparsam nach: einmal am Tag ab 13 Uhr, bis die Preise für morgen da sind.');
  return ui.group({ header: 'Tibber', footer },
    h('div', { class: 'row' }, field('tibber-token', { type: 'password', placeholder: t.token ? `Access Token: ${t.token}` : 'Access Token', 'aria-label': 'Tibber Access Token',
      value: E.token, disabled: busy,
      oninput: (ev) => { const had = !!E.token.trim(); E.token = ev.target.value; if (had !== !!E.token.trim()) changed(); } })),
    h('button', { type: 'button', class: 'row accent w600', disabled: busy || !E.token.trim(), onclick: saveTibber },
      h('span', { class: 'grow' }, 'Sichern'), E.busy === 'tibber-save' && ui.spinnerIcon()),
    t.configured && t.error && h('div', { class: 'row multiline' }, h('div', { class: 'result-line' }, icon('warn-fill', 'c-orange'), h('span', null, t.error))),
    t.configured && h('div', { class: 'row' }, h('span', null, 'Preis jetzt'), h('span', { class: 'value num' }, t.now != null ? `${fmt.decimal(t.now, 1)} ct/kWh` : '–')),
    t.configured && h('div', { class: 'row' }, h('span', null, 'Stand'), h('span', { class: 'value' }, t.until != null ? `Preise bis ${untilText(t.until)} vorhanden` : 'noch keine Preise')),
    t.configured && owner && h('label', { class: 'row' }, h('span', { class: 'grow' }, 'Abfrage pausieren'),
      ui.toggle({ checked: !!t.paused, disabled: busy, label: 'Tibber-Abfrage pausieren', onChange: setTibberPaused })),
    t.configured && h('button', { type: 'button', class: 'row destructive', disabled: busy, onclick: removeTibber },
      h('span', { class: 'grow' }, 'Entfernen'), E.busy === 'tibber-delete' && ui.spinnerIcon()));
}

// data-key: morph keeps each input (and what was typed) in place – until a save, then empty ones replace them
const field = (name, attrs) => h('input', { class: 'field', name, 'data-key': `${name}-${E.gen}`, autocapitalize: 'off', autocorrect: 'off', spellcheck: 'false', autocomplete: 'off', ...attrs });

const watts = (v) => (v == null ? '–' : `${Math.round(v)} W`);

// ---------- the tariff: spot price × (1 + VAT) + surcharge (API.md 25.1) ----------
const costsDoc = () => resource('costs', '/api/costs', { maxAge: 30000 });
const num = (v, digits = 2) => Number(v).toLocaleString('de-DE', { maximumFractionDigits: digits });
const TARIFF = {
  vatPercent: { title: 'Mehrwertsteuer', help: 'kommt auf den Börsenpreis', min: 0, max: 100, show: (v) => `${num(v, 1)} %`,
    bad: 'Bitte 0 bis 100 %.', ask: 'Wie viel Mehrwertsteuer kommt auf den Börsenpreis? In Deutschland 19 %.' },
  surchargeCt: { title: 'Abgaben & Netzentgelte', help: 'fester Aufschlag je kWh', min: 0, max: 100, show: (v) => `${num(v)} ct/kWh`,
    bad: 'Bitte 0 bis 100 ct pro kWh.',
    ask: 'Wie viel kommt je kWh fest dazu (Netzentgelte, Steuern, Umlagen, Grundgebühr des Anbieters)? So findest du es: Preis jetzt in der Tibber-App − Börsenpreis jetzt × 1,19.' },
};

// „Jetzt: Börse 12,3 ct → 30,0 ct/kWh“ from any printer's PrinterState.power – with Tibber's own price (API.md 26)
// „Jetzt: 30,2 ct/kWh von Tibber.“, the formula then only estimates a quarter hour without one
function priceNow() {
  const p = Object.values(store.states ?? {}).map((st) => st?.power).find((x) => x?.nowTotal != null && (x.now != null || x.nowSource === 'tibber'));
  if (!p) return null;
  if (p.nowSource === 'tibber') return `Jetzt: ${fmt.decimal(p.nowTotal, 1)} ct/kWh von Tibber – die Formel schätzt nur noch Viertelstunden ohne Tibber-Preis.`;
  return `Jetzt: Börse ${fmt.decimal(p.now, 1)} ct → ${fmt.decimal(p.nowTotal, 1)} ct/kWh für dich.`;
}

async function saveTariff(body, label) {
  try {
    const res = await put('/api/costs', body);
    setResource('costs', res);
    const { printers = {}, summary: _, ...hub } = res ?? {};   // the hub-wide settings go next to each printer's own
    for (const [id, p] of Object.entries(printers)) {
      if (store.states[id]) store.states[id] = { ...store.states[id], costs: { ...p, ...hub } };
    }
    changed();
  } catch (err) {
    await ui.showError(err.title || `${label} fehlgeschlagen`, err.message);
  }
}

async function editTariff(c, f) {
  const F = TARIFF[f];
  const v = await ui.promptDialog({ title: F.title, message: `${F.ask} „-“ = Richtwert (${F.show(c[`${f}Typical`])}).`,
    value: c[`${f}Default`] ? '' : num(c[f]), placeholder: F.show(c[f]), maxLength: 12, okLabel: 'Übernehmen' });
  if (v == null) return;
  const t = String(v).trim();
  const raw = t.replace(/[^\d.,-]+$/, '').replace(',', '.');
  const value = t === '-' ? null : (raw === '' ? NaN : Number(raw));   // empty or text: an error, never 0
  if (value != null && !(value >= F.min && value <= F.max)) { ui.showError(`${F.title}: ungültiger Wert`, F.bad); return; }
  saveTariff({ [f]: value }, F.title);
}

function tariffGroup() {
  const c = costsDoc();
  if (c?.surchargeCt == null || c?.vatPercent == null) return null;
  const owner = store.session?.user?.role !== 'member';
  const factor = (1 + c.vatPercent / 100).toLocaleString('de-DE', { maximumFractionDigits: 3 });
  const row = (f) => {
    const F = TARIFF[f];
    const value = F.show(c[f]);
    return h('div', { class: 'row multiline' },
      h('div', { class: 'grow' }, h('div', null, F.title), h('div', { class: 't-caption2 tertiary' }, F.help + (c[`${f}Default`] ? ' · Richtwert' : ''))),
      owner ? ui.plain(value, { cls: 't-footnote', onClick: () => editTariff(c, f) }) : h('span', { class: 'value num' }, value));
  };
  return ui.group({ header: 'Strompreis', footer: [priceNow(), 'Gilt für die Preiszeile am Drucker, die Kosten im Verlauf und den Bericht nach jedem Druck. Ohne Börsenpreis rechnet MakerSlice mit dem festen Strompreis (Drucker → Druckkosten).'].filter(Boolean).join(' ') },
    h('div', { class: 'row multiline' }, h('p', { class: 't-callout' }, `Dein Strompreis = Börsenpreis × ${factor} + ${num(c.surchargeCt)} ct`)),
    row('vatPercent'), row('surchargeCt'));
}

export function energyView({ back }) {
  const e = energy();
  const nav = ui.navBar({ title: 'Energie', left: back });
  if (!e) {
    const err = resourceError('energy');
    return { nav, body: h('div', { class: 'settings-page' }, tariffGroup(),
      err ? h('p', { class: 'callout-line c-red' }, icon('xmark-octagon'), h('span', null, err.message)) : ui.spinner(null, 'pad')) };
  }
  const busy = !!E.busy;
  const typed = ['accessKey', 'secretKey', 'serial'].some((k) => E[k].trim());
  const input = (key, label, attrs) => h('div', { class: 'row' }, field(`ef-${key}`, {
    placeholder: e[key] ? `${label}: ${e[key]}` : label, 'aria-label': label, value: E[key], disabled: busy,
    oninput: (ev) => { const had = typed; E[key] = ev.target.value; if (had !== ['accessKey', 'secretKey', 'serial'].some((k) => E[k].trim())) changed(); },
    ...attrs,
  }));
  const live = e.live;
  const owner = store.session?.user?.role !== 'member';
  const ofTibber = String(E.last).startsWith('tibber');
  return {
    nav,
    body: h('div', { class: 'settings-page' },
      tariffGroup(),
      tibberGroup(tibber(), busy),
      notes(ofTibber, 'Gesichert. Die Tibber-Preise erscheinen innerhalb einer Minute.'),
      ui.group({ header: 'EcoFlow-Speicher' }, h('div', { class: 'row multiline' }, h('p', { class: 't-callout' },
        'Die STREAM Ultra mit Solarmodulen meldet Sonnenstrom und Akkustand über die EcoFlow-Cloud. MakerSlice plant damit: '
        + 'Druckstarts und Trocknen kosten im Plan den Börsenpreis minus erwarteten Sonnenstrom; Strom aus dem Akku zählt dort zum Börsenpreis. '
        + 'Der Bericht nach jedem Druck zeigt, wie viel aus dem Netz, aus dem Akku und direkt von der Sonne kam – Akkustrom nach seiner Herkunft.'))),
      ui.group({ header: 'Zugang (EcoFlow-Entwicklerkonsole)', footer: 'Access Key und Secret Key legst du in der EcoFlow-Entwicklerkonsole (Europa) an. Die Seriennummer ist freiwillig: Ohne sie sucht MakerSlice die Geräte des Kontos selbst. netzpi speichert alles nur für den Dienst lesbar und zeigt die Schlüssel nie wieder an – leere Felder lassen den gespeicherten Wert, wie er ist.' },
        input('accessKey', 'Access Key', { type: 'password' }),
        input('secretKey', 'Secret Key', { type: 'password' }),
        input('serial', 'Seriennummer (freiwillig)', { type: 'text' }),
        h('button', { type: 'button', class: 'row accent w600', disabled: busy || !typed, onclick: save },
          h('span', { class: 'grow' }, 'Sichern'), E.busy === 'save' && ui.spinnerIcon()),
        e.configured && h('button', { type: 'button', class: 'row destructive', disabled: busy, onclick: remove },
          h('span', { class: 'grow' }, 'Zugang löschen'), E.busy === 'delete' && ui.spinnerIcon())),
      e.configured && ui.group({ header: 'Jetzt', footer: (e.paused
        ? 'Pausiert: MakerSlice schickt EcoFlow gerade keine einzige Anfrage. Geplant wird solange nur mit dem Strompreis, der Bericht zählt den Druckstrom als Netzstrom. '
        : 'MakerSlice fragt sparsam nach: alle 5 Minuten eine Anfrage an ein Gerät. ')
        + `Gelernt: Sonnenstrom je Viertelstunde aus ${e.profileDays} ${e.profileDays === 1 ? 'Tag' : 'Tagen'} (höchstens 14).` },
        owner && h('label', { class: 'row' }, h('span', { class: 'grow' }, 'Abfrage pausieren'),
          ui.toggle({ checked: !!e.paused, disabled: busy, label: 'EcoFlow-Abfrage pausieren', onChange: setPaused })),
        e.error && h('div', { class: 'row multiline' }, h('div', { class: 'result-line' }, icon('warn-fill', 'c-orange'), h('span', null, e.error))),
        h('div', { class: 'row' }, h('span', null, 'Solar'), h('span', { class: 'value num' }, live ? watts(live.solarW) : '–')),
        h('div', { class: 'row' }, h('span', null, 'Akku'), h('span', { class: 'value num' }, live?.socPercent != null ? `${Math.round(live.socPercent)} %` : '–')),
        live?.gridW != null && h('div', { class: 'row' }, h('span', null, 'Netz'), h('span', { class: 'value num' }, watts(live.gridW))),
        live?.loadW != null && h('div', { class: 'row' }, h('span', null, 'Hausverbrauch'), h('span', { class: 'value num' }, watts(live.loadW))),
        live?.at && h('div', { class: 'row' }, h('span', null, 'Stand'), h('span', { class: 'value num' }, fmt.clockTime(live.at)))),
      notes(!ofTibber, 'Gesichert. Die ersten Werte kommen innerhalb einer Minute.')),
  };
}
