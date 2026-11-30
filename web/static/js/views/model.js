// Model detail sheet (DESIGN.md 3.12, API.md 14.2 / 15.5): pictures, title, author, licence, description, MakerWorld
// print profiles or Printables files, import into the library with progress, "In der Bibliothek" dialog.

import { h, icon, morph } from '../dom.js';
import * as ui from '../ui.js';
import * as fmt from '../format.js';
import { get, post } from '../api.js';
import { store, changed, resource, putFeature, onEvent } from '../store.js';

const FINAL = ['done', 'failed', 'cancelled'];
const importKeys = new Map();    // "<source>:<model>:<file|profile>" -> import job id (started on this page)
const watched = new Set();       // job ids whose end shows the dialog
let openSheet = null;            // the open model sheet (for the dialog)

const SOURCE_TITLE = { makerWorld: 'MakerWorld', printables: 'Printables' };
const pageUrlFor = (source, id) => (source === 'makerWorld' ? `https://makerworld.com/de/models/${id}` : `https://www.printables.com/model/${id}`);
const safeUrl = (u) => (typeof u === 'string' && /^https:\/\/[^\s]+$/.test(u) ? u : null);

const LOGIN_TEXT = 'MakerWorld gibt Modelle nur angemeldet heraus. Unter Einstellungen → MakerWorld-Konto mit dem Bambu-Konto anmelden.';

async function loginNeeded(message) {
  const go = await ui.alertDialog({
    title: 'Anmeldung nötig', message: message || LOGIN_TEXT,
    buttons: [{ label: 'Abbrechen', value: false, cancel: true }, { label: 'Anmelden', value: true, primary: true }],
  });
  if (go) location.hash = '#/einstellungen/makerworld';
}

// Answers of POST may be older than an SSE update that already arrived.
function mergeJob(job) {
  const cur = store.features.imports[job.id];
  if (cur && FINAL.includes(cur.state) && !FINAL.includes(job.state)) return cur;
  putFeature('imports', job);
  return job;
}

async function startImport(body, key) {
  try {
    const r = await post('/api/library/import', body);
    importKeys.set(key, r.job.id);
    watched.add(r.job.id);
    const job = mergeJob(r.job);
    ui.toast('Wird in die Bibliothek geladen …');
    if (FINAL.includes(job.state)) finished(job);
  } catch (err) {
    if (err.code === 'login_required') return loginNeeded(err.message);
    await ui.showError(err.title || 'Import fehlgeschlagen', err.message);
  }
  changed();
}

async function finished(job) {
  if (!watched.has(job.id)) return;
  watched.delete(job.id);
  if (!openSheet) return;
  if (job.state === 'failed') { await ui.showError('Import fehlgeschlagen', job.error?.message || job.text); return; }
  if (job.state !== 'done' || !job.itemId) return;
  let item = store.library?.items?.find((i) => i.id === job.itemId) ?? null;
  if (!item) { try { item = (await get(`/api/library/${job.itemId}`)).item; } catch { item = null; } }
  const name = item?.name ?? job.title ?? job.fileName;
  const isGcode = item && (item.kind === 'gcode' || item.kind === 'slicedProject');
  const pick = await ui.alertDialog({
    title: 'In der Bibliothek', message: `„${name}“ liegt jetzt auf netzpi.`,
    buttons: [
      { label: isGcode ? 'Senden' : 'Slicen', value: 'next', primary: true },
      { label: 'Zur Bibliothek', value: 'library' },
      { label: 'OK', value: null, cancel: true },
    ],
  });
  if (pick === 'next') location.hash = isGcode ? `#/bibliothek/${job.itemId}` : `#/bibliothek/${job.itemId}/slicen`;
  else if (pick === 'library') location.hash = '#/bibliothek';
}

onEvent('import', (job) => { if (FINAL.includes(job.state)) finished(job); });

// Right side of a profile / file row: import icon, progress or done.
function importState(key) {
  const id = importKeys.get(key);
  const job = id ? store.features.imports[id] : null;
  if (!job || job.state === 'cancelled' || job.state === 'failed') return null;
  return job;
}

function progressRight(job) {
  if (job.state === 'done') return icon('check-circle-fill', 'c-green row-end');
  return h('span', { class: 'import-progress t-caption secondary num' }, ui.spinnerIcon(),
    job.progress != null && job.state === 'downloading' ? `${Math.trunc(job.progress * 100)} %` : null);
}

// ---------- sheet ----------

export function openModel(source, id, { onClose }) {
  const S = { loading: true, model: null, error: null, img: 0, licenseOpen: false, descOpen: false };
  const sheet = ui.presentSheet({ label: SOURCE_TITLE[source], onDismiss: onClose });
  let node = h('div');
  sheet.body.append(node);
  let closed = false;
  openSheet = sheet;

  get(`/api/discover/models/${source}/${id}`).then(
    (r) => { S.model = r.model; S.loading = false; render(); },
    (err) => { S.error = err.message; S.loading = false; render(); });

  const signedIn = () => resource('account', '/api/makerworld/account', { maxAge: 120000 })?.signedIn === true;

  async function shareLink() {
    const url = safeUrl(S.model?.pageUrl) ?? pageUrlFor(source, id);
    if (navigator.share) {
      try { await navigator.share({ title: S.model?.title, url }); return; } catch (err) { if (err?.name === 'AbortError') return; }
    }
    if (await ui.copyText(url)) ui.toast('Link kopiert');
  }

  function profileRow(m, p) {
    const key = `makerWorld:${m.id}:${p.id}`;
    const job = importState(key);
    const facts = [
      p.seconds != null && h('span', { class: 'fact' }, icon('clock'), fmt.duration(p.seconds)),
      p.plates > 1 && h('span', { class: 'fact' }, icon('grid'), `${p.plates} Platten`),
      p.grams != null && h('span', { class: 'fact' }, icon('scale'), fmt.grams(p.grams)),
      p.size != null && h('span', { class: 'fact' }, fmt.size(p.size)),
    ].filter(Boolean);
    const onClick = () => {
      if (job) return;
      if (!signedIn()) return loginNeeded();
      startImport({ source: 'makerWorld', designId: String(m.id), profileId: String(p.id) }, key);
    };
    return h('button', { type: 'button', class: 'row profile-row', disabled: m.paid, onclick: onClick, 'data-key': key },
      ui.image(p.image, { cls: 'thumb56' }),
      h('div', { class: 'grow' },
        h('div', { class: 'profile-title' }, h('span', { class: 't-subheadline w500 clamp2' }, p.title || 'Profil'), p.isDefault && ui.badge('Standard', 'accent')),
        facts.length > 0 && h('div', { class: 'facts t-caption secondary num' }, facts),
        p.printerName && h('div', { class: 't-caption2 tertiary' }, `Erstellt für ${p.printerName} – beim Slicen wird es an deinen Drucker angepasst`)),
      job ? progressRight(job) : icon('download-circle', 'c-accent row-end big'));
  }

  function fileRow(m, f) {
    const key = `printables:${m.id}:${f.id}`;
    const job = importState(key);
    const onClick = () => { if (!job && f.printable) startImport({ source: 'printables', modelId: String(m.id), fileId: String(f.id), fileType: f.fileType }, key); };
    return h('button', { type: 'button', class: ['row', 'file-row2', !f.printable && 'muted'], disabled: !f.printable, onclick: onClick, 'data-key': key },
      icon('doc', 'secondary row-icon'),
      h('div', { class: 'grow' },
        h('div', { class: 't-subheadline clamp2 break' }, f.name),
        h('div', { class: 'facts t-caption secondary num' }, f.size != null && fmt.size(f.size), f.fileType === 'gcode' && ui.badge('G-Code', 'accent'))),
      f.printable && (job ? progressRight(job) : h('span', { class: 't-subheadline w600 c-accent' }, 'Laden')));
  }

  function content() {
    if (S.loading) return ui.spinner('Lade Details …', 'pad');
    if (S.error || !S.model) {
      return h('div', { class: 'stack' },
        h('p', { class: 'callout-line c-orange' }, icon('warn'), h('span', null, S.error || 'Nicht gefunden.')),
        h('div', null, h('a', { class: 'plain', href: pageUrlFor(source, id), target: '_blank', rel: 'noopener noreferrer' }, 'Im Browser öffnen')));
    }
    const m = S.model;
    const images = (m.images ?? []).slice(0, 12);
    const longLicense = (m.license?.text ?? '').length > 160;
    const longDesc = (m.description ?? '').length > 320 || (m.description ?? '').split('\n').length > 6;
    const parts = [];
    if (images.length) {
      parts.push(h('div', null,
        h('div', {
          class: 'carousel', 'aria-label': 'Bilder',
          onscroll: (e) => {
            const el = e.currentTarget;
            const i = Math.round(el.scrollLeft / Math.max(1, el.clientWidth));
            if (i !== S.img) { S.img = i; render(); }
          },
        }, images.map((src, i) => ui.image(src, { cls: 'contain', alt: `Bild ${i + 1}`, lazy: i > 0 }))),
        images.length > 1 && h('div', { class: 'dots', 'aria-hidden': 'true' }, images.map((_, i) => h('i', { class: i === S.img ? 'on' : null })))));
    }
    parts.push(h('div', { class: 'model-head' },
      h('h2', { class: 't-title3' }, m.title),
      h('div', { class: 'model-by t-subheadline secondary' },
        h('span', { class: 'ellipsis' }, m.author ? `von ${m.author}` : ''),
        m.paid ? ui.badge('Kostenpflichtig', 'orange') : ui.badge('Kostenlos', 'green')),
      h('div', { class: 'facts t-caption secondary num' },
        m.likes != null && h('span', { class: 'fact' }, icon('heart'), fmt.thousands(m.likes)),
        m.likes != null && m.downloads != null && h('span', null, '·'),
        m.downloads != null && h('span', { class: 'fact' }, icon('download-circle'), fmt.thousands(m.downloads)))));
    if (m.note) parts.push(h('p', { class: 'note-line' }, icon('info'), h('span', null, m.note)));
    if (m.license?.name || m.license?.text) {
      parts.push(ui.group({ header: 'Lizenz' }, h('div', { class: 'row multiline' },
        m.license.name && h('div', { class: 't-subheadline w600' }, m.license.name),
        m.license.text && h('p', { class: ['t-footnote secondary prewrap', !S.licenseOpen && 'clamp3'] }, m.license.text),
        m.license.text && longLicense && ui.plain(S.licenseOpen ? 'Weniger' : 'Mehr', { cls: 't-footnote', onClick: () => { S.licenseOpen = !S.licenseOpen; render(); } }))));
    }
    if (m.description) {
      parts.push(ui.group({ header: 'Beschreibung' }, h('div', { class: 'row multiline' },
        h('p', { class: ['t-callout prewrap', !S.descOpen && 'clamp6'] }, m.description),
        longDesc && ui.plain(S.descOpen ? 'Weniger' : 'Mehr', { cls: 't-subheadline', onClick: () => { S.descOpen = !S.descOpen; render(); } }))));
    }
    if (source === 'makerWorld') {
      const profiles = m.profiles ?? [];
      const account = signedIn();
      const footer = !account && !m.paid ? h('div', null, 'Zum Herunterladen von MakerWorld ist ein Bambu-Konto nötig. ',
        ui.plain('Anmelden …', { cls: 't-footnote', onClick: () => { location.hash = '#/einstellungen/makerworld'; } })) : null;
      if (profiles.length) parts.push(ui.group({ header: 'Druckprofile', footer, cls: 'profiles' }, ...profiles.map((p) => profileRow(m, p))));
      else parts.push(h('p', { class: 'note-line' }, icon('warn', 'c-orange'), h('span', null, 'Keine Druckprofile gefunden.')));
    } else {
      const files = m.files ?? [];
      if (!files.some((f) => f.printable)) parts.push(h('p', { class: 'note-line' }, icon('warn', 'c-orange'), h('span', null, 'Keine druckbaren Dateien (STL/3MF/OBJ) gefunden.')));
      if (files.length) parts.push(ui.group({ header: 'Dateien', cls: 'files-list' }, ...files.map((f) => fileRow(m, f))));
    }
    return h('div', { class: 'stack model-detail' }, parts);
  }

  function render() {
    if (closed) return;
    sheet.setNav(ui.navBar({
      title: SOURCE_TITLE[source] ?? '',
      left: ui.navText('Schließen', onClose),
      right: ui.navIcon('share', 'Teilen', shareLink),
    }));
    node = morph(node, h('div', null, content()));
  }
  render();
  return {
    update: render,
    close() { closed = true; if (openSheet === sheet) openSheet = null; sheet.close(); },
  };
}
