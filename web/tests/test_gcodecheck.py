import unittest

from makerslice_web.gcodecheck import objects, stacked


def define(name, x, y, w=20):
    return (f"EXCLUDE_OBJECT_DEFINE NAME={name} CENTER={x},{y} "
            f"POLYGON=[[{x - w / 2},{y - w / 2}],[{x + w / 2},{y - w / 2}],[{x + w / 2},{y + w / 2}],[{x - w / 2},{y + w / 2}]]")


class StackedTests(unittest.TestCase):
    def test_inlays_arranged_onto_one_spot(self):
        # 2026-12-12: glow lettering of several key rings on one spot, the bodies spread over the plate
        lines = [define("Lu_Glow_id_0_copy_0", 247, 245, 18), define("Lu_Glow_id_2_copy_0", 248.6, 245, 18),
                 define("Lu_Glow_id_4_copy_0", 248.6, 245, 18), define("Lu_Body_id_1_copy_0", 247, 245, 28),
                 define("Lu_Body_id_3_copy_0", 120, 60, 28)]
        w = stacked(objects(lines))
        self.assertEqual(len(w), 1, "one warning per spot")
        self.assertIn("3 Objekte liegen übereinander", w[0])

    def test_inlay_over_its_own_body_is_fine(self):
        lines = [define("Spinner_Glow_id_18_copy_0", 228, 113, 46), define("Spinner_Body_id_19_copy_0", 228, 113, 50),
                 define("Spinner_Glow_id_20_copy_0", 170, 113, 46), define("Spinner_Body_id_21_copy_0", 170, 113, 50)]
        self.assertEqual(stacked(objects(lines)), [])

    def test_dense_plate_with_small_gaps_is_fine(self):
        lines = [define(f"Anh_{k}_id_{k}_copy_0", 20 + 31 * (k % 8), 20 + 33 * (k // 8), 28) for k in range(60)]
        self.assertEqual(stacked(objects(lines)), [])


def box(name, x0, x1, y0, y1):
    return f"EXCLUDE_OBJECT_DEFINE NAME={name} CENTER={(x0 + x1) / 2},{(y0 + y1) / 2} POLYGON=[[{x0},{y0}],[{x1},{y0}],[{x1},{y1}],[{x0},{y1}]]"


class AroundIsNotOnTop(unittest.TestCase):
    # 17.12.2026: a 0.84 mm wind-shield frame around two puzzle pieces (the real outlines of that plate)
    PLATE = [box("ITM_K1_vorn_rechts_im_Rahmen_id_4_copy_0", 174.7, 215.4, 8.2, 39.8),
             box("TELIX_N2_vorn_rechts_im_Rahmen_id_5_copy_0", 219.2, 248.8, 8.2, 39.8),
             box("Windschutz_vorn_rechts_im_Rahmen_id_6_copy_0", 171.3, 252.1, 4.9, 43.2)]

    def test_a_frame_around_parts_lying_side_by_side_is_no_pile(self):
        self.assertEqual(stacked(objects(self.PLATE)), [])
        # also with any other name: what counts is that the enclosed parts do not lie on each other
        other = [line.replace("Windschutz", "Bilderrahmen") for line in self.PLATE]
        self.assertEqual(stacked(objects(other)), [])

    def test_a_real_pile_inside_a_frame_is_still_found(self):
        pile = self.PLATE + [box("TELIX_N2_vorn_rechts_im_Rahmen_id_7_copy_0", 219.2, 248.8, 8.2, 39.8)]
        w = stacked(objects(pile))
        self.assertEqual(len(w), 1)
        self.assertIn("2 Objekte liegen übereinander", w[0])
        three = self.PLATE[:2] + [box("Schrift_A_id_8_copy_0", 176, 214, 10, 38), box("Schrift_B_id_9_copy_0", 177, 215, 9, 39)]
        self.assertIn("3 Objekte liegen übereinander", stacked(objects(three))[0])

    def test_the_wind_shield_is_no_piece_and_no_body(self):
        from makerslice_web.gcodecheck import is_helper, parts
        self.assertEqual(parts(objects(self.PLATE)), 2, "two puzzle pieces come off the plate")
        for name in ("Windschutz_vorn", "wind-shield 2", "Draft Shield", "draft_shield_id_1_copy_0", "wipe_tower"):
            self.assertTrue(is_helper(name), name)
        for name in ("Bilderrahmen", "Windrad", "Schutzkappe"):
            self.assertFalse(is_helper(name), name)
