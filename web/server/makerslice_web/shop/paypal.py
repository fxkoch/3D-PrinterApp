"""PayPal REST (Orders v2) for the test shop – SANDBOX only (API.md 27.3).

- Keys: the owner creates a sandbox app at developer.paypal.com and enters client id and secret on the page „Shop“.
  They live in the vault (secrets/paypal.json, 0600) like the Tibber token; the page only learns whether the secret is
  there. The client id is no secret – the customer page needs it for the PayPal JS SDK anyway.
- Every call goes through outbound.py (fixed hosts, public addresses only, no cookies). The base URL is outbound's
  "paypal" service (https://api-m.sandbox.paypal.com; tests point it at a local fake with --test-endpoints). The live
  host api-m.paypal.com is allowed in outbound but used by nothing yet: going live needs its own review (VAT, legal
  texts, the live keys).
- Token: OAuth2 client credentials, kept until shortly before it expires.
- Create and capture carry a PayPal-Request-Id: a retried call (network gone after PayPal got it) returns the first
  answer instead of a second order or a second capture.
- Errors become German messages; the secret never appears in one."""
from __future__ import annotations

import base64
import logging
import re
import time

from ..outbound import OutboundError
from . import pricing

log = logging.getLogger("makerslice.shop")

SECRET_FILE = "paypal.json"                 # vault: {"clientId", "secret"}
MODE = "sandbox"
LIVE_BASE = "https://api-m.paypal.com"      # not used before the shop goes live (see above)
SDK_URL = "https://www.paypal.com/sdk/js"
BRAND = "MakerSlice Testshop"
KEY_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
TOKEN_MARGIN = 120                           # s before PayPal's expiry the token is renewed
LIMIT = 256 * 1024
NOT_SET_UP = "Bezahlung noch nicht eingerichtet."


class PayPalError(Exception):
    """German message for the page; status is the HTTP status the shop answers with, code the error code."""

    def __init__(self, message: str, status: int = 502, code: str = "paypal") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def _issue(answer) -> str:
    """The first PayPal issue code of an error answer ("INSTRUMENT_DECLINED", …) or its name."""
    if not isinstance(answer, dict):
        return ""
    details = answer.get("details")
    if isinstance(details, list) and details and isinstance(details[0], dict):
        return str(details[0].get("issue") or "")
    return str(answer.get("name") or answer.get("error") or "")


ISSUES = {
    "INSTRUMENT_DECLINED": ("Die Zahlungsart wurde abgelehnt. Bitte eine andere wählen.", 422, "instrument_declined"),
    "PAYER_ACTION_REQUIRED": ("Die Zahlung ist noch nicht bestätigt.", 422, "payer_action_required"),
    "ORDER_NOT_APPROVED": ("Die Zahlung ist noch nicht bestätigt.", 422, "payer_action_required"),
    "ORDER_ALREADY_CAPTURED": ("Diese Bestellung ist schon bezahlt.", 409, "already_captured"),
    "RESOURCE_NOT_FOUND": ("Diese PayPal-Bestellung gibt es nicht (mehr).", 404, "not_found"),
    "invalid_client": ("PayPal lehnt die Zugangsdaten ab – bitte Client-ID und Secret prüfen.", 502, "paypal_auth"),
}


class PayPal:
    def __init__(self, vault, outbound, clock=time.monotonic) -> None:
        self.vault = vault
        self.outbound = outbound
        self.clock = clock
        self._token: tuple[str, float] | None = None     # (access token, monotonic expiry)

    # --- keys (vault) ----------------------------------------------------------------------------------------------
    def keys(self) -> tuple[str, str] | None:
        d = self.vault.read_json(SECRET_FILE) if self.vault is not None else None
        cid, secret = (d or {}).get("clientId"), (d or {}).get("secret")
        ok = isinstance(cid, str) and KEY_RE.match(cid) and isinstance(secret, str) and KEY_RE.match(secret)
        return (cid, secret) if ok else None

    def client_id(self) -> str | None:
        d = self.vault.read_json(SECRET_FILE) if self.vault is not None else None
        cid = (d or {}).get("clientId")
        return cid if isinstance(cid, str) and KEY_RE.match(cid) else None

    def store(self, client_id: str | None, secret: str | None) -> None:
        """Checked values; None keeps what is there (the secret is write-only: the page never has it to send back)."""
        d = self.vault.read_json(SECRET_FILE) or {}
        if client_id is not None:
            d["clientId"] = client_id
        if secret is not None:
            d["secret"] = secret
        self.vault.write_json(SECRET_FILE, d)
        self._token = None

    def clear(self) -> None:
        self.vault.delete(SECRET_FILE)
        self._token = None

    def public(self) -> dict:
        """GET /api/shop/paypal: never the secret – only whether it is there."""
        d = self.vault.read_json(SECRET_FILE) or {}
        return {"mode": MODE, "clientId": self.client_id(), "secretSet": isinstance(d.get("secret"), str),
                "configured": self.keys() is not None}

    # --- calls -----------------------------------------------------------------------------------------------------
    def _base(self) -> str:
        return self.outbound.base("paypal")

    async def _call(self, method: str, path: str, headers: dict, *, json_body=None, data=None):
        try:
            r = await self.outbound.request(method, self._base() + path, kind="api", headers=headers,
                                            json_body=json_body, data=data, timeout=30.0, limit=LIMIT)
        except OutboundError as e:
            log.warning("PayPal %s nicht erreichbar: %s", path.split("?")[0], e)
            raise PayPalError("PayPal ist gerade nicht erreichbar. Bitte gleich noch einmal versuchen.", 503,
                              "paypal_unreachable") from None
        return r.status, r.json()

    def _fail(self, what: str, status: int, answer) -> PayPalError:
        issue = _issue(answer)
        log.warning("PayPal %s: HTTP %s %s", what, status, issue[:60])
        if status == 401:
            self._token = None
        if issue in ISSUES:
            return PayPalError(*ISSUES[issue])
        return PayPalError(f"PayPal meldet einen Fehler ({status}). Bitte später noch einmal versuchen.")

    async def token(self) -> str:
        if self._token is not None and self.clock() < self._token[1]:
            return self._token[0]
        keys = self.keys()
        if keys is None:
            raise PayPalError(NOT_SET_UP, 503, "not_configured")
        basic = base64.b64encode(f"{keys[0]}:{keys[1]}".encode()).decode()
        status, answer = await self._call("POST", "/v1/oauth2/token", {
            "Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json"}, data="grant_type=client_credentials")
        tok = answer.get("access_token") if isinstance(answer, dict) else None
        if status != 200 or not isinstance(tok, str):
            raise self._fail("Anmeldung", status, {"error": "invalid_client"} if status == 401 else answer)
        life = answer.get("expires_in") if isinstance(answer.get("expires_in"), int) else 3600
        self._token = (tok, self.clock() + max(60, life - TOKEN_MARGIN))
        return tok

    async def _authed(self, method: str, path: str, request_id: str, body=None):
        headers = {"Authorization": f"Bearer {await self.token()}", "Content-Type": "application/json",
                   "Accept": "application/json", "PayPal-Request-Id": request_id, "Prefer": "return=representation"}
        return await self._call(method, path, headers, json_body=body)

    async def create_order(self, local_id: str, q: dict) -> str:
        """The PayPal order for a quote (pricing.quote, cents) → PayPal's order id."""
        status, answer = await self._authed("POST", "/v2/checkout/orders", f"create-{local_id}", order_body(local_id, q))
        pid = answer.get("id") if isinstance(answer, dict) else None
        if status not in (200, 201) or not isinstance(pid, str) or not re.fullmatch(r"[A-Z0-9]{5,40}", pid):
            raise self._fail("Bestellung", status, answer)
        return pid

    async def capture(self, local_id: str, paypal_id: str) -> dict:
        """Captures an approved order; the answer (payer, shipping address, capture) as PayPal sends it."""
        status, answer = await self._authed("POST", f"/v2/checkout/orders/{paypal_id}/capture", f"capture-{local_id}")
        if status not in (200, 201) or not isinstance(answer, dict):
            raise self._fail("Zahlung", status, answer)
        return answer


def order_body(local_id: str, q: dict) -> dict:
    """POST /v2/checkout/orders: intent CAPTURE in EUR, the lines as items, amount = item_total + shipping (PayPal
    checks that the parts add up). application_context instead of payment_source.paypal.experience_context: it works
    for every button of the JS SDK (also „Debit- oder Kreditkarte“), not only for the PayPal wallet."""
    eur = lambda cents: {"currency_code": "EUR", "value": pricing.paypal_value(cents)}  # noqa: E731
    ship = q["shipping"]
    return {
        "intent": "CAPTURE",
        "purchase_units": [{
            "reference_id": local_id, "custom_id": local_id, "description": BRAND,
            "amount": {**eur(q["total"]), "breakdown": {"item_total": eur(q["itemTotal"]), "shipping": eur(ship["price"])}},
            "items": [{"name": ln["name"][:127], "sku": ln["productId"], "quantity": str(ln["quantity"]),
                       "unit_amount": eur(ln["unit"]), "category": "PHYSICAL_GOODS"} for ln in q["lines"]],
        }],
        "application_context": {"brand_name": BRAND, "shipping_preference": "GET_FROM_FILE", "user_action": "PAY_NOW",
                                "locale": "de-DE"},
    }


def capture_details(answer: dict) -> dict:
    """What the shop keeps of a capture answer: {"status", "captureId", "amount" (cents), "currency", "payer": {"name",
    "email"}, "address": {...}}. Personal data – stored in shop-orders.json only, never logged."""
    unit = (answer.get("purchase_units") or [{}])[0] if isinstance(answer.get("purchase_units"), list) else {}
    unit = unit if isinstance(unit, dict) else {}
    caps = ((unit.get("payments") or {}).get("captures") or [{}]) if isinstance(unit.get("payments"), dict) else [{}]
    cap = caps[0] if caps and isinstance(caps[0], dict) else {}
    payer = answer.get("payer") if isinstance(answer.get("payer"), dict) else {}
    pname = payer.get("name") if isinstance(payer.get("name"), dict) else {}
    ship = unit.get("shipping") if isinstance(unit.get("shipping"), dict) else {}
    addr = ship.get("address") if isinstance(ship.get("address"), dict) else {}

    def s(v, n=200):
        return str(v)[:n] if isinstance(v, (str, int)) and str(v).strip() else None
    amount = (cap.get("amount") or {}) if isinstance(cap.get("amount"), dict) else {}
    try:
        cents = pricing.to_cents(float(amount.get("value")))
    except (TypeError, ValueError):
        cents = None
    return {
        "status": s(answer.get("status"), 40), "captureId": s(cap.get("id"), 60), "captureStatus": s(cap.get("status"), 40),
        "amount": cents, "currency": s(amount.get("currency_code"), 3),
        "payer": {"name": " ".join(x for x in (s(pname.get("given_name")), s(pname.get("surname"))) if x) or None,
                  "email": s(payer.get("email_address"))},
        "address": {"name": s((ship.get("name") or {}).get("full_name")) if isinstance(ship.get("name"), dict) else None,
                    "line1": s(addr.get("address_line_1")), "line2": s(addr.get("address_line_2")),
                    "postalCode": s(addr.get("postal_code"), 20), "city": s(addr.get("admin_area_2")),
                    "region": s(addr.get("admin_area_1")), "country": s(addr.get("country_code"), 2)},
    }
