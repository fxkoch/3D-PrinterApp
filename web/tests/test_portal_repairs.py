"""Two repairs of 18.12.2026: a MakerWorld project whose settings Orca refuses (tools/cloudslice/orca_slice.py pulls the
values into range and slices again), and Printables' browser check on downloads (a clear message instead of "no link").
No printer, no network, no OrcaSlicer."""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import support  # noqa: F401 – import path

sys.path.insert(0, str(support.REPO / "tools" / "cloudslice"))
import orca_slice  # noqa: E402

from makerslice_web.discover import printables  # noqa: E402
from makerslice_web.discover.common import PortalFailed  # noqa: E402

ORCA_LOG = """warning: model.3mf: value "enabled" for ensure_vertical_shell_thickness is not valid, using "ensure_all" instead
Param values in 3mf/config error:
raft_first_layer_expansion: -1 not in range [0, 3.40282e+38]
top_surface_line_width: 250% not in range [0, 200]
run found error, exit"""


class RangeFix(unittest.TestCase):
    def test_reads_the_refused_keys(self):
        bad = orca_slice.out_of_range(ORCA_LOG)
        self.assertEqual(set(bad), {"raft_first_layer_expansion", "top_surface_line_width"})
        self.assertEqual(bad["raft_first_layer_expansion"][0], 0.0)
        self.assertEqual(orca_slice.out_of_range("all fine"), {})

    def test_clamps_numbers_and_percent_and_leaves_the_rest(self):
        self.assertEqual(orca_slice.clamp_text("-1", 0, 1e38), "0")
        self.assertEqual(orca_slice.clamp_text("250%", 0, 200), "200%")
        self.assertEqual(orca_slice.clamp_text("0.5", 0, 3), "0.5")
        self.assertEqual(orca_slice.clamp_text("nil", 0, 3), "nil")

    def test_writes_a_fixed_copy_of_the_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "model.3mf", Path(tmp) / "model_orca.3mf"
            settings = {"raft_first_layer_expansion": "-1", "top_surface_line_width": ["250%", "100%"], "layer_height": "0.2"}
            objects = '<config><object id="1"><metadata key="raft_first_layer_expansion" value="-1"/></object></config>'
            with zipfile.ZipFile(src, "w") as z:
                z.writestr("3D/3dmodel.model", "<model/>")
                z.writestr("Metadata/project_settings.config", json.dumps(settings))
                z.writestr("Metadata/model_settings.config", objects)
            changed = orca_slice.fix_project_ranges(src, orca_slice.out_of_range(ORCA_LOG), dst)
            self.assertEqual(sorted(changed), ["raft_first_layer_expansion", "top_surface_line_width"])
            with zipfile.ZipFile(dst) as z:
                cfg = json.loads(z.read("Metadata/project_settings.config"))
                self.assertEqual(cfg["raft_first_layer_expansion"], "0")
                self.assertEqual(cfg["top_surface_line_width"], ["200%", "100%"])
                self.assertEqual(cfg["layer_height"], "0.2")
                self.assertIn('value="0"', z.read("Metadata/model_settings.config").decode())
                self.assertEqual(z.read("3D/3dmodel.model"), b"<model/>")


class PrintablesBrowserCheck(unittest.TestCase):
    def link(self, answer):
        with mock.patch.object(printables, "_post", mock.AsyncMock(return_value={"getDownloadLink": answer})):
            return asyncio.run(printables.download_link(None, "5183024", "1245941", "stl"))

    def test_browser_check_says_what_to_do(self):
        answer = {"ok": False, "errors": [{"field": "non_field_error", "messages": ["turnstile_verification_failed"]}],
                  "output": None}
        with self.assertRaises(PortalFailed) as e:
            self.link(answer)
        self.assertIn("selbst herunterladen", str(e.exception))

    def test_other_failures_and_success_unchanged(self):
        with self.assertRaises(PortalFailed) as e:
            self.link({"ok": False, "errors": [], "output": None})
        self.assertIn("keinen Download-Link", str(e.exception))
        self.assertEqual(self.link({"ok": True, "output": {"link": "https://files.printables.com/x.stl"}}),
                         "https://files.printables.com/x.stl")


if __name__ == "__main__":
    unittest.main()
