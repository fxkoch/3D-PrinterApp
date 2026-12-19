// Printer commands (API.md 5) with the confirmations of DESIGN.md 4 and the temperature dialog (3.8).

import { h } from './dom.js';
import * as ui from './ui.js';
import { get, post } from './api.js';
import { store, putState, changed } from './store.js';
import { tempPair } from './format.js';
import { cheapPreview, planAfterUpload, planBody } from './cheapstart.js';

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

// Kamera-Wächter (API.md 18.4): does the camera still see the last print on the plate? Idle printers with a snapshot
// camera only; no answer within 12 s or an error is no warning.
export function plateCheck(printer) {
  const st = store.states[printer.id];
  if (!store.session.features?.alerts || st?.capabilities?.camera !== 'snapshot' || !st?.online || st?.status?.isActive) return Promise.resolve([]);
  return Promise.race([get(`/api/printers/${printer.id}/plateCheck`).then((r) => r?.warnings ?? [], () => []),
    new Promise((ok) => setTimeout(() => ok([]), 12000))]);
}

export async function confirmStartFile(printer, file) {
  // Objects on top of each other (glow lettering arranged onto one spot, 2026-12-12): stop before heating up.
  let warn = [], cal = [], r = null;
  const plateAsk = plateCheck(printer);
  // „Stromgünstig“ (API.md 24.1) asked at the same time: start and end for the default finish (the next 7:30 …)
  const previewAsk = post(`/api/printers/${printer.id}/startPlan/preview`, { path: file.path }).catch(() => null);
  try {
    r = await get(`/api/printers/${printer.id}/files/check?path=${encodeURIComponent(file.path)}`);
    warn = r.objectWarnings ?? []; cal = [...(r.calibrationWarnings ?? []), ...(r.preflightWarnings ?? [])];   // + Vorab-Check
  } catch { /* no check */ }
  const plate = await plateAsk;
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
  if (warn.length || cal.length || plate.length) {
    const go = await ui.alertDialog({
      title: warn.length ? 'Objekte liegen übereinander' : plate.length ? 'Platte noch belegt?' : 'Vor dem Druck prüfen',
      build: () => h('div', { class: 'stack-s' }, warn.map((w) => h('p', { class: 't-footnote c-red' }, w)),
        plate.map((w) => h('p', { class: 't-footnote c-red' }, w)), cal.map((w) => h('p', { class: 't-footnote c-orange' }, w))),
      buttons: [{ label: 'Nicht drucken', value: false, cancel: true, primary: true }, { label: 'Trotzdem drucken', value: true, destructive: true }],
    });
    if (!go) return;
  }
  // "Druckkosten ≈ …" and below it "Selbstkosten ≈ … · Preisvorschlag ≈ …" (tap: the way there), API.md 5.6
  const cost = ui.printCostInfo(r?.printCost, { cls: 't-footnote secondary', remember: false });
  // „Stromgünstig – fertig bis ca. …“ (API.md 24.1): only when the hub knows the spot prices and the file's time
  const preview = await Promise.race([previewAsk, new Promise((ok) => setTimeout(() => ok(null), 2500))]);
  let cheap = null;   // cheapPreview (cheapstart.js) once the dialog is built
  const cheapBlock = (ctx) => {
    const line = h('p', { class: 't-caption secondary', 'aria-live': 'polite' });
    const msg = () => line.closest('.alert')?.querySelector('.msg');
    cheap = cheapPreview({
      time: preview?.finishByText || '07:30',
      ask: (finishBy) => post(`/api/printers/${printer.id}/startPlan/preview`, { path: file.path, finishBy }),
      view: {
        busy: (on) => { ctx.buttons.go.disabled = on; },
        line: (text) => { line.textContent = text; },
        shown: (p) => {
          const plan = p?.mode === 'plan';
          ctx.buttons.go.textContent = plan ? 'Einplanen' : 'Drucken';
          const m = msg();
          if (m) m.textContent = plan ? PLAN_TEXT : NOW_TEXT;
        },
      },
    });
    return h('div', { class: 'stack-s' },
      cheapRow({ time: cheap.state.time, onTime: (t) => cheap.setTime(t), onToggle: (v) => cheap.setOn(v) }), line);
  };
  const extras = cost || pickable || preview?.available;
  const ok = await ui.alertDialog({
    title: `„${file.name}“ drucken?`,
    message: NOW_TEXT,
    build: extras ? (ctx) => [cost, pickable && h('div', { class: 'stack-s' }, h('p', { class: 't-caption secondary' }, 'Mit welcher Spule drucken?'),
      choices.map((c) => h('div', { class: 'prow tight' },
        h('span', { class: 't-footnote grow' }, `Kopf ${c.i + 1} der Datei · ${c.mat} · ${Math.round(c.g)} g`),
        h('select', { 'aria-label': `Spule für Kopf ${c.i + 1}`, onchange: (e) => { headMap[c.i] = Number(e.target.value); } },
          c.opts.map((k) => h('option', { value: String(k), selected: k === headMap[c.i] }, `Spule ${k + 1} · ${loaded[k]?.displayName || loaded[k]?.type}`)))))),
    preview?.available && cheapBlock(ctx)] : undefined,
    buttons: [{ label: 'Abbrechen', value: false, cancel: true }, { label: 'Drucken', key: 'go', value: true, primary: true }],
  });
  const changedMap = headMap.some((k, i) => k !== i);
  if (!ok) return;
  if (cheap?.state.on) {
    // the hub decides again: a plan at the cheapest time, or – nothing to save – the normal start right now
    // expectAt: what the dialog showed – the hub asks again instead of starting now when the plan changed meanwhile
    const done = await command(printer, planBody({ path: file.path, finishBy: cheap.state.time, plan: cheap.state.plan,
      headMap: changedMap ? headMap : null }), 'Drucken');
    if (done) toastPlanned(printer);
    return;
  }
  await command(printer, { command: 'startFile', path: file.path, confirm: true, ...(changedMap ? { headMap } : {}) });
}

const NOW_TEXT = 'Der Drucker heizt auf und beginnt sofort. Ist die Druckplatte leer und sauber?';
const PLAN_TEXT = 'Der Drucker startet dann von selbst. Ist die Druckplatte leer und sauber – und bleibt sie es bis dahin?';

function toastPlanned(printer) {
  const planned = (store.states[printer.id]?.plans ?? []).find((p) => p.kind === 'start');
  if (planned) ui.toast(planned.text.replace(/^Druck „[^“]*“: /, 'Geplant: '), 3500);
}

// „Stromgünstig – fertig bis ca. [07:30] [Schalter]“ (API.md 24.1) – the start dialog and „Hochladen und drucken“.
function cheapRow({ time, onTime, onToggle }) {
  return h('div', { class: 'row-toggle' }, h('span', { class: 't-footnote' }, 'Stromgünstig – fertig bis ca.'),
    h('input', { type: 'time', value: time, class: 'pm-time', 'data-nofocus': '', 'aria-label': 'fertig bis ca.',
      onchange: (e) => { if (e.target.value) onTime(e.target.value); } }),
    ui.toggle({ checked: false, label: 'Stromgünstig drucken', onChange: onToggle }));
}

// The switch can be offered when the hub has prices (PrinterState.power: spot or Tibber) and starts files on this printer.
export const cheapOffered = (st) => !!(st?.power && (st.power.now != null || st.power.nowTotal != null || st.power.cheapest) && st?.capabilities?.files);

// „Hochladen und drucken“ (send.js, API.md 24.1): the same switch. The file is not on the printer yet, so the start is
// worked out after the upload (uploadPlanned). On: the button says „Hochladen und einplanen“, the file goes up with
// mode "upload" only. state: {on, time} – read by the caller after the dialog. go: key of the print button.
export function uploadCheapBlock(ctx, state, { go, nowLabel, nowText }) {
  const line = h('p', { class: 't-caption secondary', 'aria-live': 'polite' });
  const sync = () => {
    const m = line.closest('.alert')?.querySelector('.msg');
    ctx.buttons[go].textContent = state.on ? 'Hochladen und einplanen' : nowLabel;
    if (m) m.textContent = state.on ? PLAN_TEXT : nowText;
    line.textContent = state.on ? `Nach dem Hochladen sucht MakerSlice den günstigsten Start, fertig bis ca. ${state.time}. Ohne Ersparnis wird nichts gestartet – die Datei bleibt dann auf dem Drucker.` : '';
  };
  return h('div', { class: 'stack-s' },
    cheapRow({ time: state.time, onTime: (t) => { state.time = t; sync(); }, onToggle: (v) => { state.on = v; sync(); } }), line);
}

// After „Hochladen und einplanen“: the file `path` is on the printer – preview with its estimate, plan exactly that
// start (expectAt). Anything that goes wrong is shown; the file stays on the printer and nothing starts right away.
export async function uploadPlanned(printer, path, { finishBy, headMap }) {
  try {
    const r = await planAfterUpload({
      path, finishBy, headMap,
      ask: (p, fb) => post(`/api/printers/${printer.id}/startPlan/preview`, { path: p, finishBy: fb }),
      send: async (body) => {
        const res = await post(`/api/printers/${printer.id}/command`, body);   // errors (409 plan_changed …): below
        if (res?.state) putState(res.state);
        return true;
      },
    });
    if (r.planned) toastPlanned(printer);
    else if (r.text) await ui.showError('Nicht eingeplant', r.text);
  } catch (err) {
    await ui.showError(err.title || 'Einplanen fehlgeschlagen', `${err.message} Die Datei liegt auf dem Drucker.`);
  }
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
