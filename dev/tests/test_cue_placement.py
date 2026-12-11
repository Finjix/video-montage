import unittest

from montage import package as PACKAGE
from montage.packaging import nameplates


ROW = {"index": 1, "text": "先挖煤啊", "font_size": 8}
CUE = {"text": "先挖煤啊", "start_ms": 0, "end_ms": 1000}


class CuePlacement(unittest.TestCase):
    def test_small_figure_protects_its_body(self):
        face = (800, 1640, 860, 1700)  # a wide shot: a 60 px face
        boxes = nameplates.figures([face])
        self.assertEqual(boxes[0], face)
        self.assertGreater(boxes[1][3], 1700 + 4 * 60)

    def test_close_up_protects_only_the_face(self):
        face = (400, 500, 1000, 1200)
        self.assertEqual(nameplates.figures([face]), [face])

    def test_cue_moves_off_a_small_figure_and_stays_when_clear(self):
        people = nameplates.figures([(690, 1640, 750, 1700)])
        y, cover = PACKAGE.cue_height(ROW, CUE, "w8", people, .69)
        self.assertNotEqual(y, .69)
        self.assertEqual(cover, 0.)
        box = PACKAGE.cue_box(ROW, CUE, "w8", y)
        self.assertEqual(PACKAGE.covered(box, people), 0.)
        self.assertEqual(PACKAGE.cue_height(ROW, CUE, "w8", [], .69), (.69, 0.))

    def test_downward_heights_are_tried_first(self):
        people = [(0, 1700, 1440, 1830)]  # covers only the default band
        y, _ = PACKAGE.cue_height(ROW, CUE, "w8", people, .69)
        self.assertGreater(y, .69)


    def test_a_medium_shot_body_is_kept_clear_when_a_height_allows(self):
        face = (620, 900, 820, 1100)  # a medium shot: face about a seventh of the frame wide
        self.assertEqual(nameplates.figures([face]), [face])
        bodies = nameplates.bodies([face])
        self.assertEqual(len(bodies), 1)
        y, cover = PACKAGE.cue_height(ROW, CUE, "w8", [face], .69, bodies)
        self.assertEqual(cover, 0.)
        self.assertEqual(PACKAGE.covered(PACKAGE.cue_box(ROW, CUE, "w8", y), bodies), 0.)
        self.assertEqual(nameplates.bodies([(300, 300, 1100, 1100)]), [])  # a close-up has no body to protect


if __name__ == "__main__":
    unittest.main()
