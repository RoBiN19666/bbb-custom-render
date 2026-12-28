import sys
import types
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "renderers"))
try:
    import cairosvg  # noqa: F401
except ModuleNotFoundError:
    sys.modules.setdefault("cairosvg", types.ModuleType("cairosvg"))
import render_screenshare_pilot


class ParticipantPanelPlanTests(unittest.TestCase):
    def test_avatar_only_tiles_are_small_and_dense(self):
        plan = render_screenshare_pilot.participant_panel_plan(
            0, 20, 390, 424,
        )
        self.assertEqual(plan["webcam_count"], 0)
        self.assertEqual(plan["avatar_count"], 11)
        self.assertEqual(plan["overflow_count"], 9)
        self.assertEqual(plan["avatar_rows"], 4)
        self.assertAlmostEqual(plan["avatar_height"], 78.0)

    def test_one_webcam_uses_one_of_two_columns(self):
        plan = render_screenshare_pilot.participant_panel_plan(
            1, 19, 390, 424,
        )
        self.assertEqual(plan["webcam_count"], 1)
        self.assertEqual(plan["webcam_cols"], 2)
        self.assertAlmostEqual(plan["webcam_width"], 190.0)
        self.assertAlmostEqual(plan["webcam_height"], 160.0)
        self.assertGreater(plan["webcam_width"], plan["avatar_width"])
        self.assertGreater(plan["webcam_height"], plan["avatar_height"])
        self.assertEqual(plan["avatar_count"], 8)
        self.assertEqual(plan["overflow_count"], 11)

    def test_several_webcams_use_two_columns(self):
        plan = render_screenshare_pilot.participant_panel_plan(
            2, 18, 390, 424,
        )
        self.assertEqual(plan["webcam_cols"], 2)
        self.assertEqual(plan["webcam_rows"], 1)
        self.assertAlmostEqual(plan["webcam_width"], 190.0)
        self.assertAlmostEqual(plan["webcam_height"], 160.0)
        self.assertEqual(plan["avatar_count"], 8)
        self.assertGreater(plan["webcam_height"], plan["avatar_height"])

    def test_four_webcams_leave_a_row_for_avatars(self):
        plan = render_screenshare_pilot.participant_panel_plan(
            4, 16, 390, 424,
        )
        self.assertEqual(plan["webcam_count"], 4)
        self.assertEqual(plan["webcam_rows"], 2)
        self.assertAlmostEqual(plan["webcam_height"], 163.0)
        self.assertEqual(plan["avatar_rows"], 1)
        self.assertEqual(plan["avatar_count"], 2)
        self.assertEqual(plan["overflow_count"], 14)

    def test_extra_webcams_collapse_into_overflow(self):
        plan = render_screenshare_pilot.participant_panel_plan(
            5, 15, 390, 424,
        )
        self.assertEqual(plan["webcam_count"], 4)
        self.assertTrue(plan["overflow"])
        self.assertEqual(plan["overflow_count"], 14)

    def test_poll_sized_panel_keeps_two_avatar_rows(self):
        plan = render_screenshare_pilot.participant_panel_plan(
            1, 19, 390, 324,
        )
        self.assertEqual(plan["webcam_count"], 1)
        self.assertAlmostEqual(plan["webcam_height"], 148.0)
        self.assertEqual(plan["avatar_rows"], 2)
        self.assertEqual(plan["avatar_count"], 5)
        self.assertTrue(plan["overflow"])


if __name__ == "__main__":
    unittest.main()
