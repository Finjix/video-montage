"""Speech timing: audible stretches, words anchored to what each stretch holds, agent-measured spans and untimed sound."""
import unittest

import numpy as np

from montage import asr as ASR
from montage import catalog as CATALOG

HOP = CATALOG.HOP
WORDS = ["这也太难了！", "分分钟", "零下，", "冻死了！"]


def envelope(seconds: float, *loud: tuple[float, float], quiet: float = -80.0, level: float = -10.0) -> np.ndarray:
    """dBFS per hop: `quiet` everywhere, `level` over each (start, end) in seconds."""
    env = np.full(round(seconds / HOP), quiet, np.float32)
    for start, end in loud:
        env[round(start / HOP):round(end / HOP)] = level
    return env


def early_words() -> list[dict]:
    """Recognized words a clause early: each about 1 s before it is said."""
    times = [(17.0, 18.6), (18.9, 20.0), (20.0, 21.1), (21.3, 23.6)]
    return [{"word": word, "start": start, "end": end} for word, (start, end) in zip(WORDS, times)]


def finished(timed: str = "") -> list[dict]:
    """Two units; 1 s of loud sound runs on after the first unit's words, well before the second's."""
    units = [{"id": "U01", "words": [{"word": "开局先砍树，", "start": 1.0, "end": 2.0}], "sentence_end": False},
             {"id": "U02", "words": [{"word": "再升熔炉。", "start": 3.5, "end": 4.5}], "sentence_end": True}]
    for unit in units:
        if unit["id"] == timed:
            unit["timed"] = True
    clock = {"fps_num": 60, "fps_den": 1, "frames": 360, "duration": 6.0, "cuts": []}
    series = (np.zeros(360, np.float32), np.zeros(360, np.float32))
    return CATALOG.finish_units(units, envelope(6.0, (1.0, 3.0), (3.5, 4.5), quiet=-70.0, level=-8.0), clock, series)


def found(env: np.ndarray) -> list[tuple[float, float]]:
    return [(round(start, 3), round(end, 3)) for start, end in ASR.stretches(env, -40.0)]


class Stretches(unittest.TestCase):
    def test_short_quiet_is_bridged_and_long_quiet_ends_a_stretch(self):
        self.assertEqual(found(envelope(4.0, (1.0, 1.5), (1.6, 2.1))), [(1.0, 2.1)])
        self.assertEqual(found(envelope(4.0, (1.0, 1.5), (1.8, 2.3))), [(1.0, 1.5), (1.8, 2.3)])

    def test_a_click_is_no_stretch(self):
        self.assertEqual(found(envelope(4.0, (1.0, 1.05), (2.0, 2.5))), [(2.0, 2.5)])

    def test_a_long_stretch_is_split_at_its_quietest_moment(self):
        env = envelope(10.0, (0.5, 9.5))
        env[490:510] = -30.0                      # a dip, still audible, at 5.0 s
        pieces = found(env)
        self.assertGreater(len(pieces), 1)
        self.assertEqual((pieces[0][0], pieces[-1][1]), (0.5, 9.5))
        self.assertEqual([end for _, end in pieces[:-1]], [start for start, _ in pieces[1:]])
        self.assertTrue(all(end - start <= ASR.MAX_STRETCH + 1e-9 for start, end in pieces), pieces)
        self.assertTrue(any(abs(end - 5.0) <= 0.1 for _, end in pieces[:-1]), pieces)


class Anchor(unittest.TestCase):
    heard = [(18.0, 19.6, "这也太难了"), (19.9, 22.1, "分分钟零下"), (22.3, 24.6, "冻死了")]

    def assert_ordered(self, words):
        for word in words:
            self.assertGreater(word["end"], word["start"])
        for before, after in zip(words, words[1:]):
            self.assertLessEqual(before["end"], after["start"] + 1e-9)

    def test_a_clause_shift_is_undone(self):
        words = ASR.anchor(early_words(), self.heard, 30.0)
        self.assertEqual([word["word"] for word in words], WORDS)
        for word, stretch in zip(words, [0, 1, 1, 2]):
            start, end, _ = self.heard[stretch]
            self.assertGreaterEqual(word["start"], start - 1e-6, word)
            self.assertLessEqual(word["end"], end + 1e-6, word)
        self.assertAlmostEqual(words[-1]["end"], 24.6, places=2)
        self.assert_ordered(words)

    def test_an_unheard_word_shares_the_time_between_its_neighbours(self):
        for middle in ("纷纷中零下", "零下"):          # a homophone, a word missing from the stretch's text
            with self.subTest(middle=middle):
                heard = [self.heard[0], (19.9, 22.1, middle), self.heard[2]]
                words = ASR.anchor(early_words(), heard, 30.0)
                self.assertGreaterEqual(words[1]["start"], 19.6 - 1e-6)
                self.assertLessEqual(words[1]["end"], words[2]["start"] + 1e-6)
                self.assertGreaterEqual(words[2]["start"], 19.9 - 1e-6)
                self.assertAlmostEqual(words[-1]["end"], 24.6, places=2)
                self.assert_ordered(words)

    def test_nothing_heard_keeps_the_words(self):
        self.assertEqual(ASR.anchor(early_words(), [], 30.0), early_words())


class Units(unittest.TestCase):
    words = [{"word": "开局先砍树，", "start": 1.0, "end": 2.0}, {"word": "再升熔炉。", "start": 2.1, "end": 3.0},
             {"word": "然后", "start": 3.1, "end": 3.4}, {"word": "出发", "start": 3.5, "end": 3.9}]

    def test_an_earlier_split_keeps_its_units(self):
        units = CATALOG.raw_units([dict(word) for word in self.words], [1, 3])
        self.assertEqual([unit["id"] for unit in units], ["U01", "U02"])
        self.assertEqual([len(unit["words"]) for unit in units], [1, 3])
        self.assertEqual([unit["sentence_end"] for unit in units], [False, True])

    def test_a_split_that_does_not_add_up_is_redone(self):
        units = CATALOG.raw_units([dict(word) for word in self.words], [1, 2])
        self.assertEqual([unit["id"] for unit in units], ["U01", "U02", "U03"])
        self.assertEqual([len(unit["words"]) for unit in units],
                         [len(unit["words"]) for unit in CATALOG.split_units([dict(word) for word in self.words])])

    def test_measured_times_stretch_the_words(self):
        units = CATALOG.raw_units([dict(word) for word in self.words], [2, 2])
        result = CATALOG.apply_times("S01", units, {"U02": [3.2, 5.0]}, 6.0)
        self.assertNotIn("timed", result[0])
        self.assertTrue(result[1]["timed"])
        self.assertEqual([(w["start"], w["end"]) for w in result[1]["words"]], [(3.2, 3.875), (4.1, 5.0)])
        self.assertEqual(result[0]["words"], units[0]["words"])

    def test_bad_times_are_input_errors(self):
        units = CATALOG.raw_units([dict(word) for word in self.words], [2, 2])
        for times in ({"U09": [1.0, 2.0]}, {"U01": [1.0, 3.5]}, {"U02": [3.2, 6.5]}):
            with self.subTest(times=times), self.assertRaises(ValueError):
                CATALOG.apply_times("S01", units, times, 6.0)

    def test_a_muted_span_is_silenced_in_the_clip_audio(self):
        from montage import render as RENDER
        clip = {"in": 30, "out": 300, "fps_num": 30, "fps_den": 1, "protect": [1.2, 9.5], "mute": [[6.18, 6.52]]}
        chain = RENDER.audio_chain(clip, 0.0)
        self.assertIn("*(1-clip((t-5.175000)", chain)      # 6.18 s of source is 5.18 s into the clip
        plain = {**clip, "mute": []}
        self.assertNotIn("1-clip", RENDER.audio_chain(plain, 0.0))
        output = lambda c: {"clips": [{"path": "a", "sha256": "s", **c}]}
        self.assertEqual(RENDER.render_key(output(plain)), RENDER.render_key(output({k: v for k, v in plain.items() if k != "mute"})))
        self.assertNotEqual(RENDER.render_key(output(clip)), RENDER.render_key(output(plain)))

    def test_heard_match(self):
        text = "开局先砍树，再升级熔炉。"
        self.assertEqual(CATALOG.heard_match(text, "开局先砍树再升级熔炉"), (1.0, 1.0))
        recall, precision = CATALOG.heard_match(text, "开局先砍树")
        self.assertAlmostEqual(recall, 0.5)
        self.assertEqual(precision, 1.0)
        self.assertEqual(CATALOG.heard_match(text, ""), (0.0, 0.0))


class Untimed(unittest.TestCase):
    def test_sound_edge_bridges_short_dips(self):
        env = envelope(4.0, (1.0, 1.5), (1.55, 2.0))
        self.assertAlmostEqual(CATALOG.sound_edge(env, -40.0, 1.0, 3.0), 2.0)
        self.assertAlmostEqual(CATALOG.sound_edge(env, -40.0, 2.0, 0.0), 1.0)
        self.assertAlmostEqual(CATALOG.sound_edge(env, -40.0, 1.0, 1.4), 1.4)
        self.assertAlmostEqual(CATALOG.sound_edge(envelope(4.0, (1.0, 1.5), (1.6, 2.0)), -40.0, 1.0, 3.0), 1.5)

    def test_sound_after_the_words_blocks_the_out_point(self):
        first, second = finished()
        self.assertEqual(first["untimed"], [["after", 2.28, 3.0]])
        self.assertEqual(first["out_frames"], [])
        self.assertTrue(first["in_frames"])
        self.assertEqual(second["untimed"], [])
        self.assertTrue(second["in_frames"] and second["out_frames"])

    def test_timed_units_are_trusted(self):
        for timed in ("U01", "U02"):
            with self.subTest(timed=timed):
                first, _ = finished(timed)
                self.assertEqual(first["untimed"], [])
                self.assertTrue(first["out_frames"])


if __name__ == "__main__":
    unittest.main()
