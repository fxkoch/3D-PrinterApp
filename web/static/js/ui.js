// Components of DESIGN.md 1.5: panel, metric, swatch, status badge, ring, bar, spinner, buttons, toggle, segments,
// stepper, inset-grouped list, navigation bar, tab bar, content-unavailable, plus the overlay layer (sheet, full-screen
// cover, alert, action sheet). Overlays are promise based and live in #layer.

import { h, icon, svg, safeColor, inkFor } from './dom.js';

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
export function swatch(number, { color, empty, selected, small, label } = {}) {
  const hex = empty ? null : safeColor(color);
  const style = {};
  if (empty) { style['--swatch'] = 'var(--slot-empty)'; style['--swatch-ink'] = '#000'; }
  else if (hex) { style['--swatch'] = hex; style['--swatch-ink'] = inkFor(hex); }
  else { style['--swatch'] = 'var(--slot-unknown)'; style['--swatch-ink'] = '#fff'; }
  return h('div', { class: ['swatch', small && 'small', selected && 'selected'], style, 'aria-label': label }, number != null ? String(number) : '');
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
    const focusEl = box.querySelector('input') || box.querySelector('button.primary:not(:disabled)') || btnEls[0];
    setTimeout(() => focusEl?.focus({ preventScroll: true }), 30);
  });
}

export const showError = (title, message) => alertDialog({ title, message, buttons: [{ label: 'OK', value: true, primary: true }] });

// Action sheet (confirmationDialog). actions: [{label, value, destructive}] – resolves with value or null.
export function actionSheet({ title, message, actions }) {
  return new Promise((resolve) => {
    let ov;
    const close = (v) => { ov.close(); resolve(v); };
    const rows = [];
    actions.forEach((a, i) => {
      if (i > 0) rows.push(h('div', { class: 'sep' }));
      rows.push(h('button', { type: 'button', class: a.destructive ? 'destructive' : null, onclick: () => close(a.value) }, a.label));
    });
    const sheet = h('div', { class: 'action-sheet' },
      (title || message) && h('div', { class: 'action-head' }, title && h('strong', null, title), message && h('span', null, message)),
      (title || message) && h('div', { class: 'sep' }),
      rows,
      h('div', { class: 'sep' }),
      h('button', { type: 'button', class: 'cancel', onclick: () => close(null) }, 'Abbrechen'));
    ov = mountOverlay('dim action-wrap', sheet, { onDim: () => close(null), label: title });
    onEscape(ov.el, () => close(null));
    setTimeout(() => sheet.querySelector('button')?.focus({ preventScroll: true }), 30);
  });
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
