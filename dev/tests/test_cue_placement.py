import unittest

from montage import package as PACKAGE


ROW = {"index": 1, "text": "先挖煤啊", "font_size": 8}
CUE = {"text": "先挖煤啊", "start_ms": 0, "end_ms": 1000}


class CuePlacement(unittest.TestCase):
    def test_a_cue_stays_at_its_height_unless_it_covers_a_face(self):
        self.assertEqual(PACKAGE.cue_height(ROW, CUE, "w8", [], .69), (.69, 0.))
        body = (300, 1600, 1100, 2400)  # a torso, hands or lap under the default band: no face, no move
        self.assertEqual(PACKAGE.cue_height(ROW, CUE, "w8", [], .69)[0], .69)
        self.assertGreater(PACKAGE.covered(PACKAGE.cue_box(ROW, CUE, "w8", .69), [body]), 0)

    def test_a_cue_over_a_face_moves_to_the_nearest_clear_height(self):
        face = (560, 1700, 880, 1830)  # a face right in the default band
        y, cover = PACKAGE.cue_height(ROW, CUE, "w8", [face], .69)
        self.assertNotEqual(y, .69)
        self.assertEqual(cover, 0.)
        self.assertEqual(PACKAGE.covered(PACKAGE.cue_box(ROW, CUE, "w8", y), [face]), 0.)

    def test_downward_heights_are_tried_first(self):
        faces = [(0, 1700, 1440, 1830)]  # covers only the default band
        y, _ = PACKAGE.cue_height(ROW, CUE, "w8", faces, .69)
        self.assertGreater(y, .69)


if __name__ == "__main__":
    unittest.main()
