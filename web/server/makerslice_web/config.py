"""Settings: environment (systemd unit) first, command line overrides. See README.md, "Einstellungen"."""
from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

# web/ in the repository, /opt/makerslice-web on the Pi (server/makerslice_web/config.py -> parents[2]).
WEB_DIR = Path(__file__).resolve().parents[2]

LOOPBACK = ("127.0.0.1", "::1", "localhost")
# Names of the fake services the tests may point the server at (--test-endpoints, only with --dev-user).
TEST_ENDPOINT_NAMES = ("github", "makerworld", "printables", "printablesFiles", "bambu", "images", "paypal")


@dataclass(frozen=True)
class Config:
    state_dir: Path
    cache_dir: Path
    static_dir: Path = WEB_DIR / "static"
    live_dir: Path = WEB_DIR / "live"
    host: str = "127.0.0.1"
    port: int = 8095
    public_origin: str = "https://netzpi.taild99820.ts.net"
    allowed_logins: tuple[str, ...] = ()
    max_upload_bytes: int = 512 * 1024 * 1024
    rss_limit_mb: int = 150
    # Local tests only: stands in for the Tailscale-User-Login header and allows http://127.0.0.1 origins.
    dev_user: str | None = None
    # Local tests only: printers (simulators) on 127.0.0.1.
    allow_loopback_printers: bool = False
    # First start without printers.json: "<model>:<kind>:<host>", e.g. "snapmakerU1:moonraker:192.168.68.57".
    seed: str | None = None
    # --- 0.2 (API.md 13.6) ---
    library_mb: int = 2048
    viewer_host: str = "127.0.0.1"
    viewer_port: int = 8096
    viewer_origin: str = "https://netzpi.taild99820.ts.net:8443"
    spool_dir: Path = Path("/var/spool/netzpi-meldungen")
    funnel_state: Path = Path("/run/makerslice-funnel/state")
    cloud_repo: str = "fxkoch/3D-PrinterApp"
    # Gastzugang (guest/): own listener on 127.0.0.1, published by the root helper on Funnel HTTPS 10000.
    guest_port: int = 8097
    guest_funnel_state: Path = Path("/run/makerslice-guest-funnel/state")
    # For netzpi's Funnel-Wache: {"v":1,"aktive_zugaenge":n,"zeit":t}, 0644, every TICK and on every change.
    # None (default, local tests) = not written.
    zugang_status: Path | None = None
    # Day-ahead spot prices DE-LU from api.energy-charts.info (power.py, API.md 23.1). On in operation (load()),
    # off by default so tests never reach the internet – and always off with dev_user or test_endpoints (ui_e2e and
    # local dev servers never call the real service).
    power_prices: bool = False
    # Only with dev_user: base URLs of fake services, {"github": "http://127.0.0.1:28700", …}.
    test_endpoints: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.host not in LOOPBACK:
            raise ValueError("Der Dienst lauscht nur auf 127.0.0.1 (tailscale serve leitet weiter).")
        if self.viewer_host not in LOOPBACK:
            raise ValueError("Der Zuschauer-Listener lauscht nur auf 127.0.0.1 (tailscale funnel leitet weiter).")
        if self.viewer_port == self.port:
            raise ValueError("Hub und Zuschauer-Listener brauchen verschiedene Ports.")
        parts = urlsplit(self.public_origin)
        if parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/"):
            raise ValueError("MAKERSLICE_PUBLIC_ORIGIN muss https://<name> sein.")
        vparts = urlsplit(self.viewer_origin)
        if vparts.scheme != "https" or not vparts.hostname or vparts.path not in ("", "/"):
            raise ValueError("MAKERSLICE_VIEWER_ORIGIN muss https://<name>:<port> sein.")
        unknown = set(self.test_endpoints) - set(TEST_ENDPOINT_NAMES)
        if unknown:
            raise ValueError(f"Unbekannte Test-Endpunkte: {', '.join(sorted(unknown))}")
        if self.power_prices and (self.dev_user is not None or self.test_endpoints):
            # local tests and dev servers: never api.energy-charts.info, whatever the environment says
            object.__setattr__(self, "power_prices", False)
        if self.test_endpoints and self.dev_user is None:
            # Never in operation: the endpoints would redirect GitHub/Bambu traffic (and tokens) elsewhere.
            object.__setattr__(self, "test_endpoints", {})

    @property
    def dev(self) -> bool:
        return self.dev_user is not None

    @property
    def public_host(self) -> str:
        return urlsplit(self.public_origin).netloc

    @property
    def allowed_hosts(self) -> frozenset[str]:
        local = {f"127.0.0.1:{self.port}", f"localhost:{self.port}", f"[::1]:{self.port}"}
        return frozenset({self.public_host, *local})

    @property
    def allowed_origins(self) -> frozenset[str]:
        origins = {self.public_origin.rstrip("/")}
        if self.dev:
            origins |= {f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"}
        return frozenset(origins)

    @property
    def viewer_hosts(self) -> frozenset[str]:
        """Host headers the viewer listener answers to (API.md 17.3)."""
        netloc = urlsplit(self.viewer_origin).netloc
        name = urlsplit(self.viewer_origin).hostname or ""
        return frozenset({netloc, name, f"127.0.0.1:{self.viewer_port}", f"localhost:{self.viewer_port}"})

    @property
    def upload_dir(self) -> Path:
        return self.cache_dir / "uploads"

    @property
    def library_dir(self) -> Path:
        return self.state_dir / "library"

    @property
    def library_bytes(self) -> int:
        return self.library_mb * 1024 * 1024

    @property
    def funnel_wanted(self) -> Path:
        return self.state_dir / "funnel" / "wanted"


def _env_int(env: dict, key: str, default: int) -> int:
    value = env.get(key)
    return int(value) if value else default


def _listen(value: str, default_port: int) -> tuple[str, int]:
    host, _, port = value.rpartition(":")
    return host.strip("[]") or "127.0.0.1", int(port or default_port)


def load(argv: list[str] | None = None, env: dict | None = None) -> Config:
    env = dict(os.environ if env is None else env)
    ap = argparse.ArgumentParser(prog="makerslice-web", description="MakerSlice Web – Drucker-Zentrale auf netzpi")
    ap.add_argument("--listen", default=env.get("MAKERSLICE_LISTEN", "127.0.0.1:8095"), help="Adresse:Port (nur Loopback)")
    # systemd sets STATE_DIRECTORY / CACHE_DIRECTORY from StateDirectory= / CacheDirectory=.
    ap.add_argument("--state-dir", default=env.get("MAKERSLICE_STATE_DIR") or env.get("STATE_DIRECTORY"))
    ap.add_argument("--cache-dir", default=env.get("MAKERSLICE_CACHE_DIR") or env.get("CACHE_DIRECTORY"))
    ap.add_argument("--static-dir", default=env.get("MAKERSLICE_STATIC_DIR", str(WEB_DIR / "static")))
    ap.add_argument("--live-dir", default=env.get("MAKERSLICE_LIVE_DIR", str(WEB_DIR / "live")))
    ap.add_argument("--public-origin", default=env.get("MAKERSLICE_PUBLIC_ORIGIN", "https://netzpi.taild99820.ts.net"))
    ap.add_argument("--allowed-logins", default=env.get("MAKERSLICE_ALLOWED_LOGINS", ""),
                    help="Komma-getrennte Tailscale-Logins; leer = alle im Tailnet")
    ap.add_argument("--max-upload-mb", type=int, default=_env_int(env, "MAKERSLICE_MAX_UPLOAD_MB", 512))
    ap.add_argument("--rss-limit-mb", type=int, default=_env_int(env, "MAKERSLICE_RSS_LIMIT_MB", 150))
    ap.add_argument("--seed", default=env.get("MAKERSLICE_SEED"))
    ap.add_argument("--library-mb", type=int, default=_env_int(env, "MAKERSLICE_LIBRARY_MB", 2048))
    ap.add_argument("--viewer-listen", default=env.get("MAKERSLICE_VIEWER_LISTEN", "127.0.0.1:8096"))
    ap.add_argument("--viewer-origin", default=env.get("MAKERSLICE_VIEWER_ORIGIN", "https://netzpi.taild99820.ts.net:8443"))
    ap.add_argument("--spool-dir", default=env.get("MAKERSLICE_SPOOL_DIR", "/var/spool/netzpi-meldungen"))
    ap.add_argument("--funnel-state", default=env.get("MAKERSLICE_FUNNEL_STATE", "/run/makerslice-funnel/state"))
    ap.add_argument("--cloud-repo", default=env.get("MAKERSLICE_CLOUD_REPO", "fxkoch/3D-PrinterApp"))
    ap.add_argument("--guest-port", type=int, default=_env_int(env, "MAKERSLICE_GUEST_PORT", 8097))
    ap.add_argument("--guest-funnel-state", default=env.get("MAKERSLICE_GUEST_FUNNEL_STATE", "/run/makerslice-guest-funnel/state"))
    ap.add_argument("--zugang-status", default=env.get("MAKERSLICE_ZUGANG_STATUS", ""))
    ap.add_argument("--power-prices", default=env.get("MAKERSLICE_POWER_PRICES", "1"),
                    help="Börsenstrompreise (Energy-Charts) abrufen: 1 = ja, 0 = nein (mit --dev-user immer aus)")
    ap.add_argument("--dev-user", default=None, help="NUR lokale Tests: Login, wenn der Tailscale-Kopf fehlt")
    ap.add_argument("--allow-loopback-printers", action="store_true", help="NUR lokale Tests: Simulatoren auf 127.0.0.1")
    ap.add_argument("--test-endpoints", default=None, help="NUR mit --dev-user: JSON mit Basis-URLs der Attrappen")
    a = ap.parse_args(argv)

    if not a.state_dir or not a.cache_dir:
        ap.error("--state-dir und --cache-dir fehlen (unter systemd kommen sie aus StateDirectory=/CacheDirectory=).")
    try:
        host, port = _listen(a.listen, 8095)
        vhost, vport = _listen(a.viewer_listen, 8096)
        endpoints = json.loads(a.test_endpoints) if a.test_endpoints else {}
        if not isinstance(endpoints, dict) or not all(isinstance(v, str) for v in endpoints.values()):
            raise ValueError("--test-endpoints muss ein JSON-Objekt mit Texten sein.")
        if endpoints and not a.dev_user:
            raise ValueError("--test-endpoints nur zusammen mit --dev-user.")
        return Config(
            state_dir=Path(a.state_dir), cache_dir=Path(a.cache_dir), static_dir=Path(a.static_dir),
            live_dir=Path(a.live_dir), host=host, port=port, public_origin=a.public_origin,
            allowed_logins=tuple(x.strip() for x in a.allowed_logins.split(",") if x.strip()),
            max_upload_bytes=a.max_upload_mb * 1024 * 1024, rss_limit_mb=a.rss_limit_mb, seed=a.seed or None,
            dev_user=a.dev_user, allow_loopback_printers=a.allow_loopback_printers,
            library_mb=a.library_mb, viewer_host=vhost, viewer_port=vport, viewer_origin=a.viewer_origin,
            spool_dir=Path(a.spool_dir), funnel_state=Path(a.funnel_state), cloud_repo=a.cloud_repo,
            guest_port=a.guest_port, guest_funnel_state=Path(a.guest_funnel_state),
            zugang_status=Path(a.zugang_status) if a.zugang_status else None,
            power_prices=str(a.power_prices).strip().lower() not in ("0", "", "no", "nein", "false", "off"),
            test_endpoints=endpoints,
        )
    except ValueError as e:
        ap.error(str(e))
        raise  # unreachable; ap.error exits
