"""Part C – Slicen in der Cloud (API.md 16): the real OrcaSlicer on GitHub Actions like the app's CloudSliceClient;
settings with the token's expiry date, one job at a time, the result lands in the library (source „cloud“)."""
from __future__ import annotations

import asyncio
import contextlib

from aiohttp import web

from . import orcajob
from .github import CloudSettings
from .jobs import SliceManager

CLOUD = web.AppKey("cloud", CloudSettings)
SLICES = web.AppKey("slices", SliceManager)
WARN_CHECK = 6 * 3600.0


def setup(app: web.Application) -> None:
    from . import routes
    routes.setup(app)


async def _warn_loop(settings: CloudSettings) -> None:
    """≤ 7 days left on the token: one log entry a day (API.md 16.2)."""
    while True:
        try:
            settings.daily_warning()
        except OSError:
            pass
        await asyncio.sleep(WARN_CHECK)


async def service(app: web.Application):
    from ..app import CONFIG, EVENTS
    from ..eventlog import EVENTLOG
    from ..features import OUTBOUND, VAULT
    from ..library import LIBRARY
    cfg = app[CONFIG]
    settings = CloudSettings(cfg.state_dir, app[VAULT], cfg.cloud_repo, app[EVENTLOG])
    slices = SliceManager(app[LIBRARY], settings, app[OUTBOUND], app[EVENTLOG], app[EVENTS].broadcast,
                          cfg.cache_dir / "cloud", cfg.state_dir)
    slices.restore()
    from ..hub import HUB
    slices.spools = app[HUB].spools if HUB in app else None     # prices per head → cost of each result
    slices.costs = app[HUB].costs if HUB in app else None       # electricity, machine and calculation of each result
    app[CLOUD], app[SLICES] = settings, slices
    tasks = [asyncio.create_task(slices.tick()), asyncio.create_task(_warn_loop(settings))]
    yield
    for t in tasks:
        t.cancel()
    for t in tasks:
        with contextlib.suppress(asyncio.CancelledError):
            await t
    await slices.close()


def session(app: web.Application) -> dict:
    return orcajob.session_block()


def snapshot(app: web.Application) -> dict:
    return {"sliceJobs": app[SLICES].list_json()}
