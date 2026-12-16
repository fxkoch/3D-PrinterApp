// Components of DESIGN.md 1.5: panel, metric, swatch, status badge, ring, bar, spinner, buttons, toggle, segments,
// stepper, inset-grouped list, navigation bar, tab bar, content-unavailable, plus the overlay layer (sheet, full-screen
// cover, alert, action sheet). Overlays are promise based and live in #layer. 0.2 adds NavRow, search bar, remote
// image with placeholder, copy field, text prompt, toast and numbered steps.

import { h, icon, svg, safeColor, inkFor } from './dom.js';
import { changed } from './store.js';
import { euro, printCost as printCostText, priceLine, priceSteps } from './format.js';

// ---------- small pieces ----------

export const TONES = { printing: 'accent', paused: 'orange', complete: 'green', error: 'red', cancelled: 'red' };
export const toneFor = (state) => TONES[state] ?? 'secondary';

export function panel(title, iconName, ...content) {
  return h('section', { class: 'panel' },
    title && h('h3', { class: 'panel-title' }, iconName && icon(iconName), h('span', null, title)),
    ...content);
}

export function metric(iconName, label, value) {
  return h('div', { class: 'metric' },
    h('div', { class: 'metric-label' }, icon(iconName), h('span', null, label)),
    h('div', { class: 'metric-value' }, value ?? '–'));
}

export const badge = (text, tone) => h('span', { class: `badge tone-${tone}` }, text);
export const divider = () => h('div', { class: 'divider', role: 'separator' });

const clamp01 = (p) => Math.min(1, Math.max(0, Number(p) || 0));

export function ring(progress, tone) {
  const p = clamp01(progress);
  const r = 38.5;
  const c = 2 * Math.PI * r;
  return h('div', { class: `ring tone-${tone}`, role: 'img', 'aria-label': `${Math.trunc(p * 100)} %` },
    svg('svg', { viewBox: '0 0 86 86', 'aria-hidden': 'true' },
      svg('circle', { class: 'track', cx: 43, cy: 43, r }),
      svg('circle', { class: p > 0 ? 'arc' : 'arc zero', cx: 43, cy: 43, r, 'stroke-dasharray': c.toFixed(2), 'stroke-dashoffset': (c * (1 - p)).toFixed(2) })),
    h('div', { class: 'ring-label' }, `${Math.trunc(p * 100)} %`));
}

export function bar(progress, tone = 'accent') {
  const p = clamp01(progress);
  return h('div', { class: `bar tone-${tone}`, role: 'progressbar', 'aria-valuemin': 0, 'aria-valuemax': 100, 'aria-valuenow': Math.trunc(p * 100), style: { '--p': p.toFixed(4) } }, h('i'));
}

export const spinnerIcon = () => icon('spinner', 'spinner');
export function spinner(label, cls = '') {
  return h('div', { class: `spinner-row ${cls}`, role: 'status' }, spinnerIcon(), label && h('span', null, label));
}

// buttons: style 'bordered' | 'prominent'; tone '' | 'destructive' | 'warn' | 'gray' | 'light'
export function button(label, { iconName, prominent, tone, size, wide, disabled, onClick, ariaLabel } = {}) {
  return h('button', {
    type: 'button', class: ['btn', prominent && 'prominent', tone, size, wide && 'wide'],
    disabled: !!disabled, onclick: onClick, 'aria-label': ariaLabel,
  }, iconName && icon(iconName), label && h('span', null, label));
}

export function plain(label, { iconName, onClick, disabled, cls } = {}) {
  return h('button', { type: 'button', class: ['plain', cls], disabled: !!disabled, onclick: onClick }, iconName && icon(iconName), h('span', null, label));
}

export function toggle({ checked, disabled, onChange, label }) {
  return h('input', {
    type: 'checkbox', role: 'switch', class: 'switch', checked: !!checked, disabled: !!disabled, 'aria-label': label,
    onchange: (e) => onChange?.(e.target.checked),
  });
}

export function segmented(options, value, onPick, { disabled, label } = {}) {
  return h('div', { class: ['segmented', disabled && 'disabled'], role: 'group', 'aria-label': label },
    options.map((o) => h('button', {
      type: 'button', 'aria-pressed': String(o.value === value), disabled: !!disabled,
      onclick: () => { if (o.value !== value) onPick(o.value); },
    }, o.label)));
}

export function stepper({ onMinus, onPlus, minusDisabled, plusDisabled, label }) {
  return h('div', { class: 'stepper', role: 'group', 'aria-label': label },
    h('button', { type: 'button', 'aria-label': 'Weniger', disabled: !!minusDisabled, onclick: onMinus }, '−'),
    h('button', { type: 'button', 'aria-label': 'Mehr', disabled: !!plusDisabled, onclick: onPlus }, '+'));
}

// Swatch (36 main slots, 30 ACE slots). colour: hex or null; empty: no filament.
// level 0..1 (optional): what is left on the roll – the circle filled from the bottom in the filament colour, the empty
// part a neutral track; the number takes the page's text colour while it sits on the track (level below half).
export function swatch(number, { color, empty, selected, small, label, level } = {}) {
  const hex = empty ? null : safeColor(color);
  const style = {};
  if (empty) { style['--swatch'] = 'var(--slot-empty)'; style['--swatch-ink'] = '#000'; }
  else if (hex) { style['--swatch'] = hex; style['--swatch-ink'] = inkFor(hex); }
  else { style['--swatch'] = 'var(--slot-unknown)'; style['--swatch-ink'] = '#fff'; }
  const lv = !empty && Number.isFinite(level) ? Math.max(0, Math.min(1, level)) : null;
  if (lv != null) {
    style['--level'] = `${Math.round(lv * 100)}%`;
    // halo around the number in the colour it stands on, so it stays legible across the fill line
    if (lv < 0.5) { style['--swatch-ink'] = 'var(--label)'; style['--swatch-halo'] = 'var(--surface)'; } else style['--swatch-halo'] = style['--swatch'];
  }
  return h('div', { class: ['swatch', small && 'small', selected && 'selected', lv != null && 'level'], style, 'aria-label': label }, number != null ? String(number) : '');
}

// ---------- lists ----------

export function group({ header, footer, cls } = {}, ...rows) {
  return h('section', { class: ['group', cls] },
    header && h('h3', { class: 'group-header' }, header),
    h('div', { class: 'list' }, ...rows),
    footer && h('div', { class: 'group-footer' }, footer));
}

export function contentUnavailable({ iconName, title, text, action }) {
  return h('div', { class: 'empty' },
    icon(iconName),
    h('h2', { class: 't-title2' }, title),
    text && h('p', { class: 't-subheadline secondary' }, text),
    action);
}

// ---------- navigation bar and tab bar ----------

export function navIcon(name, label, onClick, { href } = {}) {
  const attrs = { class: 'nav-btn only-icon glass', 'aria-label': label, title: label };
  if (href) return h('a', { ...attrs, href }, icon(name));
  return h('button', { ...attrs, type: 'button', onclick: onClick }, icon(name));
}

export function navText(label, onClick, { bold, disabled, href } = {}) {
  if (href) return h('a', { class: ['nav-btn glass', bold && 'bold'], href }, label);
  return h('button', { type: 'button', class: ['nav-btn glass', bold && 'bold'], disabled: !!disabled, onclick: onClick }, label);
}

export function navBack(label, onClick) {
  return h('button', { type: 'button', class: 'nav-btn only-icon glass', 'aria-label': label || 'Zurück', title: label || 'Zurück', onclick: onClick }, icon('chev-l'));
}

// Several toolbar items share one glass capsule (iOS 26).
export function navGroup(...items) {
  const list = items.filter(Boolean);
  if (list.length <= 1) return list[0] ?? null;
  for (const it of list) it.classList.remove('glass');
  return h('div', { class: 'nav-group glass' }, ...list);
}

export function navBar({ title, large, left, right }) {
  return h('header', { class: ['navbar', large && 'large'] },
    h('div', { class: 'nav-left' }, left),
    h('h1', { class: 'nav-title', 'aria-hidden': large ? 'true' : null }, title ?? ''),
    h('div', { class: 'nav-right' }, right));
}

// ---------- overlay layer ----------

const layer = () => document.getElementById('layer');
let openCount = 0;

function lock(on) {
  openCount = Math.max(0, openCount + (on ? 1 : -1));
  document.documentElement.classList.toggle('locked', openCount > 0);
}

function mountOverlay(cls, child, { onDim, label } = {}) {
  const el = h('div', { class: `overlay ${cls}`, role: 'dialog', 'aria-modal': 'true', 'aria-label': label }, child);
  if (onDim) el.addEventListener('click', (e) => { if (e.target === el) onDim(); });
  const prevFocus = document.activeElement;
  layer().append(el);
  lock(true);
  let closed = false;
  return {
    el,
    close() {
      if (closed) return;
      closed = true;
      lock(false);
      el.classList.add('closing');
      const done = () => el.remove();
      el.addEventListener('animationend', done, { once: true });
      setTimeout(done, 400);
      if (prevFocus && prevFocus.isConnected) prevFocus.focus?.({ preventScroll: true });
    },
  };
}

function onEscape(el, fn) {
  el.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.preventDefault(); fn(); } });
}

// Alert (DESIGN 1.5 "Dialog"). buttons: [{label, value, primary, destructive, cancel, disabled}] – resolves with value
// (cancel / Escape: the value of the cancel button or null). build(ctx) may return extra content; ctx.buttons gives
// access to the button elements, ctx.close(value) closes.
export function alertDialog({ title, message, messageRed, build, buttons = [{ label: 'OK', value: true, primary: true }] }) {
  return new Promise((resolve) => {
    const cancelValue = buttons.find((b) => b.cancel)?.value ?? null;
    const ctx = { buttons: {}, close: null };
    const btnEls = buttons.map((b) => {
      const el = h('button', { type: 'button', class: [b.primary && 'primary', b.destructive && 'destructive'], disabled: !!b.disabled }, b.label);
      el.onclick = () => ctx.close(b.value);
      ctx.buttons[b.key ?? b.label] = el;
      return el;
    });
    const extra = build ? build(ctx) : null;
    const box = h('div', { class: 'alert' },
      title && h('h2', null, title),
      message && h('p', { class: ['msg', messageRed && 'red'] }, message),
      extra && h('div', { class: 'extra' }, extra),
      h('div', { class: ['buttons', buttons.length >= 3 && 'stacked'] }, btnEls));
    const ov = mountOverlay('dim alert-wrap', box, { label: title });
    ctx.close = (value) => { ov.close(); resolve(value); };
    onEscape(ov.el, () => ctx.close(cancelValue));
    const focusEl = box.querySelector('input:not([data-nofocus])') || box.querySelector('button.primary:not(:disabled)') || btnEls[0];
    setTimeout(() => focusEl?.focus({ preventScroll: true }), 30);
  });
}

export const showError = (title, message) => alertDialog({ title, message, buttons: [{ label: 'OK', value: true, primary: true }] });

// Action sheet (confirmationDialog). actions: [{label, value, destructive, checked, disabled, iconName, note, href}]
// and section titles {header: 'text'}; optional footer text. Resolves with value or null. Rows with href open a new
// tab (portals) and resolve with null.
export function actionSheet({ title, message, actions, footer }) {
  return new Promise((resolve) => {
    let ov;
    const close = (v) => { ov.close(); resolve(v); };
    const rows = [];
    const checks = actions.some((a) => a.checked != null);
    actions.forEach((a, i) => {
      if (i > 0 && !a.header) rows.push(h('div', { class: 'sep' }));
      if (a.header) { rows.push(h('div', { class: 'action-section' }, a.header)); return; }
      const inner = [
        checks && h('span', { class: 'action-check' }, a.checked ? icon('check') : null),
        a.iconName && icon(a.iconName, 'action-icon'),
        a.note ? h('span', { class: 'action-text' }, h('span', null, a.label), h('span', { class: 'action-note clamp2' }, a.note)) : h('span', null, a.label),
      ];
      const cls = ['action-row', a.destructive && 'destructive', (a.note || a.iconName || checks) && 'rich'];
      rows.push(a.href
        ? h('a', { class: cls, href: a.href, target: '_blank', rel: 'noopener noreferrer', onclick: () => close(null) }, inner)
        : h('button', { type: 'button', class: cls, disabled: !!a.disabled, onclick: () => close(a.value) }, inner));
    });
    const sheet = h('div', { class: 'action-sheet' },
      (title || message) && h('div', { class: 'action-head' }, title && h('strong', null, title), message && h('span', null, message)),
      (title || message) && h('div', { class: 'sep' }),
      h('div', { class: 'action-rows' }, rows,
        footer && h('div', { class: 'action-foot' }, footer)),
      h('div', { class: 'sep' }),
      h('button', { type: 'button', class: 'cancel', onclick: () => close(null) }, 'Abbrechen'));
    ov = mountOverlay('dim action-wrap', sheet, { onDim: () => close(null), label: title });
    onEscape(ov.el, () => close(null));
    setTimeout(() => sheet.querySelector('.action-rows button, .action-rows a, button')?.focus({ preventScroll: true }), 30);
  });
}

// Short glass hint above the tab bar (DESIGN 3.11 "Wird in die Bibliothek geladen …").
export function toast(text, ms = 2500) {
  const el = h('div', { class: 'toast glass', role: 'status' }, text);
  document.body.append(el);
  setTimeout(() => { el.classList.add('closing'); setTimeout(() => el.remove(), 300); }, ms);
}

// ---------- 0.2 building blocks (DESIGN 1.5, app.css) ----------

// NavRow in settings: icon, label, value on the right, chevron; the whole row is a link.
export function navRow({ iconName, label, value, href, warn }) {
  return h('a', { class: 'row navrow', href },
    iconName && icon(iconName, 'navrow-icon'),
    h('span', { class: 'grow' }, label),
    h('span', { class: 'value' }, warn && icon('warn-fill', 'c-orange'), value != null && h('span', { class: 'ellipsis' }, value)),
    icon('chev-r', 'chev'));
}

// iOS search bar: capsule with magnifier, clear button; submit searches.
export function searchField({ name, placeholder, value, onInput, onSubmit }) {
  const clear = (e) => {
    const input = e.currentTarget.closest('form').querySelector('input');
    input.value = '';
    onInput?.('');
    onSubmit?.('');
    input.focus({ preventScroll: true });
  };
  return h('form', { class: 'searchbar', role: 'search', onsubmit: (e) => { e.preventDefault(); const v = e.target.querySelector('input').value; e.target.querySelector('input').blur(); onSubmit?.(v); } },
    icon('search'),
    h('input', {
      type: 'search', name, placeholder, 'aria-label': placeholder, value: value ?? '', enterkeyhint: 'search',
      autocomplete: 'off', autocorrect: 'off', autocapitalize: 'off', spellcheck: 'false',
      oninput: (e) => onInput?.(e.target.value),
    }),
    value ? h('button', { type: 'button', class: 'search-clear', 'aria-label': 'Suche leeren', onclick: clear }, icon('xmark-circle-fill')) : null);
}

// Remote images (always same-origin URLs from the server, e.g. /api/img?…). A failed image is remembered so the next
// render shows the placeholder instead of trying again.
const failedImages = new Set();
export function image(src, { cls, alt = '', placeholder = 'cube', lazy = true } = {}) {
  const ok = typeof src === 'string' && src.startsWith('/') && !src.startsWith('//') && !failedImages.has(src);
  if (!ok) return h('div', { class: ['img-ph', cls] }, icon(placeholder));
  return h('div', { class: ['img-box', cls] }, h('img', {
    src, alt, loading: lazy ? 'lazy' : null, decoding: 'async',
    onerror: () => { failedImages.add(src); changed(); },
  }));
}

// Copy field with a middle ellipsis (start shrinks, the last characters stay visible).
export function copyField(text) {
  const tail = text.slice(-12);
  return h('div', { class: 'copyfield', title: text },
    h('span', { class: 'copy-start' }, text.slice(0, -12)), h('span', { class: 'copy-end' }, tail));
}

export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const ta = h('textarea', { class: 'vh', readonly: true });
    ta.value = text;
    document.body.append(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch { ok = false; }
    ta.remove();
    return ok;
  }
}

// Text input dialog (rename, title): resolves with the trimmed text or null.
export async function promptDialog({ title, message, value = '', placeholder, maxLength = 120, okLabel = 'Sichern' }) {
  let input;
  const res = await alertDialog({
    title, message,
    buttons: [{ label: 'Abbrechen', value: null, cancel: true }, { label: okLabel, key: 'ok', value: 'ok', primary: true }],
    build(ctx) {
      input = h('input', { class: 'num-input', type: 'text', value, placeholder, maxlength: String(maxLength), 'aria-label': title, autocomplete: 'off',
        oninput: () => { ctx.buttons.ok.disabled = !input.value.trim(); },
        onkeydown: (e) => { if (e.key === 'Enter' && input.value.trim()) ctx.close('ok'); } });
      input.value = value;
      return input;
    },
  });
  return res === 'ok' ? input.value.trim() : null;
}

// Numbered setup steps (CloudSetupView).
export function steps(list) {
  return h('ol', { class: 'steps' }, list.map((t, i) => h('li', null, h('span', { class: 'step-num' }, String(i + 1)), h('span', null, t))));
}

// ---------- print cost and calculation (server: costs.py, API.md 5.6) ----------

// One tappable line "Selbstkosten ≈ … · Preisvorschlag ≈ … ›" under the print cost; it opens the way there (Material,
// Strom, Maschine, Fehldrucke, Arbeit, Aufschlag), on a computer also as tooltip. remember (the slice view): open or
// closed is kept for the session, so the re-rendered page (morph) keeps it. Dialogs pass false and always start closed –
// a table opened once after slicing must not push the spool choice of every later dialog off a phone screen. null
// without a calculation.
let calcOpen = false;
export function priceDetails(c, cls = 't-caption secondary', remember = true) {
  const line = priceLine(c);
  if (!line) return null;
  const rows = priceSteps(c);
  const title = rows.map(([label, value]) => `${label}: ${value}`).join('\n');
  // the click comes before the browser opens or closes it: remember the state it is about to get
  const keep = (e) => { calcOpen = !e.currentTarget.parentElement.open; };
  return h('details', { class: ['calc', cls], open: remember && calcOpen },
    h('summary', { title, onclick: remember ? keep : null }, h('span', null, line), icon('chev-r', 'calc-chev')),
    h('div', { class: 'calc-grid' }, rows.map(([label, value, sum]) => [
      h('span', { class: sum ? 'w600' : null }, label), h('span', { class: ['num', sum && 'w600'] }, value)])),
    h('p', { class: 'calc-note' }, 'Werte ändern: Drucker → Filament & Kalibrierung → Druckkosten & Kalkulation'));
}

// Vorab-Check of a G-code (preflight.py, API.md 21): hints from rules learned on real prints, and what differs from the
// print marked „Gut geworden“ with the same printer, plate and materials. null without a check.
export function preflightBlock(c) {
  if (!c) return null;
  const g = c.good;
  const day = (t) => new Date(t * 1000).toLocaleDateString('de-DE', { day: '2-digit', month: '2-digit' });
  const hints = c.hints ?? [];
  return h('div', { class: 'slice-tips' },
    h('p', { class: 't-caption w600' }, 'Vorab-Check'),
    hints.length ? hints.map((t) => h('p', { class: 't-caption c-orange' }, '• ', t))
      : h('p', { class: 't-caption secondary' }, '✓ Keine bekannte Fehlerquelle gefunden'),
    c.isGood && h('p', { class: 't-caption c-green' }, '✓ Dieser Druck ist das Vorbild für neue Drucke'),
    g && g.same && h('p', { class: 't-caption secondary' }, `✓ Gleiche Einstellungen wie der gute Druck „${g.file}“ vom ${day(g.time)}`),
    g && !g.same && h('p', { class: 't-caption secondary' }, `Anders als beim guten Druck „${g.file}“ vom ${day(g.time)}:`),
    g && !g.same && (g.lines ?? []).map((l) => h('p', { class: 't-caption secondary' }, '– ', l)),
    !g && !c.isGood && h('p', { class: 't-caption2 tertiary' },
      `Noch kein Vorbild für ${c.label}: nach einem gelungenen Druck unter „Verlauf“ auf „Gut geworden“ tippen – dann zeigt MakerSlice hier jede Abweichung.`));
}

// "Druckkosten ≈ … (Material … + Strom …)" (or, without printCost, "Material ≈ …") and below it priceDetails – after
// slicing, when sending and before a start (dialogs: remember false). null without any cost.
export function printCostInfo(c, { material = null, cls = 't-caption secondary', suffix = '', remember = true } = {}) {
  const first = printCostText(c) ?? (material != null ? `Material ≈ ${euro(material)}` : null);
  if (!first) return null;
  return h('div', { class: 'cost-info' }, h('p', { class: cls }, first + suffix), priceDetails(c, cls, remember));
}

// Sheet (page sheet from below) – returns {el, body, nav, close, setNav}. The caller fills body.
export function presentSheet({ label, onDismiss }) {
  const navSlot = h('div');
  const body = h('div', { class: 'sheet-body' });
  const sheet = h('div', { class: 'sheet' }, navSlot, body);
  const ov = mountOverlay('dim', sheet, { onDim: () => onDismiss?.(), label });
  onEscape(ov.el, () => onDismiss?.());
  return {
    el: ov.el, sheet, body,
    setNav(nav) { navSlot.replaceChildren(nav); },
    close: ov.close,
  };
}

// Full-screen cover (live view).
export function presentCover({ label, onDismiss }) {
  const navSlot = h('div');
  const body = h('div', { class: 'cover-body' });
  const ov = mountOverlay('cover', h('div', null, navSlot, body), { label });
  onEscape(ov.el, () => onDismiss?.());
  return {
    el: ov.el, body,
    setNav(nav) { navSlot.replaceChildren(nav); },
    close: ov.close,
  };
}
