// Printer detail: "Filament bedienen" (load / unload heads from the ACE, push / pull by hand, ACE dryer) and
// "Automatisch kalibrieren" (U1: nozzle offsets, bed mesh, pressure advance per head, resonance) – the app's
// FilamentControlView and calibration, server side in machine_ops.py. Every action asks first: the nozzle gets hot.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import * as act from '../actions.js';
import { changed, resource, resourceError, setResource, store } from '../store.js';
import { post, put, del } from '../api.js';
import * as fmt from '../format.js';
import { busyLine } from './detail.js';
import { filamentName } from './filamentpick.js';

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
const planned = (st, head) => (st.plans ?? []).some((p) => p.kind === 'loadHead' && p.head === head);

export function filamentPanel(printer, st) {
  const caps = st.capabilities?.filament;
  const s = st.status;
  if (!caps || !s) return null;
  const busy = act.isBusy(printer.id);
  const printing = s.isActive || s.state === 'printing' || s.state === 'paused';
  const locked = busy || printing || s.ace?.swapInProgress;
  const content = [];
  if (printing) content.push(h('p', { class: 't-footnote c-orange' }, icon('lock'), ' Während eines Drucks ist das Filament gesperrt.', s.ace ? ' Bei leerer Spule füllt multiACE (Quad Replenish) selbst aus einem anderen Fach nach.' : ''));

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
        printing
          // during a print: queued, the hub loads once the print has finished – never in the quiet night (API.md 23.2)
          ? ui.button(planned(st, head) ? `Kopf ${head + 1} ist vorgemerkt` : `Kopf ${head + 1} nach dem Druck laden`, {
            iconName: 'clock', prominent: true, size: 'sub', disabled: busy || planned(st, head),
            onClick: () => act.command(printer, { command: 'plan', kind: 'loadHead', head }, 'Vormerken') })
          : ui.button(`Kopf ${head + 1} laden`, { iconName: 'doc-down', prominent: true, size: 'sub', disabled: locked, onClick: async () => {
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
    // the active head's own filament (not the first loaded one: PLA on T1 would heat a PETG head to 215 °C)
    // Kobra S1 with Rinkhals reports none: what was chosen on the page
    const type = s.ace?.headSlots?.[head]?.material || (s.filaments?.[head]?.present ? s.filaments[head].type : null)
      || (st.loaded?.[head] && !st.loaded[head].empty ? st.loaded[head].material : null);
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
          : ui.button('4 h trocknen', { size: 'sub', tone: 'gray', disabled: busy, onClick: async () => {
            const t = Math.min(45, top);
            if (await ask(`${u.model} ${u.index + 1} trocknen?`, `${t} °C für 4 Stunden (PLA/PETG). Die Box wird warm.`, 'Trocknen')) act.command(printer, { command: 'aceDry', unit: u.index, on: true, temperature: t, minutes: 240 }, 'Trocknen');
          } })));
    }
  }
  if (printer.model === 'snapmakerU1' && s.purifier) {
    content.push(ui.divider(), h('div', { class: 'subtitle' }, icon('wind'), h('span', null, 'Kammer (Haube)')),
      h('p', { class: 't-caption secondary' }, `Haube: ${s.purifier.mode || '–'}. Für ASA/ABS 15–20 Minuten vor dem Druck vorheizen: Bett 100 °C, die Haube wälzt die Wärme um. Das hält große Teile und Spültürme am Bett.`),
      h('div', { class: 'btn-wrap' },
        ui.button('Kammer vorheizen', { iconName: 'flame', size: 'sub', disabled: busy || printing, onClick: async () => {
          if (await ask('Kammer vorheizen?', 'Das Bett heizt auf 100 °C, die Haube bleibt geschlossen und wälzt die Luft um. Danach den ASA-Druck starten.', 'Vorheizen')) act.command(printer, { command: 'chamber', on: true }, 'Kammer vorheizen');
        } }),
        ui.button('Aus', { size: 'sub', tone: 'gray', disabled: busy || printing, onClick: () => act.command(printer, { command: 'chamber', on: false }, 'Kammer aus') })));
  }
  return content.length ? ui.panel('Filament bedienen', 'hexgrid', content) : null;
}

// ---------- fill level of the spools (server: spools.py) ----------
// The U1 / ACE do not report what is left on a spool: MakerSlice counts. "Neue Rolle" sets what a roll holds, every
// print that ends takes off its grams per head.
const LOW = 50;
// What is on the roll of head k right now: the counted fill level minus what the running print used so far (server:
// spools.track, by the head that really prints – also after the U1 switched an empty spool to another head).
export function spoolLeft(st, k) {
  const sp = st.spools?.[k];
  if (!sp || sp.grams == null) return null;
  const live = st.spoolsLive;
  const empty = Boolean(live?.empty?.includes(k));
  const grams = empty ? 0 : Math.max(0, sp.grams - (live?.used?.[k] ?? 0));
  const size = sp.size || 1000;
  return { grams, size, pct: Math.max(0, Math.min(1, grams / size)), low: grams < LOW, empty, running: Boolean(live) && (live.used?.[k] ?? 0) > 0 };
}

// Kobra S1 with Rinkhals (Moonraker) and no ACE data: one external spool on head 0, Klipper reports no filament.
export const singleSpool = (printer, s) => printer.model === 'kobraS1' && printer.kind === 'moonraker' && !s?.ace;

// How many spools MakerSlice counts: the U1's heads, the S1's one spool, else none.
export function spoolHeads(printer, st) {
  const s = st?.status;
  if (!s || !st.spools) return 0;
  if (printer.model === 'snapmakerU1') return Math.max(1, Math.min(4, s.filaments?.length || s.tools?.length || 4));
  return singleSpool(printer, s) ? 1 : 0;
}

export function spoolPanel(printer, st) {
  const s = st.status;
  const n = spoolHeads(printer, st);
  if (!n) return null;
  const single = singleSpool(printer, s);
  const word = (k) => (single ? 'Spule' : `Kopf ${k + 1}`);
  const rollTitle = (k) => (single ? 'Rolle' : `Rolle an Kopf ${k + 1}`);
  const owner = store.session.user?.role !== 'member';
  const busy = act.isBusy(printer.id);
  // New roll: pick its size (1 kg is the usual one) – it starts full. "Andere Menge" for a roll already in use.
  const SIZES = [[250, '250 g'], [500, '500 g'], [1000, '1 kg'], [1100, '1,1 kg']];
  const set = async (head) => {
    const cur = st.spools[head];
    const pick = await ui.alertDialog({
      title: rollTitle(head),
      message: 'Neue, volle Rolle eingelegt? Größe antippen (Nettogewicht, ohne Spule). Angebrochen: „Andere Menge“.',
      buttons: [
        ...SIZES.map(([g, label]) => ({ label, value: g, primary: g === 1000 })),
        { label: 'Andere Menge …', value: 'custom' },
        ...(cur ? [{ label: 'Nicht mehr mitzählen', value: 'off', destructive: true }] : []),
        { label: 'Abbrechen', value: null, cancel: true },
      ],
    });
    if (pick == null) return;
    if (pick === 'off') { act.command(printer, { command: 'spool', head, grams: null }, 'Rolle'); return; }
    if (pick !== 'custom') { act.command(printer, { command: 'spool', head, grams: pick, size: pick }, 'Rolle'); return; }
    const v = await ui.promptDialog({
      title: rollTitle(head),
      message: 'Wie viel ist noch auf der Rolle (Gramm, ohne Spule)? Tipp: Rolle wiegen und das Leergewicht der Spule abziehen (meist 150–250 g).',
      value: cur ? String(Math.round(cur.grams)) : '', placeholder: 'Gramm', maxLength: 5, okLabel: 'Übernehmen',
    });
    if (v == null) return;
    const grams = Number(String(v).trim().replace(',', '.'));
    if (!(grams >= 0 && grams <= 5000)) { ui.showError('Ungültige Menge', 'Bitte 0 bis 5000 g.'); return; }
    act.command(printer, { command: 'spool', head, grams, size: cur?.size ?? null }, 'Rolle');
  };
  // Price of the roll in euro per kg → cost of every print (without: a typical price for the material).
  const setPrice = async (head) => {
    const v = await ui.promptDialog({ title: single ? 'Preis der Rolle' : `Preis Kopf ${head + 1}`, message: 'Was hat die Rolle pro Kilogramm gekostet (€)? „-“ = Richtwert fürs Material (PLA/PETG 20 €, Glow 35 €).',
      value: st.spools[head]?.price ? String(st.spools[head].price).replace('.', ',') : '', placeholder: '€ pro kg', maxLength: 6, okLabel: 'Übernehmen' });
    if (v == null) return;
    const t = String(v).trim().replace(',', '.');
    const price = t === '-' ? null : Number(t);
    if (price != null && !(price > 0 && price <= 500)) { ui.showError('Ungültiger Preis', 'Bitte 0,01 bis 500 €.'); return; }
    act.command(printer, { command: 'spool', head, price }, 'Rolle');
  };
  const rows = Array.from({ length: n }, (_, k) => {
    const f = s.filaments?.[k];
    const sp = st.spools[k];
    const L = st.loaded?.[k];
    const mat = L ? (L.empty ? 'leer' : filamentName(L)) : f?.present ? `${f.type || ''}${f.subType && f.subType !== 'Basic' ? ` ${f.subType}` : ''}` : single ? 'Filament nicht eingetragen' : 'leer';
    const left = spoolLeft(st, k);
    const counted = left != null;
    const pct = counted ? left.pct : 0;
    const low = counted && left.low;
    return h('div', { class: 'spool-row' },
      ui.swatch(null, { color: L?.color ?? (f?.present ? f.color : null), small: true, level: counted ? pct : undefined }),
      h('div', { class: 'grow' },
        h('div', { class: 't-subheadline' }, `${word(k)} · ${mat}`),
        counted ? h('div', { class: 'spool-bar' }, h('i', { style: { '--w': `${Math.round(pct * 100)}%` }, class: low ? 'low' : null })) : null,
        h('div', { class: ['t-caption', low ? 'c-orange' : 'secondary'] },
          counted ? (left.empty ? 'Leer gelaufen – der Drucker hat auf einen anderen Kopf umgeschaltet. Neue Rolle einlegen und hier eintragen.'
            : `≈ ${Math.round(left.grams)} g von ${sp.size >= 1000 ? `${String(sp.size / 1000).replace('.', ',')} kg` : `${Math.round(sp.size || 1000)} g`} übrig${left.running ? ' (zählt beim Drucken mit)' : ''}${sp.used ? ` · ${Math.round(sp.used)} g verbraucht seit dem Einlegen` : ''}${low ? ' – fast leer' : ''}`)
            : 'Füllstand unbekannt')),
      owner && h('div', { class: 'spool-actions' },
        ui.plain(counted ? 'Ändern' : 'Neue Rolle', { cls: 't-footnote', disabled: busy, onClick: () => set(k) }),
        ui.plain(sp?.price ? `${String(sp.price).replace('.', ',')} €/kg` : 'Preis', { cls: 't-caption', disabled: busy, onClick: () => setPrice(k) })));
  });
  const notes = [];
  if (s.replenish != null) {
    // Same colour only: the U1 switches to another head only with identical material and colour (vendor, type,
    // sub type, colour); otherwise the print pauses and waits for "Fortsetzen" (server: hub.enforce_replenish).
    const same = s.replenishIgnoresColor === false;
    notes.push(h('label', { class: 'row-toggle' }, h('span', null, 'Automatisch nachladen nur bei gleicher Farbe'),
      ui.toggle({ checked: same, disabled: !owner || busy, label: 'Nur bei gleicher Farbe nachladen',
        onChange: (v) => act.command(printer, { command: 'startPrefs', prefs: { sameColor: v } }, 'Nachladen') })),
      h('p', { class: ['t-caption', same ? 'secondary' : 'c-orange'] }, icon(same ? 'reload' : 'warn'), ' ', same
        ? 'Läuft eine Rolle leer, wechselt der U1 nur auf einen Kopf mit gleichem Material und gleicher Farbe. Gibt es keinen, pausiert der Druck – du bekommst eine Meldung, legst eine Rolle nach und tippst „Fortsetzen“. So lässt sich endlos drucken: leere Rolle im ACE tauschen, während der andere Kopf druckt.'
        : 'Aus: der U1 nimmt beim Leerlaufen auch einen Kopf mit gleichem Material, aber anderer Farbe – bei Mehrfarb-Drucken falsche Farben.'));
    if (s.replenish === false) notes.push(h('p', { class: 't-caption secondary' }, icon('info'), ' Automatisches Nachladen ist am Drucker ganz aus – bei leerer Rolle pausiert der Druck immer.'));
  }
  return ui.panel('Füllstand der Rollen', 'gauge', [...rows, ...notes,
    h('p', { class: 't-caption2 tertiary' }, 'Gezählt von MakerSlice: Verbrauch laut Slicer nach jedem Druck, abgebrochene Drucke anteilig. Rolle neu einlegen → „Ändern“.')]);
}

// ---------- print costs and calculation (server: costs.py, API.md 5.6) ----------
// Per printer: watts while printing and the machine (purchase price / lifetime + wear = euro per print hour, how much
// is paid off); for all printers: euro per kWh and the calculation (failed prints, labour, setup, handling, markup).
// Material comes from the roll prices above (per head).
const comma = (v) => String(v).replace('.', ',');
const kwh = (v) => Number(v).toLocaleString('de-DE', { minimumFractionDigits: 2, maximumFractionDigits: 4 });   // 0,30 – 0,3215
const num = (v, digits = 2) => Number(v).toLocaleString('de-DE', { maximumFractionDigits: digits });            // 5.000 · 0,5
// field → title, a short help line under it, the value as shown, the question in the input dialog, limits (costs.py)
const COST_FIELDS = {
  watts: { printer: true, title: 'Strom beim Drucken', help: 'Watt im Schnitt, während er druckt', min: 10, max: 2000, unit: 'Watt',
    show: (v) => `${Math.round(v)} W`, bad: 'Bitte 10 bis 2000 W.',
    ask: 'Wie viel Watt zieht der Drucker im Schnitt, während er druckt? Ein Strommessgerät an der Steckdose zeigt es.' },
  purchasePrice: { printer: true, title: 'Anschaffungspreis', help: 'was der Drucker gekostet hat', min: 0, max: 20000, unit: '€', big: true,
    show: (v) => `${num(v)} €`, bad: 'Bitte 0 bis 20.000 €.',
    ask: 'Was hat der Drucker gekostet (mit Zubehör wie dem ACE)? Der Preis verteilt sich auf seine Lebensdauer: jede Druckstunde zahlt einen Teil ab.' },
  lifetimeHours: { printer: true, title: 'Lebensdauer', help: 'Druckstunden, bis er ersetzt wird', min: 100, max: 100000, unit: 'Stunden', big: true,
    show: (v) => `${num(v, 0)} h`, bad: 'Bitte 100 bis 100.000 Stunden.',
    ask: 'Wie viele Druckstunden soll der Drucker halten, bis er ersetzt wird? 5000 Stunden sind etwa 3 Jahre mit 5 Stunden am Tag.' },
  wearPerHour: { printer: true, title: 'Verschleiß', help: 'Düsen, Druckplatten, Riemen, Wartung', min: 0, max: 5, unit: '€ pro Stunde',
    show: (v) => `${Number(v).toLocaleString('de-DE', { minimumFractionDigits: 2, maximumFractionDigits: 3 })} €/h`, bad: 'Bitte 0 bis 5 € pro Stunde.',
    ask: 'Was kosten Ersatzteile und Wartung je Druckstunde? Düsen (Glow schleift sie aus), PEI-Platten, Riemen, Lüfter. 0,10 € je Stunde sind 100 € auf 1000 Stunden.' },
  kwhPrice: { title: 'Strompreis', help: 'für Schätzungen vor dem Druck und wenn kein Börsenpreis da ist', min: 0.01, max: 2, unit: '€ pro kWh', cent: true,
    show: (v) => `${kwh(v)} €/kWh`, bad: 'Bitte in Euro (z. B. 0,35) oder in Cent (z. B. 35).',
    ask: 'Was kostet eine Kilowattstunde? Steht auf der Stromrechnung als „Arbeitspreis“, meist in Cent: 32 ct = 0,32 €.' },
  scrapPercent: { title: 'Fehldrucke', help: 'Zuschlag für misslungene Drucke', min: 0, max: 100, unit: '%',
    show: (v) => `+${num(v)} %`, bad: 'Bitte 0 bis 100 %.',
    ask: 'Wie viel geht im Schnitt schief? Der Anteil kommt auf Material, Strom und Maschine drauf: 10 % heißt, etwa jeder zehnte Druck muss neu.' },
  labourPerHour: { title: 'Arbeitslohn', help: 'was eine Stunde deiner Zeit kostet', min: 0, max: 200, unit: '€ pro Stunde',
    show: (v) => `${num(v)} €/h`, bad: 'Bitte 0 bis 200 € pro Stunde.',
    ask: 'Was soll eine Stunde deiner Arbeit kosten? Gezählt wird nur die Zeit, in der du etwas tust (Rüsten, Handgriffe), nicht die Druckzeit. 0 = ohne Arbeit.' },
  setupMinutes: { title: 'Rüsten je Druck', help: 'Platte vorbereiten, starten, abnehmen', min: 0, max: 240, unit: 'Minuten',
    show: (v) => `${num(v)} min`, bad: 'Bitte 0 bis 240 Minuten.',
    ask: 'Wie viele Minuten Arbeit macht ein Druck, egal wie viele Teile darauf sind? Slicen, Platte reinigen, starten, Teile abnehmen.' },
  partMinutes: { title: 'Handgriffe je Teil', help: 'Stützen entfernen, entgraten, verpacken', min: 0, max: 60, unit: 'Minuten',
    show: (v) => `${num(v)} min`, bad: 'Bitte 0 bis 60 Minuten.',
    ask: 'Wie viele Minuten braucht jedes einzelne Teil nach dem Druck? Stützen entfernen, entgraten, verpacken.' },
  markupPercent: { title: 'Aufschlag', help: 'Gewinn und Puffer auf die Selbstkosten', min: 0, max: 500, unit: '%',
    show: (v) => `+${num(v)} %`, bad: 'Bitte 0 bis 500 %.',
    ask: 'Wie viel Prozent sollen auf die Selbstkosten drauf (Gewinn, Puffer)? Das ergibt den Preisvorschlag.' },
};

// "899 €", "0,10 €/h", "+10 %" (also "+ 10 %"), "1.299" (thousands, only for big values) → number; NaN when it is none.
function parseNumber(text, big) {
  let t = String(text).trim().replace(/^\+\s*/, '').replace(/[^\d.,]+$/, '').trim();
  if (big && /^\d{1,3}(\.\d{3})+(,\d+)?$/.test(t)) t = t.replace(/\./g, '');
  return t === '' ? NaN : Number(t.replace(',', '.'));
}

const hoursText = (hrs) => (hrs < 10 ? num(hrs, 1) : num(Math.round(hrs), 0));
// "Abgeschrieben: 22 € von 899 € (3 %) · 125 Druckstunden" – only the device: print hours / lifetime × purchase price
// (server: CostStore.amortisation, the print hours MakerSlice counted for this printer). Number and unit never wrap apart.
function amortisationText(a) {
  if (!a) return null;
  if (!(a.price > 0)) return `${hoursText(a.hours)} Druckstunden – ohne Anschaffungspreis nichts abzuschreiben`;
  if (!(a.hours > 0)) return 'Abgeschrieben: noch nichts – MakerSlice zählt die Druckstunden ab dem nächsten Druck.';
  // the server rounds percent to 0.1: a few minutes are 0.0 % next to a few cents
  const pct = (a.amount > 0 || a.percent > 0) && a.percent < 1 ? '< 1' : num(Math.round(a.percent), 0);
  return `Abgeschrieben: ${a.amount < 10 ? fmt.euro(a.amount) : `${num(Math.round(a.amount), 0)} €`} von ${num(a.price)} € (${pct} %) · ${hoursText(a.hours)} Druckstunden${a.percent >= 100 ? ' – abbezahlt' : ''}`;
}

export function costPanel(printer, st) {
  const c = st.costs;
  if (!c) return null;
  const owner = store.session.user?.role !== 'member';
  const save = async (body, label) => {
    try {
      const res = await put('/api/costs', body);
      const { printers = {}, summary: _, ...hub } = res ?? {};   // the hub-wide settings go next to each printer's own
      for (const [id, p] of Object.entries(printers)) {
        if (store.states[id]) store.states[id] = { ...store.states[id], costs: { ...p, ...hub } };
      }
      changed();
    } catch (err) {
      await ui.showError(err.title || `${label} fehlgeschlagen`, err.message);
    }
  };
  const edit = async (f) => {
    const F = COST_FIELDS[f];
    const v = await ui.promptDialog({ title: F.printer ? `${F.title} · ${printer.name}` : F.title,
      message: `${F.ask}${F.printer ? '' : ' Gilt für alle Drucker.'} „-“ = Richtwert (${F.show(c[`${f}Typical`])}).`,
      value: c[`${f}Default`] ? '' : F.cent ? kwh(c[f]) : comma(c[f]), placeholder: F.unit, maxLength: 12, okLabel: 'Übernehmen' });
    if (v == null) return;
    let value = String(v).trim() === '-' ? null : parseNumber(v, F.big);
    if (F.cent && value != null && value >= 5 && value <= 200) value /= 100;   // typed in cent, as on the bill
    if (value != null && !(value >= F.min && value <= F.max)) { ui.showError(`${F.title}: ungültiger Wert`, F.bad); return; }
    save({ ...(F.printer ? { printerId: printer.id } : {}), [f]: value }, F.title);
  };
  const row = (f) => {
    const F = COST_FIELDS[f];
    if (c[f] == null) return null;
    const value = F.show(c[f]);
    return h('div', { class: 'spool-row cost-row' },
      h('div', { class: 'grow' }, h('div', { class: 't-subheadline' }, F.title), h('div', { class: 't-caption2 tertiary' }, F.help)),
      h('div', { class: 'spool-actions' },
        owner ? ui.plain(value, { cls: 't-footnote', onClick: () => edit(f) }) : h('span', { class: 't-footnote secondary' }, value),
        c[`${f}Default`] && h('span', { class: 't-caption2 tertiary' }, 'Richtwert')));
  };
  return ui.panel('Druckkosten & Kalkulation', 'bulb', [
    h('div', { class: 'subtitle' }, icon('printer'), h('span', null, 'Dieser Drucker')),
    ['watts', 'purchasePrice', 'lifetimeHours', 'wearPerHour'].map(row),
    c.machineRate != null && h('p', { class: 't-caption secondary' }, `Maschine ≈ ${fmt.euro(c.machineRate)} je Druckstunde (Anschaffung ÷ Lebensdauer + Verschleiß)`),
    c.amortisation && h('p', { class: 't-caption secondary' }, amortisationText(c.amortisation)),
    ui.divider(),
    h('div', { class: 'subtitle' }, icon('sliders'), h('span', null, 'Für alle Drucker')),
    ['kwhPrice', 'scrapPercent', 'labourPerHour', 'setupMinutes', 'partMinutes', 'markupPercent'].map(row),
    h('p', { class: 't-caption2 tertiary' }, `Druckkosten = Material (${spoolHeads(printer, st) ? 'Preis der Rolle je Kopf, oben' : 'Richtwert, z. B. PLA/PETG 20 €/kg'}) + Strom. Selbstkosten = Druckkosten + Maschine + Fehldrucke + Arbeit, Preisvorschlag = Selbstkosten + Aufschlag – zu sehen nach dem Slicen, beim Senden und vor dem Start; die Summe je Monat unter „Verlauf → Letzte Drucke“. Abgeschrieben wird nach den Druckstunden, die MakerSlice gezählt hat.`)]);
}

// ---------- camera AI of the U1 (defect_detection): spaghetti, plate not empty, residue ----------
export function defectPanel(printer, st) {
  const d = st.status?.defect;
  if (!d || printer.model !== 'snapmakerU1') return null;
  const owner = store.session.user?.role !== 'member';
  const busy = act.isBusy(printer.id);
  const set = (kind, body, label) => act.command(printer, { command: 'defectDetection', kind, ...body }, label);
  const KINDS = [['noodle', 'Spaghetti erkennen', 'Während des Drucks: löst sich ein Teil oder druckt in die Luft, pausiert der Drucker.'],
    ['clean_bed', 'Platte leer prüfen', 'Vor dem Druck: liegt noch etwas auf der Platte, startet er nicht.'],
    ['residue', 'Reste erkennen', 'Reste und Fäden auf dem Bett während des Drucks.']];
  return ui.panel('Kamera-KI', 'video', [
    h('label', { class: 'row-toggle' }, h('span', null, 'Kamera-KI an'),
      ui.toggle({ checked: !!d.main, disabled: !owner || busy, label: 'Kamera-KI', onChange: (v) => set('main', { enable: v }, 'Kamera-KI') })),
    ...KINDS.filter(([k]) => d[k]).map(([k, title, detail]) => h('div', { class: 'pgroup' },
      h('label', { class: 'row-toggle' }, h('span', null, title),
        ui.toggle({ checked: !!d[k].enable, disabled: !owner || busy || !d.main, label: title, onChange: (v) => set(k, { enable: v }, 'Kamera-KI') })),
      h('p', { class: 't-caption secondary' }, detail),
      d[k].enable && d.main && ui.segmented([{ value: 'low', label: 'Weniger Fehlalarme' }, { value: 'high', label: 'Empfindlicher' }], d[k].sensitivity,
        (v) => set(k, { sensitivity: v }, 'Kamera-KI'), { label: `${title}: Empfindlichkeit` }))),
    h('p', { class: 't-caption2 tertiary' }, 'Ein Treffer pausiert den Druck; MakerSlice schickt die Meldung mit Foto. Danach in der Druckerseite fortsetzen oder einzelne Teile abbrechen.')]);
}

// ---------- wear and maintenance (server: maintenance.py) ----------
export function maintenancePanel(printer, st) {
  const items = st.maintenance ?? [];
  if (!items.length) return null;
  const owner = store.session.user?.role !== 'member';
  const busy = act.isBusy(printer.id);
  return ui.panel('Wartung', 'gear', [
    ...items.map((x) => h('div', { class: 'fc-row' }, icon(x.due ? 'warn-fill' : 'check-circle-fill', x.due ? 'c-orange' : 'c-green'),
      h('div', { class: 'grow' }, h('div', { class: 't-subheadline w600' }, x.title), h('div', { class: ['t-footnote', x.due ? 'c-orange' : 'secondary'] }, x.detail)),
      owner && ui.plain('Erledigt', { cls: 't-footnote', disabled: busy, onClick: async () => {
        const ok = await ask(`${x.title}: erledigt?`, x.what === 'nozzle' ? 'Der Zähler für diese Düse beginnt von vorn (nach Prüfen oder Tauschen).' : 'Der Zähler beginnt von vorn.', 'Erledigt');
        if (ok) act.command(printer, { command: 'maintenance', what: x.what, head: x.head ?? null }, 'Wartung');
      } }))),
    h('p', { class: 't-caption2 tertiary' }, 'Gezählt nach jedem Druck: Filament je Düse (Glow/CF nutzen normale Düsen schnell ab), Drucke seit dem Reinigen, Tage seit dem Schmieren.')]);
}

export function calibrationPanel(printer, st) {
  const s = st.status;
  if (!s || !st.capabilities?.autoCalibrate || store.session.user?.role === 'member') return null;   // owner only (server enforces)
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

// ---------- Filament kalibrieren (calibration/ on the server; the app's CalibrationOverviewView) ----------

const CLOUD_PRINTERS = ['snapmakerU1', 'kobraS1'];
const calData = () => resource('calibration', '/api/calibration', { maxAge: 10000 });
const calReload = () => resource('calibration', '/api/calibration', { maxAge: 0 });
const picks = new Map();   // test id -> chosen step index
const calBusy = new Set();  // test ids / saved values being saved or removed (no double tap)
// The routes answer with the whole calibration state: use it directly – a reload started before the change could
// otherwise bring back a test that is already saved (review 06.12.).
const calApply = (r) => { if (r && Array.isArray(r.pending) && r.results) setResource('calibration', r); else calReload(); changed(); };
let starting = false;      // a test is being prepared (no second tap)

function headFilaments(s) {
  // Kobra S1 (one nozzle, ACE Pro): every ACE slot can be tested – filament n of the slice comes from slot n
  const slots = (s.tools?.length || 1) <= 1 && Boolean(s.filamentBox) && (s.filaments?.length || 0) > 1;
  const n = slots ? Math.min(4, s.filaments.length) : Math.max(1, Math.min(4, s.tools?.length || 1));
  return Array.from({ length: n }, (_, k) => {
    const a = s.ace?.headSlots?.[k];
    const f = s.filaments?.[k];
    const material = (a?.present && a.material) || (f?.present && f.type) || null;
    return { head: k, slot: slots, material, color: (a?.present && a.color) || (f?.present && f.color) || '#FFFFFF' };
  });
}

function fmtValue(kind, v) {
  if (kind === 'temperature') return `${Math.round(v)} °C`;
  if (kind === 'flow') return `Fluss ${v.toFixed(3)}`;
  if (kind === 'pressureAdvance') return `PA ${v.toFixed(3)}`;
  if (kind === 'retraction') return `Rückzug ${v.toFixed(1)} mm`;
  return `max. ${v.toFixed(1)} mm³/s`;
}

export function filamentCalibrationPanel(printer, st) {
  const s = st.status;
  if (!s || !CLOUD_PRINTERS.includes(printer.model)) return null;
  const d = calData();
  if (!d) {
    const err = resourceError('calibration');
    return ui.panel('Filament kalibrieren', 'steps', err ? h('p', { class: 't-footnote c-red' }, `Nicht ladbar: ${err.message}`) : ui.spinner(null, 'start'));
  }
  const content = [h('p', { class: 't-footnote secondary' },
    'Testdrucke wie in der App: Temperatur, Fluss, Pressure Advance, Rückzug und max. Fluss. Danach wählst du die beste Stufe – der Wert gilt ab dann bei jedem Slicen mit diesem Material.')];
  for (const t of d.pending.filter((x) => x.printerModel === printer.model)) {
    const kindName = d.kinds.find((k) => k.id === t.kind)?.name ?? t.kind;
    const sel = h('select', { class: 'field', 'aria-label': 'Beste Stufe', 'data-key': t.id, onchange: (e) => picks.set(t.id, Number(e.target.value)) },
      h('option', { value: '' }, 'Beste Stufe wählen …'),
      t.steps.map((x) => h('option', { value: String(x.index), selected: picks.get(t.id) === x.index }, `${x.label} (${x.zFrom}–${x.zTo} mm)`)));
    content.push(ui.divider(),
      h('p', { class: 't-subheadline w600' }, `${kindName}: ${t.material} (${t.printerModel === 'kobraS1' ? 'Fach' : 'Kopf'} ${t.head + 1})`),
      h('p', { class: 't-caption secondary' }, `${t.note} ${d.kinds.find((k) => k.id === t.kind)?.summary ?? ''}`),
      sel,
      h('div', { class: 'btn-wrap' },
        ui.button('Wert speichern', { size: 'sub', prominent: true, disabled: calBusy.has(t.id), onClick: async () => {
          if (!picks.has(t.id)) { ui.toast('Bitte zuerst die beste Stufe wählen.'); return; }
          calBusy.add(t.id); changed();
          let r = null;
          try {
            r = await post('/api/calibration/result', { testId: t.id, step: picks.get(t.id) });
            ui.toast(`Gespeichert: ${t.material} ${fmtValue(r.saved.kind, r.saved.value)}`);
          } catch (err) { ui.showError('Speichern fehlgeschlagen', err.message); }
          calBusy.delete(t.id); calApply(r);
        } }),
        ui.plain('Verwerfen', { cls: 't-caption', disabled: calBusy.has(t.id), onClick: async () => {
          calBusy.add(t.id); changed();
          let r = null;
          try { r = await del(`/api/calibration/tests/${t.id}`); } catch (err) { ui.showError('Verwerfen fehlgeschlagen', err.message); }
          calBusy.delete(t.id); calApply(r);
        } })));
  }
  const saved = d.results[printer.model] ?? {};
  const mats = Object.keys(saved).filter((m) => Object.keys(saved[m]).length);
  if (mats.length) {
    content.push(ui.divider(), h('p', { class: 't-caption w600' }, 'Gespeicherte Werte'));
    // each value can be removed again (a wrong step picked): later slices of that material use the profile again
    for (const m of mats) {
      for (const [k, v] of Object.entries(saved[m])) {
        content.push(h('div', { class: 'cal-saved', 'data-key': `${m}/${k}` }, h('span', { class: 't-footnote grow' }, `${m}: ${fmtValue(k, v.value)}`),
          ui.plain('Löschen', { cls: 't-caption', onClick: async () => {
            const ok = await ui.actionSheet({ title: `${m}: ${fmtValue(k, v.value)} löschen?`, message: 'Danach slict MakerSlice dieses Material wieder mit dem Wert aus dem Profil.',
              actions: [{ label: 'Löschen', value: true, destructive: true }] });
            if (!ok) return;
            let r = null;
            try { r = await del(`/api/calibration/${encodeURIComponent(printer.model)}/${encodeURIComponent(m)}/${encodeURIComponent(k)}`); } catch (err) { ui.showError('Löschen fehlgeschlagen', err.message); }
            calApply(r);
          } })));
      }
    }
  }
  content.push(ui.button(starting ? 'Wird vorbereitet …' : 'Testdruck vorbereiten …', { iconName: 'steps', prominent: true, wide: true, disabled: starting, onClick: () => startTest(printer, s, d) }));
  return ui.panel('Filament kalibrieren', 'steps', content);
}

async function startTest(printer, s, d) {
  const heads = headFilaments(s).filter((x) => x.material);
  if (!heads.length) { ui.showError('Kein Filament erkannt', 'Bitte zuerst einen Kopf mit Filament laden.'); return; }
  let head = heads[0];
  let kind = d.kinds[0].id;
  const ok = await ui.alertDialog({
    title: 'Testdruck vorbereiten',
    message: 'Der Test wird in der Cloud geslict und landet in der Bibliothek. Drucken startest du dort selbst.',
    build: () => [
      h('p', { class: 't-caption secondary' }, 'Filament'),
      choice(heads.map((x) => ({ value: x, label: `${x.slot ? 'Fach' : 'Kopf'} ${x.head + 1}: ${x.material}` })), head, (v) => { head = v; }),
      h('p', { class: 't-caption secondary' }, 'Test'),
      choice(d.kinds.map((k) => ({ value: k.id, label: `${k.name} (${k.effort})` })), kind, (v) => { kind = v; }),
    ],
    buttons: [{ label: 'Abbrechen', value: false, cancel: true }, { label: 'Slicen', value: true, primary: true }],
  });
  if (!ok || starting) return;
  starting = true; changed();
  try {
    await post('/api/calibration/start', { printerModel: printer.model, printerId: printer.id, head: head.head,
      material: head.material, color: /^#[0-9A-Fa-f]{6}$/.test(head.color || '') ? head.color : '#FFFFFF', kind });
    ui.toast('Wird in der Cloud geslict – danach in der Bibliothek drucken und hier die beste Stufe eintragen.', 5000);
  } catch (err) { ui.showError('Test nicht gestartet', err.message); }
  starting = false;
  calReload(); changed();
}

// A vertical single choice that keeps its own state (inside a dialog nothing re-renders).
function choice(options, value, onPick) {
  const el = h('div', { class: 'segmented vertical', role: 'group' },
    options.map((o) => h('button', { type: 'button', 'aria-pressed': String(o.value === value) }, o.label)));
  [...el.children].forEach((b, i) => {
    b.onclick = () => {
      [...el.children].forEach((x, k) => x.setAttribute('aria-pressed', String(k === i)));
      onPick(options[i].value);
    };
  });
  return el;
}

// ---------- page "Filament & Kalibrierung" (#/drucker/<id>/wartung) ----------

export const hasCare = (printer, st) => !!(st?.capabilities?.filament || st?.capabilities?.autoCalibrate || CLOUD_PRINTERS.includes(printer.model));

// ---------- "Zu tun": what is needed or recommended now, with a jump to the place where it is done ----------
const ABRASIVE = /glow|cf|gf|marble/i;
export function todoPanel(printer, st) {
  const s = st.status;
  if (!s) return null;
  const items = [];   // {level: 'problem' | 'warning' | 'tip', title, detail, go}
  const go = (id) => () => document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  const sp = st.startPrefs ?? {};
  for (const h_ of sp.uncalibrated ?? []) {
    items.push({ level: 'problem', title: `Kopf ${h_ + 1}: Düsenversatz messen`, go: go('care-auto'),
      detail: 'Neue Düse – ohne Messung liegen bei Mehrfarb-Drucken die Farben versetzt. Druckplatte abnehmen, dann „Automatisch kalibrieren → Düsenversatz“.' });
  }
  const fil = s.filaments ?? [];
  fil.forEach((f, k) => {
    const type = `${f?.type ?? ''} ${f?.subType ?? ''}`;
    if (f?.present && ABRASIVE.test(type) && !(sp.hardened ?? []).includes(k)) {
      items.push({ level: 'warning', title: `Kopf ${k + 1}: abrasives Filament in normaler Düse`, go: null,
        detail: `${f.displayName || type.trim()} schleift Messing/Edelstahl schnell aus. Gehärtete Düse einsetzen und auf der Druckerseite unter „Vor jedem Druck → Gehärtete Düse“ markieren.` });
    }
  });
  const d = calData();
  const pend = (d?.pending ?? []).filter((x) => x.printerModel === printer.model);
  for (const t of pend) items.push({ level: 'warning', title: `Testdruck auswerten: ${t.material}`, go: go('care-filcal'), detail: 'Beste Stufe wählen und speichern – dann gilt der Wert bei jedem Slicen.' });
  if (d) {
    const saved = d.results?.[printer.model] ?? {};
    const mats = [...new Set(fil.filter((f) => f?.present && f.type).map((f) => f.type.toUpperCase()))];
    const raw = mats.filter((m) => !Object.keys(saved).some((x) => x.toUpperCase() === m && Object.keys(saved[x] ?? {}).length));
    if (raw.length) items.push({ level: 'tip', title: `${raw.join(', ')}: noch nicht kalibriert`, go: go('care-filcal'),
      detail: 'Für die besten Ergebnisse je Material einmal Temperatur- und Flusstest drucken (je ca. 15–25 min). Danach stimmt jeder Druck mit diesem Filament.' });
  }
  const hum = Math.max(-1, ...(s.ace?.units ?? []).filter((u) => u.connected && u.humidity != null).map((u) => u.humidity));
  if (hum > 40 && fil.some((f) => f?.present && /^(PETG|TPU|PA|PC)/i.test(f.type ?? ''))) {
    items.push({ level: 'warning', title: `${Math.round(hum)} % Feuchte im ACE`, go: go('care-fil'), detail: 'PETG nimmt Wasser auf (Fäden, Bläschen, spröde). 4 h bei 65 °C trocknen.' });
  }
  for (const m of (st.maintenance ?? []).filter((x) => x.due)) items.push({ level: 'warning', title: m.title, detail: m.detail, go: go('care-maint') });
  const unknown = fil.map((f, k) => (f?.present && !(st.spools?.[k]?.grams != null) ? k + 1 : null)).filter(Boolean);
  if (unknown.length && st.spools) items.push({ level: 'tip', title: `Füllstand eintragen: Kopf ${unknown.join(', ')}`, go: go('care-spool'), detail: 'Dann warnt MakerSlice vor einem Druck, der eine Rolle leer laufen ließe.' });
  if (s.defect && !s.defect.main) items.push({ level: 'tip', title: 'Kamera-KI ist aus', go: go('care-ai'), detail: 'Sie erkennt Spaghetti und eine nicht leere Platte und pausiert rechtzeitig.' });
  const LV = { problem: ['c-red', 'xmark-circle-fill'], warning: ['c-orange', 'warn-fill'], tip: ['c-accent', 'info'] };
  const order = { problem: 0, warning: 1, tip: 2 };
  items.sort((a, b) => order[a.level] - order[b.level]);
  return ui.panel('Zu tun', 'list-rect', items.length
    ? items.map((x) => h('div', { class: 'fc-row' }, icon(LV[x.level][1], LV[x.level][0]),
      h('div', { class: 'grow' }, h('div', { class: 't-subheadline w600' }, x.title), h('div', { class: 't-footnote secondary' }, x.detail)),
      x.go && ui.plain('Hin', { cls: 't-footnote', onClick: x.go })))
    : [h('p', { class: 't-footnote c-green' }, icon('check-circle-fill'), ' Alles erledigt – Drucker kalibriert, Rollen erfasst, nichts fällig.')]);
}

// Number of problems and warnings of "Zu tun" (tips not counted) – shown on the printer page.
export function careTodo(printer, st) {
  try {
    const el = todoPanel(printer, st);
    return el ? el.querySelectorAll('.icon.c-red, .icon.c-orange').length : 0;
  } catch { return 0; }
}

export function careView(printer, back) {
  const st = store.states[printer.id];
  const nav = ui.navBar({ title: 'Filament & Kalibrierung', left: back });
  if (!st?.status) {
    return { nav, body: st?.error ? h('p', { class: 'callout-line c-red pad' }, icon('xmark-octagon'), h('span', null, st.error)) : ui.spinner('Verbinde …', 'pad') };
  }
  const safe = (fn) => { try { return fn(printer, st); } catch (err) { console.error(err); return null; } };
  return { nav, body: h('div', { class: 'stack' }, busyLine(printer),
    safe(todoPanel),
    h('div', { id: 'care-spool' }, safe(spoolPanel)), h('div', { id: 'care-cost' }, safe(costPanel)), h('div', { id: 'care-fil' }, safe(filamentPanel)),
    h('div', { id: 'care-auto' }, safe(calibrationPanel)), h('div', { id: 'care-filcal' }, safe(filamentCalibrationPanel)),
    h('div', { id: 'care-maint' }, safe(maintenancePanel)), h('div', { id: 'care-ai' }, safe(defectPanel))) };
}
