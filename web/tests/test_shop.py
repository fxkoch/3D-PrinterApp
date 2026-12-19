"""Testshop (API.md 27): pricing and shipping, cart validation, server-side totals, the PayPal flow against a local
fake (token → create → capture), write-only keys and owner-only management. Never reaches PayPal itself: the "paypal"
service points at the fake through --test-endpoints."""
from __future__ import annotations

import json
import shutil
import unittest
from urllib.parse import urlencode

import support

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from makerslice_web.app import create_app
from makerslice_web.shop import model_key, pricing
from makerslice_web.shop.paypal import capture_details, order_body
from makerslice_web.shop.public import Budget
from makerslice_web.shop.store import analyse_gcode

OWNER = {"Tailscale-User-Login": "owner@example"}
MEMBER = {"Tailscale-User-Login": "member@example", "User-Agent": "Test"}
CLIENT_ID = "AbCdEf0123456789-sandbox_client"
SECRET = "SeCrEt0123456789-only_for_tests"


def plate_gcode() -> str:
    """Four gyros, lettering on the first one (no piece of its own) and a prime tower (none at all)."""
    box = lambda x0, y0, x1, y1: f"[[{x0},{y0}],[{x1},{y0}],[{x1},{y1}],[{x0},{y1}]]"  # noqa: E731
    defs = [f"EXCLUDE_OBJECT_DEFINE NAME=Gyro_{i}_id_{i}_copy_0 CENTER=0,0 POLYGON={box(10 + 50 * i, 10, 50 + 50 * i, 50)}"
            for i in range(4)]
    defs.append(f"EXCLUDE_OBJECT_DEFINE NAME=Schrift_id_9_copy_0 CENTER=0,0 POLYGON={box(20, 20, 40, 40)}")
    defs.append(f"EXCLUDE_OBJECT_DEFINE NAME=Prime_tower_id_10 CENTER=0,0 POLYGON={box(200, 200, 230, 230)}")
    return support.gcode_text("Snapmaker U1", start="\n".join(defs) + "\nG28")


class PricingTest(unittest.TestCase):
    def test_round_up_to_90(self):
        self.assertEqual([pricing.up_to_90(c) for c in (712, 790, 791, 795, 10, 90, 1)], [790, 790, 890, 890, 90, 90, 90])

    def test_suggested_price_factor_fee_and_minimum(self):
        # 3,00 € cost → 3 × 2,5 / 0,9701 = 7,73 € → 7,90 €
        self.assertEqual(pricing.suggested_price(300), 790)
        # 1,00 € → 2,58 € → minimum 4,90 €
        self.assertEqual(pricing.suggested_price(100), 490)
        # 7,76 € → 19,998 → 20,00 € → 20,90 €
        self.assertEqual(pricing.suggested_price(776), 2090)
        self.assertIsNone(pricing.suggested_price(None))
        self.assertEqual(pricing.effective_price(1234, 790), 1234, "the owner's price wins")
        self.assertEqual(pricing.effective_price(None, 790), 790)

    def test_shipping_tiers_and_rounding(self):
        s = pricing.shipping(940)                         # + 60 g packaging = 1000 g: still a Päckchen
        self.assertEqual((s["name"], s["postage"], s["price"], s["grams"]), ("DHL Päckchen S", 449, 549, 1000))
        self.assertEqual(pricing.shipping(941)["name"], "DHL Paket 2 kg")
        self.assertEqual(pricing.shipping(941)["price"], 749)        # 6,19 + 0,50 + 0,39 = 7,08 → 7,49
        self.assertEqual(pricing.shipping(4000)["price"], 899)       # 7,69 + 0,89 = 8,58 → 8,99
        self.assertIsNone(pricing.shipping(4941), "over 5 kg: not orderable")
        self.assertEqual([pricing.up_to_49_99(c) for c in (538, 549, 550, 599, 600)], [549, 549, 599, 599, 649])

    def test_quote_too_heavy_and_values(self):
        offers = {"pa": {"name": "Gyro", "price": 990, "grams": 40.0}, "pb": {"name": "Anhänger", "price": 490, "grams": 3.0}}
        q = pricing.quote([("pa", 2), ("pb", 3)], offers)
        self.assertEqual((q["itemTotal"], q["shipping"]["price"], q["total"]), (3450, 549, 3999))
        self.assertEqual(pricing.quote_json(q)["total"], 39.99)
        heavy = pricing.quote([("pa", 50)] * 1, {"pa": {"name": "Gyro", "price": 990, "grams": 110.0}})
        self.assertFalse(heavy["orderable"])
        self.assertIn("Bitte anfragen", heavy["message"])
        body = order_body("o1", q)
        unit = body["purchase_units"][0]
        self.assertEqual(unit["amount"]["value"], "39.99")
        self.assertEqual(unit["amount"]["breakdown"]["item_total"]["value"], "34.50")
        self.assertEqual(unit["items"][0]["unit_amount"]["value"], "9.90")
        self.assertEqual(body["application_context"]["shipping_preference"], "GET_FROM_FILE")

    def test_cart_validation(self):
        bad = [None, [], [{"productId": "pa", "quantity": 0}], [{"productId": "pa", "quantity": 51}],
               [{"productId": "pa", "quantity": "2"}], [{"productId": "pa", "quantity": True}],
               [{"productId": "pa", "quantity": 1.5}], [{"productId": 5, "quantity": 1}],
               [{"productId": "pa", "quantity": 30}, {"productId": "pa", "quantity": 30}],
               [{"productId": f"p{i}", "quantity": 1} for i in range(21)]]
        for raw in bad:
            with self.assertRaises(pricing.CartError, msg=repr(raw)[:80]):
                pricing.parse_cart(raw)
        self.assertEqual(pricing.parse_cart([{"productId": "pa", "quantity": 2, "price": 0.01},
                                             {"productId": "pa", "quantity": 1}]), [("pa", 3)])
        with self.assertRaises(pricing.CartError):
            pricing.quote([("unknown", 1)], {})

    def test_plate_analysis_and_model(self):
        path = support.TMP / "shop-analysis" / "plate.gcode"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(plate_gcode())
        a = analyse_gcode(path)
        self.assertEqual(a["pieces"], 4, "lettering belongs to its gyro, the prime tower is no piece")
        self.assertEqual(a["kinds"], [{"name": "Gyro", "count": 4}], "numbered copies are one kind")
        self.assertEqual((a["grams"], a["materials"]), ([12.34], ["PLA", "PETG"]), "the total line comes first")
        self.assertEqual(model_key("Snapmaker U1"), "snapmakerU1")
        self.assertIsNone(model_key("Prusa MK4"))
        shutil.rmtree(path.parent, ignore_errors=True)

    def test_budget(self):
        b = Budget(per_client=2, total=3, window=60)
        self.assertEqual([b.allow("a", 0), b.allow("a", 1), b.allow("a", 2)], [True, True, False])
        self.assertEqual([b.allow("b", 3), b.allow("c", 4)], [True, False], "total cap")
        self.assertTrue(b.allow("a", 70), "window over")

    def test_capture_details(self):
        d = capture_details(fake_capture("ORDER1", "34.50"))
        self.assertEqual((d["status"], d["captureId"], d["amount"], d["currency"]), ("COMPLETED", "CAP123", 3450, "EUR"))
        self.assertEqual(d["payer"]["name"], "Erika Muster")
        self.assertEqual((d["address"]["city"], d["address"]["country"]), ("Musterstadt", "DE"))


def fake_capture(order_id: str, value: str) -> dict:
    return {"id": order_id, "status": "COMPLETED",
            "payer": {"name": {"given_name": "Erika", "surname": "Muster"}, "email_address": "buyer@example.com"},
            "purchase_units": [{"reference_id": "x", "shipping": {
                "name": {"full_name": "Erika Muster"},
                "address": {"address_line_1": "Beispielweg 1", "admin_area_2": "Musterstadt", "postal_code": "12345",
                            "country_code": "DE"}},
                "payments": {"captures": [{"id": "CAP123", "status": "COMPLETED",
                                           "amount": {"currency_code": "EUR", "value": value}}]}}]}


class FakePayPal:
    """Token, create and capture like api-m.sandbox.paypal.com – it records what it got."""

    def __init__(self) -> None:
        self.tokens = 0
        self.created: list[dict] = []
        self.request_ids: list[str] = []
        self.captured: list[str] = []
        self.decline = False

    async def token(self, request: web.Request) -> web.Response:
        if request.headers.get("Authorization", "").split(" ")[0] != "Basic":
            return web.json_response({"error": "invalid_client"}, status=401)
        self.tokens += 1
        return web.json_response({"access_token": "fake-access", "token_type": "Bearer", "expires_in": 32400})

    async def create(self, request: web.Request) -> web.Response:
        assert request.headers["Authorization"] == "Bearer fake-access"
        self.request_ids.append(request.headers["PayPal-Request-Id"])
        body = await request.json()
        self.created.append(body)
        return web.json_response({"id": f"FAKE{len(self.created):06d}", "status": "CREATED"}, status=201)

    async def capture(self, request: web.Request) -> web.Response:
        oid = request.match_info["id"]
        self.request_ids.append(request.headers["PayPal-Request-Id"])
        if self.decline:
            return web.json_response({"name": "UNPROCESSABLE_ENTITY", "details": [{"issue": "INSTRUMENT_DECLINED"}]},
                                     status=422)
        self.captured.append(oid)
        created = self.created[int(oid[4:]) - 1]
        return web.json_response(fake_capture(oid, created["purchase_units"][0]["amount"]["value"]), status=201)

    async def serve(self) -> int:
        app = web.Application()
        app.router.add_post("/v1/oauth2/token", self.token)
        app.router.add_post("/v2/checkout/orders", self.create)
        app.router.add_post("/v2/checkout/orders/{id}/capture", self.capture)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        port = support.free_port()
        await web.TCPSite(self.runner, "127.0.0.1", port).start()
        return port

    async def close(self) -> None:
        await self.runner.cleanup()


class ShopApiTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.fake = FakePayPal()
        fake_port = await self.fake.serve()
        self.port = support.free_port()
        self.base = support.TMP / f"shop-{self.port}"
        self.cfg = support.make_config(f"shop-{self.port}", self.port, owner="owner@example",
                                       members=("member@example",), dev_user="dev@example",
                                       test_endpoints={"paypal": f"http://127.0.0.1:{fake_port}"},
                                       guest_port=support.free_port(), viewer_port=support.free_port())
        self.app = create_app(self.cfg)
        self.client = TestClient(TestServer(self.app, host="127.0.0.1", port=self.port))
        await self.client.start_server()

    async def asyncTearDown(self) -> None:
        await self.client.close()
        await self.fake.close()
        shutil.rmtree(self.base, ignore_errors=True)

    async def call(self, who: dict, method: str, path: str, body=None):
        h = {"Host": f"127.0.0.1:{self.port}", **who}
        if method != "GET":
            h.update({"Origin": self.cfg.public_origin, "X-MakerSlice": "1"})
        r = await self.client.request(method, path, json=body, headers=h)
        text = await r.text()
        return r.status, (json.loads(text) if r.content_type == "application/json" and text else None), text

    async def product(self) -> dict:
        h = {"Host": f"127.0.0.1:{self.port}", **OWNER, "Origin": self.cfg.public_origin, "X-MakerSlice": "1",
             "Content-Type": "application/octet-stream"}
        r = await self.client.post("/api/library/upload?" + urlencode({"name": "Gyro_Platte.gcode"}),
                                   data=plate_gcode().encode(), headers=h)
        item = (await r.json())["item"]
        self.assertEqual(r.status, 201)
        status, p, _ = await self.call(OWNER, "POST", "/api/shop/products",
                                       {"itemId": item["id"], "name": "Kugel-Gyro", "description": "Dreht sich."})
        self.assertEqual(status, 201, p)
        return p

    async def test_product_prices_follow_the_cost_book(self):
        p = await self.product()
        self.assertEqual((p["pieces"], p["piecesGuess"], p["gramsPerPiece"]), (4, 4, 3.1))
        self.assertTrue(p["orderable"], p["problem"])
        cost = pricing.to_cents(p["costPerPiece"])
        self.assertEqual(pricing.to_cents(p["suggestedPrice"]), pricing.suggested_price(cost))
        self.assertEqual(p["effectivePrice"], p["suggestedPrice"])
        self.assertEqual(p["thumbnail"], f"/api/shop/public/products/{p['id']}/image")
        status, q, _ = await self.call(OWNER, "PATCH", f"/api/shop/products/{p['id']}", {"price": 12.9, "pieces": 2})
        self.assertEqual((status, q["effectivePrice"], q["price"], q["pieces"], q["gramsPerPiece"]), (200, 12.9, 12.9, 2, 6.2))
        status, q, _ = await self.call(OWNER, "PATCH", f"/api/shop/products/{p['id']}", {"price": None})
        self.assertEqual(q["effectivePrice"], q["suggestedPrice"], "null = automatic again")
        status, _, _ = await self.call(OWNER, "PATCH", f"/api/shop/products/{p['id']}", {"price": -1})
        self.assertEqual(status, 400)

    async def test_product_from_a_sliced_3mf_plate(self):
        path = support.write_3mf(self.base / "projekt.3mf", {1: "Snapmaker U1", 2: "Snapmaker U1"},
                                 printer_model="Snapmaker U1")
        h = {"Host": f"127.0.0.1:{self.port}", **OWNER, "Origin": self.cfg.public_origin, "X-MakerSlice": "1",
             "Content-Type": "application/octet-stream"}
        r = await self.client.post("/api/library/upload?name=projekt.3mf", data=path.read_bytes(), headers=h)
        item = (await r.json())["item"]
        self.assertEqual(item["kind"], "slicedProject")
        status, p, _ = await self.call(OWNER, "POST", "/api/shop/products", {"itemId": item["id"], "plate": 2})
        self.assertEqual((status, p["plate"], p["seconds"], p["pieces"], p["name"]), (201, 2, 2000, 1, item["name"]))
        self.assertTrue(p["orderable"], p["problem"])
        status, _, _ = await self.call(OWNER, "POST", "/api/shop/products", {"itemId": item["id"], "plate": 7})
        self.assertEqual(status, 400, "a plate that is not sliced")
        r = await self.client.get(p["thumbnail"], headers={"Host": f"127.0.0.1:{self.port}", **MEMBER})
        self.assertEqual((r.status, r.content_type), (200, "image/png"))

    async def test_cart_errors_and_hidden_products(self):
        p = await self.product()
        for lines in ([{"productId": "p0000000000000000", "quantity": 1}], [{"productId": p["id"], "quantity": 0}],
                      [{"productId": p["id"], "quantity": 51}], []):
            status, data, _ = await self.call(MEMBER, "POST", "/api/shop/public/quote", {"lines": lines})
            self.assertEqual(status, 400, lines)
        await self.call(OWNER, "PATCH", f"/api/shop/products/{p['id']}", {"visible": False})
        status, data, _ = await self.call(MEMBER, "GET", "/api/shop/public/catalog")
        self.assertEqual((status, data["products"]), (200, []))
        status, data, _ = await self.call(MEMBER, "POST", "/api/shop/public/quote",
                                          {"lines": [{"productId": p["id"], "quantity": 1}]})
        self.assertEqual(status, 400, "a hidden product cannot be ordered")

    async def test_order_and_capture_with_server_side_totals(self):
        p = await self.product()
        status, cat, _ = await self.call(MEMBER, "GET", "/api/shop/public/catalog")
        self.assertEqual((cat["paypal"]["ready"], len(cat["products"])), (False, 1))
        cart = {"lines": [{"productId": p["id"], "quantity": 3, "price": 0.01, "unit": 0.01}], "total": 0.01}
        status, data, _ = await self.call(MEMBER, "POST", "/api/shop/public/orders", cart)
        self.assertEqual((status, data["error"]["code"]), (503, "not_configured"))
        self.assertEqual(data["error"]["message"], "Bezahlung noch nicht eingerichtet.")
        status, _, _ = await self.call(OWNER, "PUT", "/api/shop/paypal", {"clientId": CLIENT_ID, "secret": SECRET})
        self.assertEqual(status, 200)
        status, quote, _ = await self.call(MEMBER, "POST", "/api/shop/public/quote", cart)
        unit = pricing.to_cents(p["effectivePrice"])
        ship = pricing.shipping(3 * 3.1)["price"]
        self.assertEqual(pricing.to_cents(quote["total"]), 3 * unit + ship, "prices from the client are ignored")
        status, data, _ = await self.call(MEMBER, "POST", "/api/shop/public/orders", cart)
        self.assertEqual(status, 201, data)
        sent = self.fake.created[0]["purchase_units"][0]
        self.assertEqual(sent["amount"]["value"], pricing.paypal_value(3 * unit + ship))
        self.assertEqual(sent["items"][0]["quantity"], "3")
        self.assertEqual(self.fake.request_ids, [f"create-{data['orderId']}"])
        # capture → paid with the buyer from PayPal's answer; a second capture asks PayPal nothing
        status, paid, _ = await self.call(MEMBER, "POST", "/api/shop/public/capture", {"paypalOrderId": data["id"]})
        self.assertEqual((status, paid["status"], paid["orderId"]), (200, "paid", data["orderId"]))
        self.assertNotIn("Erika", json.dumps(paid), "the customer answer carries no personal data")
        status, again, _ = await self.call(MEMBER, "POST", "/api/shop/public/capture", {"paypalOrderId": data["id"]})
        self.assertEqual((status, again["status"], len(self.fake.captured), self.fake.tokens), (200, "paid", 1, 1))
        status, orders, _ = await self.call(OWNER, "GET", "/api/shop/orders")
        o = orders["orders"][0]
        self.assertEqual((o["status"], o["buyer"], o["warnings"]), ("paid", "Erika Muster", []))
        self.assertNotIn("address", o)
        self.assertNotIn("buyer@example.com", json.dumps(orders))
        status, detail, _ = await self.call(OWNER, "GET", f"/api/shop/orders/{o['id']}")
        self.assertEqual((detail["address"]["city"], detail["email"], detail["paypal"]["captureId"]),
                         ("Musterstadt", "buyer@example.com", "CAP123"))
        status, shipped, _ = await self.call(OWNER, "POST", f"/api/shop/orders/{o['id']}/shipped")
        self.assertEqual((status, shipped["status"]), (200, "shipped"))
        path = self.cfg.state_dir / "shop-orders.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    async def test_declined_payment_is_german(self):
        p = await self.product()
        await self.call(OWNER, "PUT", "/api/shop/paypal", {"clientId": CLIENT_ID, "secret": SECRET})
        _, data, _ = await self.call(MEMBER, "POST", "/api/shop/public/orders",
                                     {"lines": [{"productId": p["id"], "quantity": 1}]})
        self.fake.decline = True
        status, err, _ = await self.call(MEMBER, "POST", "/api/shop/public/capture", {"paypalOrderId": data["id"]})
        self.assertEqual((status, err["error"]["code"]), (422, "instrument_declined"))
        self.assertIn("abgelehnt", err["error"]["message"])

    async def test_secret_is_write_only(self):
        status, data, _ = await self.call(OWNER, "PUT", "/api/shop/paypal", {"clientId": CLIENT_ID, "secret": SECRET})
        self.assertEqual((status, data["secretSet"], data["clientId"], data["mode"]), (200, True, CLIENT_ID, "sandbox"))
        for path in ("/api/shop/paypal", "/api/shop/public/catalog", "/api/session", "/api/shop/products"):
            status, _, text = await self.call(OWNER, "GET", path)
            self.assertEqual(status, 200, path)
            self.assertNotIn(SECRET, text, path)
        status, _, page = await self.call(MEMBER, "GET", "/shop/")
        self.assertEqual(status, 200)
        self.assertIn(f"client-id={CLIENT_ID}", page)
        self.assertNotIn(SECRET, page)
        for f in self.cfg.state_dir.rglob("*"):
            if f.is_file() and "secrets" not in f.parts:
                self.assertNotIn(SECRET.encode(), f.read_bytes(), f.name)
        status, _, _ = await self.call(OWNER, "PUT", "/api/shop/paypal", {"secret": "kurz"})
        self.assertEqual(status, 400)

    async def test_shop_page_has_its_own_csp(self):
        status, _, page = await self.call(MEMBER, "GET", "/shop/")
        r = await self.client.get("/shop/", headers={"Host": f"127.0.0.1:{self.port}", **MEMBER})
        csp = r.headers["Content-Security-Policy"]
        self.assertIn("https://www.paypal.com", csp)
        self.assertIn("frame-src https://*.paypal.com", csp)
        self.assertIn("TESTSHOP", page)
        self.assertNotIn("paypal.com/sdk", page, "no SDK without a client id")
        r = await self.client.get("/", headers={"Host": f"127.0.0.1:{self.port}", **OWNER})
        self.assertNotIn("paypal", r.headers["Content-Security-Policy"], "the app keeps its strict CSP")

    async def test_owner_only(self):
        for method, path, body in [("GET", "/api/shop/products", None), ("POST", "/api/shop/products", {}),
                                   ("GET", "/api/shop/paypal", None), ("PUT", "/api/shop/paypal", {"secret": SECRET}),
                                   ("DELETE", "/api/shop/paypal", None), ("GET", "/api/shop/orders", None),
                                   ("PATCH", "/api/shop/products/p0000000000000000", {"price": 1}),
                                   ("POST", "/api/shop/orders/o0000000000000000/shipped", None)]:
            status, data, _ = await self.call(MEMBER, method, path, body)
            self.assertEqual((status, data["error"]["code"]), (403, "owner_only"), f"{method} {path}")
        status, _, _ = await self.call(MEMBER, "GET", "/api/shop/public/catalog")
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
