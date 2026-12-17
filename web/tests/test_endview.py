import tempfile
import unittest
from pathlib import Path

from makerslice_web import endview

HEAD = "; HEADER_BLOCK_START\n; total layer number: 53\n; max_z_height: {z}\n; HEADER_BLOCK_END\n"
BODY = ("PRINT_START\n;LAYER_CHANGE\n;Z:10.6\nG1 Z10.6 F600\nG1 X1 Y1 E.1 F1500\n;TYPE:Custom\n; max_layer_z 10.6\n"
        "{end}TIMELAPSE_STOP\nM73 P100 R0\n; EXECUTABLE_BLOCK_END\n; CONFIG_BLOCK_START\n"
        "; machine_end_gcode = G91\\nG1 Z1\\nPRINT_END\\nTIMELAPSE_STOP\n; CONFIG_BLOCK_END\n")


class EndView(unittest.TestCase):
    def run_on(self, text: str) -> tuple[bool, str]:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.gcode"
            p.write_text(text, encoding="utf-8", newline="")
            changed = endview.apply(p)
            self.assertEqual([f.name for f in Path(d).iterdir()], ["a.gcode"])     # no temp file left behind
            return changed, p.read_bytes().decode("utf-8")          # as written, line ends included

    def test_the_bed_goes_down_30_mm_instead_of_to_200(self):
        src = HEAD.format(z="10.60") + BODY.format(end="PRINT_END\n")
        changed, out = self.run_on(src)
        self.assertTrue(changed)
        block = "G91\nG1 Z25 F600\nG90\nG92 Z200\nPRINT_END\nTIMELAPSE_STOP\n"
        self.assertIn(block, out)
        self.assertEqual(out.count("G92 Z200"), 1)
        # everything else is untouched, the comment with the profile's end G-code too
        lines = [ln for ln in out.splitlines(keepends=True) if ln not in endview.BLOCK.splitlines(keepends=True)]
        self.assertEqual("".join(lines), src)
        # the pretended height lies in the macro's "5 mm further" branch (Z 195…265) and the bed stays in its travel
        self.assertTrue(195 <= endview.PRETEND_Z < 265)
        self.assertLess(endview.MAX_Z + endview.LOWER + endview.MACRO_STEP, 195)

    def test_a_second_run_changes_nothing(self):
        _, once = self.run_on(HEAD.format(z="10.60") + BODY.format(end="PRINT_END\n"))
        changed, twice = self.run_on(once)
        self.assertFalse(changed)
        self.assertEqual(twice, once)

    def test_tall_prints_and_foreign_files_keep_their_ending(self):
        for name, text in (
            ("taller than the rule's limit", HEAD.format(z="170.00") + BODY.format(end="PRINT_END\n")),
            ("no print height in the header", "; other slicer\n" + BODY.format(end="PRINT_END\n")),
            ("no PRINT_END line", HEAD.format(z="10.60") + BODY.format(end="END_PRINT\n")),
            ("two PRINT_END lines", HEAD.format(z="10.60") + BODY.format(end="PRINT_END\nPRINT_END\n")),
            ("height not a number", HEAD.format(z="hoch") + BODY.format(end="PRINT_END\n")),
        ):
            with self.subTest(name):
                changed, out = self.run_on(text)
                self.assertFalse(changed)
                self.assertEqual(out, text)

    def test_windows_line_ends_survive(self):
        src = (HEAD.format(z="4.00") + BODY.format(end="PRINT_END\n")).replace("\n", "\r\n")
        changed, out = self.run_on(src)
        self.assertTrue(changed)
        self.assertIn("G92 Z200\nPRINT_END\r\n", out)
        self.assertEqual(out.replace(endview.BLOCK, ""), src)


if __name__ == "__main__":
    unittest.main()
