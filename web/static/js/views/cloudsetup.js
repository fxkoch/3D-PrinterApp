// Settings → "Profi-Slicing" (DESIGN.md 3.16, API.md 16.2): GitHub repository, branch and fine-grained token (write
// only), token expiry and visibility of the repository, connection check, setup steps. Also the settings row and the
// orange badge of the settings tab when the token runs out within 14 days.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import * as fmt from '../format.js';
import { post, put } from '../api.js';
import { store, changed, resource, setResource, resourceError } from '../store.js';

const C = { repo: null, branch: null, token: '', removeToken: false, saving: false, checking: false, error: null };
const REPO = /^[A-Za-z0-9-]{1,39}\/[A-Za-z0-9._-]{1,100}$/;
const BRANCH = /^[A-Za-z0-9._/-]{1,100}$/;

const config = () => resource('cloud', '/api/cloud', { maxAge: 60000 });

// Badge "!" on the settings tab (DESIGN 2): only from an already loaded config, never triggers a request.
export function tokenBadge() {
  const c = store.res.cloud?.data;
  return !!(c?.tokenSet && c.tokenExpiresAt != null && c.tokenDaysLeft != null && c.tokenDaysLeft <= 14);
}

export function settingsRows() {
  if (!store.session.features?.cloud) return [];
  const c = config();
  const value = c ? (c.worker?.online ? 'Mac bereit' : c.configured ? 'Eingerichtet' : 'Nicht eingerichtet') : (resourceError('cloud') ? '–' : '');
  return [ui.group({ header: 'Slicen' },
    ui.navRow({ iconName: 'cloud', label: 'Profi-Slicing (OrcaSlicer)', value, warn: tokenBadge(), href: '#/einstellungen/profi-slicing' }))];
}

// The owner's Mac as local slicer (API.md 16.7): jobs go there first, GitHub only when it does not answer.
export function macPanel(c) {
  const w = c?.worker;
  if (!w) return null;
  const seen = w.lastSeen ? fmt.logDate(w.lastSeen) : 'noch nie';
  return ui.group({ header: 'Mac als Slicer', footer: 'Ist der Mac an, slict er – meist in Sekunden bis wenigen Minuten. Schläft er oder antwortet nicht, übernimmt GitHub automatisch.' },
    h('div', { class: 'row' }, h('span', null, 'Status'),
      h('span', { class: ['value', w.online ? 'c-green' : 'secondary'] }, w.online ? (w.busy ? 'Slict gerade' : 'Bereit') : 'Nicht erreichbar')),
    h('div', { class: 'row' }, h('span', null, 'OrcaSlicer'), h('span', { class: 'value' }, w.orca || '–')),
    !w.online && h('div', { class: 'row' }, h('span', null, 'Zuletzt gemeldet'), h('span', { class: 'value' }, seen)),
    w.jobsDone > 0 && h('div', { class: 'row' }, h('span', null, 'Seit dem Start geslict'), h('span', { class: 'value num' }, String(w.jobsDone))));
}

export function expiryText(c) {
  if (!c?.tokenSet) return '–';
  if (c.tokenExpiresAt == null) return 'ohne Ablaufdatum';
  const d = c.tokenDaysLeft;
  const when = fmt.shortDate(c.tokenExpiresAt);
  if (d == null) return when;
  if (d < 0) return `${when} (abgelaufen)`;
  return `${when} (noch ${d} ${d === 1 ? 'Tag' : 'Tage'})`;
}

function clearTokenInput() {
  const el = document.querySelector('[name="cloud-token"]');
  if (el) el.value = '';
}

const valid = () => REPO.test((C.repo ?? '').trim()) && (!(C.branch ?? '').trim() || (BRANCH.test(C.branch.trim()) && !C.branch.includes('..')));

async function save({ thenCheck = true } = {}) {
  if (C.saving || !valid()) return false;
  C.saving = true; C.error = null; changed();
  const body = { repository: C.repo.trim(), branch: (C.branch ?? '').trim() };
  if (C.token.trim()) body.token = C.token.trim();
  else if (C.removeToken) body.token = null;
  const newToken = !!body.token;
  try {
    const r = await put('/api/cloud', body);
    setResource('cloud', r);
    C.token = ''; C.removeToken = false;
    clearTokenInput();
    C.saving = false; changed();
    if (thenCheck && newToken) await check();
    return true;
  } catch (err) {
    C.saving = false; C.error = err.message; changed();
    await ui.showError(err.title || 'Sichern fehlgeschlagen', err.message);
    return false;
  }
}

async function check() {
  if (C.checking) return;
  const cur = store.res.cloud?.data;
  const dirty = C.token.trim() || C.removeToken || (C.repo ?? '').trim() !== (cur?.repository ?? '') || (C.branch ?? '').trim() !== (cur?.branch ?? '');
  if (dirty && !(await save({ thenCheck: false }))) return;
  C.checking = true; changed();
  try { setResource('cloud', await post('/api/cloud/check')); } catch (err) {
    const c = store.res.cloud?.data;
    if (c) setResource('cloud', { ...c, check: { ok: false, at: Date.now() / 1000, message: err.message } });
  }
  C.checking = false; changed();
}

const field = (name, attrs) => h('input', { class: 'field', name, 'data-key': name, autocomplete: 'off', autocapitalize: 'off', autocorrect: 'off', spellcheck: 'false', ...attrs });

export function cloudSetupView({ back }) {
  const c = config();
  if (c && C.repo === null) { C.repo = c.repository ?? ''; C.branch = c.branch ?? ''; }
  const nav = ui.navBar({ title: 'Profi-Slicing', left: back, right: ui.navText('Sichern', () => save(), { bold: true, disabled: !c || C.saving || !valid() }) });
  if (!c) {
    const err = resourceError('cloud');
    return { nav, body: err ? h('p', { class: 'callout-line c-red' }, icon('xmark-octagon'), h('span', null, err.message)) : ui.spinner(null, 'pad') };
  }
  const stored = c.tokenSet && !C.removeToken;
  const canCheck = valid() && (stored || !!C.token.trim()) && !C.checking && !C.saving;
  const showToken = c.tokenSet && (c.check || c.tokenExpiresAt != null || c.repoPrivate != null);
  return {
    nav,
    body: h('div', { class: 'settings-page cloud-setup' },
      ui.group({}, h('div', { class: 'row multiline' }, h('p', { class: 't-callout' },
        'MakerSlice nutzt den echten OrcaSlicer mit den offiziellen Profilen von Snapmaker bzw. Anycubic – zuerst auf deinem Mac, sonst kostenlos auf einem GitHub-Rechner. Der fertige G-Code kommt zurück in die Bibliothek.'))),
      macPanel(c),
      ui.group({ header: 'GitHub', footer: 'Der Token liegt nur auf netzpi (nur für den Dienst lesbar) und wird nie angezeigt oder an den Browser geschickt.' },
        h('div', { class: 'row' }, field('cloud-repo', {
          type: 'text', placeholder: 'Repository (Besitzer/Name)', 'aria-label': 'Repository (Besitzer/Name)', value: C.repo ?? '', maxlength: '140',
          oninput: (e) => { const was = valid(); C.repo = e.target.value; if (was !== valid()) changed(); },
        })),
        h('div', { class: 'row' },
          field('cloud-token', {
            type: 'password', placeholder: stored ? 'Gespeichert – leer lassen zum Behalten' : 'Zugangs-Token', 'aria-label': 'Zugangs-Token', maxlength: '255',
            oninput: (e) => { const had = !!C.token.trim(); C.token = e.target.value; if (had !== !!C.token.trim()) changed(); },
          }),
          stored && ui.plain('Entfernen', { onClick: () => { C.removeToken = true; C.token = ''; clearTokenInput(); changed(); } })),
        h('div', { class: 'row' }, field('cloud-branch', {
          type: 'text', placeholder: 'Branch mit dem Workflow (leer = Standard)', 'aria-label': 'Branch mit dem Workflow', value: C.branch ?? '', maxlength: '100',
          oninput: (e) => { const was = valid(); C.branch = e.target.value; if (was !== valid()) changed(); },
        }))),
      showToken && ui.group({ header: 'Token', footer: c.repoPrivate === false ? h('span', { class: 'c-orange' }, 'Aufträge in einem öffentlichen Repository sind für alle sichtbar (Modell, Einstellungen und G-Code, drei Tage lang). Besser ein privates Repository nehmen – dort sind 2000 Minuten im Monat kostenlos.') : null },
        h('div', { class: 'row' }, h('span', null, 'Gültig bis'), h('span', { class: ['value', tokenBadge() && 'c-orange'] }, expiryText(c))),
        c.tokenWarning && h('div', { class: 'row multiline' }, h('p', { class: 'note-line c-orange' }, icon('warn-fill'), h('span', null, c.tokenWarning))),
        h('div', { class: 'row' }, h('span', null, 'Sichtbarkeit'), h('span', { class: 'value' }, c.repoPrivate == null ? '–' : c.repoPrivate ? 'Privat' : 'Öffentlich'))),
      ui.group({},
        h('button', { type: 'button', class: 'row accent', disabled: !canCheck, onclick: check },
          icon('shield-check', 'navrow-icon'), h('span', { class: 'grow' }, 'Verbindung prüfen'), (C.checking || C.saving) && ui.spinnerIcon()),
        c.check && h('div', { class: 'row multiline' }, h('div', { class: 'result-line' },
          icon(c.check.ok ? 'check-circle-fill' : 'warn-fill', c.check.ok ? 'c-green' : 'c-orange'), h('span', { class: 'prewrap' }, c.check.message)))),
      ui.group({ header: 'So richtest du es ein (einmalig)' }, h('div', { class: 'row multiline steps-row' }, ui.steps([
        'Ein Repository mit dem Workflow „Cloud slice“ (.github/workflows/cloud-slice.yml und tools/cloudslice/) in deinem GitHub-Konto, z. B. „fxkoch/3D-PrinterApp“ – am besten privat. Liegt der Workflow noch nicht im Haupt-Branch, oben den Branch eintragen.',
        'Auf github.com: Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token.',
        'Nur dieses Repository auswählen. Berechtigungen: „Contents“ und „Actions“ jeweils Read and write. Ein Ablaufdatum setzen (z. B. 90 Tage) – netzpi erinnert rechtzeitig.',
        'Token kopieren, oben einfügen, „Verbindung prüfen“ tippen.',
        'In der Bibliothek ein Modell öffnen und „Slicen“ tippen.',
      ]))),
      ui.group({ header: 'Gut zu wissen' },
        h('div', { class: 'row multiline' },
          h('p', { class: 't-footnote secondary' }, '• Für private Repositories sind 2000 Minuten pro Monat kostenlos, öffentliche unbegrenzt. Ein Auftrag dauert meist 1–3 Minuten.'),
          h('p', { class: 't-footnote secondary' }, '• Aufträge liegen im Branch „slice-jobs“ und werden nach drei Tagen automatisch gelöscht.'),
          h('p', { class: 't-footnote secondary' }, '• Für Bambu-Drucker hat der Cloud-Slicer noch keine Profile.')))),
  };
}
