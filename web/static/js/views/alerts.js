// Settings → "Meldungen über netzpi" (DESIGN.md 3.19, API.md 18.2): four alert groups (saved at once), state of
// netzpi's spool folder, messages of the last hour, test message. Log entries of alerts get a bell (views/log.js).

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import { post, put } from '../api.js';
import { store, changed, resource, setResource, resourceError } from '../store.js';

const E = { saving: new Set(), testing: false, test: null };
const config = () => resource('alerts', '/api/alerts', { maxAge: 30000 });
const groups = () => store.session.features?.alerts?.groups ?? [];

function summary(cfg) {
  const ids = groups().map((g) => g.id);
  if (!cfg || !ids.length) return '';
  const on = ids.filter((id) => cfg.groups?.[id] !== false).length;
  return on === ids.length ? 'An' : on === 0 ? 'Aus' : 'Teilweise';
}

export function settingsRows() {
  if (!store.session.features?.alerts) return [];
  const cfg = config();
  return [ui.group({ header: 'Meldungen' },
    ui.navRow({ iconName: 'bell', label: 'Meldungen über netzpi', value: cfg ? summary(cfg) : (resourceError('alerts') ? '–' : ''), href: '#/einstellungen/meldungen' }))];
}

async function setGroup(id, on) {
  const cfg = config();
  if (!cfg) return;
  E.saving.add(id);
  setResource('alerts', { ...cfg, groups: { ...cfg.groups, [id]: on } });   // optimistic, the answer replaces it
  try { setResource('alerts', await put('/api/alerts', { groups: { [id]: on } })); } catch (err) {
    setResource('alerts', cfg);
    ui.showError('Sichern fehlgeschlagen', err.message);
  }
  E.saving.delete(id); changed();
}

// Kamera-Wächter (API.md 18.4): pause by itself when the camera is quite sure the print failed
async function setAutoPause(on) {
  const cfg = config();
  if (!cfg) return;
  E.saving.add('camAutoPause');
  setResource('alerts', { ...cfg, camAutoPause: on });
  try { setResource('alerts', await put('/api/alerts', { camAutoPause: on })); } catch (err) {
    setResource('alerts', cfg);
    ui.showError('Sichern fehlgeschlagen', err.message);
  }
  E.saving.delete('camAutoPause'); changed();
}

async function sendTest() {
  E.testing = true; E.test = null; changed();
  try {
    const r = await post('/api/alerts/test');
    E.test = { ok: r?.ok !== false, text: r?.text ?? 'Testmeldung an netzpi übergeben.' };
  } catch (err) {
    E.test = { ok: false, text: err.message };
  }
  E.testing = false; changed();
  const cfg = store.res.alerts?.data;
  if (cfg) resource('alerts', '/api/alerts', { maxAge: 0 });
}

export function alertsView({ back }) {
  const cfg = config();
  const nav = ui.navBar({ title: 'Meldungen über netzpi', left: back });
  if (!cfg) {
    const err = resourceError('alerts');
    return { nav, body: err ? h('p', { class: 'callout-line c-red' }, icon('xmark-octagon'), h('span', null, err.message)) : ui.spinner(null, 'pad') };
  }
  const spool = cfg.spool ?? {};
  const n = cfg.sentLastHour ?? 0;
  return {
    nav,
    body: h('div', { class: 'settings-page' },
      ui.group({}, h('div', { class: 'row multiline' }, h('p', { class: 't-callout' },
        'netzpi schickt Auffälligkeiten während eines Drucks per Telegram (mit Kamerabild). Jede Art kommt höchstens alle 10 Minuten.'))),
      ui.group({ header: 'Melden bei' }, ...groups().map((g) => h('label', { class: 'row tall', 'data-key': g.id },
        h('span', { class: 'grow' }, h('span', { class: 't-body' }, g.name), g.detail && h('span', { class: 'row-sub' }, g.detail)),
        ui.toggle({ checked: cfg.groups?.[g.id] !== false, disabled: E.saving.has(g.id), label: g.name, onChange: (v) => setGroup(g.id, v) })))),
      cfg.camAutoPause != null && ui.group({ header: 'Kamera-Wächter',
        footer: 'Die Kamera wird während eines Drucks einmal pro Minute geprüft. Steht das Bild still oder sieht es nach Fadensalat '
          + 'aus, kommt eine Meldung mit Foto. Vor dem Start warnt MakerSlice, wenn der letzte Druck noch auf der Platte zu liegen scheint.' },
      h('label', { class: 'row tall', 'data-key': 'camAutoPause' },
        h('span', { class: 'grow' }, h('span', { class: 't-body' }, 'Bei sicherem Verdacht pausieren'),
          h('span', { class: 'row-sub' }, 'Höchstens einmal je Druck; danach in MakerSlice fortsetzen oder abbrechen')),
        ui.toggle({ checked: cfg.camAutoPause, disabled: E.saving.has('camAutoPause'), label: 'Bei sicherem Verdacht pausieren', onChange: setAutoPause }))),
      ui.group({ header: 'Zustand', footer: 'Alle Meldungen stehen auch im Protokoll (mit Glocke).' },
        h('div', { class: 'row multiline' }, h('div', { class: 'result-line' },
          icon(spool.available ? 'check-circle-fill' : 'warn-fill', spool.available ? 'c-green' : 'c-orange'),
          h('span', null, spool.text ?? '–'))),
        h('div', { class: 'row' }, h('span', null, 'Letzte Stunde'), h('span', { class: 'value num' }, `${n} ${n === 1 ? 'Meldung' : 'Meldungen'}`)),
        h('button', { type: 'button', class: 'row accent', disabled: E.testing, onclick: sendTest },
          icon('bell', 'navrow-icon'), h('span', { class: 'grow' }, 'Testmeldung senden'), E.testing && ui.spinnerIcon()),
        E.test && h('div', { class: 'row multiline' }, h('div', { class: 'result-line' },
          icon(E.test.ok ? 'check-circle-fill' : 'xmark-circle-fill', E.test.ok ? 'c-green' : 'c-red'), h('span', null, E.test.text))))),
  };
}
