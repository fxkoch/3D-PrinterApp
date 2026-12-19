"""The customer side of the test shop (API.md 27.5): the page /shop/ and its API.

    GET  /shop/                                   the page (own CSP that lets the PayPal JS SDK in)
    GET  /api/shop/public/catalog                 products, prices, shipping table, PayPal client id
    GET  /api/shop/public/products/{id}/image     the product's picture
    POST /api/shop/public/quote                   {lines: [{productId, quantity}]} → lines, shipping, total
    POST /api/shop/public/orders                  same body → {id: PayPal order id}
    POST /api/shop/public/capture                 {paypalOrderId} → {orderId, status: "paid", total}

Nothing here asks who the visitor is (no roles, no owner): it can move to a public listener later. Until then the hub
serves it, so only the tailnet reaches it. The browser sends product ids and quantities, never a price – every amount
is computed here again (pricing.py) and PayPal gets exactly that. Order and capture are rate limited."""
from __future__ import annotations

import asyncio
import html
import logging
import re
import secrets
import time
from collections import OrderedDict, deque

from aiohttp import web

from ..discover.images import sniff
from ..errors import ApiError, invalid, not_found
from ..features import json_body
from ..share.limits import client_ip
from . import SHOP, paypal as paypal_mod, pricing

log = logging.getLogger("makerslice.shop")

PID = r"{id:p[0-9a-f]{16}}"
PAYPAL_ID_RE = re.compile(r"^[A-Z0-9]{5,40}$")
# The page's own CSP: the PayPal JS SDK loads from www.paypal.com, pulls more from *.paypalobjects.com, opens its
# buttons and the checkout in frames of *.paypal.com and talks to them. The nonce goes to the SDK (data-csp-nonce) for
# what it inserts itself; its buttons set inline styles, hence 'unsafe-inline' for styles only.
CSP = ("default-src 'self'; script-src 'self' 'nonce-{nonce}' https://www.paypal.com https://www.sandbox.paypal.com "
       "https://*.paypalobjects.com; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: https://*.paypal.com https://*.paypalobjects.com; "
       "connect-src 'self' https://*.paypal.com https://*.paypalobjects.com; "
       "frame-src https://*.paypal.com; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
SDK = ('<script src="{url}?client-id={cid}&amp;currency=EUR&amp;intent=capture&amp;components=buttons&amp;locale=de_DE" '
       'data-csp-nonce="{nonce}" nonce="{nonce}" defer></script>')


class Budget:
    """At most `per_client` calls per client and `total` over all in a sliding window – modest limits for order and
    capture, which each cost a PayPal call. Clients: the login the tailnet proxy names, else the address."""

    def __init__(self, per_client: int, total: int, window: float, max_clients: int = 1000) -> None:
        self.per_client, self.total, self.window, self.max_clients = per_client, total, window, max_clients
        self.calls: OrderedDict[str, deque] = OrderedDict()
        self.all: deque = deque()

    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        q = self.calls.setdefault(key, deque())
        self.calls.move_to_end(key)
        while len(self.calls) > self.max_clients:
            self.calls.popitem(last=False)
        for d in (q, self.all):
            while d and now - d[0] > self.window:
                d.popleft()
        if len(q) >= self.per_client or len(self.all) >= self.total:
            return False
        q.append(now)
        self.all.append(now)
        return True


ORDERS = web.AppKey("shop_order_budget", Budget)
CAPTURES = web.AppKey("shop_capture_budget", Budget)
LOCK = web.AppKey("shop_capture_lock", asyncio.Lock)
SLOW_DOWN = "Zu viele Bestellversuche. Bitte in ein paar Minuten noch einmal."


def _client(request: web.Request) -> str:
    return request.headers.get("Tailscale-User-Login") or client_ip(request.headers, request.remote)


def _limit(request: web.Request, key) -> None:
    if not request.app[key].allow(_client(request)):
        raise ApiError(429, "rate_limited", SLOW_DOWN)


def _paypal_error(e: paypal_mod.PayPalError) -> ApiError:
    return ApiError(e.status, e.code, str(e))


async def _quote(request: web.Request) -> dict:
    body = await json_body(request)
    try:
        return pricing.quote(pricing.parse_cart(body.get("lines")), request.app[SHOP].offers())
    except pricing.CartError as e:
        raise invalid(str(e), e.field) from None


# --- page and catalog ------------------------------------------------------------------------------------------------

async def page(request: web.Request) -> web.Response:
    from ..app import ASSETS
    assets = request.app[ASSETS]
    target = assets.locate("shop/index.html")
    if target is None:
        raise not_found()
    raw = await asyncio.to_thread(target.read_text, "utf-8")
    nonce = secrets.token_urlsafe(18)
    cid = request.app[SHOP].paypal.client_id()
    sdk = SDK.format(url=paypal_mod.SDK_URL, cid=html.escape(cid), nonce=nonce) if cid else ""
    text = raw.replace("{{SDK}}", sdk).replace("{{V}}", f"/static/v/{assets.version()}/")
    return web.Response(text=text, content_type="text/html", charset="utf-8", headers={
        "Content-Security-Policy": CSP.format(nonce=nonce), "Cache-Control": "no-store",
        # PayPal's buttons check which site they run on: the origin (never the path) may go along
        "Referrer-Policy": "strict-origin"})


async def to_page(request: web.Request) -> web.Response:
    raise web.HTTPFound("/shop/")


async def catalog(request: web.Request) -> web.Response:
    shop = request.app[SHOP]
    offers = shop.offers()
    rows = sorted(((pid, o) for pid, o in offers.items()), key=lambda x: shop.store.products[x[0]].get("createdAt", 0))
    return web.json_response({
        "testMode": True, "currency": "EUR", "paypal": {"mode": paypal_mod.MODE, "clientId": shop.paypal.client_id(),
                                                         "ready": shop.paypal.keys() is not None},
        "products": [{"id": pid, "name": o["name"], "description": o["description"], "price": pricing.euro(o["price"]),
                      "image": f"/api/shop/public/products/{pid}/image"} for pid, o in rows],
        "shipping": pricing.shipping_table(), "maxQuantity": pricing.MAX_QUANTITY, "maxLines": pricing.MAX_LINES})


async def image(request: web.Request) -> web.Response:
    """The library item's cover, else the picture of the product's 3MF plate (also of hidden products: the owner's list
    shows it, and a picture says nothing a product id does not)."""
    from .. import threemf
    shop = request.app[SHOP]
    p = shop.store.product(request.match_info["id"])
    it = shop.item_of(p) if p is not None else None
    if it is None:
        raise not_found()
    data = None
    if it.get("coverSize"):
        try:
            data = await asyncio.to_thread(shop.library.cover_path(it).read_bytes)
        except OSError:
            data = None
    if data is None and it["format"] == "3mf":
        plate = (p.get("analysis") or {}).get("plate") or 1
        data = await asyncio.to_thread(threemf.plate_png, shop.library.path_of(it), plate)
    ctype = sniff(data) if data else None
    if ctype is None:
        raise not_found()
    return web.Response(body=data, content_type=ctype, headers={"Cache-Control": "private, max-age=600"})


async def quote(request: web.Request) -> web.Response:
    return web.json_response(pricing.quote_json(await _quote(request)))


# --- order and capture -----------------------------------------------------------------------------------------------

async def create_order(request: web.Request) -> web.Response:
    _limit(request, ORDERS)
    shop = request.app[SHOP]
    q = await _quote(request)
    if not q["orderable"]:
        raise ApiError(422, "too_heavy", q["message"])
    local = "o" + secrets.token_hex(8)
    try:
        paypal_id = await shop.paypal.create_order(local, q)
    except paypal_mod.PayPalError as e:
        raise _paypal_error(e) from None
    shop.store.orders[local] = {"id": local, "status": "created", "createdAt": round(time.time()),
                                "lines": q["lines"], "itemTotal": q["itemTotal"], "shipping": q["shipping"],
                                "total": q["total"], "paypal": {"orderId": paypal_id}}
    await asyncio.to_thread(shop.store.save_orders)
    log.info("Shop: Bestellung %s angelegt (PayPal %s)", local, paypal_id)
    return web.json_response({"id": paypal_id, "orderId": local, "quote": pricing.quote_json(q)}, status=201)


def _public_order(o: dict) -> dict:
    return {"orderId": o["id"], "status": o["status"], "total": pricing.euro(o["total"])}


async def capture(request: web.Request) -> web.Response:
    _limit(request, CAPTURES)
    shop = request.app[SHOP]
    pid = (await json_body(request)).get("paypalOrderId")
    if not isinstance(pid, str) or not PAYPAL_ID_RE.match(pid):
        raise invalid("Ungültige Bestellung.", "paypalOrderId")
    async with request.app[LOCK]:                      # one capture at a time: a double click never pays twice
        o = shop.store.by_paypal(pid)
        if o is None:
            raise not_found("Diese Bestellung gibt es nicht (mehr).")
        if o["status"] != "created":
            return web.json_response(_public_order(o))
        try:
            answer = await shop.paypal.capture(o["id"], pid)
        except paypal_mod.PayPalError as e:
            raise _paypal_error(e) from None
        d = paypal_mod.capture_details(answer)
        if d["status"] != "COMPLETED" or d["captureStatus"] not in ("COMPLETED", "PENDING"):
            log.warning("Shop: Bestellung %s nicht bezahlt (PayPal-Status %s)", o["id"], d["status"])
            raise ApiError(402, "not_completed", "Die Zahlung wurde nicht abgeschlossen. Bitte noch einmal versuchen.")
        warnings = []
        if d["captureStatus"] == "PENDING":
            warnings.append("PayPal hält die Zahlung noch zurück – erst versenden, wenn sie gutgeschrieben ist.")
        if d["amount"] != o["total"] or d["currency"] != "EUR":
            warnings.append("Der bezahlte Betrag passt nicht zur Bestellung – bitte bei PayPal prüfen.")
        if d["address"]["country"] not in (None, "DE"):
            warnings.append("Lieferung ins Ausland – das Porto der Tabelle gilt nur innerhalb Deutschlands.")
        o.update(status="paid", paidAt=round(time.time()), payer=d["payer"], address=d["address"], warnings=warnings,
                 paypal={"orderId": pid, "captureId": d["captureId"]})
        await asyncio.to_thread(shop.store.save_orders)
    log.info("Shop: Bestellung %s bezahlt", o["id"])
    return web.json_response(_public_order(o))


def setup(app: web.Application) -> None:
    app[ORDERS] = Budget(per_client=10, total=60, window=600.0)
    app[CAPTURES] = Budget(per_client=20, total=120, window=600.0)
    app[LOCK] = asyncio.Lock()
    r = app.router
    r.add_get("/shop", to_page)
    r.add_get("/shop/", page)
    r.add_get("/api/shop/public/catalog", catalog)
    r.add_get(f"/api/shop/public/products/{PID}/image", image)
    r.add_post("/api/shop/public/quote", quote)
    r.add_post("/api/shop/public/orders", create_order)
    r.add_post("/api/shop/public/capture", capture)
