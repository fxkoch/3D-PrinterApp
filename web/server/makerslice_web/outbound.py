"""The only way into the internet (API.md 13.3): one aiohttp session (trust_env off, TLS checked, no cookie jar),
fixed API and image hosts, signed download links on any public https host, manual redirects without credentials,
bounded JSON bodies and downloads streamed to disk in 64 KB blocks.

A resolver drops every non-public address (private, loopback, link-local, Tailnet 100.64/10, the Pi's own), so a
host name can never lead the service back into the home network – also not through DNS rebinding after a check.
Tests point the fixed services at local fakes with --test-endpoints (only together with --dev-user)."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import socket
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import aiohttp
from aiohttp.abc import AbstractResolver
from aiohttp.resolver import ThreadedResolver

from .models import own_addresses

log = logging.getLogger("makerslice.outbound")

USER_AGENT = "MakerSlice-Web/0.2"
API_HOSTS = frozenset({"makerworld.com", "api.bambulab.com", "bambulab.com", "api.printables.com",
                       "files.printables.com", "api.github.com",
                       "api.energy-charts.info",         # spot prices DE-LU (power.py), no key, no user data
                       "api-e.ecoflow.com",              # EcoFlow IoT Open API, EU (ecoflow.py), owner's own keys
                       "api.tibber.com",                 # Tibber GraphQL: the owner's prices (tibber.py), own token
                       # PayPal REST for the test shop (shop/paypal.py), the owner's own app keys. Only the sandbox is
                       # used for now; the live host is listed so going live later is one constant, not a review of
                       # this list.
                       "api-m.sandbox.paypal.com", "api-m.paypal.com"})
IMAGE_HOSTS = frozenset({"makerworld.bblmw.com", "public-cdn.bblmw.com", "media.printables.com"})
JSON_LIMIT = 4 * 1024 * 1024
IMAGE_LIMIT = 1536 * 1024
BLOCK = 64 * 1024
MAX_REDIRECTS = 5
SHARED_NET = ipaddress.ip_network("100.64.0.0/10")

# Real base URLs of the fixed services; --test-endpoints replaces them.
DEFAULT_BASES = {
    "github": "https://api.github.com",
    "makerworld": "https://makerworld.com",
    "printables": "https://api.printables.com",
    "printablesFiles": "https://files.printables.com",
    "bambu": "https://api.bambulab.com",
    "bambuWeb": "https://bambulab.com",
    "paypal": "https://api-m.sandbox.paypal.com",    # test shop: SANDBOX only (shop/paypal.py)
}


class OutboundError(Exception):
    """No HTTP answer (network, TLS, timeout, refused address, too large) – German reason as the message."""


class TooLarge(OutboundError):
    pass


@dataclass
class Reply:
    status: int
    headers: dict
    body: bytes
    set_cookies: tuple[str, ...] = ()

    def json(self):
        try:
            return json.loads(self.body) if self.body else None
        except ValueError:
            return None


def is_public(ip: str, own: set[str]) -> bool:
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return False
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    if not a.is_global or a.is_multicast or str(a) in own:
        return False
    if a.version == 4 and a in SHARED_NET:
        return False
    return True


class PublicResolver(AbstractResolver):
    """Resolves like the default resolver, but only ever hands out public addresses."""

    def __init__(self, allow_loopback: bool) -> None:
        self.inner = ThreadedResolver()
        self.allow_loopback = allow_loopback
        self._own: set[str] | None = None
        self._own_at = 0.0

    def own(self) -> set[str]:
        if self._own is None or time.monotonic() - self._own_at > 300:
            self._own, self._own_at = own_addresses(), time.monotonic()
        return self._own

    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET):
        results = await self.inner.resolve(host, port, family)
        own = self.own()
        good = [r for r in results if is_public(r["host"], own)
                or (self.allow_loopback and ipaddress.ip_address(r["host"].split("%")[0]).is_loopback)]
        if not good:
            raise OSError(f"{host} zeigt auf keine öffentliche Adresse")
        return good

    async def close(self) -> None:
        await self.inner.close()


def strip_query(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}{p.path}"


def reason_of(e: BaseException) -> str:
    if isinstance(e, OutboundError):
        return str(e)
    if isinstance(e, (asyncio.TimeoutError, TimeoutError)):
        return "Zeitüberschreitung"
    if isinstance(e, aiohttp.ClientConnectorCertificateError):
        return "TLS-Zertifikat ungültig"
    if isinstance(e, aiohttp.ClientConnectorError):
        return "keine Verbindung"
    if isinstance(e, aiohttp.ServerDisconnectedError):
        return "Verbindung getrennt"
    if isinstance(e, aiohttp.ClientPayloadError):
        return "Antwort unvollständig"
    if isinstance(e, aiohttp.ClientError):
        return type(e).__name__
    if isinstance(e, OSError):
        return e.strerror or str(e) or "Netzwerkfehler"
    return str(e) or type(e).__name__


class Outbound:
    def __init__(self, test_endpoints: dict | None = None) -> None:
        self.test = dict(test_endpoints or {})
        self._session: aiohttp.ClientSession | None = None
        self._resolver: PublicResolver | None = None

    # --- configuration ---------------------------------------------------------------------------------------------
    def base(self, name: str) -> str:
        """Base URL of a fixed service (no trailing slash)."""
        if name == "bambuWeb" and "bambu" in self.test:
            return self.test["bambu"].rstrip("/")
        return (self.test.get(name) or DEFAULT_BASES[name]).rstrip("/")

    def _test_url(self, url: str) -> bool:
        return any(url.startswith(b.rstrip("/") + "/") or url == b.rstrip("/") for b in self.test.values())

    def allowed(self, url: str, kind: str) -> bool:
        """kind: api (fixed hosts) | image (image hosts) | signed (any public https host)."""
        if self._test_url(url):
            return True
        p = urlsplit(url)
        host = (p.hostname or "").lower()
        if p.scheme != "https" or not host or p.username or p.password:
            return False
        try:
            ipaddress.ip_address(host)
            return False  # literal addresses skip the resolver: never allowed
        except ValueError:
            pass
        if kind == "api":
            return host in API_HOSTS
        if kind == "image":
            return host in IMAGE_HOSTS
        return kind == "signed"

    @property
    def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._resolver = PublicResolver(allow_loopback=bool(self.test))
            self._session = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(limit=8, limit_per_host=4, ttl_dns_cache=60, resolver=self._resolver),
                timeout=aiohttp.ClientTimeout(total=None, connect=10, sock_connect=10, sock_read=60),
                cookie_jar=aiohttp.DummyCookieJar(), trust_env=False, auto_decompress=True,
                headers={"User-Agent": USER_AGENT})
        return self._session

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    # --- requests --------------------------------------------------------------------------------------------------
    async def request(self, method: str, url: str, *, kind: str = "api", headers: dict | None = None,
                      json_body=None, data=None, timeout: float = 30.0, limit: int = JSON_LIMIT,
                      quiet: bool = False) -> Reply:
        """One call without redirects; the body is read up to `limit` bytes (more → TooLarge). quiet: a failure is
        logged at debug level only – for a caller that polls and logs one line per outage itself (ecoflow.py)."""
        if not self.allowed(url, kind):
            raise OutboundError("Adresse nicht erlaubt")
        try:
            async with self.session.request(method, url, headers=headers or {}, json=json_body, data=data,
                                            allow_redirects=False,
                                            timeout=aiohttp.ClientTimeout(total=timeout, connect=10)) as r:
                body = bytearray()
                while len(body) <= limit:
                    chunk = await r.content.read(min(BLOCK, limit + 1 - len(body)))
                    if not chunk:
                        break
                    body += chunk
                if len(body) > limit:
                    raise TooLarge("Antwort zu groß")
                return Reply(r.status, {k.lower(): v for k, v in r.headers.items()}, bytes(body),
                             tuple(r.headers.getall("Set-Cookie", ())))
        except OutboundError:
            raise
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.log(logging.DEBUG if quiet else logging.INFO, "%s %s fehlgeschlagen: %s", method, strip_query(url),
                    reason_of(e))
            raise OutboundError(reason_of(e)) from None

    async def download_to(self, url: str, target: Path, *, limit: int, kind: str = "signed",
                          headers: dict | None = None, progress: Callable[[int, int | None], None] | None = None,
                          accept_status: tuple[int, ...] = (200,)) -> tuple[int, int, dict]:
        """Streams a file to `target` (64 KB blocks), following up to 5 redirects itself – credentials only go to the
        first URL. Returns (HTTP status, bytes, headers); a status outside `accept_status` leaves no file."""
        current, sent_headers = url, dict(headers or {})
        current_kind = kind
        for _ in range(MAX_REDIRECTS + 1):
            if not self.allowed(current, current_kind):
                raise OutboundError("Adresse nicht erlaubt")
            try:
                async with self.session.get(current, headers=sent_headers, allow_redirects=False) as r:
                    if r.status in (301, 302, 303, 307, 308) and r.headers.get("Location"):
                        current = urljoin(current, r.headers["Location"])
                        sent_headers, current_kind = {}, "signed"
                        continue
                    hdrs = {k.lower(): v for k, v in r.headers.items()}
                    if r.status not in accept_status:
                        return r.status, 0, hdrs
                    total = r.content_length
                    if total is not None and total > limit:
                        raise TooLarge("Datei zu groß")
                    done = 0
                    with open(target, "wb") as f:
                        async for chunk in r.content.iter_chunked(BLOCK):
                            done += len(chunk)
                            if done > limit:
                                raise TooLarge("Datei zu groß")
                            f.write(chunk)
                            if progress:
                                progress(done, total)
                    if total is not None and done != total:
                        raise OutboundError("Download unvollständig")
                    log.info("Download %s → %d (%d B)", strip_query(current), r.status, done)
                    return r.status, done, hdrs
            except OutboundError:
                target.unlink(missing_ok=True)
                raise
            except asyncio.CancelledError:
                target.unlink(missing_ok=True)
                raise
            except Exception as e:  # noqa: BLE001
                target.unlink(missing_ok=True)
                log.info("Download %s fehlgeschlagen: %s", strip_query(current), reason_of(e))
                raise OutboundError(reason_of(e)) from None
        raise OutboundError("Zu viele Weiterleitungen")


async def file_chunks(path: Path, block: int = BLOCK) -> AsyncIterator[bytes]:
    with open(path, "rb") as f:
        while chunk := await asyncio.to_thread(f.read, block):
            yield chunk
