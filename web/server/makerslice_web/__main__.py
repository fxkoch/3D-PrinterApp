"""Entry point: `python3 -I -B -u web/server/run.py --state-dir … --cache-dir … [--dev-user …]`."""
from __future__ import annotations

import logging
import sys

from aiohttp import web

from . import VERSION, config
from .app import create_app

log = logging.getLogger("makerslice")


def main(argv: list[str] | None = None) -> int:
    cfg = config.load(argv)
    # Journal only (systemd adds time stamps); no log files of our own. Access logs would flood the journal
    # (camera pictures every second), so only warnings and errors from aiohttp.
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiohttp").setLevel(logging.WARNING)
    if cfg.dev:
        log.warning("Entwicklungsmodus: Login „%s“ ohne Tailscale – nur für lokale Tests", cfg.dev_user)
    app = create_app(cfg)
    log.info("MakerSlice Web %s auf http://%s:%d", VERSION, cfg.host, cfg.port)
    web.run_app(app, host=cfg.host, port=cfg.port, access_log=None, print=None, shutdown_timeout=5)
    return 0


if __name__ == "__main__":
    sys.exit(main())
