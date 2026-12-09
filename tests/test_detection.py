import unittest

from udg_throw_line.calibration import CalibrationError, compute
from udg_throw_line.detection import Detector, Evaluation, GeometryError, LineGeometry, LineTracker, Probe
from udg_throw_line.frame import FrameFormat, frame_from_bytes

from .support import make_cfg, quiet_logs, sim_frames


def evaluate(detector, fmt, data):
    frame = frame_from_bytes(fmt, data)
    try:
        return detector.evaluate(frame.view)
    finally:
        frame.release()


class GeometryTest(unittest.TestCase):
    def setUp(self):
        self.fmt = FrameFormat(640, 480, 1280, "raw16", "BGGR", 1023)

    def test_samples(self):
        geometry = LineGeometry(self.fmt, (0.1, 0.5, 0.9, 0.5), step=2, search=6)
        # Red plane 320 wide: from u = 31.5 to 287.5, 256 pixels, one sample every 2.
        self.assertAlmostEqual(geometry.length, 256.0)
        self.assertEqual(geometry.n, 129)
        self.assertAlmostEqual(geometry.t[-1], 1.0)
        self.assertTrue(all(geometry.inside))
        self.assertEqual(len(geometry.windows[0]), 13)
        # Horizontal line: the window runs down the image, one red row per step.
        rows = [index // 640 for index in geometry.windows[10]]
        self.assertEqual([b - a for a, b in zip(rows, rows[1:])], [2] * 12)
        self.assertEqual(geometry.point(0), (31.5, 119.5))
        self.assertEqual(geometry.point(0, 3), (31.5, 122.5))

    def test_border_samples_are_outside(self):
        geometry = LineGeometry(self.fmt, (0.1, 0.01, 0.9, 0.01), step=2, search=6)
        self.assertFalse(any(geometry.inside))
        with self.assertRaises(GeometryError):
            Probe(geometry, [i for i in range(geometry.n) if geometry.inside[i]])

    def test_too_short(self):
        with self.assertRaises(GeometryError):
            LineGeometry(self.fmt, (0.5, 0.5, 0.51, 0.5), step=2, search=6)

    def test_smooth_samples(self):
        from udg_throw_line.detection import smooth_samples
        self.assertEqual([smooth_samples(0.08, n) for n in (19, 95, 130)], [3, 9, 11])
        self.assertEqual((smooth_samples(0, 130), smooth_samples(0.004, 130)), (1, 1))


class MeasureTest(unittest.TestCase):
    """Light summed across the line and its sub-pixel centroid."""

    def measure(self, profile):
        from udg_throw_line.frame import FrameFormat
        fmt = FrameFormat(64, 64, 128, "raw16", "BGGR", 1023)
        words = [20] * (64 * 64)
        for u in range(32):                       # red photosites of red rows 10..16
            for k, value in enumerate(profile):
                words[fmt.index(u, 10 + k)] += value
        frame = frame_from_bytes(fmt, bytes(b for w in words for b in (w & 0xFF, w >> 8)))
        geometry = LineGeometry(fmt, ((0.5 + 2) / 32, (13 + 0.5) / 32, (0.5 + 28) / 32, (13 + 0.5) / 32), 2, 6)
        probe = Probe(geometry, range(geometry.n))
        try:
            return probe.measure(frame.view, [(4, 9)] * geometry.n)   # rows 11..15 around row 13
        finally:
            frame.release()

    def test_a_line_split_over_two_rows_keeps_its_light(self):
        offsets, single = self.measure([0, 0, 0, 200, 0, 0, 0])
        self.assertTrue(all(o == 0 for o in offsets))
        self.assertTrue(all(c == 200 for c in single))
        offsets, split = self.measure([0, 0, 0, 100, 100, 0, 0])
        self.assertEqual(split, single)                    # the peak alone would halve
        self.assertTrue(all(abs(o - 0.5) < 1e-9 for o in offsets))

    def test_centroid_to_a_fraction_of_a_pixel(self):
        offsets, _ = self.measure([0, 0, 0, 150, 50, 0, 0])
        self.assertTrue(all(abs(o - 0.25) < 1e-9 for o in offsets))


class DetectorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        quiet_logs()
        cls.cfg = make_cfg()
        off, cls.fmt = sim_frames(cls.cfg, lit=False, count=4)
        on, _ = sim_frames(cls.cfg, lit=True, count=4)
        cls.cal = compute(cls.fmt, off, on, cls.cfg, "sim")

    def detector(self, **values):
        cfg = make_cfg(**values)
        geometry = LineGeometry(self.fmt, self.cal.line, cfg.step, cfg.search)
        return Detector(geometry, self.cal.offsets, self.cal.contrasts, cfg)

    def frame(self, lit=True, feet=()):
        frames, _ = sim_frames(self.cfg, lit=lit, count=1, feet=feet, start=5.0)
        return frames[0]

    def test_measure_on_the_line(self):
        detector = self.detector()
        frame = frame_from_bytes(self.fmt, self.frame())
        try:
            offsets, contrasts = detector.probe.measure(frame.view)
        finally:
            frame.release()
        self.assertTrue(all(abs(o) <= 1 for o in offsets))
        self.assertGreater(min(contrasts), 300)    # intensity 0.5 x 1023 on a ~80 floor

    def test_clear(self):
        result = evaluate(self.detector(), self.fmt, self.frame())
        self.assertEqual(result.cls, "clear")
        self.assertEqual(result.runs, [])
        self.assertEqual(result.coverage, 0.0)

    def test_foot_is_a_crossing(self):
        result = evaluate(self.detector(), self.fmt, self.frame(feet=[(0.5, 0.1, 8)]))
        self.assertEqual(result.cls, "crossed")
        start, end, length = result.largest
        middle = (start + end) / 2
        self.assertAlmostEqual(middle, 0.5, delta=0.03)
        self.assertAlmostEqual(end - start, 0.1 * 0.84 / 0.81, delta=0.03)

    def test_light_sent_back_in_place_is_invisible(self):
        """Known limit, kept as a test: when the beam on the shoe shows up
        exactly where the floor line was (lift 0, same brightness), the line
        looks intact. Only parallax makes a foot visible: the camera must
        not look along the laser plane (doc/DETECTION.md, mise en place)."""
        result = evaluate(self.detector(), self.fmt, self.frame(feet=[(0.3, 0.1, 0)]))
        self.assertEqual(result.cls, "clear")

    def test_shoe_light_inside_the_window_shifts_the_peak(self):
        # The beam caught 4 pixels above the floor: still inside the +/-6
        # window, the peak moves by 4 > tolerance 2.
        result = evaluate(self.detector(), self.fmt, self.frame(feet=[(0.3, 0.1, 4)]))
        self.assertEqual(result.cls, "crossed")

    def test_narrow_object_is_ignored(self):
        result = evaluate(self.detector(), self.fmt, self.frame(feet=[(0.5, 0.004, 8)]))
        self.assertEqual(result.cls, "clear")

    def test_two_feet(self):
        result = evaluate(self.detector(), self.fmt, self.frame(feet=[(0.3, 0.08, 8), (0.7, 0.08, 8)]))
        self.assertEqual(result.cls, "crossed")
        self.assertEqual(len(result.runs), 2)

    def test_close_feet_merge_with_gap(self):
        feet = [(0.40, 0.06, 8), (0.48, 0.06, 8)]     # 3 intact samples apart
        merged = evaluate(self.detector(gap=3, smooth=0), self.fmt, self.frame(feet=feet))
        split = evaluate(self.detector(gap=0, smooth=0), self.fmt, self.frame(feet=feet))
        self.assertEqual(len(merged.runs), 1)
        self.assertEqual(len(split.runs), 2)

    def test_smoothing_closes_a_short_gap(self):
        # The documented cost of [detect] smooth: one intact sample between
        # two broken stretches averages with broken neighbours.
        feet = [(0.40, 0.06, 8), (0.465, 0.06, 8)]     # ~1 sample apart
        smoothed = evaluate(self.detector(gap=0, smooth=0.02), self.fmt, self.frame(feet=feet))   # 3 samples
        single = evaluate(self.detector(gap=0, smooth=0), self.fmt, self.frame(feet=feet))
        self.assertEqual(len(smoothed.runs), 1)
        self.assertEqual(len(single.runs), 2)
        # ... while the extent of a foot is unchanged.
        foot = [(0.5, 0.06, 8)]
        a = evaluate(self.detector(smooth=0.02), self.fmt, self.frame(feet=foot)).largest
        b = evaluate(self.detector(smooth=0), self.fmt, self.frame(feet=foot)).largest
        self.assertEqual(a, b)

    def test_dim_line_in_sensor_noise(self):
        """Regression test on fixed noise draws, NOT a brightness threshold.
        Floor noise +/-12 counts (sd ~7, between the ~6 and ~9 measured on
        the board), line 1.5 times the 5 mW laser's ~20 counts, min_contrast
        lowered from 0.04 to 0.005, no laser-off frames (laser not
        switchable). These draws were used while the measure was developed;
        5 other draws gave, with the 0.3.0 measure and smooth = 0.08, no
        non-clear frame out of 600 and 94 feet out of 100
        (doc/DETECTION.md, section 6)."""
        sim = dict(sim_intensity=0.03, sim_noise=0.0, sim_floor_noise=0.012)
        on, fmt = sim_frames(make_cfg(**sim), lit=True, count=8, seed=11)
        clear, _ = sim_frames(make_cfg(**sim), lit=True, count=40, start=7.0, seed=12)
        crossed, _ = sim_frames(make_cfg(**sim), lit=True, count=10, start=7.0, seed=13, feet=[(0.5, 0.08, 8)])
        with self.assertRaisesRegex(CalibrationError, "usable"):
            compute(fmt, [], on, make_cfg(smooth=0, min_contrast=0.005, **sim), "sim")
        cfg = make_cfg(min_contrast=0.005, **sim)
        cal = compute(fmt, [], on, cfg, "sim")
        self.assertEqual(cal.usable, cal.samples)
        detector = Detector(LineGeometry(fmt, cal.line, cfg.step, cfg.search), cal.offsets, cal.contrasts, cfg)
        self.assertEqual([evaluate(detector, fmt, data).cls for data in clear], ["clear"] * 40)
        # 9 of 10: one frame of this draw misses the foot (the fresh draws: 94 %).
        self.assertEqual(sum(evaluate(detector, fmt, data).cls == "crossed" for data in crossed), 9)

    def test_blocked(self):
        result = evaluate(self.detector(), self.fmt, self.frame(feet=[(0.5, 0.8, 8)]))
        self.assertEqual(result.cls, "blocked")
        self.assertGreater(result.coverage, 0.6)
        result = evaluate(self.detector(), self.fmt, self.frame(lit=False))
        self.assertEqual(result.cls, "blocked")
        self.assertEqual(result.coverage, 1.0)

    def test_dead_samples_are_not_watched(self):
        contrasts = list(self.cal.contrasts)
        n = len(contrasts)
        for i in range(n // 2 - 10, n // 2 + 10):
            contrasts[i] = None
        cfg = make_cfg()
        geometry = LineGeometry(self.fmt, self.cal.line, cfg.step, cfg.search)
        detector = Detector(geometry, self.cal.offsets, contrasts, cfg)
        self.assertEqual(len(detector.ids), n - 20)
        result = evaluate(detector, self.fmt, self.frame(feet=[(0.5, 0.05, 8)]))
        self.assertEqual(result.cls, "clear")

    def test_no_usable_sample(self):
        cfg = make_cfg()
        geometry = LineGeometry(self.fmt, self.cal.line, cfg.step, cfg.search)
        with self.assertRaises(GeometryError):
            Detector(geometry, self.cal.offsets, [None] * geometry.n, cfg)

    def test_adaptation_is_bounded(self):
        cfg = make_cfg(adapt=0.5, brighter=0)     # 4x brighter would break every sample
        geometry = LineGeometry(self.fmt, self.cal.line, cfg.step, cfg.search)
        # Reference at a quarter of the real contrast: tracking pulls it up,
        # but never beyond three times the calibrated value.
        quarter = [None if c is None else c / 4 for c in self.cal.contrasts]
        detector = Detector(geometry, self.cal.offsets, quarter, cfg)
        data = self.frame()
        for _ in range(30):
            evaluate(detector, self.fmt, data)
        for ref, initial in zip(detector.ref_contrasts, detector._initial):
            self.assertAlmostEqual(ref, 3 * initial, places=6)

    def run_with(self, offsets=None, contrasts=None, **values):
        cfg = make_cfg(**values)
        geometry = LineGeometry(self.fmt, self.cal.line, cfg.step, cfg.search)
        detector = Detector(geometry, offsets or self.cal.offsets, contrasts or self.cal.contrasts, cfg)
        return evaluate(detector, self.fmt, self.frame()), detector

    def test_a_sub_pixel_move_of_a_stretch_breaks_it(self):
        # The light caught by a toe barely over the line: all of it still
        # there, a fraction of a pixel away, over a stretch of the line.
        n = len(self.cal.offsets)
        moved = [None if o is None else (o + 1.0 if 0.45 * n <= i < 0.6 * n else o)
                 for i, o in enumerate(self.cal.offsets)]
        result, _ = self.run_with(moved)
        self.assertEqual(result.cls, "crossed")
        start, end, _ = result.largest
        self.assertAlmostEqual((start + end) / 2, 0.52, delta=0.04)
        result, _ = self.run_with(moved, shift=0)
        self.assertEqual(result.cls, "clear")

    def test_the_whole_line_moving_is_not_a_foot(self):
        # A dart hitting the cabinet shakes the camera: the whole line moves
        # in the image. Reference 1 pixel off everywhere here.
        moved = [None if o is None else o + 1.0 for o in self.cal.offsets]
        result, detector = self.run_with(moved)
        self.assertEqual(result.cls, "clear")
        self.assertAlmostEqual(detector.motion, -1.0, delta=0.15)
        result, _ = self.run_with(moved, compensate=False)
        self.assertEqual(result.cls, "blocked")
        # A camera that turns a little: the move grows along the line.
        n = len(self.cal.offsets)
        turned = [None if o is None else o + 2.0 * i / n - 1.0 for i, o in enumerate(self.cal.offsets)]
        result, _ = self.run_with(turned)
        self.assertEqual(result.cls, "clear")
        result, _ = self.run_with(turned, compensate=False)
        self.assertNotEqual(result.cls, "clear")

    def test_light_shared_by_the_whole_line(self):
        # The whole line at 35 % of its reference (a smeared, shaken frame):
        # followed within x0.75, so it stays clear; without, all broken.
        dim = [None if c is None else c / 0.35 for c in self.cal.contrasts]
        result, detector = self.run_with(contrasts=dim)
        self.assertEqual(result.cls, "clear")
        self.assertAlmostEqual(detector.light, 0.75, places=2)
        result, _ = self.run_with(contrasts=dim, compensate=False)
        self.assertEqual(result.cls, "blocked")
        # ... but a line that goes dark as a whole still shows.
        frame = frame_from_bytes(self.fmt, self.frame(lit=False))
        try:
            dark = self.run_with()[1].evaluate(frame.view)
        finally:
            frame.release()
        self.assertEqual(dark.cls, "blocked")

    def test_a_much_brighter_line_breaks_too(self):
        # The light a toe front sends back to the camera, at the line's own
        # place: 2 to 4 times the floor's on the board. References at a
        # third of the real light here.
        third = [None if c is None else c / 3 for c in self.cal.contrasts]
        cfg = make_cfg()
        geometry = LineGeometry(self.fmt, self.cal.line, cfg.step, cfg.search)
        result = evaluate(Detector(geometry, self.cal.offsets, third, cfg), self.fmt, self.frame())
        self.assertEqual(result.cls, "blocked")
        off = make_cfg(brighter=0)
        result = evaluate(Detector(geometry, self.cal.offsets, third, off), self.fmt, self.frame())
        self.assertEqual(result.cls, "clear")

    def test_no_adaptation_while_crossed(self):
        detector = self.detector(adapt=0.5)
        before = list(detector.ref_contrasts)
        evaluate(detector, self.fmt, self.frame(feet=[(0.5, 0.1, 8)]))
        self.assertEqual(detector.ref_contrasts, before)


def ev(cls, runs=(), coverage=0.0):
    runs = list(runs)
    return Evaluation(cls, runs, coverage, [], [])


class TrackerTest(unittest.TestCase):
    def test_sequence(self):
        tracker = LineTracker(confirm=2, release=3)
        self.assertEqual(tracker.feed(ev("clear"), 0.0), [("state", "clear"), ("seq", 1)])
        self.assertIsNone(tracker.feed(ev("crossed", [(0.4, 0.5, 13)]), 0.1))
        event = tracker.feed(ev("crossed", [(0.4, 0.5, 13), (0.8, 0.85, 7)]), 0.2)
        self.assertEqual(event, [("state", "crossed"), ("seq", 2), ("pos", "0.450"), ("from", "0.400"),
                                 ("to", "0.500"), ("runs", 2)])
        self.assertEqual(tracker.crossings, 1)
        self.assertIsNone(tracker.feed(ev("crossed", [(0.4, 0.5, 13)]), 0.3))
        self.assertIsNone(tracker.feed(ev("clear"), 0.4))
        self.assertIsNone(tracker.feed(ev("clear"), 0.5))
        event = tracker.feed(ev("clear"), 0.6)
        self.assertEqual(event, [("state", "clear"), ("seq", 3), ("duration", "0.40")])

    def test_single_bad_frame_is_ignored(self):
        tracker = LineTracker(confirm=2, release=3)
        tracker.feed(ev("clear"), 0.0)
        self.assertIsNone(tracker.feed(ev("crossed", [(0.4, 0.5, 13)]), 0.1))
        self.assertIsNone(tracker.feed(ev("clear"), 0.2))
        self.assertIsNone(tracker.feed(ev("crossed", [(0.4, 0.5, 13)]), 0.3))
        self.assertEqual(tracker.state, "clear")

    def test_blocked_and_back_to_crossed(self):
        tracker = LineTracker(confirm=1, release=1)
        tracker.feed(ev("clear"), 0.0)
        event = tracker.feed(ev("blocked", coverage=0.9), 0.1)
        self.assertEqual(event, [("state", "blocked"), ("seq", 2), ("coverage", "0.90")])
        event = tracker.feed(ev("crossed", [(0.1, 0.2, 13)]), 0.2)
        self.assertEqual(event[0], ("state", "crossed"))
        self.assertEqual(tracker.crossings, 1)

    def test_starting_on_the_line(self):
        tracker = LineTracker(confirm=2, release=3)
        self.assertIsNone(tracker.feed(ev("crossed", [(0.4, 0.5, 13)]), 0.0))
        self.assertEqual(tracker.feed(ev("crossed", [(0.4, 0.5, 13)]), 0.1)[0], ("state", "crossed"))

    def test_reverse_position(self):
        tracker = LineTracker(confirm=1, release=1, reverse=True)
        event = tracker.feed(ev("crossed", [(0.1, 0.3, 20)]), 0.0)
        self.assertEqual(event[2:5], [("pos", "0.800"), ("from", "0.700"), ("to", "0.900")])

    def test_reset_and_current(self):
        tracker = LineTracker(confirm=1, release=1)
        self.assertEqual(tracker.current("laser-off"), [("state", "unknown"), ("seq", 0), ("reason", "laser-off")])
        self.assertIsNone(tracker.reset(0.0, "camera"))
        tracker.feed(ev("crossed", [(0.1, 0.3, 20)]), 0.0)
        self.assertEqual(tracker.current()[0], ("state", "crossed"))
        self.assertIn(("from", "0.100"), tracker.current())
        event = tracker.reset(1.0, "laser-off")
        self.assertEqual(event, [("state", "unknown"), ("seq", 2), ("reason", "laser-off")])
        self.assertEqual(tracker.current("x"), [("state", "unknown"), ("seq", 2), ("reason", "laser-off")])
        self.assertEqual(tracker.feed(ev("clear"), 2.0), [("state", "clear"), ("seq", 3)])


if __name__ == "__main__":
    unittest.main()
