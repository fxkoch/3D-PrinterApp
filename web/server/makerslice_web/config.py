"""Settings: environment (systemd unit) first, command line overrides. See README.md, "Einstellungen"."""
from __future__ import annotations

import argparse
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

# web/ in the repository, /opt/makerslice-web on the Pi (server/makerslice_web/config.py -> parents[2]).
WEB_DIR = Path(__file__).resolve().parents[2]

LOOPBACK = ("127.0.0.1", "::1", "localhost")


@dataclass(frozen=True)
class Config:
    state_dir: Path
    cache_dir: Path
    static_dir: Path = WEB_DIR / "static"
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

    def __post_init__(self) -> None:
        if self.host not in LOOPBACK:
            raise ValueError("Der Dienst lauscht nur auf 127.0.0.1 (tailscale serve leitet weiter).")
        parts = urlsplit(self.public_origin)
        if parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/"):
            raise ValueError("MAKERSLICE_PUBLIC_ORIGIN muss https://<name> sein.")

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
    def upload_dir(self) -> Path:
        return self.cache_dir / "uploads"


def _env_int(env: dict, key: str, default: int) -> int:
    value = env.get(key)
    return int(value) if value else default


def load(argv: list[str] | None = None, env: dict | None = None) -> Config:
    env = dict(os.environ if env is None else env)
    ap = argparse.ArgumentParser(prog="makerslice-web", description="MakerSlice Web – Drucker-Zentrale auf netzpi")
    ap.add_argument("--listen", default=env.get("MAKERSLICE_LISTEN", "127.0.0.1:8095"), help="Adresse:Port (nur Loopback)")
    # systemd sets STATE_DIRECTORY / CACHE_DIRECTORY from StateDirectory= / CacheDirectory=.
    ap.add_argument("--state-dir", default=env.get("MAKERSLICE_STATE_DIR") or env.get("STATE_DIRECTORY"))
    ap.add_argument("--cache-dir", default=env.get("MAKERSLICE_CACHE_DIR") or env.get("CACHE_DIRECTORY"))
    ap.add_argument("--static-dir", default=env.get("MAKERSLICE_STATIC_DIR", str(WEB_DIR / "static")))
    ap.add_argument("--public-origin", default=env.get("MAKERSLICE_PUBLIC_ORIGIN", "https://netzpi.taild99820.ts.net"))
    ap.add_argument("--allowed-logins", default=env.get("MAKERSLICE_ALLOWED_LOGINS", ""),
                    help="Komma-getrennte Tailscale-Logins; leer = alle im Tailnet")
    ap.add_argument("--max-upload-mb", type=int, default=_env_int(env, "MAKERSLICE_MAX_UPLOAD_MB", 512))
    ap.add_argument("--rss-limit-mb", type=int, default=_env_int(env, "MAKERSLICE_RSS_LIMIT_MB", 150))
    ap.add_argument("--seed", default=env.get("MAKERSLICE_SEED"))
    ap.add_argument("--dev-user", default=None, help="NUR lokale Tests: Login, wenn der Tailscale-Kopf fehlt")
    ap.add_argument("--allow-loopback-printers", action="store_true", help="NUR lokale Tests: Simulatoren auf 127.0.0.1")
    a = ap.parse_args(argv)

    if not a.state_dir or not a.cache_dir:
        ap.error("--state-dir und --cache-dir fehlen (unter systemd kommen sie aus StateDirectory=/CacheDirectory=).")
    host, _, port = a.listen.rpartition(":")
    try:
        return Config(
            state_dir=Path(a.state_dir), cache_dir=Path(a.cache_dir), static_dir=Path(a.static_dir),
            host=host.strip("[]") or "127.0.0.1", port=int(port), public_origin=a.public_origin,
            allowed_logins=tuple(x.strip() for x in a.allowed_logins.split(",") if x.strip()),
            max_upload_bytes=a.max_upload_mb * 1024 * 1024, rss_limit_mb=a.rss_limit_mb, seed=a.seed or None,
            dev_user=a.dev_user, allow_loopback_printers=a.allow_loopback_printers,
        )
    except ValueError as e:
        ap.error(str(e))
        raise  # unreachable; ap.error exits
