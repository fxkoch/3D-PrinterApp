import tempfile
import unittest
from pathlib import Path

from makerslice_web import speedlock

GCODE = """; HEADER_BLOCK_START
;TYPE:Custom
PRINT_START
T2
;LAYER_CHANGE
;Z:0.2
G1 Z.2 F600
;TYPE:Outer wall
G1 X1 Y1 E.1 F1500
T3
;TYPE:Bottom surface
G1 X2 Y2 E.1 F1500
;LAYER_CHANGE
;Z:0.4
G1 Z.4 F600
;TYPE:Inner wall
G1 X3 Y3 E.1 F6000
;TYPE:Sparse infill
G1 X3 Y4 E.1 F9000
;TYPE:Top surface
G1 X4 Y4 E.1 F4800
G1 X40 Y40 F30000
G1 X41 Y40 E.1 F4800
;TYPE:Ironing
M106 S255
G1 X5 Y5 E.01 F1200
M106 P2 S0
;TYPE:Sparse infill
G1 X6 Y6 E.1
;TYPE:Top surface
G1 X7 Y7 E.1 F4800
;LAYER_CHANGE
;Z:0.6
G1 X8 Y8 E.1
;TYPE:Custom
PRINT_END
; EXECUTABLE_BLOCK_END
; CONFIG_BLOCK_START
; top_surface_speed = 80
"""


class SpeedlockTests(unittest.TestCase):
    def run_on(self, text):
        d = Path(tempfile.mkdtemp())
        p = d / "a.gcode"
        p.write_text(text)
        n = speedlock.apply(p)
        return n, p.read_text()

    def test_first_layer_top_and_ironing_are_wrapped(self):
        n, out = self.run_on(GCODE)
        lines = out.splitlines()
        self.assertEqual(n, 5)      # layer 1 before/after the head change, top+ironing (split by a travel), last top
        # visible walls too: the outer wall of layer 1 is part of the first layer section
        self.assertEqual(speedlock.PROTECTED >= {"Outer wall", "Bridge", "Top surface", "Ironing"}, True)
        self.assertEqual(out.count("SAVE_GCODE_STATE NAME=MS_FIX"), out.count("RESTORE_GCODE_STATE NAME=MS_FIX"))
        # a head change always runs at the printer's tempo: closed before T3, opened again at the next feature
        i = lines.index("T3")
        self.assertEqual(lines[i - 2:i], ["RESTORE_GCODE_STATE NAME=MS_FIX", "G1 F1500"])
        self.assertEqual(lines[i + 1:i + 4], [";TYPE:Bottom surface", "SAVE_GCODE_STATE NAME=MS_FIX", "M220 S101"])
        # layer 2: inner wall and infill unprotected, top surface + ironing one section, closed before the infill
        j = lines.index(";TYPE:Top surface")
        self.assertNotIn("MS_FIX", "\n".join(lines[lines.index(";TYPE:Inner wall"):j]))
        self.assertEqual(lines[j + 1:j + 3], ["SAVE_GCODE_STATE NAME=MS_FIX", "M220 S101"])
        k = lines.index(";TYPE:Sparse infill", j)
        self.assertEqual(lines[k - 4], "RESTORE_GCODE_STATE NAME=MS_FIX")
        self.assertNotIn("M220", "\n".join(lines[k:k + 3]))
        # closed at the layer change, the travel and the end G-code are not protected
        m = len(lines) - 1 - lines[::-1].index(";LAYER_CHANGE")
        self.assertEqual(lines[m - 2:m], ["RESTORE_GCODE_STATE NAME=MS_FIX", "G1 F4800"])
        self.assertNotIn("MS_FIX", "\n".join(lines[m:]))

    def test_travel_inside_a_section_follows_the_printer(self):
        _, out = self.run_on(GCODE)
        lines = out.splitlines()
        i = lines.index("G1 X40 Y40 F30000")
        self.assertEqual(lines[i - 2:i], ["RESTORE_GCODE_STATE NAME=MS_FIX", "G1 F4800"])
        self.assertEqual(lines[i + 1:i + 3], ["SAVE_GCODE_STATE NAME=MS_FIX", "M220 S101"])

    def test_fan_commands_inside_a_section_survive_the_restore(self):
        # the U1's RESTORE_GCODE_STATE also restores the fans saved at the start of the section
        _, out = self.run_on(GCODE)
        lines = out.splitlines()
        k = lines.index(";TYPE:Sparse infill", lines.index(";TYPE:Ironing"))
        self.assertEqual(lines[k - 4:k], ["RESTORE_GCODE_STATE NAME=MS_FIX", "M106 S255", "M106 P2 S0", "G1 F1200"])

    def test_second_run_and_foreign_files_change_nothing(self):
        d = Path(tempfile.mkdtemp())
        p = d / "a.gcode"
        p.write_text(GCODE)
        speedlock.apply(p)
        once = p.read_text()
        self.assertEqual(speedlock.apply(p), 0)
        self.assertEqual(p.read_text(), once)
        n, out = self.run_on("G28\nG1 X1 Y1 F3000\nM104 S0\n")
        self.assertEqual((n, out), (0, "G28\nG1 X1 Y1 F3000\nM104 S0\n"))


if __name__ == "__main__":
    unittest.main()
