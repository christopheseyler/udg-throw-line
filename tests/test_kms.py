"""DRM/KMS output against a fake display driver.

Expected numbers from a C program compiled against the uapi headers
(drm/drm.h, drm/drm_mode.h; the vendor kernel's structures have the same
fields): sizeof drm_mode_card_res 64, drm_mode_get_connector 80,
drm_mode_modeinfo 68, drm_mode_get_encoder 20, drm_mode_crtc 104,
drm_mode_create_dumb 32, drm_mode_map_dumb 16, drm_mode_fb_cmd 28;
offsetof get_connector.count_modes 32, .encoder_id 44, .connector_type 52,
.connection 60; modeinfo.hdisplay 4, .vdisplay 14, .vrefresh 24, .type 32,
.name 36; crtc.crtc_id 12, .fb_id 16, .mode_valid 32, .mode 36;
create_dumb.handle 16, .pitch 20, .size 24; map_dumb.offset 8.
"""

import ctypes
import errno
import struct
import unittest

from udg_throw_line import kms
from udg_throw_line.kms import (CARD_RES, CREATE_DUMB, CRTC, FB_CMD, GET_CONNECTOR, GET_ENCODER, MAP_DUMB, MODEINFO,
                                KmsError, KmsOutput)


class AbiTest(unittest.TestCase):
    def test_sizes(self):
        sizes = {CARD_RES: 64, GET_CONNECTOR: 80, MODEINFO: 68, GET_ENCODER: 20, CRTC: 104, CREATE_DUMB: 32,
                 MAP_DUMB: 16, kms.DESTROY_DUMB: 4, FB_CMD: 28}
        for layout, size in sizes.items():
            self.assertEqual(layout.size, size, layout.format)
        self.assertEqual(struct.calcsize("<4Q4I"), 48)          # .connector_id after encoder_id at 44
        self.assertEqual(struct.calcsize("<I5H"), 14)           # modeinfo.vdisplay
        self.assertEqual(struct.calcsize("<I10H"), 24)          # .vrefresh
        self.assertEqual(struct.calcsize("<Q6I"), 32)           # crtc.mode_valid

    def test_ioctl_numbers(self):
        expected = {
            "DRM_IOCTL_MODE_GETRESOURCES": 0xC04064A0, "DRM_IOCTL_MODE_GETCONNECTOR": 0xC05064A7,
            "DRM_IOCTL_MODE_GETENCODER": 0xC01464A6, "DRM_IOCTL_MODE_GETCRTC": 0xC06864A1,
            "DRM_IOCTL_MODE_SETCRTC": 0xC06864A2, "DRM_IOCTL_MODE_CREATE_DUMB": 0xC02064B2,
            "DRM_IOCTL_MODE_MAP_DUMB": 0xC01064B3, "DRM_IOCTL_MODE_DESTROY_DUMB": 0xC00464B4,
            "DRM_IOCTL_MODE_ADDFB": 0xC01C64AE, "DRM_IOCTL_MODE_RMFB": 0xC00464AF,
        }
        for name, value in expected.items():
            self.assertEqual(getattr(kms, name), value, name)
        self.assertEqual((kms.DRM_MODE_TYPE_PREFERRED, kms.CONNECTOR_TYPES[11]), (8, "HDMI-A"))


def mode(width, height, refresh, preferred=False):
    return MODEINFO.pack(148500, width, width + 88, width + 132, width + 280, 0, height, height + 4, height + 9,
                         height + 45, 0, refresh, 5, 0x40 | (kms.DRM_MODE_TYPE_PREFERRED if preferred else 0),
                         b"%dx%d" % (width, height))


class FakeDrm:
    FD = 950

    def __init__(self, hdmi_connected=True, master=True, encoder_bound=True):
        self.crtcs = [70, 85]
        hdmi_modes = [mode(1280, 720, 60), mode(1920, 1080, 60, preferred=True), mode(720, 576, 50)]
        # id: (type, type_id, connected, encoder_id, encoders, modes)
        self.connectors = {
            200: (18, 1, True, 0, [], [mode(1920, 1080, 60)]),                         # writeback
            201: (10, 1, False, 0, [301], []),                                          # DisplayPort, unplugged
            202: (11, 1, hdmi_connected, 300 if encoder_bound else 0, [300],
                  hdmi_modes if hdmi_connected else []),
        }
        self.encoders = {300: (85 if encoder_bound else 0, 0b10), 301: (0, 0b01)}
        self.master = master
        self.saved = (7, mode(1280, 720, 60))
        self.calls = []
        self.setcrtc = []
        self.mapped = None

    def opener(self, path, flags):
        self.calls.append(("open", path))
        return self.FD

    def mapper(self, fd, length, offset):
        self.calls.append(("mmap", length, offset))
        self.mapped = bytearray(b"\x55" * length)
        return self.mapped

    def ioctl(self, fd, request, arg):
        names = {value: name for name, value in vars(kms).items()
                 if name.startswith("DRM_IOCTL_") and isinstance(value, int)}
        name = names.get(request, hex(request))
        self.calls.append(name)
        return getattr(self, "_" + name.lower())(arg)

    def _drm_ioctl_mode_getresources(self, arg):
        values = list(CARD_RES.unpack(arg))
        ids = ([], self.crtcs, list(self.connectors), list(self.encoders))
        if values[4:8] != [0, 0, 0, 0]:
            for pointer, items in zip(values[0:4], ids):
                if items:
                    data = struct.pack("<%dI" % len(items), *items)
                    ctypes.memmove(pointer, data, len(data))
        values[4:8] = [len(items) for items in ids]
        arg[:] = CARD_RES.pack(*values)

    def _drm_ioctl_mode_getconnector(self, arg):
        values = list(GET_CONNECTOR.unpack(arg))
        ctype, type_id, connected, encoder_id, encoders, modes = self.connectors[values[8]]
        if values[4] or values[6]:
            ctypes.memmove(values[1], b"".join(modes), MODEINFO.size * len(modes))
            if encoders:
                data = struct.pack("<%dI" % len(encoders), *encoders)
                ctypes.memmove(values[0], data, len(data))
        values[4], values[5], values[6] = len(modes), 0, len(encoders)
        values[7], values[9], values[10], values[11] = encoder_id, ctype, type_id, 1 if connected else 2
        arg[:] = GET_CONNECTOR.pack(*values)

    def _drm_ioctl_mode_getencoder(self, arg):
        encoder_id = GET_ENCODER.unpack(arg)[0]
        crtc_id, possible = self.encoders[encoder_id]
        arg[:] = GET_ENCODER.pack(encoder_id, 2, crtc_id, possible, 0)

    def _drm_ioctl_mode_getcrtc(self, arg):
        values = list(CRTC.unpack(arg))
        values[3], values[7], values[8] = self.saved[0], 1, self.saved[1]
        arg[:] = CRTC.pack(*values)

    def _drm_ioctl_mode_create_dumb(self, arg):
        height, width, bpp, flags, _, _, _ = CREATE_DUMB.unpack(arg)
        pitch = (width * bpp // 8 + 63) // 64 * 64
        arg[:] = CREATE_DUMB.pack(height, width, bpp, flags, 5, pitch, pitch * height)

    def _drm_ioctl_mode_map_dumb(self, arg):
        handle, pad, _ = MAP_DUMB.unpack(arg)
        arg[:] = MAP_DUMB.pack(handle, pad, 0x100000000)

    def _drm_ioctl_mode_addfb(self, arg):
        values = list(FB_CMD.unpack(arg))
        values[0] = 42
        self.addfb = values
        arg[:] = FB_CMD.pack(*values)

    def _drm_ioctl_mode_setcrtc(self, arg):
        if not self.master:
            raise OSError(errno.EACCES, "Permission denied")
        values = CRTC.unpack(arg)
        connectors = struct.unpack("<%dI" % values[1], ctypes.string_at(values[0], 4 * values[1]))
        self.setcrtc.append((values[2], values[3], connectors, values[7], values[8]))

    def _drm_ioctl_mode_rmfb(self, arg):
        self.rmfb = struct.unpack("<I", arg)[0]

    def _drm_ioctl_mode_destroy_dumb(self, arg):
        self.destroyed = kms.DESTROY_DUMB.unpack(arg)[0]


def output(fake):
    return KmsOutput("/dev/dri/card0", ioctl=fake.ioctl, opener=fake.opener, mapper=fake.mapper)


class KmsOutputTest(unittest.TestCase):
    def test_open_shows_a_black_buffer_on_the_hdmi_screen(self):
        fake = FakeDrm()
        out = output(fake)
        out.open()
        self.assertEqual(out.connector.name, "HDMI-A-1")
        self.assertEqual((out.width, out.height, out.refresh), (1920, 1080, 60))     # preferred, not first
        self.assertEqual(out.pitch, 7680)
        self.assertEqual(out.crtc_id, 85)
        self.assertEqual(fake.calls.count("DRM_IOCTL_MODE_GETCONNECTOR"), 6)        # 3 connectors, 2 passes each
        self.assertIn(("mmap", 7680 * 1080, 0x100000000), fake.calls)
        self.assertEqual(bytes(out.buffer[:16]), bytes(16))                         # cleared
        self.assertEqual(fake.addfb, [42, 1920, 1080, 7680, 32, 24, 5])
        crtc, fb, connectors, valid, shown = fake.setcrtc[0]
        self.assertEqual((crtc, fb, connectors, valid), (85, 42, (202,), 1))
        self.assertEqual(kms.mode_size(shown), (1920, 1080, 60))

    def test_close_restores_the_previous_image(self):
        fake = FakeDrm()
        out = output(fake)
        out.open()
        out.close()
        crtc, fb, connectors, valid, shown = fake.setcrtc[1]
        self.assertEqual((crtc, fb, connectors), (85, 7, (202,)))
        self.assertEqual(kms.mode_size(shown), (1280, 720, 60))
        self.assertEqual((fake.rmfb, fake.destroyed), (42, 5))
        self.assertIsNone(out.fd)
        out.close()                                                                  # twice is harmless

    def test_crtc_from_the_encoder_mask_when_nothing_is_bound(self):
        fake = FakeDrm(encoder_bound=False)
        out = output(fake)
        out.open()
        self.assertEqual(out.crtc_id, 85)          # possible_crtcs 0b10 -> second CRTC

    def test_no_screen(self):
        fake = FakeDrm(hdmi_connected=False)
        out = output(fake)
        self.assertIsNone(out.find_screen()[0])
        with self.assertRaisesRegex(KmsError, "no screen"):
            out.open()

    def test_screen_owned_by_weston(self):
        out = output(FakeDrm(master=False))
        with self.assertRaisesRegex(KmsError, "Weston"):
            out.open()
        out.close()

    def test_missing_card(self):
        def opener(path, flags):
            raise FileNotFoundError(errno.ENOENT, "No such file or directory")
        out = KmsOutput("/dev/dri/card9", ioctl=FakeDrm().ioctl, opener=opener)
        with self.assertRaisesRegex(KmsError, "card9"):
            out.open()


if __name__ == "__main__":
    unittest.main()
