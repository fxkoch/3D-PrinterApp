"""The owner's shop API (API.md 27.1, 27.3, 27.4) – every route here is owner only (users.OWNER_ONLY):

    GET    /api/shop/products               products with cost, suggested and effective price, grams, thumbnail
    POST   /api/shop/products               {itemId, plate?, name?, description?, pieces?, price?, visible?}
    PATCH  /api/shop/products/{id}          {name?, description?, pieces? (null = guessed), price? (null = automatic),
                                             visible?}
    DELETE /api/shop/products/{id}
    GET    /api/shop/paypal                 {mode, clientId, secretSet, configured} – never the secret
    PUT    /api/shop/paypal                 {clientId?, secret?}
    DELETE /api/shop/paypal
    GET    /api/shop/orders                 the orders without e-mail and address
    GET    /api/shop/orders/{id}            one order with e-mail and shipping address
    POST   /api/shop/orders/{id}/shipped    status paid → shipped
"""
from __future__ import annotations

import asyncio
import logging
import time

from aiohttp import web

from ..errors import ApiError, invalid, not_found
from ..features import json_body
from ..library.store import ID_RE, clean_name
from . import SHOP, pricing
from .paypal import KEY_RE
from .store import MAX_PIECES, MAX_PRICE_CENTS, NAME_LIMIT, SELLABLE, TEXT_LIMIT, analyse

log = logging.getLogger("makerslice.shop")

PID = r"{id:p[0-9a-f]{16}}"
OID = r"{id:o[0-9a-f]{16}}"
STATUS = {"created": "Offen (nicht bezahlt)", "paid": "Bezahlt", "shipped": "Versendet"}


def _text(v, limit: int) -> str:
    """One cleaned line (name) or a text with line breaks kept (description)."""
    if limit == NAME_LIMIT:
        return clean_name(v, limit)
    lines = [clean_name(x, limit) for x in str(v or "").replace("\r", "").split("\n")]
    return "\n".join(lines).strip()[:limit]


def _fields(body: dict) -> dict:
    """The editable fields of a product, checked; only those the body names."""
    out: dict = {}
    if "name" in body:
        if not isinstance(body["name"], str) or not _text(body["name"], NAME_LIMIT):
            raise invalid("Bitte einen Namen eintragen.", "name")
        out["name"] = _text(body["name"], NAME_LIMIT)
    if "description" in body:
        if not isinstance(body["description"], str):
            raise invalid("Ungültige Beschreibung.", "description")
        out["description"] = _text(body["description"], TEXT_LIMIT)
    if "pieces" in body:
        v = body["pieces"]
        if v is not None and (not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= MAX_PIECES):
            raise invalid(f"Bitte 1 bis {MAX_PIECES} Stück.", "pieces")
        out["pieces"] = v
    if "price" in body:
        v = body["price"]
        if v is not None:
            ok = isinstance(v, (int, float)) and not isinstance(v, bool) and 0.5 <= v <= MAX_PRICE_CENTS / 100
            if not ok:
                raise invalid("Bitte einen Preis von 0,50 bis 1000 € – oder leer für automatisch.", "price")
            v = pricing.to_cents(v)
        out["price"] = v
    if "visible" in body:
        if not isinstance(body["visible"], bool):
            raise invalid("Ungültiger Wert.", "visible")
        out["visible"] = body["visible"]
    return out


def _list(shop) -> dict:
    rows = sorted(shop.store.products.values(), key=lambda p: p.get("createdAt", 0))
    return {"products": [shop.product_json(p) for p in rows],
            "constants": {"factor": pricing.SHOP_FACTOR, "paypalPercent": pricing.PAYPAL_PERCENT * 100,
                          "minPrice": pricing.euro(pricing.MIN_PRICE_CENTS), "shipping": pricing.shipping_table()}}


async def list_products(request: web.Request) -> web.Response:
    return web.json_response(_list(request.app[SHOP]))


async def add_product(request: web.Request) -> web.Response:
    shop = request.app[SHOP]
    body = await json_body(request)
    iid = body.get("itemId")
    if not isinstance(iid, str) or not ID_RE.match(iid) or shop.library is None:
        raise invalid("Bitte einen Eintrag aus der Bibliothek wählen.", "itemId")
    item = shop.library.get(iid)                                      # 404 when it is gone
    if item["kind"] not in SELLABLE:
        raise invalid("Nur G-Code oder ein gesliced 3MF-Projekt kann ein Produkt werden.", "itemId")
    plate = body.get("plate")
    if plate is not None and (not isinstance(plate, int) or isinstance(plate, bool) or not 1 <= plate <= 999):
        raise invalid("Ungültige Platte.", "plate")
    values = _fields({"name": body.get("name") or item["name"], "description": body.get("description") or "",
                      **{k: body[k] for k in ("pieces", "price", "visible") if k in body}})
    try:
        a = await asyncio.to_thread(analyse, shop.library, item, plate, shop.tmp_dir)
    except ValueError as e:
        raise invalid(str(e), "plate") from None
    try:
        p = shop.store.add_product({"itemId": iid, "pieces": None, "price": None, "visible": True, **values,
                                    "analysis": a})
    except ValueError as e:
        raise invalid(str(e)) from None
    log.info("Shop: Produkt %s angelegt", p["id"])
    return web.json_response(shop.product_json(p), status=201)


async def patch_product(request: web.Request) -> web.Response:
    shop = request.app[SHOP]
    p = shop.store.product(request.match_info["id"])
    if p is None:
        raise not_found("Dieses Produkt gibt es nicht.")
    p.update(_fields(await json_body(request)))
    await asyncio.to_thread(shop.store.save_products)
    return web.json_response(shop.product_json(p))


async def delete_product(request: web.Request) -> web.Response:
    shop = request.app[SHOP]
    if not shop.store.delete_product(request.match_info["id"]):
        raise not_found("Dieses Produkt gibt es nicht.")
    return web.Response(status=204)


# --- PayPal keys ---------------------------------------------------------------------------------------------------------

async def get_paypal(request: web.Request) -> web.Response:
    return web.json_response(request.app[SHOP].paypal.public())


async def put_paypal(request: web.Request) -> web.Response:
    pp = request.app[SHOP].paypal
    body = await json_body(request)
    values = {}
    for key, label in (("clientId", "die Client-ID"), ("secret", "das Secret")):
        v = body.get(key)
        if v is None or (isinstance(v, str) and not v.strip()):
            continue
        if not isinstance(v, str) or not KEY_RE.match(v.strip()):
            raise invalid(f"Bitte {label} der Sandbox-App von developer.paypal.com eintragen.", key)
        values[key] = v.strip()
    if not values:
        raise invalid("Bitte Client-ID und/oder Secret eintragen.", "clientId")
    await asyncio.to_thread(pp.store, values.get("clientId"), values.get("secret"))
    log.info("Shop: PayPal-Zugang (Sandbox) hinterlegt")
    return web.json_response(pp.public())


async def delete_paypal(request: web.Request) -> web.Response:
    await asyncio.to_thread(request.app[SHOP].paypal.clear)
    log.info("Shop: PayPal-Zugang entfernt")
    return web.Response(status=204)


# --- orders ----------------------------------------------------------------------------------------------------------------

def order_json(o: dict, detail: bool = False) -> dict:
    e = pricing.euro
    out = {"id": o["id"], "status": o["status"], "statusText": STATUS.get(o["status"], o["status"]),
           "createdAt": o.get("createdAt"), "paidAt": o.get("paidAt"), "shippedAt": o.get("shippedAt"),
           "total": e(o["total"]), "itemTotal": e(o["itemTotal"]),
           "shipping": {"name": o["shipping"]["name"], "price": e(o["shipping"]["price"])},
           "lines": [{"productId": ln["productId"], "name": ln["name"], "quantity": ln["quantity"],
                      "unit": e(ln["unit"]), "total": e(ln["total"])} for ln in o["lines"]],
           "pieces": sum(ln["quantity"] for ln in o["lines"]), "weightGrams": o["shipping"].get("grams"),
           "buyer": (o.get("payer") or {}).get("name"), "country": (o.get("address") or {}).get("country"),
           "warnings": o.get("warnings") or []}
    if detail:
        out.update(email=(o.get("payer") or {}).get("email"), address=o.get("address"),
                   paypal={"orderId": (o.get("paypal") or {}).get("orderId"),
                           "captureId": (o.get("paypal") or {}).get("captureId")})
    return out


async def list_orders(request: web.Request) -> web.Response:
    rows = sorted(request.app[SHOP].store.orders.values(), key=lambda o: o.get("createdAt", 0), reverse=True)
    return web.json_response({"orders": [order_json(o) for o in rows]})


def _order(request: web.Request) -> dict:
    o = request.app[SHOP].store.orders.get(request.match_info["id"])
    if o is None:
        raise not_found("Diese Bestellung gibt es nicht.")
    return o


async def get_order(request: web.Request) -> web.Response:
    return web.json_response(order_json(_order(request), detail=True))


async def ship_order(request: web.Request) -> web.Response:
    o = _order(request)
    if o["status"] == "created":
        raise ApiError(409, "not_paid", "Diese Bestellung ist noch nicht bezahlt.")
    if o["status"] != "shipped":
        o.update(status="shipped", shippedAt=round(time.time()))
        await asyncio.to_thread(request.app[SHOP].store.save_orders)
        log.info("Shop: Bestellung %s versendet", o["id"])
    return web.json_response(order_json(o, detail=True))


def setup(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/shop/products", list_products)
    r.add_post("/api/shop/products", add_product)
    r.add_patch(f"/api/shop/products/{PID}", patch_product)
    r.add_delete(f"/api/shop/products/{PID}", delete_product)
    r.add_get("/api/shop/paypal", get_paypal)
    r.add_put("/api/shop/paypal", put_paypal)
    r.add_delete("/api/shop/paypal", delete_paypal)
    r.add_get("/api/shop/orders", list_orders)
    r.add_get(f"/api/shop/orders/{OID}", get_order)
    r.add_post(f"/api/shop/orders/{OID}/shipped", ship_order)
