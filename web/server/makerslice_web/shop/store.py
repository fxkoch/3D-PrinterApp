"""Products and orders of the test shop (API.md 27.1, 27.4).

shop.json (state dir, 0600, atomic): the products – a library plate (G-code or a plate of a sliced 3MF) with a name,
a text, how many sellable pieces the plate makes, an optional fixed price and whether customers see it. What the plate
is made of (print time, grams and material per head, the pieces found on it) is read once when the product is added
(`analyse`, in a thread) and kept with it, so listing the shop never reads a G-code again. Prices are computed on every
listing from that and the current cost settings (pricing.py, costs.py).

shop-orders.json (state dir, 0600): the orders. They hold personal data (name, e-mail, address of the buyer from
PayPal) – nothing of it goes to a log or the journal, only order ids. Unpaid orders are dropped after a day, at most
MAX_ORDERS are kept (shipped ones go first)."""
from __future__ import annotations

import collections
import contextlib
import json
import logging
import secrets
import time
from pathlib import Path

from .. import gcodecheck, spools, threemf
from ..partcosts import kind_name
from ..store import write_atomic

log = logging.getLogger("makerslice.shop")

PRODUCT_FILE = "shop.json"
ORDER_FILE = "shop-orders.json"
SELLABLE = ("gcode", "slicedProject")      # library kinds a product can be made of
ANALYSIS_VERSION = 1
MAX_PRODUCTS = 200
MAX_ORDERS = 500
UNPAID_SECONDS = 86400                     # a PayPal order nobody paid within a day is gone at PayPal too (3 h – 30 d)
MAX_PIECES = 500
NAME_LIMIT, TEXT_LIMIT = 80, 600
MAX_PRICE_CENTS = 100000                   # 1000 € per piece: a typo, not a price


def new_id(prefix: str) -> str:
    return prefix + secrets.token_hex(8)


# --- what a plate is made of (blocking: run in a thread) ----------------------------------------------------------------

def analyse_gcode(path: Path) -> dict:
    """{"grams": [per head], "materials": [per head], "pieces", "kinds": [{"name", "count"}]} of a G-code; pieces None
    without EXCLUDE_OBJECT_DEFINE (another slicer) – the owner enters it then."""
    grams = spools.needs_from_header(path) or []
    materials = spools.materials_from_header(path) or []
    try:
        with open(path, "rb") as f:
            head = f.read(gcodecheck.HEAD_BYTES)
    except OSError:
        head = b""
    found = gcodecheck.pieces(gcodecheck.objects(head.decode("utf-8", "replace").splitlines()))
    kinds = collections.Counter(kind_name(o["name"]) for o in found)
    return {"grams": grams, "materials": materials, "pieces": len(found) or None,
            "kinds": [{"name": k, "count": n} for k, n in kinds.most_common(10)]}


def analyse(lib, item: dict, plate: int | None, tmp_dir: Path) -> dict:
    """The analysis of a library item's plate: the G-code itself, or the plate's G-code copied out of the 3MF into
    tmp_dir (deleted right after). Raises ValueError with a German reason."""
    path = lib.path_of(item)
    if item["kind"] == "gcode":
        out = analyse_gcode(path)
        seconds = (item.get("estimate") or {}).get("seconds")
        if not out["grams"] and (item.get("estimate") or {}).get("grams"):
            out["grams"] = [item["estimate"]["grams"]]
    else:
        sliced = [p for p in item.get("plates") or [] if p.get("hasGcode")]
        chosen = next((p for p in sliced if p["index"] == plate), None) if plate else (sliced[0] if sliced else None)
        if chosen is None:
            raise ValueError("Diese Platte ist nicht gesliced.")
        tmp_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = tmp_dir / f"{secrets.token_hex(6)}.gcode"
        try:
            threemf.extract_plate(path, chosen["index"], tmp, lib.max_file_bytes)
            out = analyse_gcode(tmp)
        except threemf.ThreeMFError:
            raise ValueError("Die Platte lässt sich nicht lesen.") from None
        finally:
            tmp.unlink(missing_ok=True)
        plate, seconds = chosen["index"], chosen.get("seconds")
    return {"v": ANALYSIS_VERSION, "plate": plate if item["kind"] != "gcode" else None, "seconds": seconds,
            "model": item.get("printerModel"), **out}


# --- the files ---------------------------------------------------------------------------------------------------------

def _read(path: Path, key: str) -> list[dict]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        log.error("%s nicht lesbar (%s) – startet leer", path.name, e)
        with contextlib.suppress(OSError):
            path.replace(path.with_name(f"{path.stem}.unreadable-{time.strftime('%Y%m%d-%H%M%S')}.json"))
        return []
    rows = raw.get(key) if isinstance(raw, dict) else None
    return [r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)] if isinstance(rows, list) else []


class ShopStore:
    def __init__(self, state_dir: Path, clock=time.time) -> None:
        self.product_path = state_dir / PRODUCT_FILE
        self.order_path = state_dir / ORDER_FILE
        self.clock = clock
        self.products: dict[str, dict] = {p["id"]: p for p in _read(self.product_path, "products")}
        self.orders: dict[str, dict] = {o["id"]: o for o in _read(self.order_path, "orders")}

    # --- products --------------------------------------------------------------------------------------------------
    def save_products(self) -> None:
        rows = sorted(self.products.values(), key=lambda p: p.get("createdAt", 0))
        write_atomic(self.product_path, json.dumps({"version": 1, "products": rows}, ensure_ascii=False).encode())

    def product(self, pid: str) -> dict | None:
        return self.products.get(pid) if isinstance(pid, str) else None

    def add_product(self, values: dict) -> dict:
        if len(self.products) >= MAX_PRODUCTS:
            raise ValueError(f"Höchstens {MAX_PRODUCTS} Produkte.")
        p = {"id": new_id("p"), "createdAt": round(self.clock()), **values}
        self.products[p["id"]] = p
        self.save_products()
        return p

    def delete_product(self, pid: str) -> bool:
        if self.products.pop(pid, None) is None:
            return False
        self.save_products()
        return True

    # --- orders ----------------------------------------------------------------------------------------------------
    def save_orders(self) -> None:
        self._prune()
        rows = sorted(self.orders.values(), key=lambda o: o.get("createdAt", 0))
        write_atomic(self.order_path, json.dumps({"version": 1, "orders": rows}, ensure_ascii=False).encode(), 0o600)

    def _prune(self) -> None:
        now = self.clock()
        for oid in [o["id"] for o in self.orders.values()
                    if o.get("status") == "created" and now - o.get("createdAt", 0) > UNPAID_SECONDS]:
            del self.orders[oid]
        if len(self.orders) > MAX_ORDERS:
            rank = {"shipped": 0, "created": 1}           # shipped first, then unpaid, paid ones last
            drop = sorted(self.orders.values(), key=lambda o: (rank.get(o.get("status"), 2), o.get("createdAt", 0)))
            for o in drop[:len(self.orders) - MAX_ORDERS]:
                del self.orders[o["id"]]

    def by_paypal(self, paypal_id: str) -> dict | None:
        return next((o for o in self.orders.values() if (o.get("paypal") or {}).get("orderId") == paypal_id), None)
