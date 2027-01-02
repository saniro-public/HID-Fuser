"""Virtual controller outputs powered by HIDMaestro (HmBridge.dll).

Supports:
- DualSense Edge (054C:0DF2) with rear back buttons, front Fn buttons, touchpad click, mute, and calibrated IMU
- DualSense, DualShock 4 v2, Nintendo Switch Pro Controller, SInput / OpenPuck, Xbox Elite Series 2, Xbox 360
- Flydigi Vader 5 Pro (37D7:2401) native V2 protocol with M1-M4, C/Z, LM/RM, Circle, and replaced IMU
- Native cloning of either physical HID being fused ('native_pad' or 'native_gyro') via VID:PID catalog or live descriptor extraction
- Any of HIDMaestro's 344 embedded controller profiles ('profile:<id>')
"""
from collections import OrderedDict
import ctypes
import json
import os
import time
from . import drivers

# HMButton bitmask (must match HIDMaestro.HMButton)
HM_BTN = {
    "a":        1 << 0,
    "b":        1 << 1,
    "x":        1 << 2,
    "y":        1 << 3,
    "lb":       1 << 4,
    "rb":       1 << 5,
    "back":     1 << 6,
    "start":    1 << 7,
    "ls":       1 << 8,
    "rs":       1 << 9,
    "guide":    1 << 10,
    "touchpad": 1 << 11,
    "share":    1 << 12,
    "rp1":      1 << 13,  # RightPaddle  (DualSense Edge RB back paddle / Vader M1 / Elite P1)
    "lp1":      1 << 14,  # LeftPaddle   (DualSense Edge LB back paddle / Vader M2 / Elite P3)
    "misc":     1 << 15,  # Misc1        (DualSense Mic Mute / Switch Capture)
    "rp2":      1 << 16,  # RightPaddle2 (DualSense Edge Right Fn / Vader M3 / Elite P2)
    "lp2":      1 << 17,  # LeftPaddle2  (DualSense Edge Left Fn  / Vader M4 / Elite P4)
}

EXTRA_BTN = {
    "c":      1 << 0,
    "z":      1 << 1,
    "lm":     1 << 2,
    "rm":     1 << 3,
    "circle": 1 << 4,
}

# HMHat octant: 0=None, 1=N, 2=NE, 3=E, 4=SE, 5=S, 6=SW, 7=W, 8=NW
_HAT_MAP = {
    (0, 1):   1,
    (1, 1):   2,
    (1, 0):   3,
    (1, -1):  4,
    (0, -1):  5,
    (-1, -1): 6,
    (-1, 0):  7,
    (-1, 1):  8,
}

# Curated emulated controller presets shown in the output dropdown
PRESET_OUTPUTS = OrderedDict([
    ("dualsense-edge",           "DualSense Edge (PS5) [Gyro + Back Buttons + Fn]"),
    ("dualsense-edge-composite", "DualSense Edge USB Full (PS5) [Native Games / CoD / HD Haptics]"),
    ("dualsense-edge-usbip",     "DualSense Edge USB (PS5) [Fast USB/IP, No Audio]"),
    ("dualsense",                "DualSense (PS5) [Gyro + Touchpad]"),
    ("dualsense-composite",      "DualSense USB Full (PS5) [Native Games / CoD / HD Haptics]"),
    ("dualsense-usbip",          "DualSense USB (PS5) [Fast USB/IP, No Audio]"),
    ("switch-pro-usb",      "Nintendo Switch Pro Controller [Gyro]"),
    ("dualshock-4-v2",      "DualShock 4 v2 (PS4) [Gyro + Touchpad]"),
    ("sinput",              "SInput / OpenPuck [Gyro + 4 Paddles]"),
    ("flydigi-vader-5-pro", "Flydigi Vader 5 Pro [Gyro + M1-M4 + C/Z + LM/RM]"),
    ("vader-4-pro",         "Flydigi Vader 4 Pro [Paddles M1-M4]"),
    ("xbox-elite-v2",       "Xbox Elite Series 2 [4 Paddles, no gyro]"),
    ("xbox-360-wired",      "Xbox 360 Controller [XInput, no gyro]"),
])

LEGACY_ALIASES = {
    "ds4": "dualshock-4-v2",
    "x360": "xbox-360-wired",
}

_bridge = None


def _load_bridge():
    global _bridge
    if _bridge is not None:
        return _bridge

    candidates = [
        drivers.resource_path("drivers", "HmBridge.dll"),
        drivers.resource_path("HmBridge.dll"),
        os.path.abspath("HmBridge.dll"),
    ]
    lib = None
    last_err = None
    for p in candidates:
        if not os.path.exists(p):
            continue
        try:
            lib = ctypes.CDLL(p)
            break
        except OSError as e:
            last_err = e
    if lib is None:
        raise RuntimeError("Could not load HmBridge.dll (%s)" % (last_err or "file not found"))

    lib.hm_last_error.argtypes = []
    lib.hm_last_error.restype = ctypes.c_char_p

    lib.hm_init.argtypes = [ctypes.c_int]
    lib.hm_init.restype = ctypes.c_int

    lib.hm_list_profiles_json.argtypes = []
    lib.hm_list_profiles_json.restype = ctypes.c_char_p

    lib.hm_create_profile.argtypes = [ctypes.c_char_p]
    lib.hm_create_profile.restype = ctypes.c_int

    lib.hm_create_native_clone.argtypes = [ctypes.c_uint16, ctypes.c_uint16, ctypes.c_char_p]
    lib.hm_create_native_clone.restype = ctypes.c_int

    lib.hm_get_controller_info.argtypes = [ctypes.c_int]
    lib.hm_get_controller_info.restype = ctypes.c_char_p

    lib.hm_selftest_sony.argtypes = []
    lib.hm_selftest_sony.restype = ctypes.c_int

    lib.hm_submit_state.argtypes = [
        ctypes.c_int,     # handle
        ctypes.c_uint32,  # hmButtons
        ctypes.c_uint32,  # extraButtons
        ctypes.c_uint8,   # hat
        ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_float,  # lx, ly, rx, ry
        ctypes.c_float, ctypes.c_float,                                  # lt, rt
        ctypes.c_float, ctypes.c_float, ctypes.c_float,                  # gyroRadX, Y, Z
        ctypes.c_float, ctypes.c_float, ctypes.c_float,                  # accelMps2X, Y, Z
        ctypes.c_uint32,  # timestampUs
    ]
    lib.hm_submit_state.restype = ctypes.c_int

    lib.hm_submit_raw.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint8), ctypes.c_int]
    lib.hm_submit_raw.restype = ctypes.c_int

    lib.hm_poll_rumble.argtypes = [
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_uint16),
        ctypes.POINTER(ctypes.c_uint16),
        ctypes.POINTER(ctypes.c_uint16),
        ctypes.POINTER(ctypes.c_uint16),
    ]
    lib.hm_poll_rumble.restype = ctypes.c_int

    lib.hm_close_controller.argtypes = [ctypes.c_int]
    lib.hm_close_controller.restype = ctypes.c_int

    lib.hm_shutdown.argtypes = []
    lib.hm_shutdown.restype = None

    lib.hm_win_sensors_json.argtypes = []
    lib.hm_win_sensors_json.restype = ctypes.c_char_p

    lib.hm_win_sensor_open.argtypes = [ctypes.c_int]
    lib.hm_win_sensor_open.restype = ctypes.c_int

    lib.hm_win_sensor_read.argtypes = [
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_int),
    ]
    lib.hm_win_sensor_read.restype = ctypes.c_int

    lib.hm_win_sensor_close.argtypes = [ctypes.c_int]
    lib.hm_win_sensor_close.restype = ctypes.c_int

    lib.hm_gip_list_json.argtypes = []
    lib.hm_gip_list_json.restype = ctypes.c_char_p

    lib.hm_gip_switch_from_xinput.argtypes = []
    lib.hm_gip_switch_from_xinput.restype = ctypes.c_int

    lib.hm_gip_open.argtypes = [ctypes.c_uint16, ctypes.c_uint16, ctypes.c_char_p]
    lib.hm_gip_open.restype = ctypes.c_int

    lib.hm_gip_read.argtypes = [
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_uint32),
    ]
    lib.hm_gip_read.restype = ctypes.c_int

    lib.hm_gip_read_pad.argtypes = [
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_uint32),
    ]
    lib.hm_gip_read_pad.restype = ctypes.c_int

    lib.hm_gip_status.argtypes = [ctypes.c_int]
    lib.hm_gip_status.restype = ctypes.c_char_p

    lib.hm_gip_close.argtypes = [ctypes.c_int]
    lib.hm_gip_close.restype = ctypes.c_int

    lib.hm_gip_run_service.argtypes = [ctypes.c_char_p, ctypes.c_uint16, ctypes.c_uint16]
    lib.hm_gip_run_service.restype = ctypes.c_int

    _bridge = lib
    return lib


def list_win_sensors():
    """Return list of Windows Sensor API gyrometers: [{'index': int, 'name': str, 'hasAccel': bool}, ...]."""
    try:
        lib = _load_bridge()
        raw = lib.hm_win_sensors_json()
        if not raw:
            return []
        data = json.loads(raw.decode(errors="replace"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def open_win_sensor(index):
    lib = _load_bridge()
    h = int(lib.hm_win_sensor_open(int(index)))
    if h < 0:
        raise RuntimeError("Could not open Windows IMU sensor #%d" % int(index))
    return h


def read_win_sensor(handle):
    lib = _load_bridge()
    gx, gy, gz = ctypes.c_float(0.0), ctypes.c_float(0.0), ctypes.c_float(0.0)
    ax, ay, az = ctypes.c_float(0.0), ctypes.c_float(0.0), ctypes.c_float(0.0)
    has_acc = ctypes.c_int(0)
    rc = lib.hm_win_sensor_read(
        int(handle),
        ctypes.byref(gx), ctypes.byref(gy), ctypes.byref(gz),
        ctypes.byref(ax), ctypes.byref(ay), ctypes.byref(az),
        ctypes.byref(has_acc),
    )
    if rc == 1:
        gyro = (gx.value, gy.value, gz.value)
        accel = (ax.value, ay.value, az.value) if has_acc.value else None
        return rc, gyro, accel
    return rc, None, None


def close_win_sensor(handle):
    try:
        if handle >= 0:
            _load_bridge().hm_win_sensor_close(int(handle))
    except Exception:
        pass


def list_gip_devices():
    """Return list of GameSir Xbox GIP / XInput-1000Hz / HID-1022 devices detected via SetupAPI."""
    try:
        lib = _load_bridge()
        raw = lib.hm_gip_list_json()
        if not raw:
            return []
        data = json.loads(raw.decode(errors="replace"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def switch_gip_from_xinput():
    lib = _load_bridge()
    return int(lib.hm_gip_switch_from_xinput())


def open_gip(vid, pid, exe_path=""):
    lib = _load_bridge()
    ep = (exe_path or "").encode("utf-8")
    h = int(lib.hm_gip_open(int(vid), int(pid), ep))
    if h < 0:
        raise RuntimeError("Could not open Xbox GIP telemetry session for %04X:%04X" % (int(vid), int(pid)))
    return h


def read_gip(handle):
    lib = _load_bridge()
    gx, gy, gz = ctypes.c_float(0.0), ctypes.c_float(0.0), ctypes.c_float(0.0)
    ax, ay, az = ctypes.c_float(0.0), ctypes.c_float(0.0), ctypes.c_float(0.0)
    ex = ctypes.c_uint32(0)
    lt, rt = ctypes.c_float(0.0), ctypes.c_float(0.0)
    pkts = ctypes.c_uint32(0)
    rc = lib.hm_gip_read(
        int(handle),
        ctypes.byref(gx), ctypes.byref(gy), ctypes.byref(gz),
        ctypes.byref(ax), ctypes.byref(ay), ctypes.byref(az),
        ctypes.byref(ex),
        ctypes.byref(lt), ctypes.byref(rt),
        ctypes.byref(pkts),
    )
    if rc == 1:
        mask = ex.value
        extras = {
            "lp1": bool(mask & 1),
            "rp1": bool(mask & 2),
            "lp2": bool(mask & 4),
            "rp2": bool(mask & 8),
            "misc": bool(mask & 16),
            "guide": bool(mask & 32),
        }
        return rc, (gx.value, gy.value, gz.value), (ax.value, ay.value, az.value), extras, (lt.value, rt.value), int(pkts.value)
    return rc, None, None, None, None, int(pkts.value)


_GIP_PAD_BITS = (
    (0, "a"), (1, "b"), (2, "x"), (3, "y"),
    (4, "lb"), (5, "rb"), (6, "back"), (7, "start"),
    (8, "ls"), (9, "rs"), (10, "up"), (11, "down"),
    (12, "left"), (13, "right"), (14, "guide"), (15, "misc"),
    (16, "lp1"), (17, "rp1"), (18, "lp2"), (19, "rp2"),
)


def read_gip_pad(handle):
    lib = _load_bridge()
    mask = ctypes.c_uint32(0)
    lx, ly = ctypes.c_float(0.0), ctypes.c_float(0.0)
    rx, ry = ctypes.c_float(0.0), ctypes.c_float(0.0)
    lt, rt = ctypes.c_float(0.0), ctypes.c_float(0.0)
    pkts = ctypes.c_uint32(0)
    rc = lib.hm_gip_read_pad(
        int(handle),
        ctypes.byref(mask),
        ctypes.byref(lx), ctypes.byref(ly),
        ctypes.byref(rx), ctypes.byref(ry),
        ctypes.byref(lt), ctypes.byref(rt),
        ctypes.byref(pkts),
    )
    if rc == 1:
        m = mask.value
        btns = {name: bool(m & (1 << bit)) for bit, name in _GIP_PAD_BITS}
        return rc, btns, lx.value, ly.value, rx.value, ry.value, lt.value, rt.value, int(pkts.value)
    return rc, None, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, int(pkts.value)


def gip_status(handle):
    try:
        raw = _load_bridge().hm_gip_status(int(handle))
        return raw.decode(errors="replace") if raw else ""
    except Exception:
        return ""


def close_gip(handle):
    try:
        if handle >= 0:
            _load_bridge().hm_gip_close(int(handle))
    except Exception:
        pass


def run_gip_service(pipe_name, vid=0x3537, pid=0):
    lib = _load_bridge()
    return int(lib.hm_gip_run_service(pipe_name.encode("utf-8"), int(vid), int(pid)))


def last_error():
    lib = _load_bridge()
    err = lib.hm_last_error()
    return err.decode(errors="replace") if err else "unknown HIDMaestro error"


def init_bridge(install_driver=True):
    lib = _load_bridge()
    n = lib.hm_init(1 if install_driver else 0)
    if n < 0:
        raise RuntimeError("HIDMaestro init failed: %s" % last_error())
    return n


def list_catalog_profiles():
    """Return list of dicts for all deployable gamepad/joystick profiles in HIDMaestro."""
    lib = _load_bridge()
    raw = lib.hm_list_profiles_json()
    if not raw:
        return []
    return json.loads(raw.decode(errors="replace"))


def selftest_sony():
    lib = _load_bridge()
    init_bridge(install_driver=False)
    if lib.hm_selftest_sony() != 0:
        raise RuntimeError("hm_selftest_sony failed: %s" % last_error())


def normalize_output_key(key):
    if not key:
        return "dualsense-edge"
    return LEGACY_ALIASES.get(key, key)


_PRESET_VID_PIDS = {
    "dualsense-edge":           (0x054C, 0x0DF2),
    "dualsense-edge-composite": (0x054C, 0x0DF2),
    "dualsense-edge-usbip":     (0x054C, 0x0DF2),
    "dualsense":                (0x054C, 0x0CE6),
    "dualsense-composite":      (0x054C, 0x0CE6),
    "dualsense-usbip":          (0x054C, 0x0CE6),
    "dualshock-4-v2":      (0x054C, 0x09CC),
    "switch-pro-usb":      (0x057E, 0x2009),
    "sinput":              (0x2E8A, 0x10C6),
    "flydigi-vader-5-pro": (0x37D7, 0x2401),
    "vader-4-pro":         (0x37D7, 0x2401),
    "xbox-elite-v2":       (0x045E, 0x0B00),
    "xbox-360-wired":      (0x045E, 0x028E),
}


def resolve_output_vid_pid(output_key, native_target=None):
    """Return (vid, pid) for a virtual output profile, or (0, 0) for native clones / unknown IDs."""
    key = normalize_output_key(output_key)
    if key in ("native_pad", "native_gyro"):
        return (0, 0)
    if key.startswith("profile:"):
        key = key.split(":", 1)[1]
    vp = _PRESET_VID_PIDS.get(key.lower())
    if vp is not None:
        return vp
    try:
        key_low = key.lower()
        for p in list_catalog_profiles():
            if str(p.get("id", "")).lower() == key_low:
                return (int(p.get("vid", 0) or 0), int(p.get("pid", 0) or 0))
    except Exception:
        pass
    return (0, 0)


class MaestroOutput:
    """Active virtual controller managed through HIDMaestro."""

    def __init__(self, output_key, native_target=None):
        """
        output_key:
          - 'native_pad' or 'native_gyro' -> clones native_target={'vid': int, 'pid': int, 'name': str}
          - '<preset_id>' or 'profile:<id>' -> creates that HIDMaestro profile
        """
        self.lib = _load_bridge()
        init_bridge(install_driver=True)
        key = normalize_output_key(output_key)
        if key.startswith("profile:"):
            key = key.split(":", 1)[1]

        if key in ("native_pad", "native_gyro"):
            if not native_target or not (native_target.get("vid") or native_target.get("pid")):
                raise RuntimeError("Cannot clone native HID '%s': VID/PID unknown." % key)
            vid = int(native_target["vid"])
            pid = int(native_target["pid"])
            nm = (native_target.get("name") or "").encode("utf-8")
            self.handle = self.lib.hm_create_native_clone(vid, pid, nm)
        else:
            self.handle = self.lib.hm_create_profile(key.encode("utf-8"))

        if self.handle < 0:
            raise RuntimeError("Failed to create virtual output '%s': %s" % (key, last_error()))

        info_p = self.lib.hm_get_controller_info(self.handle)
        self.info = json.loads(info_p.decode(errors="replace")) if info_p else {"id": key, "mode": "catalog-profile"}
        self.mode = self.info.get("mode", "catalog-profile")
        self.profile_id = self.info.get("id", key)
        self.display_name = "%s (%04X:%04X, %s)" % (
            self.info.get("name", self.profile_id),
            self.info.get("vid", 0),
            self.info.get("pid", 0),
            self.mode,
        )
        self._t0 = time.perf_counter()
        self._r_low = ctypes.c_uint16(0)
        self._r_high = ctypes.c_uint16(0)
        self._r_lt = ctypes.c_uint16(0)
        self._r_rt = ctypes.c_uint16(0)

    @property
    def supports_native_flydigi_extras(self):
        return self.mode in ("flydigi-v2", "sinput")

    def send(self, s):
        b = s.buttons
        hm_mask = 0
        for k, bit in HM_BTN.items():
            if b.get(k):
                hm_mask |= bit

        extra_mask = 0
        for k, bit in EXTRA_BTN.items():
            if b.get(k):
                extra_mask |= bit

        dx = int(bool(b.get("right"))) - int(bool(b.get("left")))
        dy = int(bool(b.get("up"))) - int(bool(b.get("down")))
        hat = _HAT_MAP.get((dx, dy), 0)

        ts_us = int((time.perf_counter() - self._t0) * 1_000_000) & 0xFFFFFFFF
        gx, gy, gz = s.gyro
        ax, ay, az = s.accel

        rc = self.lib.hm_submit_state(
            self.handle,
            hm_mask,
            extra_mask,
            hat,
            float(s.lx), float(s.ly), float(s.rx), float(s.ry),
            float(s.lt), float(s.rt),
            float(gx), float(gy), float(gz),
            float(ax), float(ay), float(az),
            ts_us,
        )
        if rc < 0:
            raise RuntimeError("SubmitState failed: %s" % last_error())

    def prime(self, s):
        self.send(s)

    def diagnostics(self):
        p = self.lib.hm_get_controller_info(self.handle)
        if not p:
            return ""
        i = json.loads(p.decode(errors="replace"))
        frames = i.get("frames", 0)
        host_out = i.get("hostOutputs", 0)
        if self.mode == "sony-ds5-usb":
            backend = i.get("backend") or "umdf2"
            sony_mode = "umdf2-direct" if i.get("sonyDirect") else backend
            txt = "%s | frames %d, host output pkts %d (%s)" % (self.profile_id, frames, host_out, sony_mode)
        else:
            txt = "%s | frames %d, host output pkts %d" % (self.profile_id, frames, host_out)
        if self.mode in ("sony-ds5-usb", "catalog-profile") and "dualsense" in self.profile_id and host_out == 0 and frames > 1500:
            txt += " | Steam hasn't talked to it yet: Steam > Settings > Controller > enable PlayStation Support"
        return txt

    def send_raw(self, raw_bytes):
        arr = (ctypes.c_uint8 * len(raw_bytes)).from_buffer_copy(raw_bytes)
        rc = self.lib.hm_submit_raw(self.handle, arr, len(raw_bytes))
        if rc < 0:
            raise RuntimeError("SubmitRaw failed: %s" % last_error())

    def poll_rumble(self):
        if self.lib.hm_poll_rumble(
            self.handle,
            ctypes.byref(self._r_low),
            ctypes.byref(self._r_high),
            ctypes.byref(self._r_lt),
            ctypes.byref(self._r_rt),
        ):
            return (self._r_low.value, self._r_high.value, self._r_lt.value, self._r_rt.value)
        return None

    def close(self):
        if getattr(self, "handle", -1) >= 0:
            self.lib.hm_close_controller(self.handle)
            self.handle = -1
