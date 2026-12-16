// Printer commands (API.md 5) with the confirmations of DESIGN.md 4 and the temperature dialog (3.8).

import { h } from './dom.js';
import * as ui from './ui.js';
import { get, post } from './api.js';
import { store, putState, changed } from './store.js';
import { tempPair } from './format.js';

const pending = {};   // printerId -> verb of a command sent from this page

export const busyName = (printerId) => store.states[printerId]?.busy || pending[printerId] || null;
export const isBusy = (printerId) => !!busyName(printerId);

const VERBS = {
  pause: 'Pausieren', resume: 'Fortsetzen', cancel: 'Abbrechen', heatersOff: 'Heizungen aus', preheat: 'Vorheizen',
  light: 'Licht schalten', speedMode: 'Tempo ändern', speedPercent: 'Tempo ändern', startFile: 'Drucken',
};

export async function command(printer, body, verbOverride) {
  const verb = verbOverride || (body.command === 'setTemperature' ? (body.heater === 'bed' ? 'Bett heizen' : 'Düse heizen') : VERBS[body.command]);
  if (pending[printer.id]) return false;
  pending[printer.id] = verb;
  changed();
  try {
    const res = await post(`/api/printers/${printer.id}/command`, body);
    if (res?.state) putState(res.state);
    return true;
  } catch (err) {
    await ui.showError(err.title || `${verb} fehlgeschlagen`, err.message);
    return false;
  } finally {
    delete pending[printer.id];
    changed();
  }
}

export async function refresh(printer) {
  try {
    const res = await post(`/api/printers/${printer.id}/refresh`);
    if (res?.state) putState(res.state);
  } catch (err) {
    await ui.showError('Verbinden fehlgeschlagen', err.message);
  }
}

export async function confirmCancel(printer) {
  const ok = await ui.actionSheet({ title: 'Druck wirklich abbrechen?', actions: [{ label: 'Druck abbrechen', value: true, destructive: true }] });
  if (ok) await command(printer, { command: 'cancel', confirm: true });
}

// "Stopp" for a calibration, an ACE load or a macro outside a print (server: hub.stop – emergency stop + restart).
export async function confirmStop(printer) {
  const ok = await ui.actionSheet({
    title: 'Sofort stoppen?',
    message: 'Not-Aus: Motoren und Heizungen gehen sofort aus, danach startet die Drucker-Software neu (etwa 30 Sekunden). Eine laufende Kalibrierung wird nicht gespeichert.',
    actions: [{ label: 'Stoppen', value: true, destructive: true }],
  });
  if (ok) await command(printer, { command: 'stop', confirm: true }, 'Stoppen');
}

export async function confirmHeatersOff(printer) {
  const ok = await ui.actionSheet({ title: 'Alle Heizungen ausschalten?', actions: [{ label: 'Ausschalten', value: true, destructive: true }] });
  if (ok) await command(printer, { command: 'heatersOff', confirm: true });
}

export async function confirmStartFile(printer, file) {
  // Objects on top of each other (glow lettering arranged onto one spot, 2026-12-12): stop before heating up.
  let warn = [], cal = [], r = null;
  try {
    r = await get(`/api/printers/${printer.id}/files/check?path=${encodeURIComponent(file.path)}`);
    warn = r.objectWarnings ?? []; cal = [...(r.calibrationWarnings ?? []), ...(r.preflightWarnings ?? [])];   // + Vorab-Check
  } catch { /* no check */ }
  // Spool per head of the file (U1): same material, the file's own head preselected.
  const headMap = [0, 1, 2, 3];
  const loaded = store.states[printer.id]?.status?.filaments ?? [];
  const fam = (t) => (/^(PETG|PLA|ASA|ABS|TPU|PA|PC)/i.exec(String(t ?? '').trim())?.[1] ?? String(t ?? '')).toUpperCase();
  const choices = printer.model === 'snapmakerU1' && r?.filamentNeeds && r?.fileMaterials
    ? r.filamentNeeds.map((g, i) => ({ i, g, mat: r.fileMaterials[i],
      opts: loaded.map((f, k) => (f?.present && fam(f.type) === fam(r.fileMaterials[i]) ? k : null)).filter((k) => k != null) }))
      .filter((c) => c.g > 0 && c.opts.length > 0)
    : [];
  for (const c of choices) if (!c.opts.includes(c.i)) headMap[c.i] = c.opts[0];
  const pickable = choices.some((c) => c.opts.length > 1);
  if (warn.length || cal.length) {
    const go = await ui.alertDialog({
      title: warn.length ? 'Objekte liegen übereinander' : 'Vor dem Druck prüfen',
      build: () => h('div', { class: 'stack-s' }, warn.map((w) => h('p', { class: 't-footnote c-red' }, w)),
        cal.map((w) => h('p', { class: 't-footnote c-orange' }, w))),
      buttons: [{ label: 'Nicht drucken', value: false, cancel: true, primary: true }, { label: 'Trotzdem drucken', value: true, destructive: true }],
    });
    if (!go) return;
  }
  // "Druckkosten ≈ …" and below it "Selbstkosten ≈ … · Preisvorschlag ≈ …" (tap: the way there), API.md 5.6
  const cost = ui.printCostInfo(r?.printCost, { cls: 't-footnote secondary', remember: false });
  const ok = await ui.alertDialog({
    title: `„${file.name}“ drucken?`,
    message: 'Der Drucker heizt auf und beginnt sofort. Ist die Druckplatte leer und sauber?',
    build: cost || pickable ? () => [cost, pickable && h('div', { class: 'stack-s' }, h('p', { class: 't-caption secondary' }, 'Mit welcher Spule drucken?'),
      choices.map((c) => h('div', { class: 'prow tight' },
        h('span', { class: 't-footnote grow' }, `Kopf ${c.i + 1} der Datei · ${c.mat} · ${Math.round(c.g)} g`),
        h('select', { 'aria-label': `Spule für Kopf ${c.i + 1}`, onchange: (e) => { headMap[c.i] = Number(e.target.value); } },
          c.opts.map((k) => h('option', { value: String(k), selected: k === headMap[c.i] }, `Spule ${k + 1} · ${loaded[k]?.displayName || loaded[k]?.type}`))))))] : undefined,
    buttons: [{ label: 'Abbrechen', value: false, cancel: true }, { label: 'Drucken', value: true, primary: true }],
  });
  const changedMap = headMap.some((k, i) => k !== i);
  if (ok) await command(printer, { command: 'startFile', path: file.path, confirm: true, ...(changedMap ? { headMap } : {}) });
}

const toolLabel = (i, count) => (count > 1 ? `Düse T${i + 1}` : 'Düse');

// "Temperatur ändern" → "Welche Heizung?"
export async function chooseHeater(printer) {
  const s = store.states[printer.id]?.status;
  if (!s) return;
  const tools = s.tools ?? [];
  const actions = tools.map((t, i) => ({ label: `${toolLabel(i, tools.length)} · ${tempPair(t)}`, value: { heater: 'tool', tool: i } }));
  if (s.bed) actions.push({ label: `Bett · ${tempPair(s.bed)}`, value: { heater: 'bed' } });
  if (!s.isActive) actions.push({ label: 'Alle Heizungen aus', value: 'off', destructive: true });
  const pick = await ui.actionSheet({ title: 'Welche Heizung?', actions });
  if (pick === 'off') return confirmHeatersOff(printer);
  if (pick) return temperatureDialog(printer, pick);
}

export async function temperatureDialog(printer, { heater, tool = 0 }) {
  const s = store.states[printer.id]?.status;
  const limits = store.session.limits.temperature[heater];
  const active = !!s?.isActive;
  const min = active ? limits.minWhilePrinting : limits.min;
  const max = limits.max;
  const name = heater === 'bed' ? 'Bett' : toolLabel(tool, s?.tools?.length ?? 1);
  const presets = store.session.preheat.map((p) => ({ label: `${p.material} ${heater === 'bed' ? p.bed : p.tool}`, value: heater === 'bed' ? p.bed : p.tool }));
  let input;
  const target = await ui.alertDialog({
    title: `${name} heizen`,
    message: active
      ? 'Es läuft ein Druck: Eine falsche Temperatur kann ihn verderben. Ausschalten ist hier nicht möglich – dafür den Druck abbrechen.'
      : 'Der Drucker heizt sofort auf das Ziel. Nichts Brennbares in der Nähe lassen.',
    messageRed: active,
    buttons: [
      { label: 'Heizen', key: 'heat', value: 'heat', primary: true, disabled: true },
      ...(active ? [] : [{ label: 'Aus', value: 'off' }]),
      { label: 'Abbrechen', value: null, cancel: true },
    ],
    build(ctx) {
      const valid = () => {
        const v = input.value.trim();
        if (!/^\d{1,3}$/.test(v)) return null;
        const n = Number(v);
        return n >= min && n <= max ? n : null;
      };
      const sync = () => {
        const n = valid();
        const btn = ctx.buttons.heat;
        btn.disabled = n == null;
        btn.textContent = n === 0 ? 'Ausschalten' : 'Heizen';
      };
      input = h('input', {
        class: 'num-input', type: 'text', inputmode: 'numeric', pattern: '[0-9]*', maxlength: '3', placeholder: 'Ziel in °C',
        'aria-label': 'Ziel in °C', autocomplete: 'off',
        oninput: () => { input.value = input.value.replace(/\D/g, '').slice(0, 3); sync(); },
        onkeydown: (e) => { if (e.key === 'Enter' && valid() != null) ctx.close('heat'); },
      });
      ctx.valid = valid;
      queueMicrotask(sync);
      return [
        input,
        h('p', { class: 't-caption secondary' }, `Erlaubt: ${min}–${max} °C`),
        h('div', { class: 'btn-wrap' }, presets.map((p) => ui.button(p.label, { size: 'foot', onClick: () => { input.value = String(p.value); sync(); } }))),
      ];
    },
  });
  if (target == null) return;
  const value = target === 'off' ? 0 : Number(input.value.trim());
  const body = { command: 'setTemperature', heater, target: value };
  if (heater === 'tool') body.tool = tool;
  await command(printer, body);
}

export async function preheatMenu(printer) {
  const actions = store.session.preheat.map((p) => ({ label: `${p.material}: ${p.tool}° / ${p.bed}°`, value: p.material }));
  actions.push({ label: 'Abkühlen', value: 'cool', destructive: true });
  const pick = await ui.actionSheet({ title: 'Vorheizen', actions });
  if (pick === 'cool') return confirmHeatersOff(printer);
  if (pick) await command(printer, { command: 'preheat', material: pick });
}
