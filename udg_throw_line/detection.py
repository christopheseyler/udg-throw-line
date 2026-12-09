"""Line watching: sample geometry, per-frame measure, crossing state machine.

Principle (details in doc/DETECTION.md). The calibrated laser line is cut into
samples every `step` red-plane pixels. Around each sample, a short window of
2 x `search` + 1 red photosites runs across the line (along its normal). With
nobody on the line, each window shows a bright peak at a known position
(the reference offset) with a known contrast (peak minus the darkest pixel
of the window, which cancels the ambient light).

A foot that crosses the plane of the laser either hides the line at that
place (shadow) or catches the beam higher up, where the camera sees it
shifted sideways. Either way the line is no longer where it was: the peak
is looked for within `tolerance` pixels of the reference offset, and the
sample is "broken" when its contrast there falls below `visibility` x
reference. Windows can be averaged with their neighbours along the line
(`smooth`) to lift a dim line out of the sensor noise.
A run of broken samples at least `min_width` of the line long is a crossing;
more than `max_width` of the line broken at once is "blocked" (camera
covered, laser fault, someone standing across the whole line).

Per frame this costs one operator.itemgetter call over all window pixels and
three C-level calls (max, index, min) per sample: well under a millisecond
for the ~150 samples of a 640x480 frame, so every frame can be checked.
"""

import math
import operator
from itertools import accumulate, repeat


class GeometryError(ValueError):
    pass


class LineGeometry:
    """Samples of a line given in normalized frame coordinates."""

    def __init__(self, fmt, line, step, search):
        self.fmt = fmt
        self.line = tuple(line)
        self.step = step
        self.search = search
        wr, hr = fmt.red_width, fmt.red_height
        x0, y0, x1, y1 = line
        # Normalized -> red-plane pixel centers.
        u0, v0 = x0 * wr - 0.5, y0 * hr - 0.5
        u1, v1 = x1 * wr - 0.5, y1 * hr - 0.5
        du, dv = u1 - u0, v1 - v0
        length = math.hypot(du, dv)
        if length < 4 * step:
            raise GeometryError("line too short: %.1f red-plane pixels for a step of %d" % (length, step))
        self.length = length
        self.tu, self.tv = du / length, dv / length       # along the line
        self.nu, self.nv = -self.tv, self.tu              # across (positive = image down for a left-right line)
        self.n = int(length // step) + 1
        self.t = [i * step / length for i in range(self.n)]
        self.centers = []
        self.windows = []
        self.inside = []
        for i in range(self.n):
            cu = u0 + self.tu * i * step
            cv = v0 + self.tv * i * step
            self.centers.append((cu, cv))
            window = []
            for k in range(-search, search + 1):
                # floor(x + 0.5), not round(): round() goes to the even
                # integer on .5, which reads one pixel twice and skips the
                # next when the line sits between two pixel rows.
                u = math.floor(cu + self.nu * k + 0.5)
                v = math.floor(cv + self.nv * k + 0.5)
                if not (0 <= u < wr and 0 <= v < hr):
                    window = None
                    break
                window.append(fmt.index(u, v))
            self.windows.append(window)
            self.inside.append(window is not None)

    def point(self, i, offset=0.0):
        """Red-plane (u, v) of sample i, moved `offset` pixels across the line."""
        cu, cv = self.centers[i]
        return cu + self.nu * offset, cv + self.nv * offset


class Probe:
    """Compiled measure of a subset of samples.

    With `smooth` > 1, the window of each sample is averaged with those of
    its neighbours along the line (smooth // 2 on each side) before the peak
    is searched. The line is straight and the windows parallel, so the laser
    adds up at the same offset in every one of them while the sensor noise
    averages out: the peak stands sqrt(smooth) times higher above the noise
    (measured on the board with a 5 mW laser behind a band-pass filter:
    contrast 2.1 (room lit) to 2.7 (dark) times the noise of a single
    frame). Taking the maximum of a noisy window first and
    averaging afterwards would not do it: the maximum picks the noise.

    It also averages laser speckle: on the board, single points of the line
    drifted by a factor 2 to 5 within minutes while averages over 5 / 10 /
    20 cm of line dropped to 0.43 / 0.57 / 0.99 of their first value at
    worst. The cost is resolution along the line: a gap narrower than about
    half the smoothing span no longer falls below `visibility`. [detect]
    smooth is a fraction of the line (smooth_samples()), 8 % by default:
    about 5 cm of a 60 cm line, half a shoe.

    Every sample inside the image within reach takes part, whether it is
    itself measured or not, so the profile of a sample is the same during
    calibration (all samples measured) and detection (usable ones only).
    """

    def __init__(self, geometry, ids, smooth=1):
        self.ids = list(ids)
        if not self.ids:
            raise GeometryError("no sample to measure")
        self.search = geometry.search
        self.width = w = 2 * geometry.search + 1
        half = max(0, smooth // 2)
        self.smooth = 2 * half + 1
        self._smoothed = half > 0
        if not self._smoothed:
            flat = []
            for i in self.ids:
                flat.extend(geometry.windows[i])
            self._getter = operator.itemgetter(*flat)
            self._single = len(flat) == 1
            return
        members = sorted({j for i in self.ids for j in range(i - half, i + half + 1)
                          if 0 <= j < geometry.n and geometry.inside[j]})
        position = {j: p for p, j in enumerate(members)}
        lo, hi = [], []
        for i in self.ids:
            # members is sorted and holds every inside sample within reach:
            # the neighbours of i are one contiguous slice of it.
            near = [position[j] for j in range(i - half, i + half + 1) if j in position]
            lo.append(near[0])
            hi.append(near[-1] + 1)
        self._counts = [b - a for a, b in zip(lo, hi)]
        self._members = len(members)
        # Offset-major: row k holds pixel k of every member window, so the
        # running sums along the line are C-level calls per row.
        self._getter = operator.itemgetter(*[geometry.windows[j][k] for k in range(w) for j in members])
        self._lo = _picker(lo)
        self._hi = _picker(hi)

    def measure(self, view, bounds=None):
        """Returns (offsets, contrasts), one per sample id: peak position
        relative to the line (red-plane pixels) and peak - median of the
        window. The median is the floor around the line: it cancels the
        ambient light, and unlike the minimum (first version) it is not
        pulled down by sensor noise. With the minimum, a hidden line still
        showed a "contrast" of a few noise deviations (darkest pixel to
        brightest), close to that of a dim line: a foot went unseen in the
        board-like simulation.

        `bounds`: per sample, the (start, stop) slice of the window where
        the peak is looked for; None = the whole window (calibration, which
        does not know where the line is yet)."""
        if self._smoothed:
            values = self._getter(view)
            m = self._members
            lo, hi = self._lo, self._hi
            sub = operator.sub
            sums = []
            for start in range(0, len(values), m):
                acc = list(accumulate(values[start:start + m], initial=0))
                sums.append(list(map(sub, hi(acc), lo(acc))))
            profiles = zip(*sums)
            counts = self._counts
        else:
            values = self._getter(view)
            if self._single:
                values = (values,)
            w = self.width
            profiles = (values[j:j + w] for j in range(0, len(values), w))
            counts = repeat(1)
        s = self.search      # also the index of the median in a sorted window
        offsets = []
        contrasts = []
        append_o = offsets.append
        append_c = contrasts.append
        if bounds is None:
            for profile, count in zip(profiles, counts):
                peak = max(profile)
                append_o(profile.index(peak) - s)
                append_c((peak - sorted(profile)[s]) / count)
            return offsets, contrasts
        # Near the line: all of its light above the floor across the slice
        # (not the brightest pixel alone) and its centroid, to a fraction of
        # a pixel. A focused line is one or two rows thin; laser speckle and
        # sub-pixel moves shift its light between those rows from frame to
        # frame and minute to minute (measured on the board), which the
        # peak follows and the sum does not. The centroid is what the light
        # caught by a shoe changes first: a toe 3 cm over the line moved it
        # by half a 640x480 pixel and left the brightness as it was.
        for profile, count, (a, b) in zip(profiles, counts, bounds):
            floor = sorted(profile)[s]
            total = moment = 0
            for k in range(a, b):
                excess = profile[k] - floor
                if excess > 0:
                    total += excess
                    moment += k * excess
            append_o(moment / total - s if total > 0 else (a + b - 1) / 2 - s)
            append_c(total / count)
        return offsets, contrasts


COMMON_GAIN = 1.33


def _median(values):
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        return 0.0
    return ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2


def smooth_samples(fraction, n):
    """Odd number of samples averaged for [detect] smooth = `fraction` of a
    line of n samples (1 = no averaging). A fraction keeps the averaged
    length on the floor the same whatever the framing and the resolution."""
    count = int(fraction * n + 0.5)
    if count <= 1:
        return 1
    return count if count % 2 else count + 1


def search_bounds(search, offsets, tolerance):
    """Per sample, the (start, stop) slice of its window where the peak is
    looked for: within `tolerance` (at least 1) pixels of `offsets`."""
    reach = max(1, int(tolerance + 0.5))
    width = 2 * search + 1
    bounds = []
    for offset in offsets:
        c = min(search, max(-search, math.floor(offset + 0.5)))
        bounds.append((max(0, search + c - reach), min(width, search + c + reach + 1)))
    return bounds


def _picker(indexes):
    """itemgetter that always returns a tuple (even for one index)."""
    if len(indexes) == 1:
        index = indexes[0]
        return lambda seq: (seq[index],)
    return operator.itemgetter(*indexes)


class Evaluation:
    __slots__ = ("cls", "runs", "coverage", "broken", "ids", "largest")

    def __init__(self, cls, runs, coverage, broken, ids):
        self.cls = cls            # "clear", "crossed", "blocked"
        self.runs = runs          # [(t_from, t_to, n_samples)], qualifying runs, longest first
        self.coverage = coverage  # fraction of usable samples broken
        self.broken = broken      # per usable sample
        self.ids = ids
        self.largest = runs[0] if runs else None


class Detector:
    def __init__(self, geometry, offsets, contrasts, cfg):
        """`offsets` / `contrasts`: calibrated reference per sample, None for
        samples that are not usable."""
        ids = [i for i in range(geometry.n)
               if geometry.inside[i] and contrasts[i] is not None and offsets[i] is not None]
        if not ids:
            raise GeometryError("no usable sample on the calibrated line")
        self.geometry = geometry
        self.ids = ids
        self.smooth = smooth_samples(cfg.smooth, geometry.n)
        self.probe = Probe(geometry, ids, self.smooth)
        self.ref_offsets = [float(offsets[i]) for i in ids]
        self.ref_contrasts = [float(contrasts[i]) for i in ids]
        self._initial = list(self.ref_contrasts)
        self.visibility = cfg.visibility
        self.tolerance = cfg.tolerance
        # A line that moved by more than `shift` (a fraction of a pixel, the
        # centroid is that precise with the 20 mW laser: 0.02-0.17 px of
        # jitter at 640x480) breaks the sample even if its light is all
        # still there: the light on a toe barely over the line.
        self.shift = cfg.shift
        # Light that grows well above the reference breaks the sample too:
        # on the board, a toe 3 cm over the line sent 2 to 4 times more of
        # the line's light to the camera (its front faces the laser) at the
        # very place of the line, neither dimmer nor moved by more than a
        # third of a pixel at 1920x1080.
        self.brighter = cfg.brighter
        # The peak is only looked for within `tolerance` of where the line
        # is (reference offset). A light that moved further (onto a shoe)
        # leaves that place dark, which is what breaks the sample. Taking
        # the brightest pixel of the whole window instead, as a first
        # version did, broke samples whenever sensor noise somewhere in the
        # window beat a dim line. Seen in simulation only, with noise of the
        # level measured on the board: in the frames looked at, the broken
        # samples were such jumps, not contrast drops. The false crossing
        # seen on the board itself was not analysed.
        self.gap = cfg.gap
        self.max_width = cfg.max_width
        self.adapt_rate = cfg.adapt
        # Run length counted in samples of the whole line (dead samples
        # included), so min_width keeps its meaning of "fraction of the line".
        self.min_run = max(1, int(math.ceil(cfg.min_width * geometry.n - 1e-9)))
        # Motion and light change shared by the whole line are not a foot:
        # the camera shaken by a dart hitting the cabinet, a mount settling
        # (the raised camera + laser block drifted by a third of a pixel in
        # minutes on the board), the exposure of a shaken frame smearing
        # the line. A foot changes a stretch of the line, never all of it.
        # The common move is a straight function along the line (a median
        # per half of the line), so a camera that turns a little cancels
        # too; the common light ratio is the median, used within
        # 1/COMMON_GAIN..COMMON_GAIN only, so that a line going dark as a
        # whole (laser off, camera covered) still shows as "blocked".
        self.compensate = cfg.compensate and len(ids) >= 8
        t = geometry.t
        self._t = [t[i] for i in ids]
        self._half = len(ids) // 2
        self._t1 = _median(self._t[:self._half]) if self.compensate else 0.0
        self._t2 = _median(self._t[self._half:]) if self.compensate else 0.0
        self.motion = 0.0          # last common move at mid-line, pixels
        self.light = 1.0           # last common light ratio (bounded)
        self.last = None
        self._centers = None
        self._bounds = None
        self._update_bounds()

    def _update_bounds(self):
        centers = [math.floor(o + 0.5) for o in self.ref_offsets]
        if centers != self._centers:
            self._centers = centers
            self._bounds = search_bounds(self.probe.search, centers, self.tolerance)

    def evaluate(self, view):
        offsets, contrasts = self.probe.measure(view, self._bounds)
        ref_c = self.ref_contrasts
        moves = [o - ro for o, ro in zip(offsets, self.ref_offsets)]
        gain = 1.0
        if self.compensate:
            h = self._half
            m1, m2 = _median(moves[:h]), _median(moves[h:])
            t1, t2 = self._t1, self._t2
            slope = (m2 - m1) / (t2 - t1) if t2 > t1 else 0.0
            moves = [d - (m1 + slope * (t - t1)) for d, t in zip(moves, self._t)]
            self.motion = (m1 + m2) / 2
            ratio = _median([c / rc if rc > 0 else 1.0 for c, rc in zip(contrasts, ref_c)])
            gain = min(COMMON_GAIN, max(1.0 / COMMON_GAIN, ratio))
            self.light = gain
        low = self.visibility * gain
        high = (self.brighter or float("inf")) * gain
        limit = self.shift or float("inf")
        broken = [c < low * rc or c > high * rc or abs(d) > limit
                  for d, c, rc in zip(moves, contrasts, ref_c)]
        count = broken.count(True)
        coverage = count / len(broken)
        runs = []
        if count:
            ids = self.ids
            t = self.geometry.t
            start = last = None
            spans = []
            for j, b in enumerate(broken):
                if not b:
                    continue
                if start is None:
                    start = j
                elif j - last - 1 > self.gap:
                    spans.append((start, last))
                    start = j
                last = j
            spans.append((start, last))
            for a, b in spans:
                length = ids[b] - ids[a] + 1
                if length >= self.min_run:
                    runs.append((t[ids[a]], t[ids[b]], length))
            runs.sort(key=lambda run: run[2], reverse=True)
        if coverage >= self.max_width:
            cls = "blocked"
        elif runs:
            cls = "crossed"
        else:
            cls = "clear"
            if self.adapt_rate:
                self._adapt(offsets, contrasts, broken)
        self.last = Evaluation(cls, runs, coverage, broken, self.ids)
        return self.last

    def _adapt(self, offsets, contrasts, broken):
        """Slow tracking of the reference (laser speckle drifting, laser
        warming up, light level, a camera that settles by a pixel), only on
        frames where the line is clear and only for intact samples, so a
        foot is never learned. Contrast stays within 0.3x..3x of the
        calibrated value: on the board, single points of the line drifted by
        a factor 2 to 5 over minutes with nothing moving (laser speckle),
        which the first bounds (0.5x..2x) could not follow."""
        a = self.adapt_rate
        ref_o = self.ref_offsets
        ref_c = self.ref_contrasts
        initial = self._initial
        for j, b in enumerate(broken):
            if b:
                continue
            ref_o[j] += a * (offsets[j] - ref_o[j])
            c = ref_c[j] + a * (contrasts[j] - ref_c[j])
            ref_c[j] = min(3.0 * initial[j], max(0.3 * initial[j], c))
        self._update_bounds()


class LineTracker:
    """Debounced line state and the events it emits.

    States: unknown (not watching), clear, crossed, blocked.
    - unknown -> clear on the first clear frame;
    - clear/unknown -> crossed/blocked after `confirm` consecutive non-clear
      frames (the latest frame decides which);
    - crossed/blocked -> clear after `release` consecutive clear frames;
    - crossed <-> blocked after `confirm` consecutive frames of the other.
    """

    def __init__(self, confirm, release, reverse=False):
        self.confirm = confirm
        self.release = release
        self.reverse = reverse
        self.state = "unknown"
        self.seq = 0
        self.crossings = 0
        self.since = None
        self.fields = []
        self._clear_run = 0
        self._bad_run = 0
        self._other_run = 0

    def _event(self, state, now, fields):
        previous_since = self.since
        self.state = state
        self.seq += 1
        self.since = now
        # Kept to describe the current state to a new subscriber.
        self.fields = list(fields)
        event = [("state", state), ("seq", self.seq)]
        event.extend(fields)
        return event, previous_since

    def current(self, reason=None):
        """Fields describing the current state (for a new subscriber)."""
        fields = [("state", self.state), ("seq", self.seq)]
        if self.state == "unknown" and not self.fields:
            fields.append(("reason", reason or "starting"))
        else:
            fields.extend(self.fields)
        return fields

    def reset(self, now, reason):
        """Stop watching. Returns the event fields, or None if already unknown."""
        self._clear_run = self._bad_run = self._other_run = 0
        if self.state == "unknown":
            return None
        event, _ = self._event("unknown", now, [("reason", reason)])
        return event

    def _position(self, run):
        start, end = run[0], run[1]
        if self.reverse:
            start, end = 1.0 - end, 1.0 - start
        return [("pos", "%.3f" % ((start + end) / 2)), ("from", "%.3f" % start), ("to", "%.3f" % end)]

    def _bad_fields(self, evaluation):
        if evaluation.cls == "blocked":
            return [("coverage", "%.2f" % evaluation.coverage)]
        return self._position(evaluation.largest) + [("runs", len(evaluation.runs))]

    def feed(self, evaluation, now):
        """Returns the event fields (list of pairs) or None."""
        cls = evaluation.cls
        state = self.state
        if cls == "clear":
            self._bad_run = 0
            self._other_run = 0
            self._clear_run += 1
            if state == "unknown":
                return self._event("clear", now, [])[0]
            if state in ("crossed", "blocked") and self._clear_run >= self.release:
                event, since = self._event("clear", now, [])
                if since is not None:
                    event.append(("duration", "%.2f" % (now - since)))
                return event
            return None
        self._clear_run = 0
        if state in ("unknown", "clear"):
            self._bad_run += 1
            if self._bad_run >= self.confirm:
                self._bad_run = 0
                if cls == "crossed":
                    self.crossings += 1
                return self._event(cls, now, self._bad_fields(evaluation))[0]
            return None
        if cls == state:
            self._other_run = 0
            return None
        self._other_run += 1
        if self._other_run >= self.confirm:
            self._other_run = 0
            if cls == "crossed":
                self.crossings += 1
            return self._event(cls, now, self._bad_fields(evaluation))[0]
        return None
