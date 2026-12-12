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
