"""Minimal DRM/KMS output: one dumb buffer shown full screen, in pure Python.

Used by the camera preview (preview.py) to put an image on the kiosk's HDMI
screen without Weston, Godot or any library: the image of the ROCK 5C has
no /dev/fb0 (no fbdev emulation in the vendor kernel) and no GStreamer, so
the preview talks to the display controller directly, the same way v4l2.py
talks to the camera.

Sequence (the legacy KMS API, enough for one opaque buffer):
GETRESOURCES -> GETCONNECTOR (first connected one, preferred mode) ->
GETENCODER / possible_crtcs -> CREATE_DUMB (XRGB8888) -> MAP_DUMB + mmap ->
ADDFB -> SETCRTC. Closing puts back whatever the CRTC showed before.

Only one program can drive the screen (the DRM "master"): Weston (the game's
compositor) must be stopped first, otherwise SETCRTC is refused.

Structure sizes, field offsets and ioctl numbers were checked against the
uapi headers (drm.h, drm_mode.h; the vendor kernel's fields are identical):
see tests/test_kms.py.
"""

import errno
import mmap
import os
import struct
from array import array

_IOC_WRITE = 1
_IOC_READ = 2


def _iowr(nr, size):
    return ((_IOC_READ | _IOC_WRITE) << 30) | (size << 16) | (ord("d") << 8) | nr


CARD_RES = struct.Struct("<4Q8I")            # struct drm_mode_card_res
GET_CONNECTOR = struct.Struct("<4Q12I")      # struct drm_mode_get_connector
MODEINFO = struct.Struct("<I10H3I32s")       # struct drm_mode_modeinfo
GET_ENCODER = struct.Struct("<5I")           # struct drm_mode_get_encoder
CRTC = struct.Struct("<Q7I68s")              # struct drm_mode_crtc
CREATE_DUMB = struct.Struct("<6IQ")          # struct drm_mode_create_dumb
MAP_DUMB = struct.Struct("<IIQ")             # struct drm_mode_map_dumb
DESTROY_DUMB = struct.Struct("<I")           # struct drm_mode_destroy_dumb
FB_CMD = struct.Struct("<7I")                # struct drm_mode_fb_cmd

DRM_IOCTL_MODE_GETRESOURCES = _iowr(0xA0, CARD_RES.size)
DRM_IOCTL_MODE_GETCRTC = _iowr(0xA1, CRTC.size)
DRM_IOCTL_MODE_SETCRTC = _iowr(0xA2, CRTC.size)
DRM_IOCTL_MODE_GETENCODER = _iowr(0xA6, GET_ENCODER.size)
DRM_IOCTL_MODE_GETCONNECTOR = _iowr(0xA7, GET_CONNECTOR.size)
DRM_IOCTL_MODE_ADDFB = _iowr(0xAE, FB_CMD.size)
DRM_IOCTL_MODE_RMFB = _iowr(0xAF, 4)
DRM_IOCTL_MODE_CREATE_DUMB = _iowr(0xB2, CREATE_DUMB.size)
DRM_IOCTL_MODE_MAP_DUMB = _iowr(0xB3, MAP_DUMB.size)
DRM_IOCTL_MODE_DESTROY_DUMB = _iowr(0xB4, DESTROY_DUMB.size)

DRM_MODE_CONNECTED = 1            # drm_connector_status (libdrm's DRM_MODE_CONNECTED)
DRM_MODE_TYPE_PREFERRED = 1 << 3
CONNECTOR_TYPES = {11: "HDMI-A", 12: "HDMI-B", 10: "DisplayPort", 14: "eDP", 16: "DSI", 18: "Writeback"}
WRITEBACK = 18


class KmsError(Exception):
    pass


class Connector:
    __slots__ = ("id", "type", "type_id", "connected", "encoder_id", "encoders", "modes")

    def __init__(self, cid, ctype, type_id, connected, encoder_id, encoders, modes):
        self.id = cid
        self.type = ctype
        self.type_id = type_id
        self.connected = connected
        self.encoder_id = encoder_id
        self.encoders = encoders
        self.modes = modes            # raw 68-byte drm_mode_modeinfo

    @property
    def name(self):
        return "%s-%d" % (CONNECTOR_TYPES.get(self.type, "type%d" % self.type), self.type_id)


def mode_size(mode):
    """(width, height, refresh) of a raw drm_mode_modeinfo."""
    values = MODEINFO.unpack(mode)
    return values[1], values[6], values[11]


def preferred_mode(modes):
    for mode in modes:
        if MODEINFO.unpack(mode)[13] & DRM_MODE_TYPE_PREFERRED:
            return mode
    return modes[0] if modes else None


def _default_ioctl(fd, request, arg):
    import fcntl
    return fcntl.ioctl(fd, request, arg, True)


def _default_mapper(fd, length, offset):
    return mmap.mmap(fd, length, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE, offset=offset)


def _u32_array(count):
    return array("I", [0] * max(count, 1))


class KmsOutput:
    """The first connected screen, showing one XRGB8888 buffer (`buffer`,
    `pitch` bytes per line) after open()."""

    def __init__(self, card="/dev/dri/card0", ioctl=None, opener=None, mapper=None):
        self.card = card
        self._ioctl = ioctl or _default_ioctl
        self._open_node = opener or (lambda path, flags: os.open(path, flags))
        self._map = mapper or _default_mapper
        self.fd = None
        self.connector = None
        self.crtc_id = None
        self.width = self.height = self.pitch = 0
        self.refresh = 0
        self.buffer = None
        self._handle = None
        self._fb_id = None
        self._saved = None

    # --- discovery -------------------------------------------------------------

    def _resources(self):
        arg = bytearray(CARD_RES.size)
        self._ioctl(self.fd, DRM_IOCTL_MODE_GETRESOURCES, arg)
        counts = CARD_RES.unpack(arg)[4:8]
        fbs, crtcs, connectors, encoders = (_u32_array(n) for n in counts)
        arg = bytearray(CARD_RES.pack(fbs.buffer_info()[0], crtcs.buffer_info()[0], connectors.buffer_info()[0],
                                      encoders.buffer_info()[0], *counts, 0, 0, 0, 0))
        self._ioctl(self.fd, DRM_IOCTL_MODE_GETRESOURCES, arg)
        n_crtcs, n_connectors = CARD_RES.unpack(arg)[5:7]
        return list(crtcs)[:n_crtcs], list(connectors)[:n_connectors]

    def _connector(self, connector_id):
        # A first call with no arrays probes the connector (EDID, modes) and
        # returns the counts; the second fills the arrays.
        arg = bytearray(GET_CONNECTOR.pack(0, 0, 0, 0, 0, 0, 0, 0, connector_id, 0, 0, 0, 0, 0, 0, 0))
        self._ioctl(self.fd, DRM_IOCTL_MODE_GETCONNECTOR, arg)
        values = GET_CONNECTOR.unpack(arg)
        n_modes, n_props, n_encoders = values[4:7]
        modes = array("B", bytes(MODEINFO.size * max(n_modes, 1)))
        encoders = _u32_array(n_encoders)
        props = _u32_array(n_props)
        prop_values = array("Q", [0] * max(n_props, 1))
        arg = bytearray(GET_CONNECTOR.pack(encoders.buffer_info()[0], modes.buffer_info()[0], props.buffer_info()[0],
                                           prop_values.buffer_info()[0], n_modes, n_props, n_encoders,
                                           0, connector_id, 0, 0, 0, 0, 0, 0, 0))
        self._ioctl(self.fd, DRM_IOCTL_MODE_GETCONNECTOR, arg)
        values = GET_CONNECTOR.unpack(arg)
        n_modes = min(n_modes, values[4])
        n_encoders = min(n_encoders, values[6])
        raw = bytes(modes)
        mode_list = [raw[i * MODEINFO.size:(i + 1) * MODEINFO.size] for i in range(n_modes)]
        return Connector(connector_id, values[9], values[10], values[11] == DRM_MODE_CONNECTED, values[7],
                         list(encoders)[:n_encoders], mode_list)

    def screens(self):
        """Every connector of the card (probing them), writeback ones aside."""
        crtcs, connector_ids = self._resources()
        found = [self._connector(cid) for cid in connector_ids]
        return crtcs, [c for c in found if c.type != WRITEBACK]

    def _encoder_crtc(self, encoder_id):
        arg = bytearray(GET_ENCODER.pack(encoder_id, 0, 0, 0, 0))
        self._ioctl(self.fd, DRM_IOCTL_MODE_GETENCODER, arg)
        _, _, crtc_id, possible, _ = GET_ENCODER.unpack(arg)
        return crtc_id, possible

    def _pick_crtc(self, connector, crtcs):
        if connector.encoder_id:
            crtc_id, _ = self._encoder_crtc(connector.encoder_id)
            if crtc_id:
                return crtc_id
        for encoder_id in connector.encoders:
            _, possible = self._encoder_crtc(encoder_id)
            for index, crtc_id in enumerate(crtcs):
                if possible & (1 << index):
                    return crtc_id
        raise KmsError("%s: no display controller (CRTC) can drive it" % connector.name)

    # --- lifecycle ---------------------------------------------------------------

    def open_card(self):
        if self.fd is None:
            try:
                self.fd = self._open_node(self.card, os.O_RDWR | getattr(os, "O_CLOEXEC", 0))
            except OSError as exc:
                raise KmsError("%s: %s" % (self.card, exc.strerror or exc)) from None

    def find_screen(self):
        """(connector, crtcs) of the first connected screen, or (None, crtcs)."""
        self.open_card()
        crtcs, connectors = self.screens()
        for connector in connectors:
            if connector.connected and connector.modes:
                return connector, crtcs
        return None, crtcs

    def open(self):
        """Shows a black buffer on the first connected screen. Raises KmsError."""
        connector, crtcs = self.find_screen()
        if connector is None:
            raise KmsError("no screen connected (HDMI unplugged or switched off?)")
        mode = preferred_mode(connector.modes)
        width, height, refresh = mode_size(mode)
        crtc_id = self._pick_crtc(connector, crtcs)
        saved = bytearray(CRTC.pack(0, 0, crtc_id, 0, 0, 0, 0, 0, b""))
        try:
            self._ioctl(self.fd, DRM_IOCTL_MODE_GETCRTC, saved)
            self._saved = saved
        except OSError:
            self._saved = None
        arg = bytearray(CREATE_DUMB.pack(height, width, 32, 0, 0, 0, 0))
        self._ioctl(self.fd, DRM_IOCTL_MODE_CREATE_DUMB, arg)
        _, _, _, _, handle, pitch, size = CREATE_DUMB.unpack(arg)
        self._handle = handle
        arg = bytearray(MAP_DUMB.pack(handle, 0, 0))
        self._ioctl(self.fd, DRM_IOCTL_MODE_MAP_DUMB, arg)
        offset = MAP_DUMB.unpack(arg)[2]
        self.buffer = self._map(self.fd, size, offset)
        self.buffer[:] = bytes(size)
        arg = bytearray(FB_CMD.pack(0, width, height, pitch, 32, 24, handle))
        self._ioctl(self.fd, DRM_IOCTL_MODE_ADDFB, arg)
        self._fb_id = FB_CMD.unpack(arg)[0]
        connectors = array("I", [connector.id])
        arg = bytearray(CRTC.pack(connectors.buffer_info()[0], 1, crtc_id, self._fb_id, 0, 0, 0, 1, mode))
        try:
            self._ioctl(self.fd, DRM_IOCTL_MODE_SETCRTC, arg)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EPERM):
                raise KmsError("the screen is driven by another program (Weston? stop udg-game, udg-recovery "
                               "and udg-weston first)") from None
            raise KmsError("%s: cannot show the image: %s" % (connector.name, exc.strerror or exc)) from None
        self.connector, self.crtc_id = connector, crtc_id
        self.width, self.height, self.pitch, self.refresh = width, height, pitch, refresh

    def still_connected(self):
        if self.fd is None or self.connector is None:
            return False
        try:
            return self._connector(self.connector.id).connected
        except OSError:
            return False

    def close(self):
        if self.fd is None:
            return
        if self._saved is not None and self.crtc_id is not None:
            values = list(CRTC.unpack(self._saved))
            if values[3] and values[7]:            # it showed a buffer: put it back
                try:
                    connectors = array("I", [self.connector.id])
                    values[0], values[1] = connectors.buffer_info()[0], 1
                    self._ioctl(self.fd, DRM_IOCTL_MODE_SETCRTC, bytearray(CRTC.pack(*values)))
                except OSError:
                    pass
        if self.buffer is not None:
            try:
                self.buffer.close()
            except (AttributeError, BufferError, ValueError):
                pass
            self.buffer = None
        if self._fb_id is not None:
            try:
                self._ioctl(self.fd, DRM_IOCTL_MODE_RMFB, bytearray(struct.pack("<I", self._fb_id)))
            except OSError:
                pass
            self._fb_id = None
        if self._handle is not None:
            try:
                self._ioctl(self.fd, DRM_IOCTL_MODE_DESTROY_DUMB, bytearray(DESTROY_DUMB.pack(self._handle)))
            except OSError:
                pass
            self._handle = None
        try:
            os.close(self.fd)
        except OSError:
            pass
        self.fd = None
