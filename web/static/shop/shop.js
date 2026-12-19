// Testshop page (API.md 27.5): products, cart, server-computed quote, PayPal Smart Buttons (sandbox). Plain DOM, no
// framework and no import from the app – the page can later move to a public listener on its own. The browser only
// ever sends product ids and quantities; every price, the shipping and the total come from the server.

const API = '/api/shop/public';
const CART_KEY = 'makerslice-shop-cart';
const S = { catalog: null, cart: loadCart(), quote: null, quoteError: null, buttons: null, busy: false };
const $ = (id) => document.getElementById(id);
const euro = (v) => `${Number(v).toFixed(2).replace('.', ',')} €`;

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs ?? {})) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) el[k] = v; else if (k === 'class') el.className = v; else el.setAttribute(k, v === true ? '' : String(v));
  }
  for (const c of children.flat()) if (c != null && c !== false) el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return el;
}

function loadCart() {
  try {
    const raw = JSON.parse(localStorage.getItem(CART_KEY) ?? '{}');
    return new Map(Object.entries(raw).filter(([, q]) => Number.isInteger(q) && q > 0));
  } catch { return new Map(); }
}
function saveCart() {
  try { localStorage.setItem(CART_KEY, JSON.stringify(Object.fromEntries(S.cart))); } catch { /* private mode */ }
}
const lines = () => [...S.cart].map(([productId, quantity]) => ({ productId, quantity }));

async function call(method, path, body) {
  const headers = { Accept: 'application/json' };
  if (body !== undefined) Object.assign(headers, { 'Content-Type': 'application/json', 'X-MakerSlice': '1' });
  let res;
  try {
    res = await fetch(path, { method, headers, credentials: 'same-origin', cache: 'no-store', body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw Object.assign(new Error('Keine Verbindung. Bitte später noch einmal versuchen.'), { code: 'network', ours: true });
  }
  const data = await res.json().catch(() => null);
  if (!res.ok) throw Object.assign(new Error(data?.error?.message ?? `Fehler ${res.status}`), { code: data?.error?.code, ours: true });
  return data;
}

// ---------- products ----------

function renderProducts() {
  const c = S.catalog;
  const box = $('products');
  if (!c.products.length) { box.replaceChildren(h('p', { class: 'muted' }, 'Gerade gibt es hier nichts zu kaufen.')); return; }
  box.replaceChildren(...c.products.map((p) => h('article', { class: 'card' },
    h('img', { src: p.image, alt: '', loading: 'lazy', onerror: (e) => e.target.replaceWith(h('div', { class: 'ph' })) }),
    h('div', { class: 'body' },
      h('div', { class: 'name' }, p.name),
      p.description && h('div', { class: 'desc' }, p.description),
      h('div', { class: 'price' }, euro(p.price)),
      h('button', { type: 'button', class: 'btn', onclick: () => addToCart(p.id) }, 'In den Warenkorb')))));
  $('shipping-table').replaceChildren(
    'Versand innerhalb Deutschlands nach Gewicht (mit Verpackung): ',
    c.shipping.map((s, i) => `${i ? ', ' : ''}bis ${s.upTo / 1000} kg ${s.name} ${euro(s.price)}`).join(''),
    '. Schwerer: bitte anfragen.');
}

function addToCart(id) {
  const max = S.catalog.maxQuantity;
  if (!S.cart.has(id) && S.cart.size >= S.catalog.maxLines) { showMessage(`Höchstens ${S.catalog.maxLines} verschiedene Produkte.`, true); return; }
  S.cart.set(id, Math.min(max, (S.cart.get(id) ?? 0) + 1));
  cartChanged();
}

function setQuantity(id, value) {
  const n = Math.trunc(Number(value));
  if (!Number.isFinite(n) || n <= 0) S.cart.delete(id);
  else S.cart.set(id, Math.min(S.catalog.maxQuantity, n));
  cartChanged();
}

// ---------- cart and quote ----------

let quoteTimer = null;
function cartChanged() {
  saveCart();
  $('done').hidden = true;
  clearTimeout(quoteTimer);
  quoteTimer = setTimeout(loadQuote, 250);
  renderCart();
}

async function loadQuote() {
  if (!S.cart.size) { S.quote = null; S.quoteError = null; renderCart(); return; }
  try {
    S.quote = await call('POST', `${API}/quote`, { lines: lines() });
    S.quoteError = null;
  } catch (err) {
    S.quote = null;
    S.quoteError = err.message;
    // a product that is gone: drop what the catalog no longer has, so the cart can be ordered again
    const known = new Set(S.catalog.products.map((p) => p.id));
    const before = S.cart.size;
    for (const id of [...S.cart.keys()]) if (!known.has(id)) S.cart.delete(id);
    if (S.cart.size !== before) { cartChanged(); return; }
  }
  renderCart();
}

function renderCart() {
  const box = $('cart');
  box.hidden = !S.cart.size;
  if (!S.cart.size) return;
  const names = new Map(S.catalog.products.map((p) => [p.id, p]));
  const q = S.quote;
  $('cart-lines').replaceChildren(...[...S.cart].map(([id, qty]) => {
    const line = q?.lines.find((l) => l.productId === id);
    return h('div', { class: 'line' },
      h('span', { class: 'grow' }, names.get(id)?.name ?? 'Nicht mehr verfügbar'),
      h('input', { type: 'number', min: '0', max: String(S.catalog.maxQuantity), value: String(qty), 'aria-label': 'Anzahl', inputmode: 'numeric',
        onchange: (e) => setQuantity(id, e.target.value) }),
      h('span', { class: 'num' }, line ? euro(line.total) : '–'),
      h('button', { type: 'button', class: 'btn plain', 'aria-label': 'Entfernen', onclick: () => setQuantity(id, 0) }, '✕'));
  }));
  $('cart-sum').replaceChildren(...(q ? [
    h('span', null, 'Waren'), h('span', { class: 'num' }, euro(q.itemTotal)),
    h('span', null, q.shipping ? `Versand (${q.shipping.name})` : 'Versand'), h('span', { class: 'num' }, q.shipping ? euro(q.shipping.price) : '–'),
    h('span', { class: 'total' }, 'Gesamt'), h('span', { class: 'total num' }, euro(q.total)),
  ] : []));
  const problem = S.quoteError ?? (q && !q.orderable ? q.message : null);
  if (problem) showMessage(problem, true);
  else if (!S.catalog.paypal.ready || !window.paypal) showMessage('Bezahlung noch nicht eingerichtet.', false);
  else $('message').hidden = true;
  const canPay = !!q?.orderable && !S.quoteError && S.catalog.paypal.ready && !!window.paypal;
  $('paypal-buttons').hidden = !canPay;
  if (canPay && !S.buttons) renderButtons();
}

function showMessage(text, error) {
  const m = $('message');
  m.hidden = false;
  m.className = error ? 'message error' : 'message';
  m.textContent = text;
}

// ---------- PayPal (sandbox) ----------

function renderButtons() {
  S.buttons = window.paypal.Buttons({
    style: { layout: 'vertical', label: 'pay' },
    // the server builds the PayPal order from ids and quantities and returns PayPal's order id
    createOrder: async () => (await call('POST', `${API}/orders`, { lines: lines() })).id,
    onApprove: async (data, actions) => {
      try {
        const r = await call('POST', `${API}/capture`, { paypalOrderId: data.orderID });
        S.cart.clear();
        saveCart();
        S.quote = null;
        renderCart();
        done(`Danke! Bestellung ${r.orderId} ist bezahlt (${euro(r.total)}). Das war ein Test – es wird nichts verschickt und kein echtes Geld bewegt.`, false);
      } catch (err) {
        if (err.code === 'instrument_declined') return actions.restart();   // PayPal lets the buyer pick another way
        showMessage(err.message, true);
      }
      return undefined;
    },
    onCancel: () => done('Bezahlung abgebrochen – der Warenkorb bleibt erhalten.', true),
    // our own (German) error when the server refused the order, else PayPal's – which is English, so a plain line
    onError: (err) => showMessage(err?.ours ? err.message : 'Die Bezahlung hat nicht geklappt. Bitte noch einmal versuchen.', true),
  });
  S.buttons.render('#paypal-buttons').catch(() => showMessage('PayPal lässt sich gerade nicht laden.', true));
}

function done(text, cancel) {
  const d = $('done');
  d.hidden = false;
  d.className = cancel ? 'done cancel' : 'done';
  d.textContent = text;
  d.scrollIntoView({ behavior: 'smooth', block: 'center' });
}

// ---------- boot ----------

async function boot() {
  try {
    S.catalog = await call('GET', `${API}/catalog`);
  } catch (err) {
    $('products').replaceChildren(h('p', { class: 'message error' }, err.message));
    return;
  }
  const known = new Set(S.catalog.products.map((p) => p.id));
  for (const id of [...S.cart.keys()]) if (!known.has(id)) S.cart.delete(id);
  renderProducts();
  if (S.cart.size) cartChanged();
}

boot();
