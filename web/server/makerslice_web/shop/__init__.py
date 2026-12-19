"""Testshop (API.md 27): the owner sells own designs from library plates, customers pay with PayPal – SANDBOX only.

- store.py    products (shop.json) and orders (shop-orders.json, personal data, 0600)
- pricing.py  cost per piece → suggested price, shipping by weight, cart validation (pure functions)
- paypal.py   OAuth token, create and capture an order (Orders v2) through outbound.py
- routes.py   the owner's management API (/api/shop/products|paypal|orders, owner only in users.OWNER_ONLY)
- public.py   the customer page /shop/ and its API (/api/shop/public/…). It knows nothing of the owner or the roles,
              so it can later move to a public listener of its own (like guest/server.py) without changes.

For now everything is served by the hub, i.e. only inside the tailnet."""
from __future__ import annotations

from aiohttp import web

from .. import filecheck, spools
from . import pricing
from .paypal import PayPal
from .store import ShopStore

COST_MODELS = ("snapmakerU1", "kobraS1", "bambuP1S", "bambuA1")


def model_key(printer_model: str | None) -> str | None:
    """The slicer's printer name („Snapmaker U1“) → the cost book's model key, None when it is none of ours."""
    if not printer_model:
        return None
    return next((k for k in COST_MODELS if filecheck.matches(printer_model, k)), None)


class Shop:
    def __init__(self, store: ShopStore, paypal: PayPal, library, hub, tmp_dir) -> None:
        self.store = store
        self.paypal = paypal
        self.library = library
        self.hub = hub
        self.tmp_dir = tmp_dir

    # --- prices ----------------------------------------------------------------------------------------------------
    def item_of(self, p: dict) -> dict | None:
        return self.library.items.get(p.get("itemId")) if self.library is not None else None

    def pricing_of(self, p: dict) -> dict:
        """{"cost", "suggested", "price" (cents or None), "grams" (per piece), "pieces", "problem"} of a product, with
        the cost settings in use right now."""
        a = p.get("analysis") or {}
        pieces = p.get("pieces") or a.get("pieces") or 1
        grams = [g for g in a.get("grams") or [] if isinstance(g, (int, float))]
        mats = a.get("materials") or []
        material = sum(g * spools.default_price(mats[h] if h < len(mats) else None) / 1000
                       for h, g in enumerate(grams)) if grams else None
        model = model_key(a.get("model"))
        pid = next((rt.conn.id for rt in getattr(self.hub, "runtimes", {}).values() if rt.conn.model == model), None)
        est = self.hub.costs.estimate(pid, model, material, a.get("seconds"), pieces) if self.hub is not None else None
        cost = (est or {}).get("selbstkostenPerPart" if pieces > 1 else "selbstkosten")
        cost_c = pricing.to_cents(cost) if cost is not None else None
        suggested = pricing.suggested_price(cost_c)
        price = pricing.effective_price(p.get("price"), suggested)
        per_piece = round(sum(grams) / pieces, 1) if grams else None
        problem = None
        if self.item_of(p) is None:
            problem = "Die Datei ist nicht mehr in der Bibliothek."
        elif per_piece is None:
            problem = "Gewicht unbekannt – der G-Code nennt kein Filamentgewicht."
        elif price is None:
            problem = "Kein Preis: Druckzeit oder Material unbekannt. Bitte einen Preis eintragen."
        return {"cost": cost_c, "suggested": suggested, "price": price, "grams": per_piece, "pieces": pieces,
                "problem": problem}

    def product_json(self, p: dict) -> dict:
        """The owner's view of a product."""
        pr = self.pricing_of(p)
        a = p.get("analysis") or {}
        it = self.item_of(p)
        e = lambda c: pricing.euro(c) if c is not None else None  # noqa: E731
        return {"id": p["id"], "itemId": p["itemId"], "plate": a.get("plate"), "itemName": it["name"] if it else None,
                "name": p["name"], "description": p.get("description", ""), "pieces": pr["pieces"],
                "piecesGuess": a.get("pieces"), "piecesSet": p.get("pieces") is not None, "kinds": a.get("kinds") or [],
                "price": e(p.get("price")), "visible": bool(p.get("visible")), "costPerPiece": e(pr["cost"]),
                "suggestedPrice": e(pr["suggested"]), "effectivePrice": e(pr["price"]), "gramsPerPiece": pr["grams"],
                "seconds": a.get("seconds"), "problem": pr["problem"], "orderable": pr["problem"] is None,
                "thumbnail": f"/api/shop/public/products/{p['id']}/image" if it else None}

    def offers(self) -> dict[str, dict]:
        """What customers can order: visible products with a price and a weight, {id: {"name", "price", "grams"}}."""
        out = {}
        for p in self.store.products.values():
            if not p.get("visible"):
                continue
            pr = self.pricing_of(p)
            if pr["problem"] is None:
                out[p["id"]] = {"name": p["name"], "price": pr["price"], "grams": pr["grams"],
                                "description": p.get("description", "")}
        return out


SHOP = web.AppKey("shop", Shop)


def setup(app: web.Application) -> None:
    from . import public, routes
    routes.setup(app)
    public.setup(app)


async def service(app: web.Application):
    import asyncio
    from ..app import CONFIG
    from ..features import OUTBOUND, VAULT
    from ..hub import HUB
    from ..library import LIBRARY
    cfg = app[CONFIG]
    store = await asyncio.to_thread(ShopStore, cfg.state_dir)
    app[SHOP] = Shop(store, PayPal(app[VAULT], app[OUTBOUND]), app.get(LIBRARY), app.get(HUB), cfg.cache_dir / "shop")
    yield


def session(app: web.Application) -> dict:
    return {"testMode": True, "paypalMode": "sandbox"}

