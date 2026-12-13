"""Limits of the public viewer (API.md 17.3): per IP 150 requests/min (bucket, burst 30) over all paths, 900/min in
total; viewers = IPs that asked for status.json/bild.jpg in the last 20 s, at most 3 at a time over all shares;
bild.jpg at most once per 0.9 s per IP, preview.bin at most 6 per 10 min per IP; at most 1000 IPs remembered."""
from __future__ import annotations

import ipaddress
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field

PER_IP_RATE, PER_IP_BURST = 150 / 60.0, 30.0
TOTAL_RATE, TOTAL_BURST = 900 / 60.0, 150.0
VIEWER_WINDOW = 20.0
MAX_VIEWERS = 3
PICTURE_GAP = 0.9
PREVIEW_MAX, PREVIEW_WINDOW = 6, 600.0
MAX_IPS = 1000


def short_ip(ip: str) -> str:
    """For the journal only: 203.0.113.x / 2001:db8:…"""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return "?"
    if a.version == 4:
        return ".".join(str(a).split(".")[:3]) + ".x"
    return ":".join(a.exploded.split(":")[:3]) + ":…"


def client_ip(headers, peer: str | None) -> str:
    """Last address in X-Forwarded-For (Tailscale appends the real one), else the peer."""
    xff = headers.get("X-Forwarded-For", "")
    for part in reversed([p.strip() for p in xff.split(",") if p.strip()]):
        try:
            return str(ipaddress.ip_address(part.split("%")[0]))
        except ValueError:
            break
    return peer or "?"


@dataclass
class Client:
    tokens: float = PER_IP_BURST
    at: float = field(default_factory=time.monotonic)
    seen: dict = field(default_factory=dict)        # share id → last status/picture request
    last_picture: float = 0.0
    previews: deque = field(default_factory=deque)
    requests: int = 0


class Limits:
    def __init__(self) -> None:
        self.clients: OrderedDict[str, Client] = OrderedDict()
        self.total_tokens = TOTAL_BURST
        self.total_at = time.monotonic()

    @staticmethod
    def _key(ip: str) -> str:
        """IPv6 by its /64: one connection gets a whole /64, rotating addresses in it is no fresh budget."""
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return ip
        return str(ipaddress.ip_network(f"{a}/64", strict=False)) if a.version == 6 else ip

    def _client(self, ip: str) -> Client:
        ip = self._key(ip)
        c = self.clients.get(ip)
        if c is None:
            c = self.clients[ip] = Client()
            while len(self.clients) > MAX_IPS:
                self.clients.popitem(last=False)
        else:
            self.clients.move_to_end(ip)
        return c

    def allow_request(self, ip: str, known: bool = False) -> bool:
        """Every request (also 404s) costs one token of its IP and one of the total bucket. known = it carries a
        valid link or session: the total bucket does not stop it, so 404 noise from many addresses cannot lock out
        real guests and viewers (review 06.12.) – the IP's own budget still applies."""
        now = time.monotonic()
        self.total_tokens = min(TOTAL_BURST, self.total_tokens + (now - self.total_at) * TOTAL_RATE)
        self.total_at = now
        c = self._client(ip)
        c.tokens = min(PER_IP_BURST, c.tokens + (now - c.at) * PER_IP_RATE)
        c.at = now
        c.requests += 1
        if c.tokens < 1 or (self.total_tokens < 1 and not known):
            return False
        c.tokens -= 1
        self.total_tokens = max(0.0, self.total_tokens - 1)
        return True

    def _watching(self, now: float) -> set[str]:
        return {ip for ip, c in self.clients.items() if any(now - t < VIEWER_WINDOW for t in c.seen.values())}

    def viewer_slot(self, ip: str) -> bool:
        """May this IP watch (status.json, bild.jpg, preview.bin)? At most 3 IPs at a time over all shares."""
        now = time.monotonic()
        watching = self._watching(now)
        return ip in watching or len(watching) < MAX_VIEWERS

    def seen(self, ip: str, share_id: str) -> None:
        self._client(ip).seen[share_id] = time.monotonic()

    def allow_picture(self, ip: str) -> bool:
        c = self._client(ip)
        now = time.monotonic()
        if now - c.last_picture < PICTURE_GAP:
            return False
        c.last_picture = now
        return True

    def allow_preview(self, ip: str) -> bool:
        c = self._client(ip)
        now = time.monotonic()
        while c.previews and now - c.previews[0] > PREVIEW_WINDOW:
            c.previews.popleft()
        if len(c.previews) >= PREVIEW_MAX:
            return False
        c.previews.append(now)
        return True

    def viewers(self, share_id: str | None = None) -> int:
        now = time.monotonic()
        if share_id is None:
            return len(self._watching(now))
        return sum(1 for c in self.clients.values() if now - c.seen.get(share_id, -1e9) < VIEWER_WINDOW)
