"""Prices and shipping of the test shop (API.md 27.2) – pure functions, everything in whole cents internally so a sum
of lines is exactly what PayPal gets (amount = item_total + shipping, checked by PayPal to the cent).

Cost per piece comes from the cost book (costs.py: material + electricity + machine + scrap + labour = Selbstkosten).
On top of it a shop factor and PayPal's percentage; the result is rounded up to the next x,90 €. All amounts here are
Richtwerte of December 2026 – the owner overrides any price per product, and the postage changes on 1.1.2027 (check
dhl.de before the shop goes live)."""
from __future__ import annotations

import math

# Selling price = Selbstkosten × factor. Hobby seller guides name 2× the material+time cost for standard prints
# (Etsy/3D-printing seller guides, e.g. „How to price 3D prints“, all3dp.com) and about 2.5× for own designs – which
# is what this shop sells (fidget gyros, pendants).
SHOP_FACTOR = 2.5
# PayPal's fee for a German seller with checkout: 2.99 % + 0.39 € per sale (paypal.com/de/webapps/mpp/merchant-fees,
# „PayPal-Checkout“, 2026). The percentage goes into every piece price, the fixed part into the shipping charge.
PAYPAL_PERCENT = 0.0299
PAYPAL_FIXED_CENTS = 39
MIN_PRICE_CENTS = 490                # below 4,90 € a piece is not worth packing
# Shipping by weight: postage of the cheapest fitting DHL product (online franking, Richtwerte 2027; dhl.de, verify
# after 1.1.2027) – (up to grams, name, postage in cents). Päckchen S: max 1 kg and 35 × 25 × 10 cm, which fits a
# few gyros and pendants; heavier goes as a parcel.
SHIPPING_TIERS = ((1000, "DHL Päckchen S", 449), (2000, "DHL Paket 2 kg", 619), (5000, "DHL Paket 5 kg", 769))
PACKAGING_GRAMS = 60                 # box, padding, label
PACKAGING_CENTS = 50                 # box and padding
MAX_QUANTITY = 50                    # per line – more is a wholesale question („Bitte anfragen“)
MAX_LINES = 20
TOO_HEAVY_TEXT = "Diese Bestellung ist zu schwer für ein Paket (über 5 kg). Bitte anfragen."


def to_cents(euro: float) -> int:
    """Euro → whole cents; float noise (7.899999) never costs a cent."""
    return int(round(euro * 100))


def euro(cents: int) -> float:
    return round(cents / 100, 2)


def paypal_value(cents: int) -> str:
    """PayPal's amount format: "12.90"."""
    return f"{cents // 100}.{cents % 100:02d}"


def up_to_90(cents: int) -> int:
    """The next price ending in ,90 € at or above `cents`: 7,12 → 7,90; 7,90 → 7,90; 7,95 → 8,90."""
    return max(0, math.ceil((cents - 90) / 100)) * 100 + 90


def up_to_49_99(cents: int) -> int:
    """The next amount ending in ,49 or ,99 € at or above `cents`: 5,38 → 5,49; 7,08 → 7,49; 8,58 → 8,99."""
    return max(0, math.ceil((cents - 49) / 50)) * 50 + 49


def suggested_price(cost_cents: int | None) -> int | None:
    """Selbstkosten per piece × SHOP_FACTOR, grossed up for PayPal's percentage, up to x,90 €, at least 4,90 €. None
    without a cost (no print time or no material known)."""
    if cost_cents is None or cost_cents <= 0:
        return None
    raw = math.ceil(cost_cents * SHOP_FACTOR / (1 - PAYPAL_PERCENT) - 1e-9)
    return max(MIN_PRICE_CENTS, up_to_90(raw))


def effective_price(override_cents: int | None, suggested_cents: int | None) -> int | None:
    """The owner's price wins; else the suggestion."""
    return override_cents if override_cents is not None else suggested_cents


def shipping(grams: float) -> dict | None:
    """{"name", "postage", "price", "grams"} (cents) for a parcel of the goods' weight plus packaging; None above the
    largest tier. Charged = postage + packaging + PayPal's fixed fee, up to x,49/x,99 €."""
    total = math.ceil(max(0.0, grams)) + PACKAGING_GRAMS
    for limit, name, postage in SHIPPING_TIERS:
        if total <= limit:
            return {"name": name, "postage": postage, "price": up_to_49_99(postage + PACKAGING_CENTS + PAYPAL_FIXED_CENTS),
                    "grams": total}
    return None


def shipping_table() -> list[dict]:
    """The tiers for the shop page: [{"upTo": grams of goods incl. packaging, "name", "price" (euro)}]."""
    return [{"upTo": limit, "name": name, "price": euro(up_to_49_99(postage + PACKAGING_CENTS + PAYPAL_FIXED_CENTS))}
            for limit, name, postage in SHIPPING_TIERS]


class CartError(ValueError):
    """A cart the shop cannot take – German message, the field it is about."""

    def __init__(self, message: str, field: str = "lines") -> None:
        super().__init__(message)
        self.field = field


def parse_cart(raw) -> list[tuple[str, int]]:
    """[{"productId", "quantity"}] → [(product id, quantity)], the same product twice merged. Prices are never taken
    from the client – only ids and quantities."""
    if not isinstance(raw, list) or not raw:
        raise CartError("Der Warenkorb ist leer.")
    if len(raw) > MAX_LINES:
        raise CartError(f"Höchstens {MAX_LINES} verschiedene Produkte je Bestellung.")
    out: dict[str, int] = {}
    for line in raw:
        pid = line.get("productId") if isinstance(line, dict) else None
        qty = line.get("quantity") if isinstance(line, dict) else None
        if not isinstance(pid, str) or not 1 <= len(pid) <= 40:
            raise CartError("Unbekanntes Produkt im Warenkorb.")
        if not isinstance(qty, int) or isinstance(qty, bool) or not 1 <= qty <= MAX_QUANTITY:
            raise CartError(f"Bitte 1 bis {MAX_QUANTITY} Stück je Produkt.", "quantity")
        out[pid] = out.get(pid, 0) + qty
        if out[pid] > MAX_QUANTITY:
            raise CartError(f"Bitte 1 bis {MAX_QUANTITY} Stück je Produkt.", "quantity")
    return list(out.items())


def quote(cart: list[tuple[str, int]], offers: dict[str, dict]) -> dict:
    """Totals of a parsed cart against the orderable products {id: {"name", "price" (cents), "grams" (per piece)}}.
    Unknown or hidden products raise CartError (both look the same to a customer). All amounts in cents; "shipping" is
    None and "orderable" False above 5 kg."""
    lines, item_total, grams = [], 0, 0.0
    for pid, qty in cart:
        offer = offers.get(pid)
        if offer is None:
            raise CartError("Dieses Produkt gibt es nicht (mehr). Bitte den Warenkorb prüfen.")
        line_total = offer["price"] * qty
        lines.append({"productId": pid, "name": offer["name"], "quantity": qty, "unit": offer["price"],
                      "total": line_total})
        item_total += line_total
        grams += offer["grams"] * qty
    ship = shipping(grams)
    return {"lines": lines, "itemTotal": item_total, "shipping": ship,
            "total": item_total + (ship["price"] if ship else 0), "orderable": ship is not None,
            "message": None if ship else TOO_HEAVY_TEXT}


def quote_json(q: dict) -> dict:
    """A quote for the browser: euro instead of cents."""
    ship = q["shipping"]
    return {"lines": [{**ln, "unit": euro(ln["unit"]), "total": euro(ln["total"])} for ln in q["lines"]],
            "itemTotal": euro(q["itemTotal"]),
            "shipping": {"name": ship["name"], "price": euro(ship["price"]), "grams": ship["grams"]} if ship else None,
            "total": euro(q["total"]), "orderable": q["orderable"], "message": q["message"]}
