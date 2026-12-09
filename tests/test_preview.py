import unittest

from udg_throw_line import preview
from udg_throw_line.frame import frame_from_bytes
from udg_throw_line.preview import Layout, Preview, Screen, gray_lut, read_line, scale_row, xrgb

from .support import make_cfg, sim_frames


def pixel(screen, x, y):
    start = y * screen.pitch + 4 * x
    return bytes(screen.buffer[start:start + 4])


def blank(width=1920, height=1080):
    pitch = width * 4 + 64
    return Screen(bytearray(pitch * height), width, height, pitch)


def line_rows(profile, rows=240, cols=320, row=100, u0=50, u1=250, floor=30):
    """Red-plane rows with a horizontal line: `profile` = values added at row-1, row, row+1..."""
    plane = [[floor] * cols for _ in range(rows)]
    half = len(profile) // 2
    for u in range(u0, u1 + 1):
        for k, value in enumerate(profile):
            plane[row - half + k][u] += value
    return plane


class DrawingTest(unittest.TestCase):
    def test_helpers(self):
        self.assertEqual(bytes(scale_row(b"\x01\x02", 3)), b"\x01\x01\x01\x02\x02\x02")
        self.assertEqual(bytes(xrgb(b"\x10\x20")), b"\x10\x10\x10\x00\x20\x20\x20\x00")
        lut = gray_lut(100, 200, 1023)
        self.assertEqual((lut[0], lut[100], lut[150], lut[200], lut[1023]), (0, 0, 127, 255, 255))

    def test_fill_text_and_blit(self):
        screen = blank(64, 32)
        screen.fill(60, 30, 10, 10, preview.RED)               # clipped at the edges
        self.assertEqual(pixel(screen, 63, 31), preview.RED)
        screen.text(0, 0, "1", 2, preview.WHITE)
        self.assertEqual(pixel(screen, 4, 0), preview.WHITE)    # top of the "1" (column 2, row 0)
        self.assertEqual(pixel(screen, 0, 0), bytes(4))
        screen.blit_gray(10, 10, [b"\x80\x40"], 2)
        self.assertEqual(pixel(screen, 11, 11), b"\x80\x80\x80\x00")
        self.assertEqual(pixel(screen, 12, 10), b"\x40\x40\x40\x00")

    def test_every_label_character_has_a_glyph(self):
        for text in ("NETTETE", "MAX", "CADRAGE", "PAS DE LIGNE", "0123456789%"):
            self.assertTrue(all(char in preview.FONT for char in text), text)
        self.assertTrue(all(len(glyph) == 35 for glyph in preview.FONT.values()))


class ReadLineTest(unittest.TestCase):
    def test_sharp_line(self):
        reading = read_line(line_rows([200]))
        self.assertAlmostEqual(reading.sharpness, 100.0)
        self.assertEqual((reading.u0, reading.u1, reading.cv, reading.columns), (50, 250, 100, 201))
        self.assertAlmostEqual(reading.span, 201 / 320)
        self.assertEqual(reading.contrast, 200)

    def test_blurred_line_reads_lower(self):
        sharp = read_line(line_rows([40, 200, 40])).sharpness
        blurred = read_line(line_rows([60, 120, 160, 120, 60])).sharpness
        self.assertAlmostEqual(sharp, 100 * 200 / 280)
        self.assertLess(blurred, sharp)
        self.assertAlmostEqual(blurred, 100 * 160 / 520)

    def test_no_line(self):
        self.assertIsNone(read_line([[30] * 320 for _ in range(240)]))

    def test_a_lamp_away_from_the_line_is_ignored(self):
        rows = line_rows([200], u0=100, u1=250)
        for u in range(10, 20):
            rows[30][u] += 300
        reading = read_line(rows)
        self.assertEqual((reading.u0, reading.cv), (100, 100))


class FastPathTest(unittest.TestCase):
    def test_raw16_rows_match_the_lookup_table(self):
        from udg_throw_line.frame import FrameFormat
        fmt = FrameFormat(64, 8, 128, "raw16", "GBRG", 1023)
        words = [(i * 37 + (i >> 3) * 11) % 1024 for i in range(64 * 8)]
        data = bytes(b for w in words for b in (w & 0xFF, w >> 8))
        frame = frame_from_bytes(fmt, data)
        try:
            table = preview.stretch_table(10, 200)
            raw = frame.view.cast("B")
            try:
                for v in range(fmt.red_height):
                    fast = preview.gray_row_raw16(raw, fmt, v, 3, 20, table)
                    slow = bytes(table[value >> 2] for value in fmt.red_row(frame.view, v)[3:23])
                    self.assertEqual(fast, slow, v)
            finally:
                raw.release()
        finally:
            frame.release()

    def test_big_image_on_a_small_screen_is_shrunk(self):
        lay = Layout(1920, 1080, 1296, 972)
        self.assertEqual((lay.shrink, lay.scale, lay.panel_w, lay.panel_h), (2, 1, 648, 486))
        self.assertEqual(lay.to_screen(1000), 500)
        lay = Layout(3840, 1600, 1296, 972)
        self.assertEqual((lay.shrink, lay.scale), (1, 1))

    def test_band_search_reports_image_rows(self):
        rows = line_rows([200], row=100)
        reading = read_line(rows[80:130], search=6, step=2, top=80)
        self.assertEqual(reading.cv, 100)
        self.assertEqual(reading.u0 % 2, 0)


class PreviewTest(unittest.TestCase):
    def test_simulated_frame(self):
        cfg = make_cfg()
        frames, fmt = sim_frames(cfg, lit=True, count=1)
        screen = blank()
        view = Preview(screen, fmt)
        lay = view.layout
        self.assertEqual((lay.scale, lay.zoom, lay.crop_w, lay.crop_h), (3, 8, 120, 90))
        frame = frame_from_bytes(fmt, frames[0])
        try:
            reading = view.show(frame.view)
        finally:
            frame.release()
        # Simulated line from x 0.08 to 0.92 of the image.
        self.assertAlmostEqual(reading.span, 0.84, delta=0.03)
        self.assertGreater(reading.sharpness, 30)
        self.assertEqual(view.best, reading.sharpness)
        # The line is bright on the left panel, the floor is not.
        u = 160
        v = reading.cv
        self.assertGreater(pixel(screen, 3 * u + 1, 3 * v + 1)[0], 200)
        self.assertLess(pixel(screen, 3 * u + 1, 3 * (v - 20))[0], 120)
        # Zoomed panel drawn, bars below: the CADRAGE bar is green (84 % > 60 %).
        self.assertNotEqual(pixel(screen, lay.zoom_x + 480, 360), bytes(4))
        bar_rows = range(lay.bars_y, lay.height)
        self.assertTrue(any(pixel(screen, 100, y) == preview.GREEN for y in bar_rows))


if __name__ == "__main__":
    unittest.main()
