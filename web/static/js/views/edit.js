// Add / edit printer sheet (DESIGN.md 3.4, API.md 3): model and connection pickers, address, secrets (write only),
// serial number check for Bambu, connection test, remove.

import { h, icon, morph } from '../dom.js';
import * as ui from '../ui.js';
import { post, put, del } from '../api.js';
import { store, printerById, modelById, kindById, loadPrinters, putState } from '../store.js';

const KIND_LABELS = { anycubicLAN: 'LAN-Modus (Original-Firmware)', moonraker: 'Rinkhals / Moonraker' };

function footer(model, kind) {
  if (model === 'kobraS1' && kind === 'anycubicLAN') return 'Am Kobra S1 unter Einstellungen → Netzwerk den LAN-Modus einschalten. Die IP steht im selben Menü. Hinweis: Im LAN-Modus ist die Anycubic-Cloud-App getrennt.';
  if (model === 'kobraS1') return 'Für Kobra S1 mit der Community-Firmware Rinkhals (Moonraker auf Port 7125).';
  if (model === 'bambuP1S') return 'Am P1S unter Einstellungen → WLAN den LAN-Modus einschalten. Dort stehen IP-Adresse und Zugangscode; die Seriennummer steht auf dem Typenschild. Für den Druck muss eine microSD-Karte im Drucker stecken.';
  if (model === 'bambuA1') return 'Am A1 unter Einstellungen → WLAN den LAN-Modus („LAN Only“) einschalten. Dort stehen IP-Adresse und Zugangscode; die Seriennummer (beginnt mit 039) steht auf dem Aufkleber am Drucker. Für den Druck muss eine microSD-Karte im Drucker stecken.';
  return 'Die IP findest du am U1 unter Einstellungen → WLAN. Port 7125 wird automatisch verwendet.';
}

export function openEdit(printerId, { onClose, onSaved }) {
  const session = store.session;
  const existing = printerId ? printerById(printerId) : null;
  const first = session.models[0];
  const f = {
    model: existing?.model ?? first.id,
    kind: existing?.kind ?? first.defaultKind,
    name: existing?.name ?? first.name,
    host: existing?.host ?? '',
    serial: existing?.serial ?? '',
    secret: '',
    hasSecret: !!existing?.hasSecret,
    removeSecret: false,
    serialNote: null,
    invalid: null,
    testing: false,
    test: null,
    saving: false,
  };

  const sheet = ui.presentSheet({ label: existing ? 'Drucker bearbeiten' : 'Drucker hinzufügen', onDismiss: onClose });
  let formNode = h('div');
  sheet.body.append(formNode);

  const isBambu = () => f.kind === 'bambuLAN';
  const secretKind = () => (f.kind === 'moonraker' ? 'apiKey' : isBambu() ? 'code' : null);

  function setModel(id) {
    const m = modelById(id);
    if (!m) return;
    const modelNames = session.models.map((x) => x.name);
    if (!f.name.trim() || modelNames.includes(f.name.trim())) f.name = m.name;
    f.model = id;
    if (!m.kinds.includes(f.kind) || f.kind !== m.defaultKind) f.kind = m.defaultKind;
    f.test = null;
  }

  function onSerial(value) {
    f.serial = value.toUpperCase().replace(/[^0-9A-Z]/g, '').slice(0, 15);
    f.serialNote = null;
    const hit = session.models.find((m) => m.serialPrefix && f.serial.startsWith(m.serialPrefix));
    if (hit && hit.id !== f.model && modelById(f.model)?.serialPrefix) {
      setModel(hit.id);
      f.serialNote = `Laut Seriennummer ein ${hit.name} – Modell umgestellt.`;
    }
  }

  function input() {
    const body = { name: f.name.trim(), host: f.host.trim(), model: f.model, kind: f.kind };
    if (isBambu()) body.serial = f.serial || null;
    if (secretKind()) {
      if (f.secret) body.apiKey = f.secret;
      else if (f.removeSecret) body.apiKey = null;
    }
    return body;
  }

  async function test() {
    f.testing = true; f.test = null; render();
    try {
      const body = input();
      if (existing) body.id = existing.id;
      const r = await post('/api/printers/test', body);
      f.test = { ok: !!r.ok, message: r.message };
    } catch (err) {
      f.test = { ok: false, message: err.message };
    }
    f.testing = false; render();
  }

  async function save() {
    if (!f.host.trim() || f.saving) return;
    f.saving = true; f.invalid = null; render();
    try {
      const res = existing ? await put(`/api/printers/${existing.id}`, input()) : await post('/api/printers', input());
      if (res?.state) putState(res.state);
      await loadPrinters().catch(() => {});
      onSaved(res.printer);
    } catch (err) {
      f.saving = false; f.invalid = err.field; render();
      await ui.showError(err.title || 'Sichern fehlgeschlagen', err.message);
    }
  }

  async function remove() {
    const ok = await ui.alertDialog({
      title: `„${existing.name}“ entfernen?`,
      message: 'Der Drucker verschwindet nur aus MakerSlice Web; am Drucker selbst ändert sich nichts.',
      buttons: [{ label: 'Abbrechen', value: false, cancel: true }, { label: 'Entfernen', value: true, destructive: true, primary: true }],
    });
    if (!ok) return;
    try {
      await del(`/api/printers/${existing.id}`);
      await loadPrinters().catch(() => {});
      onSaved(null);
    } catch (err) {
      await ui.showError('Entfernen fehlgeschlagen', err.message);
    }
  }

  const field = (name, attrs) => h('input', {
    class: ['field', f.invalid === name && 'invalid'], name, autocomplete: 'off', autocapitalize: 'off', autocorrect: 'off', spellcheck: 'false',
    ...attrs,
  });

  function render() {
    const model = modelById(f.model);
    const sk = secretKind();
    const secretLabel = sk === 'apiKey' ? 'API-Schlüssel (optional)' : 'Zugangscode (Drucker-Display)';
    const stored = f.hasSecret && !f.removeSecret;

    sheet.setNav(ui.navBar({
      title: existing ? 'Drucker bearbeiten' : 'Drucker hinzufügen',
      left: ui.navText('Abbrechen', onClose),
      right: ui.navText('Sichern', save, { bold: true, disabled: !f.host.trim() || f.saving }),
    }));

    const kindRow = model.kinds.length > 1 && h('label', { class: 'row picker' },
      h('span', null, 'Verbindung'),
      h('span', { class: 'value' }, KIND_LABELS[f.kind] ?? kindById(f.kind)?.name, icon('chev-ud')),
      h('select', { 'aria-label': 'Verbindung', name: 'kind', onchange: (e) => { f.kind = e.target.value; f.test = null; render(); } },
        model.kinds.map((k) => h('option', { value: k, selected: k === f.kind }, KIND_LABELS[k] ?? kindById(k)?.name))));

    const secretRow = sk && h('div', { class: ['row', f.invalid === 'apiKey' && 'invalid'] },
      field('secret', {
        type: 'password', placeholder: stored ? 'Gespeichert – leer lassen zum Behalten' : secretLabel, 'aria-label': secretLabel,
        oninput: (e) => { f.secret = e.target.value; },
      }),
      stored && ui.plain('Entfernen', { onClick: () => { f.removeSecret = true; f.secret = ''; render(); } }));

    const form = h('div', null,
      ui.group({ header: 'Drucker' },
        h('label', { class: 'row picker' },
          h('span', null, 'Modell'),
          h('span', { class: 'value' }, model.name, icon('chev-ud')),
          h('select', { 'aria-label': 'Modell', name: 'model', onchange: (e) => { setModel(e.target.value); f.serialNote = null; render(); } },
            session.models.map((m) => h('option', { value: m.id, selected: m.id === f.model }, m.name)))),
        kindRow,
        h('div', { class: ['row', f.invalid === 'name' && 'invalid'] },
          field('name', { type: 'text', placeholder: 'Name', 'aria-label': 'Name', maxlength: '60', autocapitalize: 'words', oninput: (e) => { f.name = e.target.value; } }))),
      ui.group({ header: 'Adresse', footer: footer(f.model, f.kind) },
        h('div', { class: ['row', f.invalid === 'host' && 'invalid'] },
          field('host', {
            type: 'text', inputmode: 'url', placeholder: 'IP-Adresse, z. B. 192.168.1.50', 'aria-label': 'IP-Adresse',
            oninput: (e) => { const was = !!f.host.trim(); f.host = e.target.value; if (was !== !!f.host.trim()) render(); },
            onkeydown: (e) => { if (e.key === 'Enter') save(); },
          })),
        isBambu() && h('div', { class: ['row', 'multiline', f.invalid === 'serial' && 'invalid'] },
          field('serial', { type: 'text', placeholder: 'Seriennummer (Typenschild)', 'aria-label': 'Seriennummer', autocapitalize: 'characters', maxlength: '15', oninput: (e) => { const before = f.model; onSerial(e.target.value); if (before !== f.model || f.serialNote) render(); else syncValues(); } }),
          f.serialNote && h('span', { class: 'note' }, f.serialNote)),
        secretRow),
      ui.group({},
        h('button', { type: 'button', class: 'row accent', disabled: !f.host.trim() || f.testing, onclick: test },
          h('span', { class: 'grow' }, 'Verbindung testen'), f.testing && ui.spinnerIcon()),
        f.test && h('div', { class: 'row multiline' },
          h('div', { class: 'result-line' },
            icon(f.test.ok ? 'check-circle-fill' : 'xmark-circle-fill', f.test.ok ? 'c-green' : 'c-red'),
            h('span', null, f.test.message)))),
      existing && ui.group({},
        h('button', { type: 'button', class: 'row destructive', onclick: remove }, 'Drucker entfernen')));
    formNode = morph(formNode, form);
    syncValues();
  }

  // Inputs keep what the user typed; the form state is written back after each patch.
  function syncValues() {
    const set = (name, v) => {
      const el = formNode.querySelector(`[name="${name}"]`);
      if (el && el.value !== v) el.value = v;
    };
    set('model', f.model);
    set('kind', f.kind);
    set('name', f.name);
    set('host', f.host);
    set('serial', f.serial);
    set('secret', f.secret);
  }

  render();
  setTimeout(() => { if (!existing) formNode.querySelector('[name="host"]')?.focus({ preventScroll: true }); }, 400);
  return {
    key: existing ? `edit:${existing.id}` : 'new',
    update() {},
    close: sheet.close,
  };
}
