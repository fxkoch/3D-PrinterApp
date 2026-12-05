// Printer detail: "Filament bedienen" (load / unload heads from the ACE, push / pull by hand, ACE dryer) and
// "Automatisch kalibrieren" (U1: nozzle offsets, bed mesh, pressure advance per head, resonance) – the app's
// FilamentControlView and calibration, server side in machine_ops.py. Every action asks first: the nozzle gets hot.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import * as act from '../actions.js';
import { changed } from '../store.js';

const MIN_NOZZLE = 170;
const heatFor = (type) => {
  const t = (type || 'PLA').toUpperCase();
  if (t.startsWith('PETG')) return 240;
  if (t.startsWith('ABS') || t.startsWith('ASA')) return 250;
  if (t.startsWith('PA') || t.startsWith('PC')) return 265;
  if (t.startsWith('TPU')) return 225;
  return 215;
};
const heads = new Map();   // printerId -> chosen head

async function ask(title, message, label, destructive = false) {
  return ui.alertDialog({ title, message, buttons: [{ label: 'Abbrechen', value: false, cancel: true }, { label, value: true, primary: !destructive, destructive }] });
}

const ACE_NOTE = 'Der Drucker heizt die Düse selbst auf, zieht altes Filament zurück und führt das neue durch den Schlauch. Das dauert einige Minuten. Düse und Bett nicht anfassen.';

export function filamentPanel(printer, st) {
  const caps = st.capabilities?.filament;
  const s = st.status;
  if (!caps || !s) return null;
  const busy = act.isBusy(printer.id);
  const printing = s.isActive || s.state === 'printing' || s.state === 'paused';
  const locked = busy || printing || s.ace?.swapInProgress;
  const content = [];
  if (printing) content.push(h('p', { class: 't-footnote c-orange' }, icon('lock'), ' Während eines Drucks ist das Filament gesperrt. Bei leerer Spule füllt multiACE (Quad Replenish) selbst aus einem anderen Fach nach.'));

  if (caps.aceLoad) {
    const n = Math.max(1, Math.min(4, s.tools?.length || 4));
    const head = Math.min(heads.get(printer.id) ?? (s.activeTool ?? 0), n - 1);
    const label = (k) => {
      const hs = s.ace?.headSlots?.[k];
      return `${k + 1}${hs?.present ? ` ${hs.material || ''}` : ''}`.trim();
    };
    content.push(h('div', { class: 'subtitle' }, icon('hexgrid'), h('span', null, 'Druckkopf aus dem ACE')),
      ui.segmented(Array.from({ length: n }, (_, k) => ({ value: k, label: label(k) })), head, (v) => { heads.set(printer.id, v); changed(); }, { label: 'Druckkopf' }),
      h('div', { class: 'btn-wrap' },
        ui.button(`Kopf ${head + 1} laden`, { iconName: 'doc-down', prominent: true, size: 'sub', disabled: locked, onClick: async () => {
          if (await ask(`Kopf ${head + 1} laden?`, ACE_NOTE, 'Laden')) act.command(printer, { command: 'loadHead', head }, `Kopf ${head + 1} laden`);
        } }),
        ui.button(`Kopf ${head + 1} entladen`, { iconName: 'doc-up', size: 'sub', disabled: locked, onClick: async () => {
          if (await ask(`Kopf ${head + 1} entladen?`, 'Das Filament wird zurück in den ACE gezogen. Der Drucker heizt dabei selbst.', 'Entladen', true)) act.command(printer, { command: 'unloadHead', head }, `Kopf ${head + 1} entladen`);
        } })),
      h('p', { class: 't-caption secondary' }, 'Neue Rolle mitten im Druck: Druck pausieren ist nicht nötig – Spule in ein freies ACE-Fach mit gleichem Material legen, multiACE übernimmt beim Leerlaufen. Danach misst „Automatisch kalibrieren → Pressure Advance“ das neue Filament ein.'));
  }

  if (caps.extrude) {
    const head = s.activeTool ?? 0;
    const temp = s.tools?.[head]?.temperature ?? 0;
    const cold = temp < MIN_NOZZLE;
    const type = s.ace?.headSlots?.[head]?.material || s.filaments?.find((f) => f.present)?.type;
    const heat = heatFor(type);
    if (content.length) content.push(ui.divider());
    content.push(h('div', { class: 'subtitle' }, icon('chev-ud'), h('span', null, `Von Hand bewegen (Kopf ${head + 1})`)),
      h('p', { class: ['t-footnote', cold ? 'c-orange' : 'c-green'] }, `Düse: ${Math.round(temp)} °C – ${cold ? 'zu kalt, erst aufheizen.' : 'heiß genug.'}`));
    if (cold) {
      content.push(h('div', null, ui.plain(`Düse auf ${heat} °C heizen …`, { iconName: 'flame', disabled: locked, onClick: async () => {
        if (await ask(`Düse von Kopf ${head + 1} auf ${heat} °C heizen?`, 'Die Düse wird heiß. Nichts anfassen.', 'Heizen')) act.command(printer, { command: 'setTemperature', heater: 'tool', tool: head, target: heat });
      } })));
    }
    const move = (mm) => async () => {
      const verb = mm > 0 ? 'vorschieben' : 'zurückziehen';
      if (await ask(`${Math.abs(mm)} mm ${verb}?`, 'Der Extruder bewegt das Filament bei heißer Düse. Nicht in die Düse fassen.', `${Math.abs(mm)} mm ${verb}`)) {
        act.command(printer, { command: 'extrude', millimetres: mm }, 'Filament bewegen');
      }
    };
    content.push(h('div', { class: 'btn-wrap' },
      [10, -10, 50, -50].map((mm) => ui.button(`${Math.abs(mm)} mm ${mm > 0 ? 'vor' : 'zurück'}`, { size: 'sub', tone: 'gray', disabled: locked || cold, onClick: move(mm) }))));
  }

  if (caps.aceDry && s.ace?.units?.length) {
    content.push(ui.divider(), h('div', { class: 'subtitle' }, icon('sun'), h('span', null, 'Trocknen')));
    for (const u of s.ace.units.filter((x) => x.connected)) {
      const top = ['v2', 'ace2k'].includes((u.kind || '').toLowerCase()) ? 65 : 55;
      content.push(h('div', { class: 'row-toggle' }, h('span', null, `${u.model} ${u.index + 1}`, u.drying ? h('span', { class: 't-caption secondary' }, ` · ${Math.round(u.dryingTarget ?? 0)} °C, noch ${Math.round(u.dryingRemainingMinutes ?? 0)} min`) : null),
        u.drying
          ? ui.button('Aus', { size: 'sub', tone: 'gray', disabled: busy, onClick: () => act.command(printer, { command: 'aceDry', unit: u.index, on: false }, 'Trocknen aus') })
          : ui.button('4 h trocknen', { size: 'sub', tone: 'gray', disabled: busy || printing, onClick: async () => {
            const t = Math.min(45, top);
            if (await ask(`${u.model} ${u.index + 1} trocknen?`, `${t} °C für 4 Stunden (PLA/PETG). Die Box wird warm.`, 'Trocknen')) act.command(printer, { command: 'aceDry', unit: u.index, on: true, temperature: t, minutes: 240 }, 'Trocknen');
          } })));
    }
  }
  return content.length ? ui.panel('Filament bedienen', 'hexgrid', content) : null;
}

export function calibrationPanel(printer, st) {
  const s = st.status;
  if (!s || !st.capabilities?.autoCalibrate) return null;
  const steps = st.capabilities.calibrationSteps ?? [];
  const busy = act.isBusy(printer.id);
  const blocked = busy || s.isActive || s.state === 'printing' || s.state === 'paused';
  return ui.panel('Automatisch kalibrieren', 'gauge', [
    h('p', { class: 't-footnote secondary' }, 'Der Drucker misst selbst – ohne Testdrucke, ohne Ablesen: Düsenversatz der vier Köpfe (ohne Druckplatte, eigener Lauf), Druckbett, Pressure Advance je geladenem Kopf und auf Wunsch die Resonanz. Die Werte speichert er für alle folgenden Drucke.'),
    ui.button('Kalibrierung starten …', { iconName: 'gauge', prominent: true, wide: true, disabled: blocked, onClick: () => startCalibration(printer, steps) }),
  ]);
}

async function startCalibration(printer, steps) {
  // Nozzle offsets need the build plate removed, everything else needs it on: one or the other per run.
  const chosen = new Set(steps.filter((x) => x.id !== 'shaper' && x.id !== 'offsets').map((x) => x.id));
  let bed = 55;
  const ok = await ui.alertDialog({
    title: 'Automatisch kalibrieren',
    message: 'Düsen sauber? Der Drucker fährt, heizt Bett und Düsen und braucht je nach Auswahl 20–60 Minuten. Am Ende schaltet MakerSlice die Heizungen aus.',
    build: (ctx) => {
      const clash = () => chosen.has('offsets') && (chosen.has('mesh') || chosen.has('pa'));
      const note = h('p', { class: 't-caption c-orange' });
      const sync = () => {
        ctx.buttons.start.disabled = chosen.size === 0 || clash();
        note.textContent = clash() ? 'Düsenversatz misst der U1 ohne Druckplatte, Bett und Pressure Advance mit Platte – bitte getrennt starten.'
          : chosen.has('offsets') ? 'Vorher die Druckplatte abnehmen und die Düsen sauber machen.' : 'Druckplatte auflegen.';
      };
      queueMicrotask(sync);
      return [
        ...steps.map((x) => h('label', { class: 'row-toggle' }, h('span', null, x.name),
          ui.toggle({ checked: chosen.has(x.id), label: x.name, onChange: (v) => { if (v) chosen.add(x.id); else chosen.delete(x.id); sync(); } }))),
        note,
        h('p', { class: 't-caption secondary' }, 'Bett beim Vermessen'),
        pick([{ value: 55, label: 'PLA 55°' }, { value: 70, label: 'PETG 70°' }, { value: 100, label: 'ASA 100°' }], bed, (v) => { bed = v; }),
      ];
    },
    buttons: [{ label: 'Abbrechen', value: false, cancel: true }, { label: 'Starten', value: true, primary: true, key: 'start' }],
  });
  if (!ok || !chosen.size) return;
  const done = await act.command(printer, { command: 'calibrate', steps: [...chosen], bedTemperature: bed, confirm: true }, 'Kalibrieren');
  if (done) ui.toast('Kalibrierung läuft – der Fortschritt steht oben auf der Druckerseite.', 4000);
}

// Segmented control that keeps its own state (inside a dialog nothing re-renders).
function pick(options, value, onPick) {
  const el = ui.segmented(options, value, () => {}, { label: 'Betttemperatur' });
  [...el.children].forEach((b, i) => {
    b.onclick = () => {
      [...el.children].forEach((x, k) => x.setAttribute('aria-pressed', String(k === i)));
      onPick(options[i].value);
    };
  });
  return el;
}
