"""'Druck fertig' uses the picture from the last layer, not one of the lowered bed."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

import support  # noqa: F401 – import path

from makerslice_web.alerts import Alerts


class FakeHub:
    def __init__(self):
        self.frame = b"\xff\xd8last-layer"

    async def capture_picture(self, pid, timeout=12.0):
        return self.frame


class EndPictureTests(unittest.IsolatedAsyncioTestCase):
    async def test_finished_alert_uses_last_layer_picture(self):
        with tempfile.TemporaryDirectory() as d:
            hub = FakeHub()
            spool = NS(available=False)
            a = Alerts(Path(d), Path(d) / "w", spool, hub, NS(add=lambda *x, **k: None))
            rt = NS(conn=NS(id="p1", name="U1"), last_command=None, offline_since=None,
                    status=NS(state="printing", totalLayers=100, currentLayer=99, progress=0.99))
            a._grab_end_picture(rt)
            await asyncio.gather(*a.tasks)
            hub.frame = b"\xff\xd8empty-chamber"
            self.assertEqual(await a._picture("p1", "finished"), b"\xff\xd8last-layer")
            self.assertEqual(await a._picture("p1", "finished"), b"\xff\xd8empty-chamber", "used once")
            rt.status.currentLayer, rt.status.progress = 10, 0.1
            a._grab_end_picture(rt)
            self.assertFalse(a.tasks, "no pictures before the end")


if __name__ == "__main__":
    unittest.main()
