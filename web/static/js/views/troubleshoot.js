// "Problem-Helfer" on the printer page (port of the app's PrintTroubleshooter / TroubleshootView): pick what went wrong
// and the head, get the steps that help – cheap checks first, one change at a time, a test print where a value has to
// be found. Slicer settings go into the expert values of this printer model (expert.js), filament values are stored
// like a calibration result (POST /api/calibration/value). Test prints are only offered (care page), never started.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import { get, post } from '../api.js';
import { changed } from '../store.js';
import { loadOptions, saveOptions } from './expert.js';

const PROBLEMS = [
  ['stringing', 'Fäden', 'Feine Fäden oder Härchen zwischen Stellen, die nicht verbunden sein sollen.'],
  ['blobs', 'Pickel und Naht', 'Knubbel auf der Wand oder eine deutliche Linie, wo jede Schicht beginnt.'],
  ['warping', 'Ecken heben sich', 'Ecken oder Ränder biegen sich während des Drucks vom Bett hoch.'],
  ['firstLayer', 'Erste Schicht hält nicht', 'Linien der ersten Schicht lösen sich, verschieben sich oder kleben an der Düse.'],
  ['gaps', 'Lücken, dünne Wände', 'Löcher in Flächen, dünne oder raue Wände, Klackern am Extruder, zermahlenes Filament.'],
  ['weakLayers', 'Schichten halten nicht', 'Das Teil bricht leicht entlang der Schichten oder hat Risse.'],
  ['overhangs', 'Überhänge hängen durch', 'Schräge oder frei hängende Kanten rollen sich ein oder hängen nach unten.'],
  ['elephantFoot', 'Unterkante quillt', 'Die untersten Schichten sind breiter als der Rest (Elefantenfuß).'],
  ['supportsStuck', 'Stützen gehen schwer ab', 'Stützen kleben am Teil, die Unterseite reißt beim Lösen auf.'],
  ['supportsFall', 'Stützen fallen um', 'Stützen lösen sich, kippen um oder brechen während des Drucks.'],
];
// Nozzle temperature and maximum flow the profiles start from when nothing is calibrated (Snapmaker / generic U1).
const TEMP = { PLA: 220, 'PLA-GLOW': 220, 'PLA-CF': 220, PETG: 240, 'PETG-CF': 245, ABS: 260, ASA: 260, TPU: 230, PA: 270 };
const MAXFLOW = { PLA: 21, 'PLA-GLOW': 18, 'PLA-CF': 15, PETG: 12, 'PETG-CF': 10, ABS: 16, ASA: 16, TPU: 3.5, PA: 10 };

const state = new Map();   // printerId → {open, problem, head, cal}

function dryingHint(t) {
  if (t.startsWith('PLA')) return 'PLA trocknet bei 45–50 °C in 4–6 Stunden.';
  if (t.startsWith('PETG') || t.startsWith('PCTG')) return 'PETG trocknet bei 60–65 °C in 4–6 Stunden.';
  if (t.startsWith('TPU')) return 'TPU trocknet bei 50–55 °C in 4–6 Stunden.';
  if (t.startsWith('ABS') || t.startsWith('ASA')) return `${t} trocknet bei 65–80 °C in 4 Stunden.`;
  if (t.startsWith('PA')) return 'PA (Nylon) trocknet bei 70–80 °C in 8–12 Stunden.';
  return 'Temperatur und Zeit stehen meist auf der Spule.';
}

function fixesFor(problem, ctx) {
  const { type, temp, maxFlow, care } = ctx;
  const petg = type.startsWith('PETG');
  const hotEnclosure = /^(ABS|ASA|PC|PA)/.test(type);
  const dry = { title: 'Filament trocknen', detail: `Feuchtes ${type} knistert, zieht Fäden und wird spröde. ${dryingHint(type)} Erst danach Einstellungen ändern – sonst sucht man an der falschen Stelle.` };
  const clean = { title: 'Platte reinigen', detail: 'Fett von Fingern verhindert die Haftung: Platte mit warmem Wasser und Spülmittel abwaschen und gut trocknen (oder Isopropanol). Kein Aceton, es greift PEI an.' };
  const tempFix = (d, why) => ({ title: `Düse ${d > 0 ? 'wärmer' : 'kühler'}: ${temp} → ${temp + d} °C`, detail: `${why} Gilt danach für ${type} an diesem Drucker (wie ein Kalibrierwert).`, value: ['temperature', temp + d] });
  const test = (kind, title, detail) => ({ title, detail, test: kind, care });
  const slower = Math.round(maxFlow * 0.8 * 10) / 10;
  const out = [];
  switch (problem) {
    case 'stringing':
      out.push(dry, test('retraction', 'Rückzug-Test drucken', 'Zeigt die kleinste Rückzuglänge ohne Fäden. Zu viel Rückzug zieht weiches Filament in die heiße Zone und kann die Düse verstopfen.'));
      out.push(tempFix(-5, 'Heißes Filament läuft während der Leerfahrten nach. In 5-°C-Schritten senken, bis die Fäden weniger werden – nicht so weit, dass die Schichten schlecht halten.'));
      out.push(test('temperature', 'Temperaturturm drucken', 'Zeigt auf einen Blick, bei welcher Temperatur Fäden, Brücken und Oberfläche am besten sind.'));
      break;
    case 'blobs':
      out.push({ title: 'Naht in Ecken verstecken', detail: 'Bei eckigen Teilen verschwindet der Schichtbeginn in einer Ecke. Bei runden Teilen ist „Ausgerichtet hinten“ besser.', expert: { seam_position: 'nearest' } });
      out.push(test('pressureAdvance', 'Pressure Advance testen', 'Knubbel an Ecken und am Nahtpunkt kommen vom Druck in der Düse. Pressure Advance baut ihn rechtzeitig ab.'));
      out.push(test('retraction', 'Rückzug-Test drucken', 'Läuft vor dem Schichtbeginn Material nach, bleibt dort ein Knubbel.'));
      out.push(tempFix(-5, 'Zu heißes Filament quillt nach.'), dry);
      break;
    case 'warping':
      out.push({ title: 'Brim 8 mm', detail: 'Ein Rand um das Teil hält Ecken und kleine Flächen fest. Breite wird gespeichert – beim Slicen „Brim“ einschalten.', expert: { brim_width: '8' } });
      out.push(clean);
      if (hotEnclosure) out.push({ title: 'Haube zu, keine Zugluft', detail: `${type} schrumpft beim Abkühlen stark. Haube geschlossen halten, Kammer vorheizen (Wartung → Kammer vorheizen), Teil im warmen Drucker abkühlen lassen.` });
      out.push({ title: 'Bett 5 °C wärmer', detail: 'Hält die unteren Schichten weicher und haftender. Beim U1 in Snapmaker Orca oder über „Alle Slicer-Einstellungen“ der Platte einstellen.' });
      break;
    case 'firstLayer':
      out.push(clean);
      out.push({ title: 'Erste Schicht langsamer (30 / 40 mm/s)', detail: 'Langsam hat die erste Schicht Zeit, sich auf die Platte zu legen. (PETG bekommt das schon automatisch.)', expert: { initial_layer_speed: '30', initial_layer_infill_speed: '40' } });
      if (petg) out.push({ title: 'Strukturierte Platte für PETG', detail: 'Auf glattem PEI haftet PETG zu stark und kann die Beschichtung herausreißen – beim Slicen „Strukturierte PEI-Platte“ wählen.' });
      out.push({ title: 'Bett wird vor jedem Druck vermessen', detail: 'MakerSlice schaltet die Bettvermessung beim U1 vor jedem Start ein. Nach einem Plattenwechsel lohnt zusätzlich „Wartung → Automatisch kalibrieren → Bett“.' });
      out.push({ title: 'Abstand Düse–Bett prüfen', detail: 'Die erste Schicht soll leicht flachgedrückt sein, ohne Lücken zwischen den Linien. Rund und lose: Düse etwas näher (Z-Offset am Drucker in 0,02-mm-Schritten). Durchsichtig und rau: etwas weiter weg.' });
      break;
    case 'gaps':
      out.push({ title: 'Tempo am Drucker prüfen', detail: 'Steht das Tempo über 100 %, schafft der Extruder die Menge nicht und zermahlt das Filament. Auf der Druckerseite auf 100 % stellen.' });
      out.push({ title: `Max. Fluss senken (${String(maxFlow).replace('.', ',')} → ${String(slower).replace('.', ',')} mm³/s)`, detail: `Druckt langsamer, wo die Düse sonst nicht genug Filament schmelzen kann. Gilt danach für ${type} an diesem Drucker.`, value: ['maxFlow', slower] });
      out.push(tempFix(5, 'Wärmeres Filament fließt leichter durch die Düse.'));
      out.push(test('flow', 'Fluss testen', 'Lücken in Deckflächen bei sonst sauberem Druck: Fluss in 2–3-%-Schritten anpassen.'));
      out.push({ title: 'Düse prüfen', detail: 'Eine teilweise verstopfte Düse fördert zu wenig: Kaltzug (Cold Pull) oder Düse tauschen; den Schlauch zum Kopf auf Knicke prüfen.' }, dry);
      break;
    case 'weakLayers':
      out.push(tempFix(5, 'Heißere Schichten verschmelzen besser miteinander.'));
      out.push({ title: `Langsamer drucken (max. Fluss ${String(maxFlow).replace('.', ',')} → ${String(slower).replace('.', ',')} mm³/s)`, detail: 'Mehr Zeit in der heißen Düse: das Filament ist ganz geschmolzen und verbindet sich besser.', value: ['maxFlow', slower] });
      out.push({ title: '4 Wände', detail: 'Mehr Wände tragen Kräfte zwischen den Schichten besser als mehr Füllung – beim Slicen „4 Wände“ wählen.' }, dry);
      break;
    case 'overhangs':
      out.push({ title: 'Überhänge langsamer drucken', detail: 'Wände über freier Luft werden langsam und mit vollem Lüfter gedruckt.', expert: { enable_overhang_speed: '1' } });
      out.push(tempFix(-5, 'Kühleres Filament erstarrt schneller und hängt weniger durch.'));
      out.push({ title: 'Teil anders hinlegen', detail: 'Oft verschwindet der Überhang, wenn das Teil gedreht oder auf eine andere Seite gelegt wird – beim Slicen „Auf der Platte → Hinlegen auf“.' });
      out.push({ title: 'Stützen ab etwa 60°', detail: 'Steilere Überhänge brauchen Stützen – die Form-Tipps beim Slicen schalten sie nur dort ein, wo es nötig ist.' });
      break;
    case 'elephantFoot':
      out.push({ title: 'Elefantenfuß ausgleichen (0,2 mm)', detail: 'Die erste Schicht wird um diesen Betrag nach innen gezogen und quillt dann auf die richtige Breite.', expert: { elefant_foot_compensation: '0.2' } });
      out.push({ title: 'Düse nicht zu nah', detail: 'Ist die Düse beim ersten Layer zu nah am Bett, wird die Schicht breitgequetscht. Z-Offset am Drucker in 0,02-mm-Schritten erhöhen.' });
      break;
    case 'supportsStuck':
      if (petg) out.push({ title: 'Mehr Abstand für PETG (0,28 mm, seitlich 0,6 mm)', detail: 'PETG verschweißt mit sich selbst. Mit etwas mehr Luft brechen die Stützen sauber ab.', expert: { support_top_z_distance: '0.28', support_object_xy_distance: '0.6' } });
      else out.push({ title: 'Abstand oben 0,25 mm', detail: 'Eine Schichthöhe plus 0,05 mm: Die Stützen tragen noch, lösen sich aber leicht.', expert: { support_top_z_distance: '0.25' } });
      out.push({ title: 'Abstand unten 0,2 mm', detail: 'Wo Stützen auf dem Teil stehen, bleibt eine Schicht Luft.', expert: { support_bottom_z_distance: '0.2' } });
      out.push({ title: 'Kontaktschicht aus anderem Material', detail: 'Mit einem zweiten Kopf: nur die Kontaktschicht aus einem Material, das nicht am Teil haftet (PLA unter PETG, PETG unter PLA) – beim Slicen „Stütz-Material“.' });
      break;
    case 'supportsFall':
      out.push({ title: 'Brim einschalten', detail: 'Der Rand läuft auch um die Füße der Stützen und hält hohe, schmale Stützen am Bett – beim Slicen „Brim“ einschalten.' });
      out.push({ title: 'Stützen dichter (2 mm)', detail: 'Mehr Linien stützen sich gegenseitig und kippen nicht so leicht.', expert: { support_base_pattern_spacing: '2' } });
      out.push(dry);
      break;
    default:
  }
  return out;
}

async function loadCal(s) {
  try { s.cal = await get('/api/calibration'); } catch { s.cal = { results: {} }; }
  changed();
}

export function troubleshootPanel(printer, st) {
  if (!['snapmakerU1', 'kobraS1'].includes(printer.model) || !st?.status) return null;
  if (!state.has(printer.id)) state.set(printer.id, { open: false, problem: null, head: 0, cal: null, done: new Set() });
  const s = state.get(printer.id);
  const toggle = () => { s.open = !s.open; if (s.open && !s.cal) loadCal(s); changed(); };
  const head = h('button', { type: 'button', class: 'prow x-open', onclick: toggle, 'aria-expanded': String(s.open) },
    h('span', { class: 't-body grow' }, 'Etwas ist schiefgegangen?'), h('span', { class: 't-caption secondary' }, s.open ? 'ausblenden' : 'Problem-Helfer'), icon(s.open ? 'chev-ud' : 'chev-r', 'tertiary'));
  if (!s.open) return ui.panel('Problem-Helfer', 'warn', head);
  const fils = st.status.filaments ?? [];
  const word = printer.model === 'kobraS1' ? 'Fach' : 'Kopf';
  const typeOf = (i) => String(fils[i]?.type || 'PLA').toUpperCase();
  const type = typeOf(s.head);
  const saved = s.cal?.results?.[printer.model]?.[type] ?? s.cal?.results?.[printer.model]?.[type.split('-')[0]] ?? {};
  const temp = Math.round(saved.temperature?.value ?? TEMP[type] ?? TEMP[type.split('-')[0]] ?? 220);
  const maxFlow = saved.maxFlow?.value ?? MAXFLOW[type] ?? 12;
  const care = `#/drucker/${printer.id}/wartung`;
  const opts = loadOptions(printer.model);

  async function apply(f, key) {
    if (f.expert) {
      const o = loadOptions(printer.model);
      Object.assign(o, f.expert);
      saveOptions(printer.model, o);
      ui.toast('Für die nächsten Slices dieses Druckers gespeichert (Experte).', 3000);
    } else if (f.value) {
      try {
        await post('/api/calibration/value', { printerModel: printer.model, material: type, kind: f.value[0], value: f.value[1] });
        await loadCal(s);
        ui.toast(`Für ${type} an diesem Drucker gespeichert.`, 3000);
      } catch (err) { ui.showError('Nicht gespeichert', err.message); return; }
    }
    s.done.add(key); changed();
  }

  const content = [head,
    h('div', { class: 'x-pages ts-problems' }, PROBLEMS.map(([id, title]) => h('button', {
      type: 'button', class: ['chip', 'x-page', s.problem === id && 'active'], onclick: () => { s.problem = id; changed(); },
    }, title)))];
  if (fils.length > 1) {
    content.push(h('div', { class: 'prow' }, h('span', { class: 't-body grow' }, 'Filament'),
      ui.segmented(fils.slice(0, 4).map((f, i) => ({ value: i, label: `${i + 1} ${f?.present ? (f.type || '?') : '–'}` })), s.head, (v) => { s.head = v; changed(); }, { label: word })));
  }
  if (s.problem) {
    const p = PROBLEMS.find((x) => x[0] === s.problem);
    content.push(h('p', { class: 't-caption secondary' }, p[2], ` Schritte für ${type} (${word} ${s.head + 1}) – der Reihe nach, eine Änderung auf einmal:`));
    fixesFor(s.problem, { type, temp, maxFlow, care }).forEach((f, i) => {
      const key = `${s.problem}-${s.head}-${i}`;
      const already = f.expert && Object.entries(f.expert).every(([k, v]) => opts[k] === v);
      content.push(h('div', { class: 'tip-row' },
        h('p', { class: 't-subheadline w600' }, `${i + 1}. ${f.title}`),
        h('p', { class: 't-caption secondary' }, f.detail),
        (f.expert || f.value) && (s.done.has(key) || already
          ? h('p', { class: 't-caption c-green' }, '✓ übernommen')
          : ui.plain('Übernehmen', { cls: 't-caption', onClick: () => apply(f, key) })),
        f.test && ui.plain('Testdruck auf der Wartungsseite …', { cls: 't-caption', onClick: () => { location.hash = f.care; } })));
    });
  }
  return ui.panel('Problem-Helfer', 'warn', content);
}
