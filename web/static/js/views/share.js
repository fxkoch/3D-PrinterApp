// Live-stream sharing (DESIGN.md 3.18, API.md 17.1/17.2/17.4): panel in the printer detail, sheet to choose the
// title, settings list "Freigaben" and its settings row. The public link appears only once the funnel is confirmed on.

import { h, icon, morph } from '../dom.js';
import * as ui from '../ui.js';
import { get, post, patch, del } from '../api.js';
import { store, changed, putFeature, putFunnel, printerById, isOwner } from '../store.js';

const LIVE = ['active', 'ended'];
const copied = new Map();   // share id -> time of the last copy ("Kopiert" for 2 s)
const busy = new Set();     // share ids with a request running

const enabled = () => !!store.session.features?.share;
const shares = () => Object.values(store.features.shares);
export const activeShare = (printerId) => shares().filter((s) => s.printerId === printerId && LIVE.includes(s.state))
  .sort((a, b) => (b.createdAt ?? 0) - (a.createdAt ?? 0))[0] ?? null;

export function defaultTitle(fileName) {
  const base = String(fileName ?? '').split('/').pop().replace(/\.gcode\.3mf$/i, '').replace(/\.(gcode|gco|g|3mf)$/i, '');
  return base.slice(0, 80);
}

export async function confirmRevoke(share) {
  const ok = await ui.actionSheet({ title: 'Livestream beenden?', message: 'Der Link funktioniert danach nicht mehr.', actions: [{ label: 'Beenden', value: true, destructive: true }] });
  if (!ok) return;
  busy.add(share.id); changed();
  try { const r = await del(`/api/shares/${share.id}`); if (r?.share) putFeature('shares', r.share); } catch (err) { ui.showError('Beenden fehlgeschlagen', err.message); }
  busy.delete(share.id); changed();
}

async function rename(share) {
  const title = await ui.promptDialog({ title: 'Titel ändern', value: share.title, maxLength: 80 });
  if (!title || title === share.title) return;
  try { const r = await patch(`/api/shares/${share.id}`, { title }); if (r?.share) putFeature('shares', r.share); } catch (err) { ui.showError('Ändern fehlgeschlagen', err.message); }
}

async function copy(share) {
  if (await ui.copyText(share.url)) {
    copied.set(share.id, Date.now());
    changed();
    setTimeout(changed, 2100);
  }
}

async function webShare(share) {
  try { await navigator.share({ title: share.title, url: share.url }); } catch (err) { if (err?.name !== 'AbortError') copy(share); }
}

function funnelProblem() {
  const f = store.features.funnel;
  if (!f) return null;
  if (f.helper === false || f.ok === false) return f.message || 'Der Funnel-Helfer antwortet nicht.';
  return null;
}

// Panel "Livestream teilen" (only while printing or paused).
export function sharePanel(printer, st) {
  const s = st?.status;
  if (!s || !s.isActive || s.isIdle || !isOwner()) return null;     // sharing is the owner's (users.OWNER_ONLY)
  const footer = h('p', { class: 't-caption secondary' }, 'Jeder mit dem Link sieht Kamera, Fortschritt und die 3D-Vorschau dieses Drucks – ohne Anmeldung, ohne Druckername und ohne Adresse. Höchstens drei Personen gleichzeitig. Der Link endet 1 Stunde nach dem Druck.');
  if (!enabled()) {
    return ui.panel('Livestream teilen', 'broadcast',
      h('label', { class: 'row-toggle' }, h('span', null, 'Livestream teilen'), ui.toggle({ checked: false, disabled: true, label: 'Livestream teilen' })),
      h('p', { class: 'note-line' }, icon('info'), h('span', null, 'Teilen ist auf netzpi noch nicht eingerichtet. Nach dem nächsten Update von MakerSlice Web geht es hier los.')));
  }
  const share = activeShare(printer.id);
  const problem = funnelProblem();
  const parts = [h('label', { class: 'row-toggle' }, h('span', null, 'Livestream teilen'), ui.toggle({
    checked: !!share, disabled: share ? busy.has(share.id) : false, label: 'Livestream teilen',
    onChange: (on) => {
      if (on) { location.hash = `#/drucker/${printer.id}/teilen`; changed(); }
      else { changed(); if (share) confirmRevoke(share); }
    },
  }))];
  if (share) {
    const waiting = share.state === 'active' && !share.url && !problem;
    parts.push(h('div', { class: 'share-title' },
      h('span', { class: 't-subheadline w600 ellipsis' }, share.title),
      ui.plain('', { iconName: 'pencil', cls: 'icon-only', onClick: () => rename(share) })));
    parts.push(h('div', { class: 'share-text t-caption secondary' }, waiting && ui.spinnerIcon(), h('span', null, share.text)));
    if (share.url) {
      const isCopied = Date.now() - (copied.get(share.id) ?? 0) < 2000;
      parts.push(ui.copyField(share.url));
      parts.push(h('div', { class: 'btn-row' },
        ui.button(isCopied ? 'Kopiert' : 'Link kopieren', { iconName: isCopied ? 'check' : 'copy', onClick: () => copy(share) }),
        navigator.share && ui.button('Teilen …', { iconName: 'share', onClick: () => webShare(share) })));
    }
  }
  if (problem && share) parts.push(h('p', { class: 'note-line c-orange' }, icon('warn-fill'), h('span', null, problem)));
  if (!share) {
    // Off: just the switch – the explanation follows in the sheet when it is switched on.
    return h('div', { class: 'panel compact-row' }, h('label', { class: 'row-toggle' }, icon('broadcast'), h('span', null, 'Livestream für Freunde teilen'), parts[0].lastChild));
  }
  parts.push(footer);
  return ui.panel('Livestream teilen', 'broadcast', parts);
}

// Sheet "Livestream teilen": title, then POST /api/printers/{id}/share.
export function openShare(printerId, { onClose }) {
  const sheet = ui.presentSheet({ label: 'Livestream teilen', onDismiss: onClose });
  const st = store.states[printerId];
  let title = defaultTitle(st?.status?.fileName) || 'Mein 3D-Druck';
  let saving = false;
  let closed = false;
  let node = h('div');
  sheet.body.append(node);

  async function create() {
    if (saving || !title.trim()) return;
    saving = true; render();
    try {
      const r = await post(`/api/printers/${printerId}/share`, { title: title.trim() });
      if (r?.share) putFeature('shares', r.share);
      onClose();
    } catch (err) {
      saving = false; render();
      await ui.showError(err.title || 'Teilen fehlgeschlagen', err.message);
    }
  }

  function render() {
    if (closed) return;
    sheet.setNav(ui.navBar({
      title: 'Livestream teilen', left: ui.navText('Abbrechen', onClose),
      right: ui.navText('Teilen', create, { bold: true, disabled: saving || !title.trim() }),
    }));
    node = morph(node, h('div', null,
      ui.group({ header: 'Titel auf der Seite', footer: 'Den Titel sehen alle mit dem Link. Druckername, Adresse und andere Dateien bleiben verborgen.' },
        h('div', { class: 'row' }, h('input', {
          class: 'field', name: 'share-title', 'data-key': 'share-title', type: 'text', maxlength: '80', value: title, 'aria-label': 'Titel auf der Seite',
          autocomplete: 'off', spellcheck: 'false',
          oninput: (e) => { const had = !!title.trim(); title = e.target.value; if (had !== !!title.trim()) render(); },
          onkeydown: (e) => { if (e.key === 'Enter') create(); },
        }))),
      ui.group({}, h('div', { class: 'row multiline' }, h('p', { class: 't-footnote secondary' },
        'netzpi schaltet dafür eine öffentliche Adresse ein (Tailscale Funnel, nur für diese Seite) und schaltet sie wieder aus, sobald kein Link mehr gilt.'))),
      saving && ui.spinner('Wird eingeschaltet …', 'start')));
  }
  render();
  return { update: render, close() { closed = true; sheet.close(); } };
}

// GET /api/shares (also ended ones of the last 24 h) into the store; at most every 30 s.
let sharesAt = 0;
function loadShares() {
  if (Date.now() - sharesAt < 30000) return;
  sharesAt = Date.now();
  get('/api/shares').then((r) => {
    for (const sh of r?.shares ?? []) putFeature('shares', sh);
    if (r && 'funnel' in r) putFunnel(r.funnel);
  }, () => {});
}

// Settings → "Freigaben".
export function sharesView({ back }) {
  if (enabled()) loadShares();
  const all = shares().sort((a, b) => (b.createdAt ?? 0) - (a.createdAt ?? 0));
  const live = all.filter((s) => LIVE.includes(s.state));
  const day = Date.now() / 1000 - 86400;
  const old = all.filter((s) => !LIVE.includes(s.state) && (s.revokedAt ?? s.endedAt ?? s.expiresAt ?? s.createdAt ?? 0) > day);
  const f = store.features.funnel;
  const row = (s, active) => h('div', { class: ['row', 'share-row', !active && 'muted'], 'data-key': s.id },
    h('div', { class: 'grow' },
      h('div', { class: 't-body ellipsis' }, s.title),
      h('div', { class: 't-caption secondary ellipsis' }, `${s.printerName ?? printerById(s.printerId)?.name ?? ''} · ${s.text ?? ''}`)),
    active && ui.button('Beenden', { tone: 'destructive', size: 'sub', disabled: busy.has(s.id), onClick: () => confirmRevoke(s) }));
  return {
    nav: ui.navBar({ title: 'Freigaben', left: back }),
    body: h('div', { class: 'settings-page' },
      live.length || old.length
        ? ui.group({ footer: `Öffentliche Adresse: ${f?.applied === 'on' ? 'an' : 'aus'}` }, ...live.map((s) => row(s, true)), ...old.map((s) => row(s, false)))
        : h('p', { class: 'secondary empty-line' }, 'Keine Freigaben.'),
      funnelProblem() && h('p', { class: 'note-line c-orange share-problem' }, icon('warn-fill'), h('span', null, funnelProblem()))),
  };
}

// Settings → section "Livestream" (only when there are shares).
export function settingsRows() {
  if (!enabled()) return [];
  const live = shares().filter((s) => LIVE.includes(s.state));
  if (!shares().length) return [];
  return [ui.group({ header: 'Livestream' }, ui.navRow({ iconName: 'broadcast', label: 'Freigaben', value: `${live.length} aktiv`, href: '#/einstellungen/freigaben' }))];
}

