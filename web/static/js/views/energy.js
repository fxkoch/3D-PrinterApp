// Settings → "Energie" → "EcoFlow-Speicher" (API.md 24.3): the owner enters the Access Key, the Secret Key (EcoFlow
// developer console) and the serial of the STREAM Ultra. The keys stay on the Pi – the page only learns „hinterlegt“.
// Below: what the STREAM reports right now and how many days of solar the hub has learned.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import * as fmt from '../format.js';
import { put, del } from '../api.js';
import { changed, resource, setResource, resourceError } from '../store.js';

const E = { accessKey: '', secretKey: '', serial: '', busy: null, error: null, saved: false, gen: 0 };
const energy = () => resource('energy', '/api/energy', { maxAge: 30000 })?.ecoflow ?? null;

export function settingsRows() {
  const e = energy();
  const value = e ? (e.configured ? (e.error ? 'Fehler' : 'Eingerichtet') : 'Nicht eingerichtet') : (resourceError('energy') ? '–' : '');
  return [ui.group({ header: 'Energie', footer: 'Solarstrom und Akku fließen in „Stromgünstig drucken“ und das Trocknen ein.' },
    ui.navRow({ iconName: 'bulb', label: 'EcoFlow-Speicher', value, href: '#/einstellungen/energie', warn: !!e?.error }))];
}

async function run(label, fn) {
  E.busy = label; E.error = null; E.saved = false; changed();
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

async function remove() {
  const ok = await ui.actionSheet({ title: 'EcoFlow-Zugang löschen?', message: 'netzpi löscht die Schlüssel. Geplant wird dann wieder nur mit dem Börsenpreis.',
    actions: [{ label: 'Löschen', value: true, destructive: true }] });
  if (!ok) return;
  run('delete', async () => {
    await del('/api/energy');
    setResource('energy', { ecoflow: { configured: false, accessKey: null, secretKey: null, serial: null, live: null, error: null, profileDays: energy()?.profileDays ?? 0 } });
  });
}

// data-key: morph keeps each input (and what was typed) in place – until a save, then empty ones replace them
const field = (name, attrs) => h('input', { class: 'field', name, 'data-key': `${name}-${E.gen}`, autocapitalize: 'off', autocorrect: 'off', spellcheck: 'false', autocomplete: 'off', ...attrs });

const watts = (v) => (v == null ? '–' : `${Math.round(v)} W`);

export function energyView({ back }) {
  const e = energy();
  const nav = ui.navBar({ title: 'EcoFlow-Speicher', left: back });
  if (!e) {
    const err = resourceError('energy');
    return { nav, body: err ? h('p', { class: 'callout-line c-red' }, icon('xmark-octagon'), h('span', null, err.message)) : ui.spinner(null, 'pad') };
  }
  const busy = !!E.busy;
  const typed = ['accessKey', 'secretKey', 'serial'].some((k) => E[k].trim());
  const input = (key, label, attrs) => h('div', { class: 'row' }, field(`ef-${key}`, {
    placeholder: e[key] ? `${label}: ${e[key]}` : label, 'aria-label': label, value: E[key], disabled: busy,
    oninput: (ev) => { const had = typed; E[key] = ev.target.value; if (had !== ['accessKey', 'secretKey', 'serial'].some((k) => E[k].trim())) changed(); },
    ...attrs,
  }));
  const live = e.live;
  return {
    nav,
    body: h('div', { class: 'settings-page' },
      ui.group({}, h('div', { class: 'row multiline' }, h('p', { class: 't-callout' },
        'Die STREAM Ultra mit Solarmodulen meldet Sonnenstrom und Akkustand über die EcoFlow-Cloud. MakerSlice plant damit: '
        + 'Druckstarts und Trocknen kosten im Plan den Börsenpreis minus erwarteten Sonnenstrom. Strom aus dem Akku zählt zum Börsenpreis.'))),
      ui.group({ header: 'Zugang (EcoFlow-Entwicklerkonsole)', footer: 'Access Key und Secret Key legst du in der EcoFlow-Entwicklerkonsole (Europa) an; die Seriennummer steht in der EcoFlow-App bei der STREAM Ultra. netzpi speichert alles nur für den Dienst lesbar und zeigt die Schlüssel nie wieder an – leere Felder lassen den gespeicherten Wert, wie er ist.' },
        input('accessKey', 'Access Key', { type: 'password' }),
        input('secretKey', 'Secret Key', { type: 'password' }),
        input('serial', 'Seriennummer', { type: 'text' }),
        h('button', { type: 'button', class: 'row accent w600', disabled: busy || !typed, onclick: save },
          h('span', { class: 'grow' }, 'Sichern'), E.busy === 'save' && ui.spinnerIcon()),
        e.configured && h('button', { type: 'button', class: 'row destructive', disabled: busy, onclick: remove },
          h('span', { class: 'grow' }, 'Zugang löschen'), E.busy === 'delete' && ui.spinnerIcon())),
      e.configured && ui.group({ header: 'Jetzt', footer: `Gelernt: Sonnenstrom je Viertelstunde aus ${e.profileDays} ${e.profileDays === 1 ? 'Tag' : 'Tagen'} (höchstens 14). MakerSlice fragt jede Minute nach.` },
        e.error && h('div', { class: 'row multiline' }, h('div', { class: 'result-line' }, icon('warn-fill', 'c-orange'), h('span', null, e.error))),
        h('div', { class: 'row' }, h('span', null, 'Solar'), h('span', { class: 'value num' }, live ? watts(live.solarW) : '–')),
        h('div', { class: 'row' }, h('span', null, 'Akku'), h('span', { class: 'value num' }, live?.socPercent != null ? `${Math.round(live.socPercent)} %` : '–')),
        live?.gridW != null && h('div', { class: 'row' }, h('span', null, 'Netz'), h('span', { class: 'value num' }, watts(live.gridW))),
        live?.loadW != null && h('div', { class: 'row' }, h('span', null, 'Hausverbrauch'), h('span', { class: 'value num' }, watts(live.loadW))),
        live?.at && h('div', { class: 'row' }, h('span', null, 'Stand'), h('span', { class: 'value num' }, fmt.clockTime(live.at)))),
      E.saved && h('p', { class: 'callout-line c-green' }, icon('check-circle-fill'), h('span', null, 'Gesichert. Die ersten Werte kommen innerhalb einer Minute.')),
      E.error && h('p', { class: 'callout-line c-red form-error' }, icon('xmark-octagon'), h('span', null, E.error))),
  };
}
