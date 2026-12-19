// Settings → "Testshop" (API.md 27): the owner's side of the shop. Products are library plates (G-code or a plate of
// a sliced 3MF); the server reads what a plate is made of once and prices it from the cost book on every listing:
// Kosten je Stück → Preisvorschlag (× 2,5, PayPal-Gebühr, auf x,90 €) → Preis (own price wins). Then the PayPal
// sandbox keys (the secret is write-only: the page only learns „hinterlegt“), the orders with „Versendet“ and a link to
// the customer page /shop/. Owner only – the server refuses everything here to members anyway.

import { h, icon } from '../dom.js';
import * as ui from '../ui.js';
import * as fmt from '../format.js';
import { del, get, patch, post, put } from '../api.js';
import { changed, library, resource, resourceError, setResource, store } from '../store.js';

const S = { drafts: {}, busy: null, error: null, picker: false, clientId: '', secret: '', gen: 0, open: {}, details: {} };
const products = () => resource('shop', '/api/shop/products', { maxAge: 30000 });
const paypal = () => resource('shopPaypal', '/api/shop/paypal', { maxAge: 60000 });
const orders = () => resource('shopOrders', '/api/shop/orders', { maxAge: 15000 });
const euroOr = (v, none = '–') => (v == null ? none : fmt.euro(v));

export function settingsRows() {
  if (!store.session?.features?.shop) return [];
  const d = products();
  const n = d ? d.products.filter((p) => p.visible && p.orderable).length : null;
  return [ui.group({ header: 'Testshop', footer: 'Eigene Designs verkaufen – zum Ausprobieren nur mit der PayPal-Sandbox, ohne echtes Geld.' },
    ui.navRow({ iconName: 'bag', label: 'Shop', value: n == null ? (resourceError('shop') ? '–' : '') : `${n} im Angebot`, href: '#/einstellungen/shop' }))];
}

async function run(label, fn) {
  S.busy = label; S.error = null; changed();
  try { await fn(); } catch (err) { S.error = { label, text: err.message }; }
  S.busy = null; changed();
}
const errorFor = (label) => S.error?.label === label && h('p', { class: 'callout-line c-red form-error' }, icon('xmark-octagon'), h('span', null, S.error.text));
const reloadProducts = async () => setResource('shop', await get('/api/shop/products'));

// ---------- products ----------

function draft(p) {
  if (!S.drafts[p.id]) S.drafts[p.id] = { name: p.name, description: p.description, pieces: p.piecesSet ? String(p.pieces) : '', price: p.price == null ? '' : fmt.decimal(p.price, 2), gen: 0 };
  return S.drafts[p.id];
}

function saveProduct(p) {
  const d = draft(p);
  const price = d.price.trim() === '' ? null : Number(d.price.replace(',', '.'));
  const pieces = d.pieces.trim() === '' ? null : Number(d.pieces);
  return run(`save-${p.id}`, async () => {
    if (pieces !== null && !Number.isInteger(pieces)) throw new Error('Bitte eine ganze Zahl Stück – oder leer für erkannt.');
    if (price !== null && !Number.isFinite(price)) throw new Error('Bitte einen Preis wie 9,90 – oder leer für automatisch.');
    const r = await patch(`/api/shop/products/${p.id}`, { name: d.name, description: d.description, pieces, price });
    delete S.drafts[p.id];
    await reloadProducts();
    return r;
  });
}

const setVisible = (p, visible) => run(`vis-${p.id}`, async () => { await patch(`/api/shop/products/${p.id}`, { visible }); await reloadProducts(); });

async function removeProduct(p) {
  const ok = await ui.actionSheet({ title: `„${p.name}“ aus dem Shop nehmen?`, message: 'Die Datei bleibt in der Bibliothek.', actions: [{ label: 'Entfernen', value: true, destructive: true }] });
  if (ok) run(`del-${p.id}`, async () => { await del(`/api/shop/products/${p.id}`); await reloadProducts(); });
}

const field = (key, attrs) => h('input', { class: 'field', 'data-key': key, autocomplete: 'off', ...attrs });

function productGroup(p) {
  const d = draft(p);
  const busy = S.busy?.endsWith(p.id);
  const key = (name) => `${p.id}-${name}-${d.gen}`;
  const kinds = p.kinds.length > 1 ? `Auf der Platte: ${p.kinds.map((k) => `${k.count}× ${k.name}`).join(', ')} – der Preis gilt je Stück im Schnitt.` : null;
  return ui.group({ header: p.name, footer: [p.problem, kinds].filter(Boolean).join(' ') || null },
    h('div', { class: 'row tall' }, ui.image(p.thumbnail, { cls: 'thumb52' }),
      h('span', { class: 'grow' }, h('span', { class: 't-body' }, p.itemName ?? 'Datei fehlt'),
        h('span', { class: 'row-sub' }, [p.plate ? `Platte ${p.plate}` : null, p.seconds ? fmt.duration(p.seconds) : null,
          p.gramsPerPiece != null ? `${fmt.grams(p.gramsPerPiece)} je Stück` : null].filter(Boolean).join(' · '))),
      p.problem && icon('warn-fill', 'c-orange')),
    h('div', { class: 'row' }, h('span', { class: 'grow' }, 'Kosten je Stück'), h('span', { class: 'value num' }, euroOr(p.costPerPiece))),
    h('div', { class: 'row' }, h('span', { class: 'grow' }, 'Preisvorschlag'), h('span', { class: 'value num' }, euroOr(p.suggestedPrice))),
    h('div', { class: 'row' }, h('span', { class: 'grow w600' }, 'Preis im Shop'), h('span', { class: 'value num w600' }, euroOr(p.effectivePrice))),
    h('div', { class: 'row' }, field(key('name'), { type: 'text', value: d.name, maxlength: '80', placeholder: 'Name', 'aria-label': 'Name', oninput: (e) => { d.name = e.target.value; } })),
    h('div', { class: 'row' }, field(key('desc'), { type: 'text', value: d.description, maxlength: '600', placeholder: 'Beschreibung', 'aria-label': 'Beschreibung', oninput: (e) => { d.description = e.target.value; } })),
    h('label', { class: 'row' }, h('span', { class: 'grow' }, 'Stück pro Druck'),
      field(key('pieces'), { type: 'number', min: '1', max: '500', inputmode: 'numeric', value: d.pieces, placeholder: p.piecesGuess ? `${p.piecesGuess} (erkannt)` : '1', 'aria-label': 'Stück pro Druck', oninput: (e) => { d.pieces = e.target.value; } })),
    h('label', { class: 'row' }, h('span', { class: 'grow' }, 'Eigener Preis'),
      field(key('price'), { type: 'text', inputmode: 'decimal', value: d.price, placeholder: 'automatisch', 'aria-label': 'Eigener Preis in Euro', oninput: (e) => { d.price = e.target.value; } })),
    h('button', { type: 'button', class: 'row accent w600', disabled: busy, onclick: () => saveProduct(p) },
      h('span', { class: 'grow' }, 'Sichern'), S.busy === `save-${p.id}` && ui.spinnerIcon()),
    errorFor(`save-${p.id}`),
    h('label', { class: 'row' }, h('span', { class: 'grow' }, 'Im Shop sichtbar'),
      ui.toggle({ checked: p.visible, disabled: busy, label: 'Im Shop sichtbar', onChange: (v) => setVisible(p, v) })),
    h('button', { type: 'button', class: 'row destructive', disabled: busy, onclick: () => removeProduct(p) }, h('span', { class: 'grow' }, 'Aus dem Shop nehmen')));
}

// Library plates that can become a product: a G-code, or each sliced plate of a 3MF project.
function candidates() {
  const lib = library();
  const out = [];
  for (const it of lib?.items ?? []) {
    if (it.kind === 'gcode') out.push({ item: it, plate: null, label: it.name, thumb: it.cover });
    else if (it.kind === 'slicedProject') {
      for (const pl of (it.plates ?? []).filter((x) => x.hasGcode)) {
        out.push({ item: it, plate: pl.index, label: `${it.name} – Platte ${pl.index}`, thumb: pl.thumbnail ?? it.cover });
      }
    }
  }
  return out;
}

function pickerGroup() {
  if (!S.picker) {
    return ui.group({}, h('button', { type: 'button', class: 'row accent', onclick: () => { S.picker = true; changed(); } },
      icon('plus', 'navrow-icon'), h('span', { class: 'grow' }, 'Produkt aus der Bibliothek')));
  }
  const list = candidates();
  return ui.group({ header: 'Aus der Bibliothek', footer: 'Nur G-Code und geslicte 3MF-Platten. Wie viele Stücke eine Platte ergibt, erkennt netzpi aus den Objekten im G-Code – Schriften und Einlagen zählen zu ihrem Körper.' },
    ...(list.length ? list.map((c) => h('button', { type: 'button', class: 'row tall', disabled: !!S.busy,
      onclick: () => run('add', async () => {
        await post('/api/shop/products', { itemId: c.item.id, ...(c.plate ? { plate: c.plate } : {}) });
        S.picker = false;
        await reloadProducts();
      }) },
    ui.image(c.thumb, { cls: 'thumb52' }), h('span', { class: 'grow ellipsis' }, c.label), icon('plus', 'navrow-icon'))) : [h('div', { class: 'row' }, h('span', { class: 'secondary' }, 'Keine G-Codes in der Bibliothek.'))]),
    S.busy === 'add' && h('div', { class: 'row' }, ui.spinner('Lese die Platte …')),
    errorFor('add'),
    h('button', { type: 'button', class: 'row', onclick: () => { S.picker = false; changed(); } }, h('span', { class: 'grow' }, 'Abbrechen')));
}

// ---------- PayPal sandbox ----------

function paypalGroup() {
  const d = paypal();
  const typed = S.clientId.trim() || S.secret.trim();
  return ui.group({ header: 'PayPal (Sandbox)', footer: 'Unter developer.paypal.com → Apps & Credentials → Sandbox eine App anlegen und Client-ID und Secret hier eintragen. Das Secret bleibt auf netzpi – die Seite erfährt nur, ob es hinterlegt ist. Echte Zahlungen sind noch nicht möglich.' },
    h('div', { class: 'row' }, field(`pp-id-${S.gen}`, { type: 'text', value: S.clientId, placeholder: d?.clientId ? `Client-ID: …${d.clientId.slice(-6)}` : 'Client-ID', 'aria-label': 'PayPal Client-ID', autocapitalize: 'off', spellcheck: 'false',
      oninput: (e) => { const had = typed; S.clientId = e.target.value; if (had !== !!(S.clientId.trim() || S.secret.trim())) changed(); } })),
    h('div', { class: 'row' }, field(`pp-secret-${S.gen}`, { type: 'password', value: S.secret, placeholder: d?.secretSet ? 'Secret: hinterlegt' : 'Secret', 'aria-label': 'PayPal Secret',
      oninput: (e) => { const had = typed; S.secret = e.target.value; if (had !== !!(S.clientId.trim() || S.secret.trim())) changed(); } })),
    h('button', { type: 'button', class: 'row accent w600', disabled: !!S.busy || !typed, onclick: () => run('paypal', async () => {
      setResource('shopPaypal', await put('/api/shop/paypal', { clientId: S.clientId.trim() || null, secret: S.secret.trim() || null }));
      Object.assign(S, { clientId: '', secret: '', gen: S.gen + 1 });
    }) }, h('span', { class: 'grow' }, 'Sichern'), S.busy === 'paypal' && ui.spinnerIcon()),
    errorFor('paypal'),
    h('div', { class: 'row' }, h('span', { class: 'grow' }, 'Status'), h('span', { class: 'value' }, d ? (d.configured ? 'Eingerichtet (Sandbox)' : 'Bezahlung noch nicht eingerichtet') : '')),
    d?.configured && h('button', { type: 'button', class: 'row destructive', disabled: !!S.busy, onclick: async () => {
      const ok = await ui.actionSheet({ title: 'PayPal-Zugang entfernen?', message: 'Der Shop nimmt dann keine Bestellungen mehr an.', actions: [{ label: 'Entfernen', value: true, destructive: true }] });
      if (ok) run('paypal', async () => { await del('/api/shop/paypal'); setResource('shopPaypal', await get('/api/shop/paypal')); });
    } }, h('span', { class: 'grow' }, 'Entfernen')));
}

// ---------- orders ----------

const toggleOrder = (o) => {
  S.open[o.id] = !S.open[o.id];
  if (S.open[o.id]) get(`/api/shop/orders/${o.id}`).then((d) => { S.details[o.id] = d; changed(); }, (err) => ui.toast(err.message));
  changed();
};

const markShipped = (o) => run(`ship-${o.id}`, async () => {
  S.details[o.id] = await post(`/api/shop/orders/${o.id}/shipped`);
  setResource('shopOrders', await get('/api/shop/orders'));
});

function addressLines(a) {
  if (!a) return [];
  return [a.name, a.line1, a.line2, [a.postalCode, a.city].filter(Boolean).join(' '), a.region, a.country].filter(Boolean);
}

function orderRows(o) {
  const tone = { paid: 'orange', shipped: 'green', created: 'secondary' }[o.status] ?? 'secondary';
  const d = S.details[o.id];
  const rows = [h('button', { type: 'button', class: 'row tall', onclick: () => toggleOrder(o) },
    h('span', { class: 'grow' }, h('span', { class: 't-body' }, `${o.buyer ?? 'Noch nicht bezahlt'} · ${fmt.euro(o.total)}`),
      h('span', { class: 'row-sub' }, `${o.lines.map((l) => `${l.quantity}× ${l.name}`).join(', ')} · ${fmt.shortDate(o.createdAt)} ${fmt.clockTime(o.createdAt)}`)),
    ui.badge(o.statusText, tone), o.warnings.length ? icon('warn-fill', 'c-orange') : null)];
  if (S.open[o.id]) {
    rows.push(h('div', { class: 'row multiline' }, h('div', { class: 't-callout' },
      ...(d ? [...addressLines(d.address).map((x) => h('div', null, x)), d.email && h('div', { class: 'secondary' }, d.email),
        h('div', { class: 'secondary' }, `Versand: ${o.shipping.name} (${fmt.euro(o.shipping.price)}), ${o.weightGrams ?? '–'} g`),
        d.paypal?.captureId && h('div', { class: 'secondary' }, `PayPal: ${d.paypal.captureId}`)] : [ui.spinner()]),
      ...o.warnings.map((w) => h('div', { class: 'result-line' }, icon('warn-fill', 'c-orange'), h('span', null, w))))));
    if (o.status === 'paid') {
      rows.push(h('button', { type: 'button', class: 'row accent w600', disabled: !!S.busy, onclick: () => markShipped(o) },
        h('span', { class: 'grow' }, 'Versendet'), S.busy === `ship-${o.id}` && ui.spinnerIcon()));
    }
  }
  return rows;
}

function ordersGroup() {
  const d = orders();
  if (!d) return ui.group({ header: 'Bestellungen' }, h('div', { class: 'row' }, resourceError('shopOrders') ? h('span', { class: 'secondary' }, '–') : ui.spinner()));
  return ui.group({ header: 'Bestellungen', footer: 'Antippen zeigt die Lieferadresse. Unbezahlte Bestellungen verschwinden nach einem Tag.' },
    ...(d.orders.length ? d.orders.flatMap(orderRows) : [h('div', { class: 'row' }, h('span', { class: 'secondary' }, 'Noch keine Bestellungen.'))]));
}

// ---------- page ----------

export function shopView({ back }) {
  const d = products();
  const nav = ui.navBar({ title: 'Testshop', left: back });
  if (!d) {
    const err = resourceError('shop');
    return { nav, body: err ? h('p', { class: 'callout-line c-red' }, icon('xmark-octagon'), h('span', null, err.message)) : ui.spinner(null, 'pad') };
  }
  const c = d.constants;
  return {
    nav,
    body: h('div', { class: 'settings-page' },
      ui.group({ footer: `Preisvorschlag = Kosten je Stück × ${fmt.decimal(c.factor, 1)}, plus ${fmt.decimal(c.paypalPercent, 2)} % PayPal-Gebühr, aufgerundet auf x,90 € (mindestens ${fmt.euro(c.minPrice)}). Versand nach Gewicht: ${c.shipping.map((s) => `${s.name} ${fmt.euro(s.price)}`).join(', ')}.` },
        h('a', { class: 'row navrow', href: '/shop/', target: '_blank', rel: 'noopener' }, icon('bag', 'navrow-icon'),
          h('span', { class: 'grow' }, 'Shop öffnen'), h('span', { class: 'value' }, 'Testshop'), icon('arrow-up-right-sq', 'chev'))),
      ...d.products.map(productGroup),
      pickerGroup(),
      paypalGroup(),
      ordersGroup()),
  };
}
