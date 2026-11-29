"""PrinterConnection (same JSON as the app: id, name, host, apiKey?, model, kind, serial?, remoteHost?), host/port
parsing (hostOnly, explicitPort), input validation and the address rules of API.md 1.1 Nr. 6. Port of android
…/printer/Model.kt."""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import uuid
from dataclasses import asdict, dataclass, replace

from . import constants
from .errors import ApiError, invalid

ID_RE = re.compile(r"^[0-9A-F-]{36}$")
SERIAL_RE = re.compile(r"^[0-9A-Z]{15}$")
HOSTNAME_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}))*\.?$")

PRIVATE_NETS = [ipaddress.ip_network(n) for n in
                ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7", "fd7a:115c:a1e0::/48")]


def new_id() -> str:
    return str(uuid.uuid4()).upper()


@dataclass
class PrinterConnection:
    id: str
    name: str
    host: str
    model: str = constants.DEFAULT_MODEL
    kind: str = "moonraker"
    apiKey: str | None = None  # noqa: N815 – same JSON key as in the app
    serial: str | None = None
    remoteHost: str | None = None  # noqa: N815 – kept from the app, not used

    @property
    def model_name(self) -> str:
        return constants.MODELS.get(self.model, constants.MODELS[constants.DEFAULT_MODEL])["name"]

    @property
    def short_name(self) -> str:
        return constants.MODELS.get(self.model, constants.MODELS[constants.DEFAULT_MODEL])["shortName"]

    @property
    def is_bambu(self) -> bool:
        return self.model in constants.BAMBU_MODEL_IDS

    @property
    def secret(self) -> str:
        return (self.apiKey or "").strip()

    @property
    def host_only(self) -> str:
        return host_only(self.host)

    @property
    def explicit_port(self) -> int | None:
        return explicit_port(self.host)

    def to_store(self) -> dict:
        d = {"id": self.id, "name": self.name, "host": self.host}
        if self.apiKey is not None:
            d["apiKey"] = self.apiKey
        d["model"] = self.model
        d["kind"] = self.kind
        if self.serial is not None:
            d["serial"] = self.serial
        if self.remoteHost is not None:
            d["remoteHost"] = self.remoteHost
        return d

    def to_api(self) -> dict:
        """API.md 3.1 – never with the secret."""
        return {"id": self.id, "name": self.name, "host": self.host, "model": self.model, "modelName": self.model_name,
                "kind": self.kind, "kindName": constants.KINDS.get(self.kind, {}).get("name", self.kind),
                "serial": self.serial, "hasSecret": bool(self.secret)}

    @classmethod
    def from_store(cls, o: dict) -> PrinterConnection:
        def s(key: str) -> str | None:
            v = o.get(key)
            return v if isinstance(v, str) else None
        pid = (s("id") or "").upper()
        model = s("model") or constants.DEFAULT_MODEL
        kind = s("kind") or "moonraker"
        return cls(id=pid if ID_RE.match(pid) else new_id(), name=s("name") or "", host=s("host") or "",
                   model=model if model in constants.MODELS else constants.DEFAULT_MODEL,
                   kind=kind if kind in constants.KINDS else "moonraker",
                   apiKey=s("apiKey"), serial=s("serial"), remoteHost=s("remoteHost"))

    def copy(self, **changes) -> PrinterConnection:
        return replace(self, **changes)

    def as_dict(self) -> dict:
        return asdict(self)


def _strip_scheme(h: str) -> str:
    h = h.strip()
    i = h.find("://")
    return h[i + 3:] if i >= 0 else h


def host_only(host: str) -> str:
    h = _strip_scheme(host)
    if h.startswith("["):
        end = h.find("]")
        return h[: end + 1] if end >= 0 else h
    return h.split("/", 1)[0].split(":", 1)[0]


def explicit_port(host: str) -> int | None:
    h = _strip_scheme(host).split("/", 1)[0]
    if h.startswith("["):
        rest = h.partition("]")[2]
        rest = rest[1:] if rest.startswith(":") else ""
    else:
        rest = h.partition(":")[2]
    return int(rest) if rest.isdigit() and 0 < int(rest) < 65536 else None


def bare_host(host: str) -> str:
    """host_only without IPv6 brackets – for sockets."""
    return host_only(host).strip("[]")


# --- Address rules (API.md 1.1 Nr. 6) -----------------------------------------------------------------------------------

def own_addresses() -> set[str]:
    """Local addresses of this machine (Linux: /proc/net; elsewhere what the host name resolves to)."""
    addrs: set[str] = set()
    try:
        with open("/proc/net/fib_trie", encoding="ascii", errors="replace") as f:
            last = None
            for line in f:
                m = re.search(r"\|--\s+([0-9.]+)", line)
                if m:
                    last = m.group(1)
                elif "/32 host LOCAL" in line and last:
                    addrs.add(last)
    except OSError:
        pass
    try:
        with open("/proc/net/if_inet6", encoding="ascii") as f:
            for line in f:
                raw = line.split()[0]
                addrs.add(str(ipaddress.ip_address(int(raw, 16))))
    except (OSError, ValueError, IndexError):
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            addrs.add(info[4][0].split("%")[0])
    except OSError:
        pass
    return addrs


def address_problem(ip: ipaddress._BaseAddress, own: set[str], allow_loopback: bool) -> str | None:
    if ip.is_loopback:
        return None if allow_loopback else "Diese Adresse zeigt auf den Pi selbst."
    if str(ip) in own:
        return "Diese Adresse zeigt auf den Pi selbst."
    if ip.is_unspecified or ip.is_link_local or ip.is_multicast:
        return "Diese Adresse ist für einen Drucker nicht erlaubt."
    if not any(ip in net for net in PRIVATE_NETS if net.version == ip.version):
        return "Nur Adressen im Heimnetz oder im Tailnet sind erlaubt."
    return None


async def check_host(host: str, *, allow_loopback: bool) -> None:
    """Raises 400 invalid (field host) for addresses the service may not talk to – also after name resolution."""
    h = (host or "").strip()
    if not h:
        raise invalid("Bitte eine IP-Adresse eintragen.", "host")
    if "://" in h or "/" in h or "@" in h or any(c.isspace() for c in h) or len(h) > 255:
        raise invalid("Bitte nur die Adresse eintragen, z. B. 192.168.68.57 (ohne http:// und Pfad).", "host")
    name = bare_host(h)
    rest = h[len(host_only(h)):]
    if rest and (not rest.startswith(":") or explicit_port(h) is None):
        raise invalid("Der Port ist ungültig.", "host")
    try:
        ips = [ipaddress.ip_address(name)]
    except ValueError:
        if not HOSTNAME_RE.match(name):
            raise invalid("Ungültige Adresse.", "host") from None
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(name, None, type=socket.SOCK_STREAM)
        except OSError:
            raise invalid(f"Die Adresse „{name}“ ist unbekannt.", "host") from None
        ips = [ipaddress.ip_address(i[4][0].split("%")[0]) for i in infos]
    own = own_addresses()
    for ip in ips:
        problem = address_problem(ip, own, allow_loopback)
        if problem:
            raise invalid(problem, "host")


# --- Input (API.md 3.2) -------------------------------------------------------------------------------------------------

_MISSING = object()


def parse_input(body: dict, existing: PrinterConnection | None = None) -> PrinterConnection:
    """Validates a PrinterInput; returns the connection to store (secret kept/removed/set as API.md 3.2 says)."""
    if not isinstance(body, dict):
        raise invalid("Ungültige Anfrage.")
    model = body.get("model", existing.model if existing else constants.DEFAULT_MODEL)
    if model not in constants.MODELS:
        raise invalid("Unbekanntes Druckermodell.", "model")
    info = constants.MODELS[model]
    kind = body.get("kind") or info["defaultKind"]
    if kind not in info["kinds"]:
        raise invalid(f"Der {info['name']} lässt sich so nicht verbinden.", "kind")
    name = body.get("name")
    if name is not None and not isinstance(name, str):
        raise invalid("Ungültiger Name.", "name")
    name = (name or "").strip() or info["name"]
    if len(name) > 60:
        raise invalid("Der Name darf höchstens 60 Zeichen lang sein.", "name")
    host = body.get("host")
    if not isinstance(host, str) or not host.strip():
        raise invalid("Bitte eine IP-Adresse eintragen.", "host")
    host = host.strip()

    serial = body.get("serial")
    if serial is not None and not isinstance(serial, str):
        raise invalid("Ungültige Seriennummer.", "serial")
    serial = (serial or "").strip().upper() or None
    if kind == "bambuLAN":
        if not serial:
            raise invalid("Bitte die Seriennummer eintragen (steht auf dem Typenschild).", "serial")
        if not SERIAL_RE.match(serial):
            raise invalid("Die Seriennummer hat 15 Zeichen (Ziffern und Großbuchstaben).", "serial")

    raw = body.get("apiKey", _MISSING)
    if raw is _MISSING:
        api_key = existing.apiKey if existing else None
    elif raw is None:
        api_key = None
    elif isinstance(raw, str):
        api_key = raw.strip() or None
        if api_key and len(api_key) > 128:
            raise invalid("Der Schlüssel ist zu lang (höchstens 128 Zeichen).", "apiKey")
    else:
        raise invalid("Ungültiger Schlüssel.", "apiKey")
    if kind == "bambuLAN" and not (api_key and len(api_key) == 8 and api_key.isalnum()):
        raise invalid("Bitte den Zugangscode eintragen (8 Zeichen, Drucker: Einstellungen → WLAN / LAN-Modus).", "apiKey")

    return PrinterConnection(id=existing.id if existing else new_id(), name=name, host=host, model=model, kind=kind,
                             apiKey=api_key, serial=serial if kind == "bambuLAN" or serial else None,
                             remoteHost=existing.remoteHost if existing else None)


def require_id(pid: str) -> str:
    if not ID_RE.match(pid or ""):
        raise ApiError(404, "not_found", "Drucker nicht gefunden.")
    return pid
