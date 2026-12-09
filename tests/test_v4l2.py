"""V4L2 capture against a fake rkcif + OV5647.

The expected numbers come from a C program compiled against the Linux uapi
headers (linux/videodev2.h, v4l2-subdev.h, media-bus-format.h; sizes are the
same on aarch64 and x86_64):
    sizeof v4l2_capability 104, v4l2_format 208, v4l2_requestbuffers 20,
    v4l2_buffer 88, v4l2_plane 64, v4l2_control 8, v4l2_subdev_format 88,
    v4l2_queryctrl 68, v4l2_ext_controls 32, v4l2_ext_control 20;
    offsetof v4l2_buffer.m 64, .length 72; v4l2_plane.m 8;
    v4l2_pix_format_mplane.plane_fmt 20, .num_planes 180;
    v4l2_queryctrl.minimum 40, .default_value 52; v4l2_ext_controls.controls 24;
    v4l2_ext_control.value64 12.
"""

import ctypes
import errno
import os
import struct
import unittest

from udg_throw_line import v4l2
from udg_throw_line.v4l2 import (BUFFER, CAPABILITY, CONTROL, PLANE, REQUESTBUFFERS, SUBDEV_FORMAT, CameraError,
                                 V4L2Camera, fourcc, fourcc_text)

from .support import TempDirTest, make_cfg


class AbiTest(unittest.TestCase):
    def test_struct_sizes(self):
        self.assertEqual(CAPABILITY.size, 104)
        self.assertEqual(v4l2.FORMAT_SIZE, 208)
        self.assertEqual(REQUESTBUFFERS.size, 20)
        self.assertEqual(BUFFER.size, 88)
        self.assertEqual(PLANE.size, 64)
        self.assertEqual(CONTROL.size, 8)
        self.assertEqual(SUBDEV_FORMAT.size, 88)
        self.assertEqual(v4l2._FMT_PLANES, 8 + 20)
        self.assertEqual(v4l2._FMT_NUM_PLANES, 8 + 180)
        self.assertEqual(v4l2.QUERYCTRL.size, 68)
        self.assertEqual(v4l2.EXT_CONTROLS.size, 32)
        self.assertEqual(v4l2.EXT_CONTROL.size, 20)
        # Field offsets: minimum / default_value; controls pointer; value64.
        self.assertEqual(struct.calcsize("<II32s"), 40)
        self.assertEqual(struct.calcsize("<II32siii"), 52)
        self.assertEqual(struct.calcsize("<IIIiI4x"), 24)
        self.assertEqual(struct.calcsize("<III"), 12)

    def test_ioctl_numbers(self):
        expected = {
            "VIDIOC_QUERYCAP": 0x80685600, "VIDIOC_G_FMT": 0xC0D05604, "VIDIOC_S_FMT": 0xC0D05605,
            "VIDIOC_REQBUFS": 0xC0145608, "VIDIOC_QUERYBUF": 0xC0585609, "VIDIOC_QBUF": 0xC058560F,
            "VIDIOC_DQBUF": 0xC0585611, "VIDIOC_STREAMON": 0x40045612, "VIDIOC_STREAMOFF": 0x40045613,
            "VIDIOC_G_CTRL": 0xC008561B, "VIDIOC_S_CTRL": 0xC008561C,
            "VIDIOC_QUERYCTRL": 0xC0445624, "VIDIOC_G_EXT_CTRLS": 0xC0205647,
            "VIDIOC_SUBDEV_G_FMT": 0xC0585604, "VIDIOC_SUBDEV_S_FMT": 0xC0585605,
            # rkcif-config.h, _IOR/_IOW('V', BASE_VIDIOC_PRIVATE + 0/1, int)
            "RKCIF_CMD_GET_CSI_MEMORY_MODE": 0x800456C0, "RKCIF_CMD_SET_CSI_MEMORY_MODE": 0x400456C1,
        }
        for name, value in expected.items():
            self.assertEqual(getattr(v4l2, name), value, name)

    def test_codes(self):
        self.assertEqual(fourcc("BG10"), 0x30314742)
        self.assertEqual(fourcc("GB10"), 0x30314247)
        self.assertEqual(fourcc("BA10"), 0x30314142)
        self.assertEqual(fourcc("RG10"), 0x30314752)
        self.assertEqual(fourcc("BA81"), 0x31384142)
        self.assertEqual(fourcc("pBAA"), 0x41414270)
        self.assertEqual(fourcc("pgAA"), 0x41416770)
        self.assertEqual(fourcc_text(0x30314247), "GB10")
        self.assertEqual(v4l2.MBUS_CODES[0x300E], ("GBRG", 10))
        self.assertEqual(v4l2.MBUS_CODES[0x3007], ("BGGR", 10))
        self.assertEqual((v4l2.V4L2_CID_EXPOSURE, v4l2.V4L2_CID_ANALOGUE_GAIN, v4l2.V4L2_CID_HFLIP),
                         (0x00980911, 0x009E0903, 0x00980914))
        self.assertEqual((v4l2.V4L2_CID_VBLANK, v4l2.V4L2_CID_HBLANK, v4l2.V4L2_CID_PIXEL_RATE),
                         (0x009E0901, 0x009E0902, 0x009F0902))
        self.assertEqual(v4l2.V4L2_CTRL_WHICH_CUR_VAL, 0)


# (width, height): (pixel_rate, hts, vts), from ov5647_modes[] in the vendor kernel.
MODES = {(2592, 1944): (87500000, 2844, 0x7B0), (1920, 1080): (81666700, 2416, 0x450),
         (1296, 972): (81666700, 1896, 0x59B), (640, 480): (55000000, 1852, 0x1F8)}
# ov5647_get_mbus_code(): index = hflip | vflip << 1
FLIP_CODES = [0x300E, 0x3007, 0x300F, 0x300A]
OV5647_VTS_MAX = 32767
OV5647_EXPOSURE_DEFAULT = 1000


class FakeRkcif:
    """Just enough of rkcif + ov5647 for V4L2Camera."""

    VIDEO_FD = 901
    SUBDEV_FD = 902

    def __init__(self, memory_mode=True, caps=None, buffers=4):
        self.memory_mode_supported = memory_mode
        self.caps = caps if caps is not None else (v4l2.V4L2_CAP_VIDEO_CAPTURE_MPLANE | v4l2.V4L2_CAP_STREAMING)
        self.max_buffers = buffers
        self.controls = {v4l2.V4L2_CID_HFLIP: 0, v4l2.V4L2_CID_VFLIP: 0, v4l2.V4L2_CID_EXPOSURE: 1000,
                         v4l2.V4L2_CID_ANALOGUE_GAIN: 32, v4l2.V4L2_CID_EXPOSURE_AUTO: 1,
                         v4l2.V4L2_CID_AUTOGAIN: 0}
        self.blanking = True          # False: a driver without PIXEL_RATE/HBLANK/VBLANK
        self.sensor = (2592, 1944)
        self._apply_mode()
        self.mode = v4l2.CSI_LVDS_MEM_COMPACT
        self.fmt = None
        self.buffers = []
        self.queued = []
        self.done = []
        self.streaming = False
        self.sequence = 0
        self.calls = []

    # --- wiring ---
    def opener(self, path, flags):
        self.calls.append(("open", path))
        return self.SUBDEV_FD if "subdev" in path else self.VIDEO_FD

    def mapper(self, fd, length, offset):
        index = offset // 4096
        self.calls.append(("mmap", index, length))
        return self.buffers[index]

    def code(self):
        return FLIP_CODES[self.controls[v4l2.V4L2_CID_HFLIP] | self.controls[v4l2.V4L2_CID_VFLIP] << 1]

    # Control ranges, as ov5647_set_pad_fmt() / ov5647_s_ctrl() keep them.
    def _apply_mode(self):
        """Choosing a mode resets the frame length and clamps the exposure."""
        pixel_rate, hts, vts = MODES[self.sensor]
        height = self.sensor[1]
        self.ranges = {
            v4l2.V4L2_CID_VBLANK: (24, OV5647_VTS_MAX - height, vts - height),
            v4l2.V4L2_CID_EXPOSURE: (4, vts - 4, min(vts - 4, OV5647_EXPOSURE_DEFAULT)),
            v4l2.V4L2_CID_ANALOGUE_GAIN: (16, 1023, 32),
        }
        self.controls[v4l2.V4L2_CID_HBLANK] = hts - self.sensor[0]
        self.controls[v4l2.V4L2_CID_VBLANK] = vts - height
        self.pixel_rate = pixel_rate
        self._clamp(v4l2.V4L2_CID_EXPOSURE)

    def _clamp(self, cid):
        lo, hi, _ = self.ranges[cid]
        self.controls[cid] = min(hi, max(lo, self.controls[cid]))

    def frame_rate(self):
        width, height = self.sensor
        return self.pixel_rate / ((width + self.controls[v4l2.V4L2_CID_HBLANK])
                                  * (height + self.controls[v4l2.V4L2_CID_VBLANK]))

    def stride(self, width):
        if self.mode == v4l2.CSI_LVDS_MEM_COMPACT:
            return (width * 10 // 8 + 255) // 256 * 256
        return width * 2

    def produce(self, flags=0):
        index = self.queued.pop(0)
        self.sequence += 1
        struct.pack_into("<H", self.buffers[index], 0, self.sequence)
        self.done.append((index, flags, self.sequence))

    # --- ioctl ---
    def ioctl(self, fd, request, arg):
        names = {value: name for name, value in vars(v4l2).items()
                 if name.startswith(("VIDIOC_", "RKCIF_")) and isinstance(value, int)}
        self.calls.append(names.get(request, hex(request)))
        handler = getattr(self, "_" + names.get(request, "unknown").lower())
        return handler(fd, arg)

    def _unknown(self, fd, arg):
        raise OSError(errno.ENOTTY, "Inappropriate ioctl for device")

    def _vidioc_querycap(self, fd, arg):
        arg[:] = CAPABILITY.pack(b"rkcif", b"rkcif-mipi-lvds2", b"platform:rkcif", 0,
                                 self.caps | v4l2.V4L2_CAP_DEVICE_CAPS, self.caps)

    def _write_fmt(self, arg):
        width, height, pixfmt = self.fmt
        stride = self.stride(width)
        struct.pack_into("<3I", arg, 8, width, height, pixfmt)
        struct.pack_into("<II", arg, v4l2._FMT_PLANES, stride * height, stride)
        arg[v4l2._FMT_NUM_PLANES] = 1

    def _vidioc_s_fmt(self, fd, arg):
        width, height, pixfmt = struct.unpack_from("<3I", arg, 8)
        # The CIF output is the sensor size (it only crops).
        self.fmt = (min(width, self.sensor[0]), min(height, self.sensor[1]), pixfmt)
        self._write_fmt(arg)

    def _vidioc_g_fmt(self, fd, arg):
        self._write_fmt(arg)

    def _rkcif_cmd_set_csi_memory_mode(self, fd, arg):
        if not self.memory_mode_supported:
            raise OSError(errno.ENOTTY, "Inappropriate ioctl for device")
        self.mode = struct.unpack("<i", arg)[0]

    def _vidioc_reqbufs(self, fd, arg):
        count, kind, memory, caps, flags = REQUESTBUFFERS.unpack(arg)
        count = min(count, self.max_buffers)
        if count == 0:
            self.buffers = []
            return
        width, height, _ = self.fmt
        self.buffers = [bytearray(self.stride(width) * height) for _ in range(count)]
        arg[:] = REQUESTBUFFERS.pack(count, kind, memory, 0, 0)

    def _planes(self, arg):
        values = BUFFER.unpack(arg)
        return values, values[10]      # m.planes

    def _vidioc_querybuf(self, fd, arg):
        values, address = self._planes(arg)
        index = values[0]
        plane = PLANE.pack(0, len(self.buffers[index]), index * 4096, 0)
        ctypes.memmove(address, plane, len(plane))

    def _vidioc_qbuf(self, fd, arg):
        values, _ = self._planes(arg)
        self.queued.append(values[0])

    def _vidioc_dqbuf(self, fd, arg):
        if not self.done:
            raise BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable")
        index, flags, sequence = self.done.pop(0)
        values, address = self._planes(arg)
        values = list(values)
        values[0], values[3], values[5], values[6], values[8] = index, flags, 12, 500000, sequence
        arg[:] = BUFFER.pack(*values)
        plane = PLANE.pack(len(self.buffers[index]), len(self.buffers[index]), index * 4096, 0)
        ctypes.memmove(address, plane, len(plane))

    def _vidioc_streamon(self, fd, arg):
        self.streaming = True

    def _vidioc_streamoff(self, fd, arg):
        self.streaming = False

    def _known(self, cid):
        if cid not in self.controls or (not self.blanking and cid in (v4l2.V4L2_CID_VBLANK, v4l2.V4L2_CID_HBLANK)):
            raise OSError(errno.EINVAL, "Invalid argument")

    def _vidioc_s_ctrl(self, fd, arg):
        cid, value = CONTROL.unpack(arg)
        self._known(cid)
        if cid == v4l2.V4L2_CID_HBLANK:
            raise OSError(errno.EACCES, "Permission denied")     # read-only
        self.controls[cid] = value
        if cid in self.ranges:
            self._clamp(cid)
        if cid == v4l2.V4L2_CID_VBLANK:
            # ov5647_s_ctrl(): the exposure range follows the frame length.
            height = self.sensor[1]
            vblank = self.controls[cid]
            self.ranges[v4l2.V4L2_CID_EXPOSURE] = (4, height + vblank - 4,
                                                   min(height + vblank - 4, OV5647_EXPOSURE_DEFAULT))
            self._clamp(v4l2.V4L2_CID_EXPOSURE)

    def _vidioc_g_ctrl(self, fd, arg):
        cid, _ = CONTROL.unpack(arg)
        self._known(cid)
        arg[:] = CONTROL.pack(cid, self.controls[cid])

    def _vidioc_queryctrl(self, fd, arg):
        cid = v4l2.QUERYCTRL.unpack(arg)[0]
        if cid not in self.ranges or (not self.blanking and cid == v4l2.V4L2_CID_VBLANK):
            raise OSError(errno.EINVAL, "Invalid argument")
        lo, hi, default = self.ranges[cid]
        arg[:] = v4l2.QUERYCTRL.pack(cid, 1, b"control", lo, hi, 1, default, 0)

    def _vidioc_g_ext_ctrls(self, fd, arg):
        which, count, _, _, _, address = v4l2.EXT_CONTROLS.unpack(arg)
        self.calls.append(("ext", which, count))
        cid = v4l2.EXT_CONTROL.unpack(ctypes.string_at(address, v4l2.EXT_CONTROL.size))[0]
        if cid != v4l2.V4L2_CID_PIXEL_RATE or not self.blanking:
            raise OSError(errno.EINVAL, "Invalid argument")
        reply = v4l2.EXT_CONTROL.pack(cid, 0, 0, self.pixel_rate)
        ctypes.memmove(address, reply, len(reply))

    def _vidioc_subdev_g_fmt(self, fd, arg):
        values = list(SUBDEV_FORMAT.unpack(arg))
        values[2], values[3], values[4] = self.sensor[0], self.sensor[1], self.code()
        arg[:] = SUBDEV_FORMAT.pack(*values)

    def _vidioc_subdev_s_fmt(self, fd, arg):
        values = list(SUBDEV_FORMAT.unpack(arg))
        width, height = values[2], values[3]
        self.sensor = min(MODES, key=lambda m: abs(m[0] - width) + abs(m[1] - height))
        self._apply_mode()
        values[2], values[3], values[4] = self.sensor[0], self.sensor[1], self.code()
        arg[:] = SUBDEV_FORMAT.pack(*values)


class CameraTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.sysfs = self.path("sysfs")
        for entry, name in (("video0", "rkisp_mainpath"), ("video11", "stream_cif_mipi_id0"),
                            ("v4l-subdev2", "m00_b_ov5647 3-0036"), ("v4l-subdev0", "rkisp-isp-subdev")):
            self.write(os.path.join("sysfs", entry, "name"), name + "\n")

    def camera(self, fake, **cfg):
        # The tests below were written for the 640x480 mode; the default
        # 1920x1080 has its own test.
        cfg.setdefault("width", 640)
        cfg.setdefault("height", 480)
        return V4L2Camera(make_cfg(**cfg), ioctl=fake.ioctl, opener=fake.opener, mapper=fake.mapper,
                          sysfs=self.sysfs)

    def test_default_mode_is_the_full_resolution_centre(self):
        fake = FakeRkcif()
        camera = V4L2Camera(make_cfg(), ioctl=fake.ioctl, opener=fake.opener, mapper=fake.mapper, sysfs=self.sysfs)
        camera.open()
        self.assertEqual(fake.sensor, (1920, 1080))
        self.assertEqual((camera.fmt.width, camera.fmt.height, camera.fmt.layout), (1920, 1080, "raw16"))
        # 81.67 MHz / (2416 x 30) = 1127 lines: VBLANK 47, exposure up to 1123
        # (the board read back 1123 too), gain 1.0x.
        self.assertEqual(fake.controls[v4l2.V4L2_CID_VBLANK], 47)
        self.assertEqual(camera.controls, {"exposure": 1123, "gain": 16, "fps": 30.0})

    def test_open_negotiates_640x480_raw16(self):
        fake = FakeRkcif()
        camera = self.camera(fake, exposure=300, gain=16)
        camera.open()
        self.assertEqual(camera.state, "streaming")
        self.assertEqual(camera.video_path, "/dev/video11")
        self.assertEqual(camera.subdev_path, "/dev/v4l-subdev2")
        fmt = camera.fmt
        self.assertEqual((fmt.width, fmt.height, fmt.stride, fmt.layout), (640, 480, 1280, "raw16"))
        # Default flips: the OV5647 reports SGBRG10, not its table's SBGGR10.
        self.assertEqual(fmt.bayer, "GBRG")
        self.assertEqual(fourcc_text(camera.pixelformat), "GB10")
        self.assertEqual(fmt.max_value, 1023)
        self.assertEqual(fake.mode, v4l2.CSI_LVDS_MEM_WORD_LOW_ALIGN)
        self.assertEqual(fake.sensor, (640, 480))
        self.assertEqual(fake.controls[v4l2.V4L2_CID_EXPOSURE], 300)
        self.assertEqual(fake.controls[v4l2.V4L2_CID_ANALOGUE_GAIN], 16)
        self.assertEqual(camera.controls, {"exposure": 300, "gain": 16, "fps": 30.0})
        self.assertTrue(fake.streaming)
        self.assertEqual(len(fake.queued), 4)
        self.assertEqual(camera.signature, "640x480 GB10 hflip=0 vflip=0")
        self.assertEqual(camera.generation, 1)
        calls = [c for c in fake.calls if isinstance(c, str)]
        # Flips before the sensor format; memory mode between two S_FMT.
        self.assertLess(calls.index("VIDIOC_S_CTRL"), calls.index("VIDIOC_SUBDEV_S_FMT"))
        first = calls.index("VIDIOC_S_FMT")
        self.assertEqual(calls[first + 1], "RKCIF_CMD_SET_CSI_MEMORY_MODE")
        self.assertEqual(calls[first + 2], "VIDIOC_S_FMT")

    def test_frame_rate_and_longest_exposure(self):
        fake = FakeRkcif()
        camera = self.camera(fake)            # defaults: fps 30, exposure max
        camera.open()
        # 55 MHz / (1852 x 30) = 990 lines per frame: VBLANK 510, exposure up to 986.
        self.assertEqual(fake.controls[v4l2.V4L2_CID_VBLANK], 510)
        self.assertEqual(fake.controls[v4l2.V4L2_CID_EXPOSURE], 986)
        self.assertAlmostEqual(fake.frame_rate(), 30.0, places=1)
        self.assertEqual(camera.controls["exposure"], 986)
        self.assertEqual(camera.controls["fps"], 30.0)
        self.assertIn(("ext", v4l2.V4L2_CTRL_WHICH_CUR_VAL, 1), fake.calls)
        # Frame length and exposure after the mode, which resets both.
        calls = [c for c in fake.calls if isinstance(c, str)]
        mode = calls.index("VIDIOC_SUBDEV_S_FMT")
        self.assertGreater(calls.index("VIDIOC_G_EXT_CTRLS"), mode)
        self.assertGreater(len(calls) - 1 - calls[::-1].index("VIDIOC_S_CTRL"), mode)

    def test_exposure_is_set_after_the_mode(self):
        # The first version set and read it back before choosing the mode:
        # the status showed 1000 lines on the board, the mode's limit is 500.
        fake = FakeRkcif()
        camera = self.camera(fake, exposure=900)
        camera.open()
        self.assertEqual(fake.controls[v4l2.V4L2_CID_EXPOSURE], 900)
        self.assertEqual(camera.controls["exposure"], 900)

    def test_mode_frame_rate_when_fps_is_0(self):
        fake = FakeRkcif()
        camera = self.camera(fake, fps=0)
        camera.open()
        self.assertEqual(fake.controls[v4l2.V4L2_CID_VBLANK], 24)
        self.assertEqual(fake.controls[v4l2.V4L2_CID_EXPOSURE], 500)     # max of the 58.9/s mode
        self.assertNotIn("fps", camera.controls)

    def test_driver_without_blanking_controls(self):
        fake = FakeRkcif()
        fake.blanking = False
        camera = self.camera(fake)
        camera.open()                         # warning only
        self.assertEqual(camera.state, "streaming")
        self.assertEqual(fake.controls[v4l2.V4L2_CID_EXPOSURE], 500)
        self.assertNotIn("fps", camera.controls)

    def test_live_frame_rate_change_keeps_the_longest_exposure(self):
        fake = FakeRkcif()
        camera = self.camera(fake)
        camera.open()
        values = camera.set_controls(fps=15)
        self.assertEqual(fake.controls[v4l2.V4L2_CID_VBLANK], 1500)     # 1980 lines per frame
        self.assertEqual(values["exposure"], 1976)
        self.assertEqual(values["fps"], 15.0)
        # Faster than the mode allows: VBLANK at its minimum, rate as obtained.
        values = camera.set_controls(fps=60)
        self.assertEqual(fake.controls[v4l2.V4L2_CID_VBLANK], 24)
        self.assertEqual(values["exposure"], 500)
        self.assertEqual(values["fps"], 58.9)
        # A fixed exposure is kept (within the new frame).
        camera.set_controls(exposure=300)
        self.assertEqual(camera.set_controls(fps=30)["exposure"], 300)

    def test_flips_change_the_bayer_order(self):
        fake = FakeRkcif()
        camera = self.camera(fake, hflip=True)
        camera.open()
        self.assertEqual(camera.fmt.bayer, "BGGR")
        self.assertEqual(fourcc_text(camera.pixelformat), "BG10")

    def test_bayer_override(self):
        camera = self.camera(FakeRkcif(), bayer="rggb")
        camera.open()
        self.assertEqual(camera.fmt.bayer, "RGGB")

    def test_read_returns_the_newest_frame(self):
        fake = FakeRkcif()
        camera = self.camera(fake)
        camera.open()
        self.assertIsNone(camera.read())
        for _ in range(3):
            fake.produce()
        frame = camera.read()
        self.assertEqual(frame.sequence, 3)
        self.assertEqual(frame.view[0], 3)            # data of the 3rd buffer
        self.assertAlmostEqual(frame.timestamp, 12.5)
        self.assertEqual(len(fake.queued), 3)          # two older frames given back
        camera.release(frame)
        self.assertEqual(len(fake.queued), 4)
        self.assertIsNone(frame.view)

    def test_frames_with_the_error_flag_are_skipped(self):
        fake = FakeRkcif()
        camera = self.camera(fake)
        camera.open()
        fake.produce(flags=v4l2.V4L2_BUF_FLAG_ERROR)
        self.assertIsNone(camera.read())
        self.assertEqual(len(fake.queued), 4)

    def test_compact_layout_without_the_private_ioctl(self):
        fake = FakeRkcif(memory_mode=False)
        camera = self.camera(fake)
        camera.open()
        # 640 x 10 / 8 = 800 bytes, aligned to 256 by the CIF.
        self.assertEqual((camera.fmt.layout, camera.fmt.stride, camera.fmt.max_value), ("mipi10", 1024, 255))

    def test_missing_node(self):
        os.remove(self.path("sysfs", "video11", "name"))
        camera = self.camera(FakeRkcif())
        with self.assertRaises(CameraError) as ctx:
            camera.open()
        self.assertEqual(ctx.exception.state, "absent")
        self.assertEqual(camera.state, "absent")
        self.assertIsNone(camera.fileno())

    def test_node_without_multiplanar_capture(self):
        fake = FakeRkcif(caps=v4l2.V4L2_CAP_STREAMING | 1)
        camera = self.camera(fake)
        with self.assertRaises(CameraError) as ctx:
            camera.open()
        self.assertIn("multi-planar", str(ctx.exception))
        self.assertEqual(camera.state, "error")
        self.assertIsNone(camera.fd)

    def test_explicit_nodes_and_no_subdev(self):
        fake = FakeRkcif()
        fake.sensor = (640, 480)
        camera = self.camera(fake, video="/dev/video5", subdev="none")
        camera.open()
        self.assertEqual(camera.video_path, "/dev/video5")
        self.assertIsNone(camera.subdev_path)
        with self.assertRaises(CameraError):
            camera.set_controls(exposure=100)

    def test_close_stops_and_reopen_bumps_generation(self):
        fake = FakeRkcif()
        camera = self.camera(fake)
        camera.open()
        camera.close()
        self.assertFalse(fake.streaming)
        self.assertEqual(camera.state, "stopped")
        self.assertIsNone(camera.fd)
        camera.open()
        self.assertEqual(camera.generation, 2)

    def test_lost_device(self):
        fake = FakeRkcif()
        camera = self.camera(fake)
        camera.open()

        def gone(fd, arg):
            raise OSError(errno.ENODEV, "No such device")
        fake._vidioc_dqbuf = gone
        with self.assertRaises(CameraError):
            camera.read()


if __name__ == "__main__":
    unittest.main()
