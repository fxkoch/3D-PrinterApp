// Printer detail (DESIGN.md 3.2): head, offline panel, job + recovery card + controls, live button, 3D preview (3.20)
// and live-stream sharing (3.18), temperatures, material, device (+ speed panel 3.7), print files and sending (3.5),
// Bambu hint, link block.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import * as fmt from '../format.js';
import { store, prefs, modelById, loadFiles, changed } from '../store.js';
import * as act from '../actions.js';
import { pickAndSend, sendCard, isSending } from '../send.js';
import { previewPanel } from './preview.js';
import { objectsPanel } from './objects.js';
import { historyPanel } from './history.js';
import { troubleshootPanel } from './troubleshoot.js';
import { filamentCheckPanel } from './filamentcheck.js';
import { sharePanel } from './share.js';
import { hasCare, careTodo, spoolLeft, spoolHeads, singleSpool } from './machine.js';
import { pickFilament, filamentName } from './filamentpick.js';

const CONTROL_STATES = ['printing', 'paused', 'error'];
const expandedFiles = new Set();

export function detailBody(printer) {
  const st = store.states[printer.id];
  const parts = [head(printer, st)];
  if (!st || (st.connecting && !st.status && !st.error)) {
    parts.push(ui.spinner('Verbinde …', 'pad'));
    return h('div', { class: 'stack' }, parts);
  }
  const offline = !st.online && st.error;
  if (offline || !st.status) {
    parts.push(offlinePanel(printer, st));
  } else {
    parts.push(jobPanel(printer, st));
    parts.push(filamentCheckPanel(printer, st));   // only while a print stands because of filament
    parts.push(ui.button('Live-Ansicht mit Kamera', { iconName: 'video', prominent: true, wide: true, onClick: () => { location.hash = `#/drucker/${printer.id}/live`; } }));
    parts.push(slot(previewPanel, printer, st));
    parts.push(slot(objectsPanel, printer, st));
    parts.push(slot(sharePanel, printer, st));
    parts.push(temperaturePanel(printer, st));
    parts.push(materialPanel(printer, st));
    parts.push(devicePanel(printer, st));
    parts.push(filesPanel(printer, st));
    parts.push(historyPanel(printer, st));
    parts.push(troubleshootPanel(printer, st));
  }
  if (printer.kind === 'bambuLAN' && st.status?.needsAuthorization === true) {
    parts.push(ui.panel('Bambu-Freigabe aktiv', 'lock', h('p', { class: 't-footnote secondary' },
      'Dieser Drucker nimmt Befehle von MakerSlice erst an, wenn am Drucker der Entwicklermodus eingeschaltet ist (Einstellungen → WLAN → LAN-Modus, dann „Entwicklermodus“). Bis dahin zeigt die Seite den Status und schaltet das Licht.')));
  }
  parts.push(h('div', { class: 'linkblock' },
    hasCare(printer, st) && h('a', { class: 'linkrow', href: `#/drucker/${printer.id}/wartung` }, icon('gauge'), h('span', { class: 'grow' }, 'Filament & Kalibrierung'),
      careTodo(printer, st) > 0 && h('span', { class: 'badge-count' }, `${careTodo(printer, st)} zu tun`), icon('chev-r', 'chev')),
    h('a', { class: 'linkrow', href: `#/drucker/${printer.id}/protokoll` }, icon('list-rect'), h('span', null, 'Protokoll & Fehler'), icon('chev-r', 'chev'))));
  return h('div', { class: 'stack' }, parts);
}

// A part's panel must never break the detail page.
function slot(fn, printer, st) {
  try { return fn(printer, st); } catch (err) { console.error(err); return null; }
}

function head(printer, st) {
  const expert = prefs.expert;
  const fw = st?.status?.firmware;
  return h('div', { class: 'detail-head' },
    h('div', null,
      h('div', { class: 't-headline' }, printer.modelName),
      expert && h('div', { class: 't-caption secondary' }, `${printer.host} · ${printer.kindName}`),
      expert && fw && h('div', { class: 't-caption2 tertiary' }, `Firmware ${fw}`)),
    st?.online ? ui.badge('Online', 'green') : ui.badge('Offline', 'secondary'));
}

function offlinePanel(printer, st) {
  let hint = 'Prüfe, ob der Drucker eingeschaltet und im selben Netz wie netzpi ist.';
  if (printer.kind === 'anycubicLAN') hint = 'Am Kobra S1: Einstellungen → Netzwerk → LAN-Modus einschalten. Der Drucker muss im selben Netz wie netzpi sein.';
  if (printer.kind === 'bambuLAN') {
    const short = modelById(printer.model)?.shortName ?? 'Drucker';
    hint = `Am ${short}: Einstellungen → WLAN → LAN-Modus einschalten und prüfen, dass Seriennummer und Zugangscode (steht dort auch) stimmen. Der Drucker muss im selben Netz wie netzpi sein.`;
  }
  return ui.panel('Nicht erreichbar', 'wifi-excl',
    st.error && h('p', { class: 't-callout secondary' }, st.error),
    h('p', { class: 't-caption secondary' }, hint),
    h('div', null, ui.button('Erneut versuchen', { onClick: () => act.refresh(printer) })),
    // planned actions can be cancelled while the printer is off (planCancel works offline, API.md 23.2)
    (st.plans ?? []).length ? plansContent(printer, { ...st, power: null }, { all: true }) : null);
}

// ---------- job ----------

const VERDICT = { resume: ['green', 'play-circle'], checkFirst: ['orange', 'excl-circle'], discard: ['red', 'xmark-octagon'] };

export function controls(printer, st) {
  const s = st.status;
  if (!CONTROL_STATES.includes(s.state) || s.isIdle) return null;
  const busy = act.isBusy(printer.id);
  const first = s.state === 'printing'
    ? ui.button('Pause', { iconName: 'pause', wide: true, disabled: busy, onClick: () => act.command(printer, { command: 'pause' }) })
    : s.state === 'paused'
      ? ui.button('Fortsetzen', { iconName: 'play', wide: true, disabled: busy, onClick: () => act.command(printer, { command: 'resume' }) })
      : null;
  return h('div', { class: 'btn-row' }, first,
    ui.button('Abbrechen', { iconName: 'stop', tone: 'destructive', wide: true, disabled: busy, onClick: () => act.confirmCancel(printer) }));
}

// What runs on the printer right now; a long command (calibration, ACE load) or a macro outside a print can be stopped.
export function busyLine(printer) {
  const name = act.busyName(printer.id);
  const st = store.states[printer.id];
  const stoppable = Boolean(st?.status && !st.status.isActive && (st.busyLong || st.status.klipperBusy));
  if (!name && !stoppable) return null;
  return h('div', { class: 'busy-line' }, ui.spinnerIcon(), h('span', { class: 'grow' }, `${name || 'Drucker arbeitet'} …`),
    stoppable && ui.button('Stopp', { iconName: 'stop', size: 'sub', tone: 'destructive', onClick: () => act.confirmStop(printer) }));
}

function recoveryCard(printer, s) {
  const r = s.recovery;
  const [tone, iconName] = VERDICT[r.verdict] ?? VERDICT.checkFirst;
  const busy = act.isBusy(printer.id);
  const buttons = [];
  if (r.verdict !== 'discard' && s.state === 'paused') {
    buttons.push(ui.button('Fortsetzen', { iconName: 'play', size: 'foot', disabled: busy, onClick: () => act.command(printer, { command: 'resume' }) }));
  }
  buttons.push(ui.button(r.verdict === 'discard' ? 'Jetzt abbrechen' : 'Abbrechen', {
    iconName: 'stop', size: 'foot', tone: 'destructive', prominent: r.verdict === 'discard', disabled: busy,
    onClick: () => act.confirmCancel(printer),
  }));
  return h('div', { class: `card tone-${tone}` },
    h('div', { class: 'card-title t-headline' }, icon(iconName), h('span', null, r.title)),
    (r.reasons ?? []).map((t) => h('p', { class: 't-footnote secondary' }, t)),
    r.steps?.length ? h('ol', { class: 't-footnote' }, r.steps.map((t, i) => h('li', null, `${i + 1}. ${t}`))) : null,
    h('div', { class: 'btn-wrap' }, buttons));
}

function jobPanel(printer, st) {
  const s = st.status;
  const tone = ui.toneFor(s.state);
  const text = h('div', { class: 'job-text' },
    ui.badge(s.stateText, tone),
    s.fileName && h('div', { class: 't-subheadline clamp2' }, s.fileName),
    s.totalLayers > 0 && h('div', { class: 'line t-caption secondary' }, icon('layers'), h('span', { class: 'num' }, `Schicht ${s.currentLayer ?? 0} / ${s.totalLayers}`)),
    s.remainingSeconds != null && h('div', { class: 'line t-caption secondary' }, icon('clock'), h('span', { class: 'num' }, `noch ${fmt.duration(s.remainingSeconds)}`)),
    s.stateMessage && h('div', { class: 't-caption c-orange' }, s.stateMessage),
    // why it paused – the printer's own console message (e.g. multiACE: filament is being ground)
    st.pauseReason && st.pauseReason !== s.stateMessage && h('div', { class: 't-caption c-orange' }, icon('warn'), ' ', st.pauseReason));
  const idleAfter = s.isIdle && (s.state === 'error' || s.state === 'cancelled');
  return ui.panel('Auftrag', 'printer',
    h('div', { class: 'job' }, ui.ring(s.progress, tone), text),
    s.recovery && recoveryCard(printer, s),
    idleAfter && h('div', { class: 'card tone-orange' }, h('div', { class: 't-footnote line' }, icon('info', 'c-orange'), ' ',
      s.state === 'error' ? 'Der letzte Auftrag ist fehlgeschlagen.' : 'Der letzte Auftrag wurde abgebrochen.')),
    controls(printer, st),
    busyLine(printer),
    startPlans(printer, st));
}

// ---------- temperatures ----------

function temperaturePanel(printer, st) {
  const s = st.status;
  const caps = st.capabilities ?? {};
  const tools = s.tools ?? [];
  // Heads that are cold and switched off are summed up in one line instead of a tile each (U1: 4 heads).
  const idle = (t, i) => tools.length > 1 && !(t.target > 0) && t.temperature < 50 && i !== s.activeTool;
  const cells = tools.map((t, i) => (idle(t, i) ? null : ui.metric('flame', tools.length > 1 ? `Düse T${i + 1}` : 'Düse', fmt.tempPair(t)))).filter(Boolean);
  const off = tools.map((t, i) => (idle(t, i) ? `T${i + 1}` : null)).filter(Boolean);
  if (s.bed) cells.push(ui.metric('square-fill', 'Bett', fmt.tempPair(s.bed)));
  if (s.chamber?.temperature != null) cells.push(ui.metric('cube', 'Kammer', fmt.temp(s.chamber.temperature)));
  const busy = act.isBusy(printer.id);
  const pur = s.purifier;
  return ui.panel('Temperaturen', 'thermo',
    h('div', { class: 'grid3' }, cells),
    off.length > 0 && h('p', { class: 't-caption secondary' }, `${off.join(', ')} aus`),
    pur && h('p', { class: 't-caption secondary' },
      `Haube: ${pur.mode.replace(/ \(.*\)/, '')} · Abluft ${Math.trunc(pur.exhaustPercent ?? 0)} % · Umluft ${Math.trunc(pur.innerPercent ?? 0)} %`,
      pur.filterHours != null && pur.filterHours > 650 ? ` · Filter bald wechseln (${Math.round(pur.filterHours)}/720 h)` : ''),
    caps.temperatures && h('div', { class: 'btn-wrap' },
      ui.plain('Temperatur ändern', { iconName: 'flame', cls: 't-subheadline', disabled: busy, onClick: () => act.chooseHeater(printer) }),
      prefs.expert && !s.isActive && ui.plain('Vorheizen', { iconName: 'flame', cls: 't-subheadline', disabled: busy, onClick: () => act.preheatMenu(printer) })));
}

// ---------- material ----------

function materialTitle(printer, s) {
  if (s.ace) return 'ACE Pro 2 (multiACE)';
  if (printer.model === 'kobraS1' && s.filamentBox) return 'ACE Pro';   // only with the box's data
  if (printer.model === 'bambuP1S') return 'AMS';
  if (printer.model === 'bambuA1') return 'AMS lite';
  return 'Filament';
}

function materialPanel(printer, s0) {
  const s = s0.status;
  const single = singleSpool(printer, s);
  let fil = (s.filaments ?? []).slice(0, 4);
  // Kobra S1 with Rinkhals: Klipper reports no filament – one external spool, chosen and counted here
  if (single && !fil.length) fil = [{ present: true, type: null, color: null, displayName: null }];
  const content = [];
  if (!fil.length) content.push(h('p', { class: 't-caption secondary' }, 'Der Drucker meldet kein Filament.'));
  else {
    // fill level of the roll under each head (counted by MakerSlice, also during the print – machine.js spoolLeft)
    const counts = spoolHeads(printer, s0) > 0;
    const word = single ? 'Spule' : printer.model === 'kobraS1' ? 'Fach' : 'Kopf';
    // the loaded filament per head (server: filaments.py – in step with the touchscreen) can be changed right here
    const editable = (s0.loaded ?? []).length > 0 && !s.isActive && s.state !== 'printing' && s.state !== 'paused';
    let shown = 0;
    content.push(h('div', { class: 'slots' }, fil.map((f, i) => {
      const L = s0.loaded?.[i] ?? null;
      const empty = L ? Boolean(L.empty) : !f.present;
      const selected = s.activeTool === i || s.filamentBox?.activeSlot === i;
      const brand = !empty && L?.vendor && L.vendor !== 'Generic' ? L.vendor : null;
      const label = empty ? 'leer' : L ? (brand ? L.product : (L.material ?? L.product ?? '?')) : (f.type || (single ? 'Filament wählen' : '?'));
      const color = L?.color ?? f.color;
      const left = counts ? spoolLeft(s0, i) : null;
      if (left) shown += 1;
      const tone = left?.empty ? 'c-red' : left?.low ? 'c-orange' : 'secondary';
      const amount = left ? `, ${left.empty ? 'Spule leer' : `noch etwa ${Math.round(left.grams)} g`}` : '';
      const name = empty ? 'leer' : L ? filamentName(L) : (f.displayName || label);
      const kids = [ui.swatch(i + 1, { color, empty, selected, level: left?.pct }),
        brand && h('span', { class: 'slot-brand' }, brand),
        h('span', { class: 'slot-label' }, label),
        left && h('span', { class: ['slot-grams', tone] }, left.empty ? 'leer' : `${Math.round(left.grams)} g`)];
      return editable
        ? h('button', { type: 'button', class: 'slot slot-btn', 'aria-label': `${single ? word : `${word} ${i + 1}`}: ${name}${amount} – antippen zum Ändern`, onclick: () => chooseLoaded(printer, s0, i) }, kids)
        : h('div', { class: 'slot', 'aria-label': `${single ? word : `${word} ${i + 1}`}: ${name}${amount}` }, kids);
    })));
    const notes = [];
    if (editable) {
      notes.push(single ? 'Tippe auf die Spule, um das eingelegte Filament einzutragen – für Füllstand und Kosten (der Drucker selbst erfährt es nicht).'
        : `Tippe auf einen ${word}, um das eingelegte Filament zu ändern – der Drucker übernimmt es.`);
    }
    if (shown) notes.push('Füllung der Kreise = Rest auf der Rolle (läuft beim Drucken mit).');
    if (notes.length) content.push(h('p', { class: 't-caption2 tertiary' }, notes.join(' ')));
  }
  const ace = s.ace;
  if (ace) {
    content.push(ui.divider());
    if (!ace.isMultiMode) content.push(h('p', { class: 't-caption secondary' }, 'Modus: Normal – der ACE wird nicht für den Druck genutzt.'));
    for (const u of ace.units ?? []) {
      if (u.connected) continue;    // a connected box: its slots are the heads row above
      content.push(h('p', { class: 't-caption c-orange' }, `${u.model} – nicht verbunden`));
      if (false) {
        content.push(h('div', { class: 'slots' }, u.slots.map((sl) => h('div', { class: 'slot' },
          ui.swatch(sl.index + 1, { color: sl.color, empty: !sl.present, small: true }),
          h('span', { class: 'slot-label' }, !sl.present ? 'leer' : (sl.material || 'Spule'))))));
      }
    }
  }
  const box = s.filamentBox;
  if (box) {
    content.push(ui.divider());
    content.push(h('div', { class: 'grid3' },
      ui.metric('humidity', 'Feuchte', box.humidity != null ? `${Math.round(box.humidity)} %` : null),
      ui.metric('thermo', 'Box', box.temperature != null ? fmt.temp(box.temperature) : null),
      ui.metric('sun', 'Trocknen', box.drying ? `${box.dryingRemainingMinutes ?? 0} min` : 'aus')));
  }
  content.push(plansContent(printer, s0));
  return ui.panel(materialTitle(printer, s), 'hexgrid', content);
}

// Börsenstrom and planned actions (API.md 23, 24): the spot price now and the cheapest 4 h in one line, then every plan
// (a new spool or a humid box dried at the cheapest hours, a head loaded after the print, a print started at the
// cheapest time before its finish) with „Abbrechen“.
const shortTime = (t) => (t || '').replace(/^0(\d)/, '$1');

// „Strom jetzt 30,2 ct/kWh (Tibber) · am günstigsten 0:30–4:30 (28,4 ct)“: what the owner pays and where the number is
// from – Tibber's own price with the owner's Tibber key (nowSource "tibber", API.md 26), else „(geschätzt aus Börse
// 12,3 ct)“ (spot × 1,19 + Abgaben, API.md 25.1); an older server without the end price: the spot price as before. A
// block that is only estimated next to a Tibber price gets „≈“. „· Solar jetzt 420 W · Akku 85 %“ from the EcoFlow
// STREAM when the owner entered its keys (API.md 24.3).
function powerLine(p) {
  const parts = [];
  const exact = p.nowSource === 'tibber';
  if (p.nowTotal != null) {
    const from = exact ? 'Tibber' : (p.now != null ? `geschätzt aus Börse ${fmt.decimal(p.now, 1)} ct` : 'geschätzt');
    parts.push(`jetzt ${fmt.decimal(p.nowTotal, 1)} ct/kWh (${from})`);
  } else if (p.now != null) {
    parts.push(`jetzt ${fmt.decimal(p.now, 1)} ct/kWh`);
  }
  if (p.cheapest) parts.push(`am günstigsten ${shortTime(p.cheapest.from)}–${shortTime(p.cheapest.to)} (${exact && p.cheapest.source !== 'tibber' ? '≈ ' : ''}${fmt.decimal(p.cheapest.avgTotal ?? p.cheapest.avg, 1)} ct)`);
  const solar = [];
  if (p.solar?.watts != null) solar.push(`Solar jetzt ${Math.round(p.solar.watts)} W`);
  if (p.solar?.soc != null) solar.push(`Akku ${Math.round(p.solar.soc)} %`);
  const total = p.nowTotal != null || p.cheapest?.avgTotal != null;
  return [parts.length ? `${total ? 'Strom' : 'Börsenstrom'} ${parts.join(' · ')}` : null, ...solar].filter(Boolean).join(' · ');
}

function planRow(printer, pl) {
  return h('div', { class: 'file-row', 'data-key': pl.id },
    h('div', { class: 't-subheadline' }, icon(pl.kind === 'dry' ? 'sun' : pl.kind === 'start' ? 'printer' : 'clock'), ' ', pl.text),
    // only bookkeeping on the server – also while the printer is busy
    ui.button('Abbrechen', { size: 'sub', tone: 'gray', ariaLabel: `Abbrechen: ${pl.text}`,
      onClick: () => act.command(printer, { command: 'planCancel', id: pl.id }, 'Abbrechen') }));
}

// A planned print start (API.md 24.1) stands in the job panel, where the next print is looked for.
function startPlans(printer, st) {
  const plans = (st.plans ?? []).filter((pl) => pl.kind === 'start');
  return plans.length ? plans.map((pl) => planRow(printer, pl)) : null;
}

function plansContent(printer, st, { all = false } = {}) {
  const plans = (st.plans ?? []).filter((pl) => all || pl.kind !== 'start');
  const p = st.power;
  if (!plans.length && !(p && st.status?.ace)) return null;
  return [ui.divider(),
    p && h('p', { class: 't-caption secondary' }, powerLine(p)),
    plans.map((pl) => planRow(printer, pl))];
}

// What is loaded in a head: brand → product → colour (+ new roll) in one sheet; written to the printer (filaments.py).
async function chooseLoaded(printer, st, i) {
  const single = singleSpool(printer, st.status);
  const word = single ? 'Spule' : printer.model === 'kobraS1' ? 'Fach' : 'Kopf';
  const f = st.status?.filaments?.[i];
  const cur = st.loaded?.[i] ?? (f?.present ? { material: f.type, color: f.color } : null);
  const r = await pickFilament({ model: printer.model, head: i, word, current: cur, roll: Boolean(st.spools), purpose: 'eingelegt' });
  if (!r) return;
  const body = { command: 'filament', head: i, color: r.color, ...(r.id ? { id: r.id } : { material: r.material }), ...(r.grams ? { grams: r.grams, size: r.size } : {}) };
  if (await act.command(printer, body, 'Filament')) ui.toast(`${single ? word : `${word} ${i + 1}`}: ${r.name}`);
}

// ---------- device + speed ----------

export function speedLabel(s) {
  const modes = store.session.limits.speedModes;
  if (s.speedMode != null && modes[s.speedMode]) return modes[s.speedMode];
  // 101 %: a section at the slicer's tested speed (first layer, visible surfaces – speedlock, API.md 22)
  if (s.speedPercent != null && Math.abs(s.speedPercent - 101) < 0.5) return '100 % (getestete Werte)';
  if (s.speedPercent != null) return `${Math.round(s.speedPercent)} %`;
  return null;
}

export function speedContent(printer, st) {
  const s = st.status;
  const caps = st.capabilities ?? {};
  if (!s?.isActive || !caps.speed || caps.speed === 'none') return null;
  const lim = store.session.limits;
  const busy = act.isBusy(printer.id);
  if (caps.speed === 'modes') {
    const opts = [1, 2, 3].map((v) => ({ value: v, label: lim.speedModes[v] }));
    return [
      ui.segmented(opts, s.speedMode ?? 2, (v) => act.command(printer, { command: 'speedMode', mode: v }), { disabled: busy, label: 'Tempo' }),
      h('p', { class: 't-footnote secondary' }, 'Leise druckt langsamer und mit weniger Lärm, der Druck dauert länger.'),
    ];
  }
  const sp = lim.speedPercent;
  const cur = Math.round(s.speedPercent ?? 100);
  const set = (p) => act.command(printer, { command: 'speedPercent', percent: p });
  return [
    h('div', { class: 'btn-wrap' }, sp.presets.map((p) => ui.button(p.name, { size: 'sub', tone: p.percent === cur ? null : 'gray', disabled: busy, onClick: () => set(p.percent) }))),
    h('div', { class: 'stepper-row' },
      h('span', { class: 't-body num' }, `${cur} % der geplanten Geschwindigkeit`),
      ui.stepper({
        label: 'Tempo', minusDisabled: busy || cur <= sp.min, plusDisabled: busy || cur >= sp.max,
        onMinus: () => set(Math.max(sp.min, Math.min(sp.max, cur - sp.step))),
        onPlus: () => set(Math.min(sp.max, cur + sp.step)),
      })),
    cur > sp.warnAbove && [
      h('p', { class: 't-footnote c-orange' }, icon('warn-fill'), ' ',
        `${cur} % ist zu schnell: Der Extruder kommt nicht nach, zermahlt das Filament und der Druck wird lückenhaft. Das stammt meist aus Befehlen einer Kalibrierung im Druck.`),
      h('div', null, ui.button('Auf 100 % stellen', { prominent: true, tone: 'warn', size: 'sub', disabled: busy, onClick: () => set(100) })),
    ],
  ];
}

function devicePanel(printer, st) {
  const s = st.status;
  const caps = st.capabilities ?? {};
  const content = [];
  if (prefs.expert) {
    const cells = [];
    if (s.fanPercent != null) cells.push(ui.metric('fan', 'Bauteillüfter', `${Math.trunc(s.fanPercent)} %`));
    if (s.auxFanPercent != null) cells.push(ui.metric('wind', 'Zusatzlüfter', `${Math.trunc(s.auxFanPercent)} %`));
    const sl = speedLabel(s);
    if (sl) cells.push(ui.metric('speedometer', 'Tempo', sl));
    if (cells.length) content.push(h('div', { class: 'grid3' }, cells));
  }
  if (caps.speed && caps.speed !== 'none') {
    // Leise-Modus (living room), kept for every print until switched off; the hub re-applies it at each start.
    const q = st.quiet === true ? 'full' : (st.quiet || 'off');
    const hasHood = !!s.purifier;
    if (content.length) content.push(ui.divider());
    content.push(h('div', { class: 'subtitle' }, icon('speedometer'), h('span', null, 'Leise-Modus')),
      ui.segmented([{ value: 'off', label: 'Aus' }, { value: 'full', label: 'Leise' }], q === 'hood' ? 'off' : q,
        (mode) => act.command(printer, { command: 'quiet', mode }, 'Leise-Modus'), { disabled: act.isBusy(printer.id), label: 'Leise-Modus' }),
      h('p', { class: 't-caption secondary' }, {
        off: hasHood ? 'Normales Tempo. Die Haube läuft immer leise und dreht nur hoch, wenn es in der Kammer zu warm wird.' : 'Normales Tempo.',
        hood: hasHood ? 'Normales Tempo. Die Haube läuft immer leise und dreht nur hoch, wenn es in der Kammer zu warm wird.' : 'Normales Tempo.',
        full: printer.kind === 'moonraker'      // Klipper: SET_VELOCITY_LIMIT (hub QUIET_STRATEGY)
          ? 'Tempolimit 120 mm/s: Füllung und Fahrwege laufen langsamer und leiser. Erste Schicht, Außenwände, Oberseiten und Bügeln sind ohnehin langsamer und bleiben genau wie bei normalem Tempo. Kostet nur wenig Zeit.'
          : 'Leise Tempo-Stufe des Druckers – ein Druck dauert länger.',
      }[q]));
    // Nachts automatisch leise (API.md 22.2): "Ganz leise" from–to, afterwards back to the mode from before.
    const night = st.quietNight;
    const setNight = (from, to) => act.command(printer, { command: 'quietNight', from, to }, 'Leise-Modus');
    content.push(h('label', { class: 'row-toggle' }, h('span', null, 'Nachts automatisch leise'),
      ui.toggle({ checked: !!night, disabled: act.isBusy(printer.id), label: 'Nachts automatisch leise',
        onChange: (v) => (v ? setNight('23:00', '06:30') : setNight(null, null)) })));
    if (night) {
      const time = (value, other, first) => h('input', { type: 'time', value, class: 'pm-time', disabled: act.isBusy(printer.id),
        'aria-label': first ? 'leise ab' : 'leise bis',
        onchange: (e) => e.target.value && (first ? setNight(e.target.value, other) : setNight(other, e.target.value)) });
      content.push(h('div', { class: 'prow tight' }, h('span', { class: 't-caption secondary grow' }, 'von'), time(night.from, night.to, true),
        h('span', { class: 't-caption secondary' }, 'bis'), time(night.to, night.from, false)));
    }
  }
  if (printer.model === 'snapmakerU1' && st.startPrefs) {
    // Start options of the printer's own print dialog, kept per printer and set right before every start.
    const sp = st.startPrefs;
    if (content.length) content.push(ui.divider());
    content.push(h('div', { class: 'subtitle' }, icon('sliders'), h('span', null, 'Vor jedem Druck')),
      [['flow', 'Fluss kalibrieren'], ['shaper', 'Schwingungsausgleich messen'], ['timelapse', 'Zeitraffer aufnehmen']].map(([k, l]) =>
        h('label', { class: 'row-toggle' }, h('span', null, l),
          ui.toggle({ checked: !!sp[k], disabled: act.isBusy(printer.id), label: l,
            onChange: (v) => act.command(printer, { command: 'startPrefs', prefs: { [k]: v } }, 'Startoptionen') }))),
      h('div', { class: 'prow tight' }, h('span', { class: 't-body grow' }, 'Gehärtete Düse'),
        h('div', { class: 'pm-row' }, [0, 1, 2, 3].map((i) => {
          const on = (sp.hardened ?? []).includes(i);
          return ui.button(`${i + 1}`, { size: 'small', prominent: on, ariaLabel: `Kopf ${i + 1}: gehärtete Düse ${on ? 'an' : 'aus'}`, disabled: act.isBusy(printer.id),
            onClick: () => act.command(printer, { command: 'startPrefs', prefs: { hardened: on ? sp.hardened.filter((x) => x !== i) : [...(sp.hardened ?? []), i] } }, 'Startoptionen') });
        }))),
      h('div', { class: 'prow tight' }, h('span', { class: 't-body grow' }, 'Düse getauscht, Versatz ungemessen'),
        h('div', { class: 'pm-row' }, [0, 1, 2, 3].map((i) => {
          const on = (sp.uncalibrated ?? []).includes(i);
          return ui.button(`${i + 1}`, { size: 'small', prominent: on, tone: on ? 'orange' : undefined, ariaLabel: `Kopf ${i + 1}: Versatz ${on ? 'ungemessen' : 'gemessen'}`, disabled: act.isBusy(printer.id),
            onClick: () => act.command(printer, { command: 'startPrefs', prefs: { uncalibrated: on ? sp.uncalibrated.filter((x) => x !== i) : [...(sp.uncalibrated ?? []), i] } }, 'Startoptionen') });
        }))),
      (sp.uncalibrated ?? []).length > 0 && h('p', { class: 't-caption c-orange' }, `Kopf ${sp.uncalibrated.map((x) => x + 1).join(', ')}: vor Mehrfarb-Drucken den Düsenversatz messen (Filament & Kalibrierung → Automatisch kalibrieren, ohne Druckplatte). Danach verschwindet der Hinweis von selbst.`),
      h('p', { class: 't-caption secondary' }, 'Das Bett wird immer vermessen. „Fluss kalibrieren“ misst den Druckvorschub (Pressure Advance) jedes '
        + 'benutzten Kopfs, etwa 1–2 Minuten pro Kopf; hat die Spule schon einen gespeicherten Wert (multiACE), wird übersprungen.'));
  }
  const speed = speedContent(printer, st);
  if (speed) {
    if (content.length) content.push(ui.divider());
    content.push(h('div', { class: 'subtitle' }, icon('speedometer'), h('span', null, 'Tempo')), speed);
  }
  if (caps.light) {
    if (content.length) content.push(ui.divider());
    content.push(h('label', { class: 'row-toggle' }, icon('bulb'), h('span', null, 'Beleuchtung'),
      ui.toggle({ checked: s.lightOn, disabled: act.isBusy(printer.id), label: 'Beleuchtung', onChange: (on) => act.command(printer, { command: 'light', on }) })));
  }
  return content.length ? ui.panel('Gerät', 'gear', content) : null;
}

// ---------- files ----------

function filesPanel(printer, st) {
  const caps = st.capabilities ?? {};
  const hint = printer.kind === 'bambuLAN'
    ? 'G-Code oder ein geslictes 3MF aus Bambu Studio/OrcaSlicer. Filament n aus dem Slicer kommt aus AMS-Slot n (ohne AMS: externe Spule).'
    : 'G-Code oder geslictes 3MF – Modelle slicen geht über die Bibliothek.';
  const parts = [
    sendCard(printer),
    ui.button('Datei senden', { iconName: 'doc-up', prominent: true, wide: true, disabled: isSending(printer.id), onClick: () => pickAndSend(printer) }),
    h('p', { class: 't-caption secondary' }, hint),
  ];
  if (caps.files) {
    const f = store.files[printer.id];
    if (!f || (Date.now() - f.at > 60000 && !f.loading)) queueMicrotask(() => loadFiles(printer.id));
    parts.push(h('div', { class: 'subtitle' }, 'Auf dem Drucker'));
    if (!f || (f.loading && !f.files.length && !f.error)) parts.push(ui.spinner(null, 'start'));
    else if (f.error) parts.push(h('p', { class: 't-caption c-orange' }, `Dateiliste nicht lesbar: ${f.error}`));
    else if (!f.files.length) parts.push(h('p', { class: 't-subheadline secondary' }, 'Keine Dateien.'));
    else {
      const limit = store.session.limits.filesShown;
      const all = expandedFiles.has(printer.id);
      const shown = all ? f.files : f.files.slice(0, limit);
      const blocked = !!st.status?.isActive || act.isBusy(printer.id);
      parts.push(h('div', { class: 'files' }, shown.map((file) => h('div', { class: 'file-row', 'data-key': file.path },
        h('div', null,
          h('div', { class: 't-subheadline clamp2' }, file.name),
          h('div', { class: 't-caption secondary num' }, [file.size != null ? fmt.size(file.size) : null, file.modified ? fmt.fileDate(file.modified) : null].filter(Boolean).join(' · '))),
        ui.button('Drucken', { size: 'sub', disabled: blocked, onClick: () => act.confirmStartFile(printer, file) })))));
      if (!all && f.files.length > shown.length) {
        parts.push(h('div', null, ui.plain(`Alle anzeigen (${f.total ?? f.files.length})`, { cls: 't-subheadline', onClick: () => { expandedFiles.add(printer.id); changed(); } })));
      }
    }
  }
  return ui.panel('Druckdateien', 'doc', parts);
}
