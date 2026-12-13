// Library → "Platte mit Namen" (API.md 16.8): a list of names, the Mac builds a full plate from one of its templates
// (each part with its name engraved), puts the 3MF into the library and slices it. Only while the Mac slicer is online
// and has templates.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import { get, post } from '../api.js';
import { changed, resource } from '../store.js';

const N = { open: false, template: null, text: '', submitting: false, job: null, error: null, polling: false };

const names = () => N.text.split('\n').map((s) => s.trim()).filter(Boolean);

async function poll() {
  if (N.polling) return;
  N.polling = true;
  try {
    while (N.job && N.job.state === 'running') {
      await new Promise((r) => setTimeout(r, 2000));
      try {
        N.job = (await get(`/api/names-plate/${N.job.id}`)).job;
      } catch (err) {
        N.error = err.message;
        break;
      }
      changed();
    }
  } finally {
    N.polling = false;
    changed();
  }
}

async function submit(tpl) {
  N.submitting = true;
  N.error = null;
  changed();
  try {
    N.job = (await post('/api/names-plate', { template: tpl.id, names: names() })).job;
    poll();
  } catch (err) {
    N.error = err.message;
  } finally {
    N.submitting = false;
    changed();
  }
}

export function namesPanel() {
  const cfg = resource('cloud', '/api/cloud', { maxAge: 60000 });
  const tpls = cfg?.worker?.online ? cfg.worker.templates ?? [] : [];
  if (!tpls.length && !N.job) return null;
  const tpl = tpls.find((t) => t.id === N.template) ?? tpls[0];
  if (!N.open) {
    return ui.group({},
      h('button', { type: 'button', class: 'row accent', onclick: () => { N.open = true; changed(); } },
        icon('pencil', 'navrow-icon'), h('span', { class: 'grow' }, 'Platte mit Namen'),
        N.job && h('span', { class: 'value' }, N.job.state === 'running' ? 'läuft …' : N.job.state === 'done' ? 'fertig' : 'Fehler')));
  }
  const list = names();
  const over = tpl && list.length > tpl.capacity;
  const long = tpl ? list.filter((n) => n.length > tpl.maxLen) : [];
  const running = N.job?.state === 'running';
  const job = N.job;
  return ui.group({
    header: 'Platte mit Namen',
    footer: tpl ? `${tpl.hint ? `${tpl.hint} ` : ''}Der Mac baut die Platte und slict sie – das Ergebnis landet hier in der Bibliothek.` : null,
  },
    tpls.length > 1 && h('div', { class: 'row picker' }, h('span', { class: 'grow' }, 'Vorlage'), h('span', { class: 'value' }, tpl?.title ?? ''),
      h('select', { 'aria-label': 'Vorlage', onchange: (e) => { N.template = e.target.value; changed(); } },
        tpls.map((t) => h('option', { value: t.id, selected: t.id === tpl?.id }, t.title)))),
    tpls.length === 1 && h('div', { class: 'row' }, h('span', null, 'Vorlage'), h('span', { class: 'value' }, tpl.title)),
    tpl && h('div', { class: 'row multiline' }, h('textarea', {
      class: 'field', name: 'names-list', 'data-key': 'names-list', rows: '8', placeholder: 'Ein Name pro Zeile, z. B.\nLena\nDr. Anna|Schmidt',
      'aria-label': 'Namen, einer pro Zeile', value: N.text, disabled: running, style: { resize: 'vertical', width: '100%' },
      oninput: (e) => { const before = names().length; N.text = e.target.value; if (names().length !== before) changed(); },
    })),
    tpl && h('div', { class: 'row' }, h('span', { class: ['grow', over && 'c-orange'] },
      `${list.length} ${list.length === 1 ? 'Name' : 'Namen'} · eine Platte fasst ${tpl.capacity}`),
      long.length > 0 && h('span', { class: 'value c-orange' }, `${long.length} zu lang (max. ${tpl.maxLen})`)),
    tpl && h('div', { class: 'row multiline' }, ui.button(running ? 'Mac baut die Platte …' : 'Platte bauen und slicen', {
      iconName: 'slice', prominent: true, wide: true, disabled: running || N.submitting || !list.length || over || long.length > 0,
      onClick: () => submit(tpl),
    })),
    (job || N.error) && h('div', { class: 'row multiline' }, h('div', { class: 'result-line' },
      running ? ui.spinnerIcon() : icon(N.error || job?.state === 'failed' ? 'warn-fill' : 'check-circle-fill', N.error || job?.state === 'failed' ? 'c-orange' : 'c-green'),
      h('span', { class: 'prewrap' }, N.error ?? job.text))),
    job?.state === 'done' && job.itemId && h('div', { class: 'row' },
      ui.plain('Platte öffnen', { iconName: 'cube', onClick: () => { location.hash = `#/bibliothek/${job.itemId}`; } })),
    h('div', { class: 'row' }, ui.plain('Schließen', { onClick: () => { N.open = false; if (!running) { N.job = null; N.error = null; } changed(); } })));
}
