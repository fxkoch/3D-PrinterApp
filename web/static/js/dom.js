// Tiny DOM toolkit: element builder, icons and a patcher that updates a live tree in place (keeps focus, scroll and
// running animations). All text goes through text nodes – never innerHTML. Under the CSP (no inline styles) dynamic
// values are set only as CSS variables through el.style.setProperty.

const SVG_NS = 'http://www.w3.org/2000/svg';
const EVENTS = ['onclick', 'oninput', 'onchange', 'onkeydown', 'onsubmit', 'onload', 'onerror', 'onscroll', 'onfocus', 'onblur'];

export function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === 'class') el.className = Array.isArray(v) ? v.filter(Boolean).join(' ') : v;
      else if (k === 'style') for (const [p, pv] of Object.entries(v)) { if (pv != null) el.style.setProperty(p, String(pv)); }
      else if (EVENTS.includes(k)) el[k] = v;
      else if (k === 'checked') { el.checked = true; el.setAttribute('checked', ''); }
      else if (k === 'value') { el.value = v; el.setAttribute('value', String(v)); }
      else if (v === true) el.setAttribute(k, '');
      else el.setAttribute(k, String(v));
    }
  }
  add(el, children);
  return el;
}

export function add(el, children) {
  for (const c of [children].flat(Infinity)) {
    if (c == null || c === false || c === '') continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

export function icon(name, cls) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('class', cls ? `icon ${cls}` : 'icon');
  svg.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS(SVG_NS, 'use');
  use.setAttribute('href', `#i-${name}`);
  svg.append(use);
  return svg;
}

export function svg(tag, attrs, ...children) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v != null) el.setAttribute(k, String(v));
  for (const c of children) if (c) el.append(c);
  return el;
}

function sameKind(a, b) {
  if (a.nodeType !== b.nodeType || a.nodeName !== b.nodeName) return false;
  if (a.nodeType !== 1) return true;
  return a.getAttribute('data-key') === b.getAttribute('data-key');
}

// Patches `old` so it looks like `neu` and returns the node that is now in the document.
// data-keep on an element: leave it and its children alone (camera image, file inputs).
export function morph(old, neu) {
  if (!sameKind(old, neu)) { old.replaceWith(neu); return neu; }
  if (old.nodeType !== 1) {
    if (old.nodeValue !== neu.nodeValue) old.nodeValue = neu.nodeValue;
    return old;
  }
  if (old.hasAttribute('data-keep')) return old;
  for (const { name } of [...old.attributes]) {
    if (neu.hasAttribute(name)) continue;
    if (name === 'style') old.style.cssText = ''; else old.removeAttribute(name);
  }
  for (const { name, value } of [...neu.attributes]) {
    if (old.getAttribute(name) === value) continue;
    if (name === 'style') old.style.cssText = neu.style.cssText; else old.setAttribute(name, value);
  }
  for (const k of EVENTS) if (old[k] !== neu[k]) old[k] = neu[k];
  if (old.nodeName === 'INPUT' && old.type === 'checkbox' && old.checked !== neu.checked) old.checked = neu.checked;
  const oldKids = old.childNodes;
  const newKids = [...neu.childNodes];
  for (let i = 0; i < newKids.length; i++) {
    if (i < oldKids.length) morph(oldKids[i], newKids[i]);
    else old.append(newKids[i]);
  }
  while (oldKids.length > newKids.length) old.lastChild.remove();
  return old;
}

// Only accept plain hex colours from the printer before handing them to CSS.
export function safeColor(c) {
  if (typeof c !== 'string') return null;
  const m = c.trim().match(/^#?([0-9a-f]{6})([0-9a-f]{2})?$/i) || c.trim().match(/^#([0-9a-f]{3})$/i);
  if (!m) return null;
  let hex = m[1];
  if (hex.length === 3) hex = hex.split('').map((x) => x + x).join('');
  return `#${hex.toUpperCase()}`;
}

// Text colour on a swatch (DESIGN 1.5): black when 0.299 r + 0.587 g + 0.114 b > 0.6.
export function inkFor(hex) {
  const n = parseInt(hex.slice(1), 16);
  const r = ((n >> 16) & 255) / 255, g = ((n >> 8) & 255) / 255, b = (n & 255) / 255;
  return 0.299 * r + 0.587 * g + 0.114 * b > 0.6 ? '#000' : '#fff';
}
