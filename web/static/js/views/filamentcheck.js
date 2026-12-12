// Standard check after a filament problem (app: FilamentCheck.swift / FilamentCheckView): what the printer reports right
// now as traffic lights, plus the steps to do by hand. Read-only – heating and moving go through "Filament &
// Kalibrierung", which asks first.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';

const WORDS = ['filament', 'retract', 'rückgang', 'rueckgang', 'abnormal', 'runout', 'clog', 'jam', 'feed', 'extru', 'zermahlen', 'widerstand'];
export const isFilamentMessage = (m) => !!m && WORDS.some((w) => String(m).toLowerCase().includes(w));

const STEPS = [
  'Druck anhalten (ist er pausiert, so lassen), bevor du am Filament arbeitest.',
  'Düse auf Betriebstemperatur heizen (PLA 220 °C, PETG 240 °C) – unter „Filament & Kalibrierung“.',
  'Filament aus dem Kopf ziehen und das Ende ansehen: abgerieben, geknickt oder dicker als sonst heißt Rutschen oder Verstopfen – ein Stück abschneiden.',
  'Spule prüfen: dreht sich frei, nichts verheddert oder unter einer Lage eingeklemmt. Im ACE: Spulendurchmesser und Kerben am Rand beachten.',
  'Schlauch und Zuführung prüfen: kein Knick, Filament läuft von Hand leicht durch, Stecker sitzen fest.',
  'Filament von Hand vorschieben, bis es gleichmäßig aus der Düse kommt (ohne Klicken).',
  'Klickt es oder kommt nichts: Düse reinigen (Cold Pull) oder tauschen. Abrasives Filament (Glow, CF) nur mit gehärteter Düse.',
  'Danach hier fortsetzen oder den Druck neu starten.',
];

const LEVEL = { ok: ['c-green', 'check-circle-fill'], unknown: ['secondary', 'info'], warning: ['c-orange', 'warn-fill'], problem: ['c-red', 'xmark-circle-fill'] };
const RANK = { ok: 0, unknown: 1, warning: 2, problem: 3 };

export function evaluate(st) {
  const s = st.status;
  const items = [];
  const msg = [s.stateMessage, st.pauseReason].filter(Boolean).join(' – ');
  items.push(isFilamentMessage(msg)
    ? { title: 'Meldung des Druckers', level: 'problem', detail: msg }
    : { title: 'Meldung des Druckers', level: 'ok', detail: 'Keine Filament-Meldung.' });
  items.push(s.state === 'paused' || s.state === 'error'
    ? { title: 'Auftrag', level: 'warning', detail: `Der Druck steht (${s.stateText}). Erst das Filament beheben, dann fortsetzen.` }
    : s.state === 'printing' ? { title: 'Auftrag', level: 'warning', detail: 'Es wird gedruckt – zum Prüfen besser anhalten.' }
      : { title: 'Auftrag', level: 'ok', detail: 'Kein Druck läuft.' });
  const fil = s.filaments ?? [];
  if (!fil.length) items.push({ title: 'Eingelegtes Filament', level: 'unknown', detail: 'Der Drucker meldet keine Köpfe/Fächer.' });
  else if (!fil.some((f) => f.present)) items.push({ title: 'Eingelegtes Filament', level: 'problem', detail: 'Alle melden leer.' });
  else {
    const empty = fil.map((f, i) => (f.present ? null : i + 1)).filter(Boolean);
    items.push({ title: 'Eingelegtes Filament', level: 'ok', detail: empty.length ? `Leer: Kopf ${empty.join(', ')}.` : 'Alle belegt.' });
  }
  const a = s.activeTool;
  if (a != null && fil[a]) {
    items.push(fil[a].present
      ? { title: `Aktiver Kopf ${a + 1}`, level: 'ok', detail: fil[a].displayName || fil[a].type || '–' }
      : { title: `Aktiver Kopf ${a + 1}`, level: 'problem', detail: `Der Drucker arbeitet mit Kopf ${a + 1}, der meldet aber leer.` });
  }
  const hum = (s.ace?.units ?? []).filter((u) => u.connected && u.humidity != null).map((u) => u.humidity);
  if (hum.length) {
    const hmax = Math.max(...hum);
    items.push({ title: 'Feuchte im ACE', level: hmax > 40 ? 'warning' : 'ok',
      detail: hmax > 50 ? `${Math.round(hmax)} % – feuchtes Filament wird spröde und reißt. Trocknen empfohlen.`
        : hmax > 40 ? `${Math.round(hmax)} % – grenzwertig, besonders für PETG.` : `${Math.round(hmax)} %` });
  }
  const t = s.tools?.[a ?? 0];
  if (t) {
    items.push(t.target > 0 && t.temperature < t.target - 15
      ? { title: 'Düse', level: 'warning', detail: `Heizt noch: ${Math.round(t.temperature)} von ${Math.round(t.target)} °C.` }
      : t.target <= 0 && t.temperature < 150 ? { title: 'Düse', level: 'unknown', detail: `Kalt (${Math.round(t.temperature)} °C) – zum Vorschieben erst aufheizen.` }
        : { title: 'Düse', level: 'ok', detail: `${Math.round(t.temperature)} °C – heiß genug zum Vorschieben.` });
  }
  const overall = items.reduce((m, x) => (RANK[x.level] > RANK[m] ? x.level : m), 'ok');
  return { items, overall };
}

// On the printer page while a print stands because of filament (or when the user opens it from the problem helper).
export function filamentCheckPanel(printer, st, { force = false } = {}) {
  const s = st?.status;
  if (!s) return null;
  const relevant = (s.state === 'paused' || s.state === 'error') && isFilamentMessage([s.stateMessage, st.pauseReason].join(' '));
  if (!relevant && !force) return null;
  const { items, overall } = evaluate(st);
  const head = { ok: 'Alles in Ordnung.', unknown: 'Einiges lässt sich nicht erkennen – die Schritte unten von Hand prüfen.',
    warning: 'Auffälligkeiten – die Schritte unten helfen.', problem: 'Problem gefunden – bitte die Schritte unten durchgehen.' }[overall];
  return ui.panel('Filament prüfen', 'shield-check', [
    h('p', { class: ['t-subheadline', LEVEL[overall][0]] }, head),
    ...items.map((x) => h('div', { class: 'fc-row' }, icon(LEVEL[x.level][1], LEVEL[x.level][0]),
      h('div', { class: 'grow' }, h('div', { class: 't-subheadline w600' }, x.title), h('div', { class: 't-footnote secondary' }, x.detail)))),
    h('div', { class: 'subtitle' }, icon('steps'), h('span', null, 'Schritt für Schritt')),
    h('ol', { class: 'fc-steps t-footnote' }, STEPS.map((x) => h('li', null, x))),
    h('div', null, ui.plain('Filament & Kalibrierung öffnen', { cls: 't-footnote', iconName: 'hexgrid', onClick: () => { location.hash = `#/drucker/${printer.id}/wartung`; } })),
  ]);
}
