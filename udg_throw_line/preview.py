"""Live camera image on the kiosk's HDMI screen, to focus the lens and frame the line.

    systemctl stop udg-throw-line udg-game udg-recovery udg-weston
    udg-throw-line-preview            # Ctrl-C to quit, then restart what was stopped

The service owns the camera and Weston owns the screen: both must be
stopped first (the preview says so if they are not). The laser is switched
on through the configured output while the preview runs.

Screen layout:
- left, the whole image (red photosites, at the sensor's full resolution by
  default: 1296 x 972, ~16 frames/s; the detection's 640x480 mode, 320 x 240
  red photosites, is too coarse to focus by eye), with the zoomed area
  outlined in yellow and the ends of the laser line marked;
- right, that area magnified around the laser line;
- below, two bars: NETTETE (sharpness of the line, 0-100, with the best
  value seen as a white mark: turn the lens until the bar is as long as it
  gets) and CADRAGE (share of the image width the line covers: aim for the
  green part, 60 % and more).

Sharpness = peak of the line above the floor divided by the line's whole
brightness across it, per image column, median over the columns where the
line is: 100 when all of the line's light falls on one pixel row, less as
it spreads. It does not depend on the laser power or the exposure, and it
measures what the detection works with (the thinner the line, the higher
its contrast at its calibrated place). A status line is printed every
second for a remote shell.

The sharpness depends on the resolution (a line spreads over more pixels at
full resolution): compare readings taken in the same mode only.

Pure Python like the rest: a few C-level calls per image row.
"""

import argparse
import select
import signal
import sys
import time

from . import VERSION, config, log
from .kms import KmsError, KmsOutput
from .laser import make_laser
from .v4l2 import CameraError, V4L2Camera

# XRGB8888 in memory: blue, green, red, unused.
BLACK = b"\x00\x00\x00\x00"
WHITE = b"\xff\xff\xff\x00"
GREY = b"\x60\x60\x60\x00"
DARK = b"\x28\x28\x28\x00"
GREEN = b"\x40\xd0\x40\x00"
ORANGE = b"\x20\x90\xff\x00"
YELLOW = b"\x00\xe0\xff\x00"
BLUE = b"\xff\x90\x30\x00"
RED = b"\x30\x30\xe0\x00"

GOOD_SPAN = 0.60      # CADRAGE turns green from here
# OV5647 driver modes. All but 1920x1080 (a centre crop) see the whole field.
MODES = ("2592x1944", "1920x1080", "1296x972", "640x480")
LINE_MIN_CONTRAST = 20

# 5x7 glyphs, one string of 7 rows x 5 columns per character.
FONT = {
    "0": "01110100011001110101110011000101110", "1": "00100011000010000100001000010001110",
    "2": "01110100010000100010001000100011111", "3": "11111000100010000010000011000101110",
    "4": "00010001100101010010111110001000010", "5": "11111100001111000001000011000101110",
    "6": "00110010001000011110100011000101110", "7": "11111000010001000100010000100001000",
    "8": "01110100011000101110100011000101110", "9": "01110100011000101111000010001001100",
    "%": "11000110010001000100010001001100011", "A": "01110100011000111111100011000110001",
    "C": "01110100011000010000100001000101110", "D": "11110100011000110001100011000111110",
    "E": "11111100001000011110100001000011111", "G": "01110100011000010111100011000101111",
    "I": "01110001000010000100001000010001110", "L": "10000100001000010000100001000011111",
    "M": "10001110111010110101100011000110001", "N": "10001110011010110011100011000110001",
    "P": "11110100011000111110100001000010000", "R": "11110100011000111110101001001010001",
    "S": "01111100001000001110000010000111110", "T": "11111001000010000100001000010000100",
    "X": "10001100010101000100010101000110001", "-": "00000000000000011111000000000000000",
    " ": "0" * 35,
}


class Screen:
    """Drawing on an XRGB8888 buffer (an mmap or, in tests, a bytearray)."""

    def __init__(self, buffer, width, height, pitch):
        self.buffer = buffer
        self.width = width
        self.height = height
        self.pitch = pitch

    def fill(self, x, y, w, h, color):
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(self.width, x + w), min(self.height, y + h)
        if x1 <= x0 or y1 <= y0:
            return
        line = color * (x1 - x0)
        for row in range(y0, y1):
            start = row * self.pitch + 4 * x0
            self.buffer[start:start + len(line)] = line

    def outline(self, x, y, w, h, color, thickness=2):
        self.fill(x, y, w, thickness, color)
        self.fill(x, y + h - thickness, w, thickness, color)
        self.fill(x, y, thickness, h, color)
        self.fill(x + w - thickness, y, thickness, h, color)

    def text(self, x, y, text, scale, color, background=None):
        if background is not None:
            self.fill(x, y, len(text) * 6 * scale, 7 * scale, background)
        for n, char in enumerate(text.upper()):
            glyph = FONT.get(char, FONT[" "])
            for bit, on in enumerate(glyph):
                if on == "1":
                    self.fill(x + (n * 6 + bit % 5) * scale, y + (bit // 5) * scale, scale, scale, color)

    def blit_gray(self, x, y, rows, scale):
        """Grey rows (bytes, one value per pixel), each pixel drawn scale x scale."""
        for r, gray in enumerate(rows):
            line = xrgb(scale_row(gray, scale))
            top = y + r * scale
            for k in range(scale):
                row = top + k
                if 0 <= row < self.height:
                    start = row * self.pitch + 4 * x
                    self.buffer[start:start + len(line)] = line


def scale_row(gray, scale):
    if scale == 1:
        return bytes(gray)
    out = bytearray(len(gray) * scale)
    for k in range(scale):
        out[k::scale] = gray
    return out


def xrgb(gray):
    out = bytearray(4 * len(gray))
    out[0::4] = gray
    out[1::4] = gray
    out[2::4] = gray
    return out


def gray_lut(lo, hi, max_value):
    """bytes mapping a raw value (0..max_value) to 0..255, lo -> 0, hi -> 255."""
    span = max(1, hi - lo)
    return bytes(min(255, max(0, (v - lo) * 255 // span)) for v in range(max_value + 1))


def percentile(values, fraction):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(fraction * len(ordered)))]


class LineReading:
    __slots__ = ("sharpness", "contrast", "columns", "u0", "u1", "cu", "cv", "span")

    def __init__(self, sharpness, contrast, columns, u0, u1, cu, cv, span):
        self.sharpness = sharpness      # 0..100
        self.contrast = contrast        # median peak above the floor, raw counts
        self.columns = columns
        self.u0, self.u1 = u0, u1       # first and last line column (red plane)
        self.cu, self.cv = cu, cv       # middle of the line
        self.span = span                # fraction of the image width


def read_line(rows, search=6, step=1, top=0):
    """Finds a roughly horizontal laser line in red-plane rows and measures
    its sharpness; None if no column shows a clear peak. Every `step`-th
    column is looked at; `top` is the image row of rows[0] (when only a
    band around the line is passed)."""
    height = len(rows)
    if height < 2 * search + 3:
        return None
    columns = zip(*[row[::step] for row in rows]) if step > 1 else zip(*rows)
    found = []
    for k, column in enumerate(columns):
        peak = max(column)
        v = column.index(peak)
        if v < search or v >= height - search:
            continue
        window = column[v - search:v + search + 1]
        floor = sorted(window)[search]
        contrast = peak - floor
        if contrast < LINE_MIN_CONTRAST:
            continue
        energy = sum(value - floor for value in window if value > floor)
        found.append((k * step, v + top, contrast, contrast / energy))
    if not found:
        return None
    strongest = max(item[2] for item in found)
    line = [item for item in found if item[2] >= 0.3 * strongest]
    # Keep the columns that agree on where the line is (a lamp elsewhere in
    # the image is not the line): within a few rows of the median row.
    middle = percentile([item[1] for item in line], 0.5)
    line = [item for item in line if abs(item[1] - middle) <= max(8, search)]
    if len(line) < 3:
        return None
    u0, u1 = line[0][0], line[-1][0]
    width = len(rows[0])
    return LineReading(100.0 * percentile([item[3] for item in line], 0.5),
                       percentile([item[2] for item in line], 0.5), len(line), u0, u1,
                       (u0 + u1) // 2, middle, (u1 - u0 + step) / width)


# 10-bit pixels stored low-aligned in 16-bit words (raw16): the low byte holds
# bits 0-7, the high byte bits 8-9. Translating both bytes and OR-ing them as
# big integers gives value >> 2 for a whole row in a few C calls, about ten
# times faster than looking every pixel up in Python: at full resolution
# (1296 x 972 red photosites) that is the difference between a fluid
# preview and three frames a second.
_LOW_BITS = bytes(b >> 2 for b in range(256))
_HIGH_BITS = bytes((b & 3) << 6 for b in range(256))


def stretch_table(lo8, hi8):
    span = max(1, hi8 - lo8)
    return bytes(min(255, max(0, (v - lo8) * 255 // span)) for v in range(256))


def gray_row_raw16(raw, fmt, v, u0, count, table):
    """8-bit grey of `count` red photosites of cell row v from u0, raw16 layout.
    `raw` is the frame's bytes (a memoryview)."""
    offset = 2 * ((2 * v + fmt.ry) * fmt.row_elements + 2 * u0 + fmt.rx)
    end = offset + 4 * count
    low = raw[offset:end:4].tobytes().translate(_LOW_BITS)
    high = raw[offset + 1:end:4].tobytes().translate(_HIGH_BITS)
    value = int.from_bytes(low, "little") | int.from_bytes(high, "little")
    return value.to_bytes(count, "little").translate(table)


class Layout:
    """Panel geometry for a screen size and a red-plane size: the whole
    image on the left half (enlarged `scale` times, or every `shrink`-th
    pixel if it is too big), a `zoom` times enlargement on the right."""

    def __init__(self, width, height, red_width, red_height, zoom=8):
        half = width // 2
        top = height * 2 // 3
        self.shrink = max(1, -(-red_width // half), -(-red_height // top))
        self.scale = max(1, min(half // red_width, top // red_height)) if self.shrink == 1 else 1
        self.zoom = zoom
        self.crop_w = max(8, half // zoom)
        self.crop_h = max(8, top // zoom)
        self.panel_w = -(-red_width // self.shrink) * self.scale
        self.panel_h = -(-red_height // self.shrink) * self.scale
        self.zoom_x = half
        self.bars_y = max(self.panel_h, self.crop_h * zoom) + height // 30
        self.width, self.height = width, height

    def to_screen(self, value):
        """Red-plane coordinate -> left-panel pixel."""
        return value * self.scale // self.shrink


class Preview:
    def __init__(self, screen, fmt, layout=None):
        self.screen = screen
        self.fmt = fmt
        self.layout = layout or Layout(screen.width, screen.height, fmt.red_width, fmt.red_height)
        self.fast = fmt.layout == "raw16" and fmt.max_value <= 1023
        # Line search sized for the resolution: the window across the line
        # and the columns looked at scale with the red-plane width.
        self.search = max(6, 6 * fmt.red_width // 320)
        self.step = max(1, fmt.red_width // 320)
        self.lut = gray_lut(0, fmt.max_value, fmt.max_value)
        self.table = stretch_table(0, 255)
        self.best = 0.0
        self.reading = None
        self.center = (fmt.red_width // 2, fmt.red_height // 2)
        self.frames = 0
        self._shown = None

    def _levels(self, view):
        """Grey scale from the floor (1st percentile) to the line's peak (or
        the 99.95th percentile without a line: a few hot pixels must not
        make the whole image dark)."""
        fmt = self.fmt
        sample = []
        for v in range(0, fmt.red_height, 8):
            sample.extend(fmt.red_row(view, v)[::4])
        lo = percentile(sample, 0.01)
        hi = percentile(sample, 0.9995)
        if self.reading is not None:
            r = self.reading
            for v in range(max(0, r.cv - 2), min(fmt.red_height, r.cv + 3)):
                hi = max(hi, max(fmt.red_row(view, v)[r.u0:r.u1 + 1] or [0]))
        hi = max(lo + 16, hi)
        self.lut = gray_lut(lo, hi, fmt.max_value)
        self.table = stretch_table(lo >> 2, max((lo >> 2) + 4, hi >> 2))

    def _gray_rows(self, view, raw, v0, v1, u0, count, every=1):
        fmt = self.fmt
        if raw is not None:
            table = self.table
            if every == 1:
                return [gray_row_raw16(raw, fmt, v, u0, count, table) for v in range(v0, v1)]
            return [gray_row_raw16(raw, fmt, v, u0, count, table)[::every] for v in range(v0, v1, every)]
        lut = self.lut.__getitem__
        return [bytes(map(lut, fmt.red_row(view, v)[u0:u0 + count:every])) for v in range(v0, v1, every)]

    def _measure(self, view):
        """Line reading: the whole image every 15 frames (or when the line
        was lost), otherwise a band around where it was."""
        fmt, search = self.fmt, self.search
        if self.reading is None or self.frames % 15 == 0:
            top, bottom = 0, fmt.red_height
        else:
            top = max(0, self.reading.cv - 4 * search)
            bottom = min(fmt.red_height, self.reading.cv + 4 * search + 1)
        rows = [fmt.red_row(view, v) for v in range(top, bottom)]
        return read_line(rows, search, self.step, top)

    def show(self, view):
        """Draws one frame; returns the line reading (or None)."""
        fmt, lay, screen = self.fmt, self.layout, self.screen
        if self.frames % 15 == 0:
            self._levels(view)
        reading = self._measure(view)
        self.frames += 1
        self.reading = reading
        raw = view.cast("B") if self.fast else None
        try:
            rows = self._gray_rows(view, raw, 0, fmt.red_height, 0, fmt.red_width, lay.shrink)
            screen.blit_gray(0, 0, rows, lay.scale)
            if reading is not None:
                self.best = max(self.best, reading.sharpness)
                # Follow the line slowly: the zoom must not jump with each frame.
                cu, cv = self.center
                self.center = (cu + (reading.cu - cu) // 4, cv + (reading.cv - cv) // 4)
            cu, cv = self.center
            crop_w, crop_h = min(lay.crop_w, fmt.red_width), min(lay.crop_h, fmt.red_height)
            u0 = min(max(0, cu - crop_w // 2), fmt.red_width - crop_w)
            v0 = min(max(0, cv - crop_h // 2), fmt.red_height - crop_h)
            screen.blit_gray(lay.zoom_x, 0, self._gray_rows(view, raw, v0, v0 + crop_h, u0, crop_w), lay.zoom)
        finally:
            if raw is not None:
                raw.release()
        t = lay.to_screen
        screen.outline(t(u0), t(v0), max(4, t(crop_w)), max(4, t(crop_h)), YELLOW)
        if reading is not None:
            for u in (reading.u0, reading.u1):
                screen.fill(t(u) - 6, t(reading.cv) - 6, 12, 12, GREEN)
        self._bars(reading)
        return reading

    def _bars(self, reading):
        lay, screen = self.layout, self.screen
        x, w = lay.width // 40, lay.width - lay.width // 20
        label_scale = max(2, lay.height // 160)
        bar_h = max(10, lay.height // 20)
        y = lay.bars_y
        sharp = reading.sharpness if reading else 0.0
        span = reading.span if reading else 0.0
        state = (int(sharp), int(self.best), int(span * 100), reading is None)
        redraw_text = state != self._shown
        self._shown = state
        gap = 9 * label_scale
        if redraw_text:
            screen.fill(0, y, lay.width, lay.height - y, BLACK)
            if reading is None:
                screen.text(x, y, "PAS DE LIGNE", label_scale, RED)
            else:
                screen.text(x, y, "NETTETE %d   MAX %d" % state[:2], label_scale, WHITE)
        self._bar(x, y + gap, w, bar_h, sharp / 100.0, GREEN if sharp >= 0.95 * self.best else ORANGE,
                  self.best / 100.0)
        y2 = y + gap + bar_h + gap
        if redraw_text and reading is not None:
            screen.text(x, y2, "CADRAGE %d%%" % state[2], label_scale, WHITE)
        self._bar(x, y2 + gap, w, bar_h, span, GREEN if span >= GOOD_SPAN else BLUE, GOOD_SPAN, mark=GREY)

    def _bar(self, x, y, w, h, fraction, color, mark_at=None, mark=WHITE):
        filled = int(w * min(1.0, max(0.0, fraction)))
        self.screen.fill(x, y, filled, h, color)
        self.screen.fill(x + filled, y, w - filled, h, DARK)
        if mark_at:
            self.screen.fill(x + int(w * min(1.0, mark_at)) - 2, y - 4, 4, h + 8, mark)


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="udg-throw-line-preview",
        description="Live camera image on the HDMI screen, to focus the lens and frame the laser line. "
                    "Stop udg-throw-line, udg-game, udg-recovery and udg-weston first.")
    parser.add_argument("--config", default=config.DEFAULT_ETC_PATH, help="main configuration file")
    parser.add_argument("--data-dir", help="directory of the per-kiosk override (default from the configuration)")
    parser.add_argument("--card", default="/dev/dri/card0", help="DRM device (default %(default)s)")
    parser.add_argument("--set", action="append", default=[], metavar="SECTION.KEY=VALUE",
                        help="override a setting, e.g. --set camera.gain=200 (repeatable)")
    parser.add_argument("--mode", default="2592x1944", choices=MODES,
                        help="sensor mode (default %(default)s, the full resolution, ~16 frames/s: the "
                             "detection's 640x480 is too coarse to judge the focus by eye)")
    parser.add_argument("--seconds", type=float, default=0, help="quit after this long (default: Ctrl-C)")
    parser.add_argument("--no-laser", action="store_true", help="leave the laser output alone")
    parser.add_argument("--version", action="version", version="%(prog)s " + VERSION)
    return parser.parse_args(argv)


def main(argv=None):
    args = _parse_args(argv)
    log.configure(verbose=False, journal=False)
    overrides = {}
    for item in args.set:
        try:
            key, value = config.parse_override(item)
        except config.ConfigError as exc:
            print("udg-throw-line-preview: %s" % exc, file=sys.stderr)
            return 2
        overrides[key] = value
    cfg, messages = config.load(args.config, args.data_dir, overrides)
    for level, text in messages:
        print("%s: %s" % (level, text), file=sys.stderr)
    cfg.width, cfg.height = (int(part) for part in args.mode.split("x"))
    if cfg.width > 640:
        # 10 MB per full-resolution frame: fewer buffers spare the CMA pool.
        cfg.buffers = min(cfg.buffers, 3)

    stop = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.append(True))

    output = KmsOutput(args.card)
    camera = V4L2Camera(cfg)
    laser = None
    try:
        try:
            camera.open(time.monotonic())
        except CameraError as exc:
            hint = " (is udg-throw-line running? systemctl stop udg-throw-line)" if "busy" in str(exc).lower() else ""
            print("udg-throw-line-preview: camera: %s%s" % (exc, hint), file=sys.stderr)
            return 1
        print("camera: %s, %s" % (camera.describe(), " ".join("%s=%s" % kv for kv in sorted(camera.controls.items()))))
        waited = 0.0
        while not stop:
            try:
                connector, _ = output.find_screen()
            except KmsError as exc:
                print("udg-throw-line-preview: %s" % exc, file=sys.stderr)
                return 1
            if connector is not None:
                break
            if waited % 10 == 0:
                print("no screen connected: plug the HDMI screen in (Ctrl-C to quit)")
            time.sleep(1.0)
            waited += 1.0
        if stop:
            return 0
        try:
            output.open()
        except KmsError as exc:
            print("udg-throw-line-preview: %s" % exc, file=sys.stderr)
            return 1
        print("screen: %s %dx%d@%d" % (output.connector.name, output.width, output.height, output.refresh))
        if not args.no_laser:
            laser = make_laser(cfg)
            if not laser.set(True):
                print("laser: not switched on (%s)" % (laser.reason or laser.describe()))
        preview = Preview(Screen(output.buffer, output.width, output.height, output.pitch), camera.fmt)
        started = last_report = time.monotonic()
        shown = 0
        while not stop:
            now = time.monotonic()
            if args.seconds and now - started >= args.seconds:
                break
            readable, _, _ = select.select([camera.fileno()], [], [], 1.0)
            if not readable:
                continue
            frame = camera.read(time.monotonic())
            if frame is None:
                continue
            try:
                reading = preview.show(frame.view)
            finally:
                camera.release(frame)
            shown += 1
            now = time.monotonic()
            if now - last_report >= 1.0:
                if reading is None:
                    print("no laser line in the image (%.0f frames/s)" % (shown / (now - last_report)), flush=True)
                else:
                    print("sharpness %.0f (best %.0f), line %d%% of the width (%d columns, u %d-%d, row %d), "
                          "contrast %d, %.0f frames/s"
                          % (reading.sharpness, preview.best, round(100 * reading.span), reading.columns,
                             reading.u0, reading.u1, reading.cv, reading.contrast, shown / (now - last_report)),
                          flush=True)
                shown, last_report = 0, now
        return 0
    finally:
        if laser is not None:
            laser.set(False)
            laser.close()
        camera.close()
        output.close()


if __name__ == "__main__":
    sys.exit(main())
