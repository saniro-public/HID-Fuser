"""Input sources: SDL3 (supports Flydigi Vader 5 Pro paddles/C/Z/LM/RM, OpenPuck/SInput,
DualSense Edge, Switch Pro/2, Xbox, DirectInput) plus Raw HID gyro & raw passthrough."""
import ctypes
import math
import os
import struct
import sys
import time
from . import drivers
from .state import State

SDL_INIT_JOYSTICK = 0x00000200
SDL_INIT_GAMEPAD  = 0x00002000
SDL_INIT_EVENTS   = 0x00004000
SDL_INIT_SENSOR   = 0x00008000

SDL_SENSOR_ACCEL = 1
SDL_SENSOR_GYRO  = 2

SDL_AXIS_LEFTX         = 0
SDL_AXIS_LEFTY         = 1
SDL_AXIS_RIGHTX        = 2
SDL_AXIS_RIGHTY        = 3
SDL_AXIS_LEFT_TRIGGER  = 4
SDL_AXIS_RIGHT_TRIGGER = 5

SDL_EVENT_JOYSTICK_UPDATE_COMPLETE = 0x608
SDL_EVENT_GAMEPAD_SENSOR_UPDATE    = 0x659
SDL_EVENT_GAMEPAD_UPDATE_COMPLETE  = 0x65A
SDL_EVENT_SENSOR_UPDATE            = 0x1200

# SDL3 SDL_GamepadButton enum -> normalized State button key
_BTN_MAP = {
    0:  "a",         # SOUTH
    1:  "b",         # EAST
    2:  "x",         # WEST
    3:  "y",         # NORTH
    4:  "back",
    5:  "guide",
    6:  "start",
    7:  "ls",
    8:  "rs",
    9:  "lb",
    10: "rb",
    11: "up",
    12: "down",
    13: "left",
    14: "right",
    15: "misc",      # MISC1 (Mute / Share / Capture)
    16: "rp1",       # RIGHT_PADDLE1 (DualSense Edge RB back paddle / Flydigi M1 / Elite P1)
    17: "lp1",       # LEFT_PADDLE1  (DualSense Edge LB back paddle / Flydigi M2 / Elite P3)
    18: "rp2",       # RIGHT_PADDLE2 (DualSense Edge Right Fn / Flydigi M3 / Elite P2)
    19: "lp2",       # LEFT_PADDLE2  (DualSense Edge Left Fn  / Flydigi M4 / Elite P4)
    20: "touchpad",  # TOUCHPAD click
    21: "c",         # MISC2 (Flydigi C)
    22: "z",         # MISC3 (Flydigi Z)
    23: "lm",        # MISC4 (Flydigi LM)
    24: "rm",        # MISC5 (Flydigi RM)
    25: "circle",    # MISC6 (Flydigi Circle)
}

_sdl = None
_initialized = False


def _load_sdl3():
    global _sdl
    if _sdl is not None:
        return _sdl

    candidates = [
        drivers.resource_path("drivers", "SDL3.dll"),
        drivers.resource_path("SDL3.dll"),
        "SDL3.dll",
        "libSDL3.so.0",
        "libSDL3.so",
    ]
    last_err = None
    lib = None
    for p in candidates:
        if os.path.sep in p and not os.path.exists(p):
            continue
        try:
            lib = ctypes.CDLL(p)
            break
        except OSError as e:
            last_err = e
    if lib is None:
        raise RuntimeError("Could not load SDL3.dll (%s)" % last_err)

    lib.SDL_SetHint.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    lib.SDL_SetHint.restype = ctypes.c_bool
    lib.SDL_Init.argtypes = [ctypes.c_uint32]
    lib.SDL_Init.restype = ctypes.c_bool
    lib.SDL_Quit.argtypes = []
    lib.SDL_Quit.restype = None
    lib.SDL_GetError.argtypes = []
    lib.SDL_GetError.restype = ctypes.c_char_p
    lib.SDL_free.argtypes = [ctypes.c_void_p]
    lib.SDL_free.restype = None
    lib.SDL_PumpEvents.argtypes = []
    lib.SDL_PumpEvents.restype = None
    lib.SDL_UpdateGamepads.argtypes = []
    lib.SDL_UpdateGamepads.restype = None
    lib.SDL_FlushEvents.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    lib.SDL_FlushEvents.restype = None
    lib.SDL_SetEventEnabled.argtypes = [ctypes.c_uint32, ctypes.c_bool]
    lib.SDL_SetEventEnabled.restype = None

    lib.SDL_GetGamepads.argtypes = [ctypes.POINTER(ctypes.c_int)]
    lib.SDL_GetGamepads.restype = ctypes.c_void_p
    lib.SDL_GetJoysticks.argtypes = [ctypes.POINTER(ctypes.c_int)]
    lib.SDL_GetJoysticks.restype = ctypes.c_void_p
    lib.SDL_IsGamepad.argtypes = [ctypes.c_uint32]
    lib.SDL_IsGamepad.restype = ctypes.c_bool

    lib.SDL_GetGamepadNameForID.argtypes = [ctypes.c_uint32]
    lib.SDL_GetGamepadNameForID.restype = ctypes.c_char_p
    lib.SDL_GetGamepadPathForID.argtypes = [ctypes.c_uint32]
    lib.SDL_GetGamepadPathForID.restype = ctypes.c_char_p
    lib.SDL_GetGamepadVendorForID.argtypes = [ctypes.c_uint32]
    lib.SDL_GetGamepadVendorForID.restype = ctypes.c_uint16
    lib.SDL_GetGamepadProductForID.argtypes = [ctypes.c_uint32]
    lib.SDL_GetGamepadProductForID.restype = ctypes.c_uint16

    lib.SDL_GetJoystickNameForID.argtypes = [ctypes.c_uint32]
    lib.SDL_GetJoystickNameForID.restype = ctypes.c_char_p
    lib.SDL_GetJoystickPathForID.argtypes = [ctypes.c_uint32]
    lib.SDL_GetJoystickPathForID.restype = ctypes.c_char_p
    lib.SDL_GetJoystickVendorForID.argtypes = [ctypes.c_uint32]
    lib.SDL_GetJoystickVendorForID.restype = ctypes.c_uint16
    lib.SDL_GetJoystickProductForID.argtypes = [ctypes.c_uint32]
    lib.SDL_GetJoystickProductForID.restype = ctypes.c_uint16

    lib.SDL_OpenGamepad.argtypes = [ctypes.c_uint32]
    lib.SDL_OpenGamepad.restype = ctypes.c_void_p
    lib.SDL_CloseGamepad.argtypes = [ctypes.c_void_p]
    lib.SDL_CloseGamepad.restype = None
    lib.SDL_GetGamepadName.argtypes = [ctypes.c_void_p]
    lib.SDL_GetGamepadName.restype = ctypes.c_char_p
    lib.SDL_GetGamepadPath.argtypes = [ctypes.c_void_p]
    lib.SDL_GetGamepadPath.restype = ctypes.c_char_p
    lib.SDL_GetGamepadSerial.argtypes = [ctypes.c_void_p]
    lib.SDL_GetGamepadSerial.restype = ctypes.c_char_p
    lib.SDL_GetGamepadVendor.argtypes = [ctypes.c_void_p]
    lib.SDL_GetGamepadVendor.restype = ctypes.c_uint16
    lib.SDL_GetGamepadProduct.argtypes = [ctypes.c_void_p]
    lib.SDL_GetGamepadProduct.restype = ctypes.c_uint16

    lib.SDL_GamepadHasButton.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.SDL_GamepadHasButton.restype = ctypes.c_bool
    lib.SDL_GetGamepadButton.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.SDL_GetGamepadButton.restype = ctypes.c_bool
    lib.SDL_GetGamepadAxis.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.SDL_GetGamepadAxis.restype = ctypes.c_int16

    lib.SDL_GamepadHasSensor.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.SDL_GamepadHasSensor.restype = ctypes.c_bool
    lib.SDL_SetGamepadSensorEnabled.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_bool]
    lib.SDL_SetGamepadSensorEnabled.restype = ctypes.c_bool
    lib.SDL_GetGamepadSensorData.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_float), ctypes.c_int
    ]
    lib.SDL_GetGamepadSensorData.restype = ctypes.c_bool

    lib.SDL_RumbleGamepad.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_uint32]
    lib.SDL_RumbleGamepad.restype = ctypes.c_bool
    lib.SDL_RumbleGamepadTriggers.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_uint32]
    lib.SDL_RumbleGamepadTriggers.restype = ctypes.c_bool

    lib.SDL_OpenJoystick.argtypes = [ctypes.c_uint32]
    lib.SDL_OpenJoystick.restype = ctypes.c_void_p
    lib.SDL_CloseJoystick.argtypes = [ctypes.c_void_p]
    lib.SDL_CloseJoystick.restype = None
    for fn in ("SDL_GetNumJoystickButtons", "SDL_GetNumJoystickAxes", "SDL_GetNumJoystickHats"):
        getattr(lib, fn).argtypes = [ctypes.c_void_p]
        getattr(lib, fn).restype = ctypes.c_int
    lib.SDL_GetJoystickButton.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.SDL_GetJoystickButton.restype = ctypes.c_bool
    lib.SDL_GetJoystickAxis.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.SDL_GetJoystickAxis.restype = ctypes.c_int16
    lib.SDL_GetJoystickHat.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.SDL_GetJoystickHat.restype = ctypes.c_uint8
    lib.SDL_RumbleJoystick.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_uint32]
    lib.SDL_RumbleJoystick.restype = ctypes.c_bool
    lib.SDL_GamepadConnected.argtypes = [ctypes.c_void_p]
    lib.SDL_GamepadConnected.restype = ctypes.c_bool
    lib.SDL_JoystickConnected.argtypes = [ctypes.c_void_p]
    lib.SDL_JoystickConnected.restype = ctypes.c_bool

    _sdl = lib
    return lib


def _is_noise_joystick(d):
    """Unmapped joysticks that are clearly not controllers (keyboards/mice report as joysticks rarely)."""
    n = d["name"].lower()
    return any(w in n for w in ("keyboard", "mouse", "touchpad", "consumer control"))


def init(force_reinit=False):
    global _initialized
    lib = _load_sdl3()
    if _initialized:
        lib.SDL_PumpEvents()
        lib.SDL_UpdateGamepads()
        return
    lib.SDL_SetHint(b"SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", b"1")
    lib.SDL_SetHint(b"SDL_JOYSTICK_HIDAPI", b"1")
    lib.SDL_SetHint(b"SDL_JOYSTICK_WGI", b"0")
    lib.SDL_SetHint(b"SDL_JOYSTICK_RAWINPUT", b"0")
    lib.SDL_SetHint(b"SDL_JOYSTICK_GAMEINPUT", b"0")
    lib.SDL_SetHint(b"SDL_JOYSTICK_GAMEINPUT_RAW", b"0")
    if not lib.SDL_Init(SDL_INIT_GAMEPAD | SDL_INIT_JOYSTICK | SDL_INIT_SENSOR | SDL_INIT_EVENTS):
        err = lib.SDL_GetError()
        raise RuntimeError("SDL3 init failed: %s" % (err.decode(errors="replace") if err else "unknown"))
    lib.SDL_SetEventEnabled(SDL_EVENT_JOYSTICK_UPDATE_COMPLETE, False)
    lib.SDL_SetEventEnabled(SDL_EVENT_GAMEPAD_SENSOR_UPDATE, False)
    lib.SDL_SetEventEnabled(SDL_EVENT_GAMEPAD_UPDATE_COMPLETE, False)
    lib.SDL_SetEventEnabled(SDL_EVENT_SENSOR_UPDATE, False)
    _initialized = True
    lib.SDL_PumpEvents()
    lib.SDL_UpdateGamepads()


def pump():
    lib = _load_sdl3()
    lib.SDL_PumpEvents()
    lib.SDL_UpdateGamepads()


def pump_fast():
    """Single gamepad/joystick update pass safe for the background worker thread."""
    lib = _load_sdl3()
    lib.SDL_UpdateGamepads()


def flush_events():
    """Discard queued SDL events so the queue never grows unbounded while still allowing SDL_GamepadEventWatcher updates."""
    lib = _load_sdl3()
    lib.SDL_FlushEvents(0, 0xFFFFFFFF)


def set_hidapi_ignore_devices(vid_pids):
    """Set SDL_HIDAPI_IGNORE_DEVICES hint (e.g. '0x054c/0x0df2') so SDL3 skips our virtual output."""
    lib = _load_sdl3()
    items = ["0x%04x/0x%04x" % (int(v) & 0xFFFF, int(p) & 0xFFFF) for v, p in (vid_pids or ()) if v or p]
    val = ",".join(items)
    lib.SDL_SetHint(b"SDL_HIDAPI_IGNORE_DEVICES", val.encode("ascii"))


def _is_virtual_sdl_device(lib, jid, path_str):
    if drivers.is_virtual_device_path(path_str):
        return True
    gp = lib.SDL_OpenGamepad(jid)
    if gp:
        try:
            ser_p = lib.SDL_GetGamepadSerial(gp)
            ser = ser_p.decode(errors="replace") if ser_p else ""
            if ser.upper().startswith("HM-CTL-") or ser.upper().startswith("02-48-4D-") or ser.upper().startswith("02:48:4D:"):
                return True
        finally:
            lib.SDL_CloseGamepad(gp)
    return False


def list_devices(include_virtual=False):
    """Return list of dicts for connected physical joysticks/gamepads."""
    init()
    lib = _load_sdl3()
    lib.SDL_PumpEvents()
    lib.SDL_UpdateGamepads()

    count = ctypes.c_int(0)
    ptr = lib.SDL_GetJoysticks(ctypes.byref(count))
    if not ptr or count.value <= 0:
        if ptr:
            lib.SDL_free(ptr)
        return []

    try:
        ids = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_uint32 * count.value)).contents[:]
    finally:
        lib.SDL_free(ptr)

    virt_tokens = set() if include_virtual else drivers.virtual_path_tokens()
    devices = []
    for jid in ids:
        is_gc = bool(lib.SDL_IsGamepad(jid))
        if is_gc:
            nm_p = lib.SDL_GetGamepadNameForID(jid)
            pt_p = lib.SDL_GetGamepadPathForID(jid)
            vid = int(lib.SDL_GetGamepadVendorForID(jid))
            pid = int(lib.SDL_GetGamepadProductForID(jid))
        else:
            nm_p = lib.SDL_GetJoystickNameForID(jid)
            pt_p = lib.SDL_GetJoystickPathForID(jid)
            vid = int(lib.SDL_GetJoystickVendorForID(jid))
            pid = int(lib.SDL_GetJoystickProductForID(jid))

        name = nm_p.decode(errors="replace") if nm_p else ("Device %04X:%04X" % (vid, pid))
        path = pt_p.decode(errors="replace") if pt_p else ""

        if not include_virtual:
            low = path.lower()
            if "hidmaestro" in low or "#hm_" in low or any(t and t in low for t in virt_tokens):
                continue
            if is_gc and _is_virtual_sdl_device(lib, jid, path):
                continue

        has_gyro = False
        has_accel = False
        has_paddles = False
        has_extra = False
        if is_gc:
            gp = lib.SDL_OpenGamepad(jid)
            if gp:
                try:
                    has_gyro = bool(lib.SDL_GamepadHasSensor(gp, SDL_SENSOR_GYRO))
                    has_accel = bool(lib.SDL_GamepadHasSensor(gp, SDL_SENSOR_ACCEL))
                    has_paddles = any(
                        bool(lib.SDL_GamepadHasButton(gp, b)) for b in (16, 17, 18, 19)
                    )
                    has_extra = any(
                        bool(lib.SDL_GamepadHasButton(gp, b)) for b in (20, 21, 22, 23, 24, 25)
                    )
                finally:
                    lib.SDL_CloseGamepad(gp)

        devices.append({
            "jid": int(jid),
            "name": name,
            "vid": vid,
            "pid": pid,
            "path": path,
            "is_gamepad": is_gc,
            "has_gyro": has_gyro,
            "has_accel": has_accel,
            "has_paddles": has_paddles,
            "has_extra": has_extra,
        })
    return devices


def find_device(spec, require_gyro=False):
    """Find a physical SDL3 gamepad matching spec (dict with vid/pid/path/match or name substring)."""
    devs = [d for d in list_devices(include_virtual=False) if d["is_gamepad"] or not _is_noise_joystick(d)]
    devs.sort(key=lambda d: not d["is_gamepad"])
    if require_gyro:
        devs = [d for d in devs if d["has_gyro"]]
    if not devs:
        return None

    if isinstance(spec, str):
        spec = {"match": spec}
    path = (spec.get("path") or "").lower()
    vid = spec.get("vid") or 0
    pid = spec.get("pid") or 0
    match = (spec.get("match") or "").lower()

    if path:
        for d in devs:
            if d["path"].lower() == path:
                return d
    if vid and pid:
        for d in devs:
            if d["vid"] == vid and d["pid"] == pid:
                return d
    if vid and not pid:
        for d in devs:
            if d["vid"] == vid:
                return d
    if match:
        for d in devs:
            if match in d["name"].lower():
                return d
    return None


class SdlPad:
    """Reads a physical game controller through SDL3 (buttons, paddles, extra buttons, sticks, triggers, IMU)."""

    def __init__(self, dev_info, enable_sensors=True):
        self.lib = _load_sdl3()
        self.jid = dev_info["jid"]
        self.gc = self.lib.SDL_OpenGamepad(self.jid)
        if not self.gc:
            err = self.lib.SDL_GetError()
            raise RuntimeError("Failed to open gamepad '%s': %s" % (
                dev_info.get("name"), err.decode(errors="replace") if err else "unknown"
            ))
        nm_p = self.lib.SDL_GetGamepadName(self.gc)
        self.name = nm_p.decode(errors="replace") if nm_p else dev_info["name"]
        self.vid = int(self.lib.SDL_GetGamepadVendor(self.gc)) or dev_info.get("vid", 0)
        self.pid = int(self.lib.SDL_GetGamepadProduct(self.gc)) or dev_info.get("pid", 0)
        pt_p = self.lib.SDL_GetGamepadPath(self.gc)
        self.path = pt_p.decode(errors="replace") if pt_p else dev_info.get("path", "")

        self.has_gyro = bool(self.lib.SDL_GamepadHasSensor(self.gc, SDL_SENSOR_GYRO))
        self.has_accel = bool(self.lib.SDL_GamepadHasSensor(self.gc, SDL_SENSOR_ACCEL))
        self._sensors_enabled = False
        if enable_sensors:
            self.enable_sensors()
        self._gbuf = (ctypes.c_float * 3)()
        self._abuf = (ctypes.c_float * 3)()

    def enable_sensors(self):
        if self._sensors_enabled or not self.gc:
            return
        if self.has_gyro:
            self.lib.SDL_SetGamepadSensorEnabled(self.gc, SDL_SENSOR_GYRO, True)
        if self.has_accel:
            self.lib.SDL_SetGamepadSensorEnabled(self.gc, SDL_SENSOR_ACCEL, True)
        self._sensors_enabled = True

    def _axis(self, a):
        v = int(self.lib.SDL_GetGamepadAxis(self.gc, a))
        return max(-1.0, min(1.0, v / 32767.0))

    def read_pad(self, s: State, deadzone: float = 0.0):
        for sdl_btn, key in _BTN_MAP.items():
            s.buttons[key] = bool(self.lib.SDL_GetGamepadButton(self.gc, sdl_btn))
        lx, ly = self._axis(SDL_AXIS_LEFTX), -self._axis(SDL_AXIS_LEFTY)
        rx, ry = self._axis(SDL_AXIS_RIGHTX), -self._axis(SDL_AXIS_RIGHTY)
        if deadzone > 0.0:
            if (lx * lx + ly * ly) ** 0.5 < deadzone:
                lx = ly = 0.0
            if (rx * rx + ry * ry) ** 0.5 < deadzone:
                rx = ry = 0.0
        s.lx, s.ly = lx, ly
        s.rx, s.ry = rx, ry
        s.lt = max(0.0, self._axis(SDL_AXIS_LEFT_TRIGGER))
        s.rt = max(0.0, self._axis(SDL_AXIS_RIGHT_TRIGGER))

    def read_motion(self):
        gyro = accel = None
        if self.has_gyro and self.lib.SDL_GetGamepadSensorData(self.gc, SDL_SENSOR_GYRO, self._gbuf, 3):
            gyro = (float(self._gbuf[0]), float(self._gbuf[1]), float(self._gbuf[2]))
        if self.has_accel and self.lib.SDL_GetGamepadSensorData(self.gc, SDL_SENSOR_ACCEL, self._abuf, 3):
            accel = (float(self._abuf[0]), float(self._abuf[1]), float(self._abuf[2]))
        return gyro, accel

    def send_rumble(self, low16, high16, lt16=0, rt16=0):
        try:
            ok = bool(self.lib.SDL_RumbleGamepad(self.gc, int(low16) & 0xFFFF, int(high16) & 0xFFFF, 0))
            if lt16 or rt16:
                self.lib.SDL_RumbleGamepadTriggers(self.gc, int(lt16) & 0xFFFF, int(rt16) & 0xFFFF, 0)
            return ok
        except Exception:
            return False

    def is_connected(self):
        return bool(self.gc and self.lib.SDL_GamepadConnected(self.gc))

    def close(self):
        if self.gc:
            self.lib.SDL_CloseGamepad(self.gc)
            self.gc = None


class SdlJoystickPad:
    """Fallback for native-HID controllers SDL has no gamepad mapping for (e.g. custom firmware).
    Uses the raw SDL joystick interface with a conventional layout guess."""

    # raw button index -> normalized key (XInput-like order, extras become paddles/C/Z)
    _BTNS = ["a", "b", "x", "y", "lb", "rb", "back", "start", "ls", "rs", "guide",
             "rp1", "lp1", "rp2", "lp2", "c", "z", "misc", "touchpad"]

    def __init__(self, dev_info):
        self.lib = _load_sdl3()
        self.jid = dev_info["jid"]
        self.js = self.lib.SDL_OpenJoystick(self.jid)
        if not self.js:
            err = self.lib.SDL_GetError()
            raise RuntimeError("Failed to open joystick '%s': %s" % (
                dev_info.get("name"), err.decode(errors="replace") if err else "unknown"))
        self.name = dev_info["name"]
        self.vid = dev_info.get("vid", 0)
        self.pid = dev_info.get("pid", 0)
        self.path = dev_info.get("path", "")
        self.has_gyro = False
        self.has_accel = False
        self.nb = self.lib.SDL_GetNumJoystickButtons(self.js)
        self.na = self.lib.SDL_GetNumJoystickAxes(self.js)
        self.nh = self.lib.SDL_GetNumJoystickHats(self.js)

    def _axis(self, i):
        if i >= self.na:
            return 0.0
        return max(-1.0, min(1.0, int(self.lib.SDL_GetJoystickAxis(self.js, i)) / 32767.0))

    def _trig(self, i):
        if i >= self.na:
            return 0.0
        v = int(self.lib.SDL_GetJoystickAxis(self.js, i)) / 32767.0
        return max(0.0, min(1.0, (v + 1.0) / 2.0))

    def read_pad(self, s: State, deadzone: float = 0.0):
        for i, key in enumerate(self._BTNS):
            s.buttons[key] = bool(i < self.nb and self.lib.SDL_GetJoystickButton(self.js, i))
        up = down = left = right = False
        if self.nh > 0:
            h = int(self.lib.SDL_GetJoystickHat(self.js, 0))
            up, right, down, left = bool(h & 1), bool(h & 2), bool(h & 4), bool(h & 8)
        s.buttons["up"], s.buttons["down"], s.buttons["left"], s.buttons["right"] = up, down, left, right
        lx, ly = self._axis(0), -self._axis(1)
        rx, ry = self._axis(2), -self._axis(3)
        if deadzone > 0.0:
            if (lx * lx + ly * ly) ** 0.5 < deadzone:
                lx = ly = 0.0
            if (rx * rx + ry * ry) ** 0.5 < deadzone:
                rx = ry = 0.0
        s.lx, s.ly, s.rx, s.ry = lx, ly, rx, ry
        s.lt, s.rt = self._trig(4), self._trig(5)
        if self.na < 6 and self.vid == GAMESIR_VID and self.pid == 0x1022 and self.nb >= 10:
            if s.lt == 0.0 and self.lib.SDL_GetJoystickButton(self.js, 8):
                s.lt = 1.0
            if s.rt == 0.0 and self.lib.SDL_GetJoystickButton(self.js, 9):
                s.rt = 1.0

    def read_motion(self):
        return None, None

    def send_rumble(self, low16, high16, lt16=0, rt16=0):
        try:
            return bool(self.lib.SDL_RumbleJoystick(self.js, int(low16) & 0xFFFF, int(high16) & 0xFFFF, 0))
        except Exception:
            return False

    def is_connected(self):
        return bool(self.js and self.lib.SDL_JoystickConnected(self.js))

    def close(self):
        if self.js:
            self.lib.SDL_CloseJoystick(self.js)
            self.js = None


_xinput_api = None
_XINPUT_NON_KEYS = (
    "misc", "rp1", "lp1", "rp2", "lp2", "touchpad", "c", "z", "lm", "rm", "circle"
)
_XINPUT_BTN_BITS = (
    (0x0001, "up"),
    (0x0002, "down"),
    (0x0004, "left"),
    (0x0008, "right"),
    (0x0010, "start"),
    (0x0020, "back"),
    (0x0040, "ls"),
    (0x0080, "rs"),
    (0x0100, "lb"),
    (0x0200, "rb"),
    (0x0400, "guide"),
    (0x1000, "a"),
    (0x2000, "b"),
    (0x4000, "x"),
    (0x8000, "y"),
)


class _XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", ctypes.c_uint16),
        ("bLeftTrigger", ctypes.c_uint8),
        ("bRightTrigger", ctypes.c_uint8),
        ("sThumbLX", ctypes.c_int16),
        ("sThumbLY", ctypes.c_int16),
        ("sThumbRX", ctypes.c_int16),
        ("sThumbRY", ctypes.c_int16),
    ]


class _XINPUT_STATE(ctypes.Structure):
    _fields_ = [
        ("dwPacketNumber", ctypes.c_uint32),
        ("Gamepad", _XINPUT_GAMEPAD),
    ]


class _XINPUT_VIBRATION(ctypes.Structure):
    _fields_ = [
        ("wLeftMotorSpeed", ctypes.c_uint16),
        ("wRightMotorSpeed", ctypes.c_uint16),
    ]


def _load_xinput():
    """Return (lib, get_state_fn, set_state_fn) for xinput1_4/1_3/9_1_0, or raise RuntimeError."""
    global _xinput_api
    if _xinput_api is not None:
        return _xinput_api
    if sys.platform != "win32":
        raise RuntimeError("XInput is Windows-only")
    last_err = None
    for dll_name in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
        try:
            lib = ctypes.WinDLL(dll_name)
        except OSError as e:
            last_err = e
            continue
        get_state = None
        try:
            # Ordinal 100 is XInputGetStateEx (identical layout + Guide bit 0x0400).
            fn_ex = lib[100]
            fn_ex.argtypes = [ctypes.c_uint32, ctypes.POINTER(_XINPUT_STATE)]
            fn_ex.restype = ctypes.c_uint32
            get_state = fn_ex
        except (AttributeError, OSError, ValueError):
            get_state = None
        if get_state is None:
            try:
                fn = lib.XInputGetState
                fn.argtypes = [ctypes.c_uint32, ctypes.POINTER(_XINPUT_STATE)]
                fn.restype = ctypes.c_uint32
                get_state = fn
            except (AttributeError, OSError) as e:
                last_err = e
                continue
        set_state = None
        try:
            ss = lib.XInputSetState
            ss.argtypes = [ctypes.c_uint32, ctypes.POINTER(_XINPUT_VIBRATION)]
            ss.restype = ctypes.c_uint32
            set_state = ss
        except (AttributeError, OSError):
            pass
        _xinput_api = (lib, get_state, set_state)
        return _xinput_api
    raise RuntimeError("Could not load XInput DLL (%s)" % last_err)


def _parse_xinput_slot(path):
    """Parse 'XInput#<0..3>' (case-insensitive) into an integer slot index, else None."""
    if not path:
        return None
    low = str(path).strip().lower()
    if not low.startswith("xinput#"):
        return None
    rest = low[7:]
    if len(rest) == 1 and rest in "0123":
        return int(rest)
    return None


class XInputPad:
    """Direct 1000+ Hz Windows XInput reader bypassing SDL3's GameInput and per-tick battery ioctl."""

    def __init__(self, slot, dev_info):
        self.slot = int(slot)
        _, self._get_state, self._set_state = _load_xinput()
        self._state = _XINPUT_STATE()
        self._vib = _XINPUT_VIBRATION()
        rc = self._get_state(self.slot, ctypes.byref(self._state))
        if rc != 0:
            raise RuntimeError("XInput slot %d not connected (rc=%d)" % (self.slot, rc))
        self.name = dev_info.get("name") or ("XInput Controller #%d" % (self.slot + 1))
        self.vid = int(dev_info.get("vid", 0) or 0)
        self.pid = int(dev_info.get("pid", 0) or 0)
        self.path = dev_info.get("path") or ("XInput#%d" % self.slot)
        self.has_gyro = False
        self.has_accel = False
        self._connected = True

    @staticmethod
    def decode_state(wbuttons, lt, rt, lx, ly, rx, ry, s: State, deadzone: float = 0.0):
        wb = int(wbuttons)
        btns = s.buttons
        for mask, key in _XINPUT_BTN_BITS:
            btns[key] = bool(wb & mask)
        for key in _XINPUT_NON_KEYS:
            btns[key] = False
        # XInput sThumbLY / sThumbRY are already positive-up (matches State.ly / State.ry).
        flx = max(-1.0, min(1.0, lx / 32767.0))
        fly = max(-1.0, min(1.0, ly / 32767.0))
        frx = max(-1.0, min(1.0, rx / 32767.0))
        fry = max(-1.0, min(1.0, ry / 32767.0))
        if deadzone > 0.0:
            if (flx * flx + fly * fly) ** 0.5 < deadzone:
                flx = fly = 0.0
            if (frx * frx + fry * fry) ** 0.5 < deadzone:
                frx = fry = 0.0
        s.lx, s.ly = flx, fly
        s.rx, s.ry = frx, fry
        s.lt = max(0.0, min(1.0, lt / 255.0))
        s.rt = max(0.0, min(1.0, rt / 255.0))

    def read_pad(self, s: State, deadzone: float = 0.0):
        rc = self._get_state(self.slot, ctypes.byref(self._state))
        if rc != 0:
            self._connected = False
            return
        self._connected = True
        gp = self._state.Gamepad
        self.decode_state(
            gp.wButtons, gp.bLeftTrigger, gp.bRightTrigger,
            gp.sThumbLX, gp.sThumbLY, gp.sThumbRX, gp.sThumbRY,
            s, deadzone=deadzone,
        )

    def read_motion(self):
        return None, None

    def send_rumble(self, low16, high16, lt16=0, rt16=0):
        if self._set_state is None:
            return False
        try:
            self._vib.wLeftMotorSpeed = int(low16) & 0xFFFF
            self._vib.wRightMotorSpeed = int(high16) & 0xFFFF
            return self._set_state(self.slot, ctypes.byref(self._vib)) == 0
        except Exception:
            return False

    def is_connected(self):
        return bool(self._connected)

    def close(self):
        self._connected = False


def open_pad(dev_info, enable_sensors=True):
    if (
        sys.platform == "win32"
        and dev_info.get("is_gamepad")
        and not dev_info.get("has_gyro")
        and not dev_info.get("has_paddles")
        and not dev_info.get("has_extra")
    ):
        slot = _parse_xinput_slot(dev_info.get("path"))
        if slot is not None:
            try:
                return XInputPad(slot, dev_info)
            except Exception:
                pass
    return SdlPad(dev_info, enable_sensors=enable_sensors) if dev_info.get("is_gamepad") else SdlJoystickPad(dev_info)


class RawHidGyro:
    """Reads gyro (and optional raw packet stream) from a custom HID device (e.g. DIY nRF52840 IMU firmware)."""

    def __init__(self, cfg):
        import hid
        self.cfg = cfg
        self.vid = int(str(cfg["vid"]), 0)
        self.pid = int(str(cfg["pid"]), 0)
        self.dev = hid.device()
        # Open non-virtual path matching vid:pid if available
        target_path = None
        for d in hid.enumerate(self.vid, self.pid):
            p = d.get("path")
            p_str = p.decode(errors="replace") if isinstance(p, (bytes, bytearray)) else str(p or "")
            ser = d.get("serial_number") or ""
            if ser.upper().startswith("HM-CTL-") or drivers.is_virtual_device_path(p_str):
                continue
            target_path = p
            break
        if target_path:
            self.dev.open_path(target_path)
        else:
            self.dev.open(self.vid, self.pid)
        self.dev.set_nonblocking(True)
        self.gyro = (0.0, 0.0, 0.0)
        self.accel = None
        self.last_raw = None
        self._connected = True
        self.name = cfg.get("name") or ("Raw HID %04X:%04X" % (self.vid, self.pid))

    def is_connected(self):
        return bool(self._connected)

    def read_motion(self):
        off = int(self.cfg.get("offset", 1))
        k = float(self.cfg.get("units_to_rads", 0.0010642))
        acc_off = self.cfg.get("accel_offset")
        acc_k = float(self.cfg.get("accel_units_to_mps2", 9.80665 / 4096.0))
        while True:
            try:
                data = self.dev.read(128)
            except OSError:
                self._connected = False
                return None, None
            if not data:
                break
            raw = bytes(data)
            self.last_raw = raw
            if len(raw) >= off + 6:
                gx, gy, gz = struct.unpack_from("<hhh", raw, off)
                self.gyro = (gx * k, gy * k, gz * k)
            if acc_off is not None and len(raw) >= int(acc_off) + 6:
                ax, ay, az = struct.unpack_from("<hhh", raw, int(acc_off))
                self.accel = (ax * acc_k, ay * acc_k, az * acc_k)
        return self.gyro, self.accel

    def close(self):
        self._connected = False
        try:
            self.dev.close()
        except Exception:
            pass


# ── XInput Companion IMU & Extra-Button Sources ──

GAMESIR_VID = 0x3537
GAMESIR_GIP_PIDS = {
    0x1003, 0x1004, 0x100A,
    0x105D, 0x105E, 0x105F,  # G7 Pro Zenless Zone Zero (ZZZ) edition
    0x106A, 0x106B,          # G7 Pro Black & Yellow edition
    0x109B, 0x109C, 0x109D,  # G7 Pro Black / Shadow Ember
    0x10BA, 0x10BB,          # G7 Pro Amazon edition
    0x092E, 0x092F, 0x0930, 0x0931,  # G7 Pro BlackPink / BlackRed
}
GAMESIR_XINPUT_1000HZ_PIDS = {0x100A, 0x105F}
ASUS_ALLY_VID = 0x0B05
ASUS_ALLY_PIDS = {0x1ABE, 0x1B4C}  # ROG Ally, Ally X, ROG Xbox Ally, Xbox Ally X
FLYDIGI_VIDS = {0x37D7, 0x04B4}


def _decode_hid_path(p):
    return p.decode(errors="replace") if isinstance(p, (bytes, bytearray)) else str(p or "")


def is_asus_ally_present():
    """Return True if an ASUS ROG Ally / Ally X / Xbox Ally / Xbox Ally X MCU HID is present."""
    try:
        import hid
        return any((d.get("product_id") or 0) in ASUS_ALLY_PIDS for d in hid.enumerate(ASUS_ALLY_VID))
    except Exception:
        return False


def enumerate_companion_hids():
    """Enumerate vendor/raw HID interfaces suitable for XInput IMU or extra-button fusion.
    Unlike the old raw-gyro scanner, this DOES NOT skip VID:PIDs already opened by SDL/XInput."""
    results = []
    try:
        import hid
    except Exception:
        return results

    virt_tokens = drivers.virtual_path_tokens()
    gamesir_best = {}   # (vid, pid) -> (priority, entry)
    ally_best = {}      # (vid, pid) -> (priority, entry)
    flydigi_seen = set()
    raw_seen = set()

    for hd in hid.enumerate():
        vid = int(hd.get("vendor_id") or 0)
        pid = int(hd.get("product_id") or 0)
        if not (vid or pid):
            continue
        up = int(hd.get("usage_page") or 0)
        us = int(hd.get("usage") or 0)
        # Skip Mice, Keyboards, System Control, Consumer audio/media, Digitizer
        if (up == 0x01 and us in (0x02, 0x06, 0x80)) or up in (0x0C, 0x0D):
            continue

        p_raw = hd.get("path")
        p_str = _decode_hid_path(p_raw)
        ser = (hd.get("serial_number") or "").upper()
        if ser.startswith("HM-CTL-") or "hidmaestro" in p_str.lower():
            continue
        if any(t and t in p_str.lower() for t in virt_tokens):
            continue

        nm = (hd.get("product_string") or "").strip() or ("HID %04X:%04X" % (vid, pid))
        entry = {
            "name": nm,
            "vid": vid,
            "pid": pid,
            "path": p_str,
            "usage_page": up,
            "usage": us,
        }

        if vid == GAMESIR_VID and pid not in GAMESIR_GIP_PIDS and (up >= 0xFF00 or up == 0x01):
            prio = 3 if (up == 0xFFF0 and us == 0x0040) else (2 if up >= 0xFF00 else 1)
            prev = gamesir_best.get((vid, pid))
            if prev is None or prio > prev[0]:
                e = dict(entry, kind="gamesir_hid")
                gamesir_best[(vid, pid)] = (prio, e)
            continue

        if vid == ASUS_ALLY_VID and pid in ASUS_ALLY_PIDS:
            prio = 3 if up == 0xFF31 else (2 if up >= 0xFF00 else 1)
            prev = ally_best.get((vid, pid))
            if prev is None or prio > prev[0]:
                e = dict(entry, kind="asus_ally")
                ally_best[(vid, pid)] = (prio, e)
            continue

        if vid in FLYDIGI_VIDS and up == 0xFFA0:
            key = (vid, pid, up, us)
            if key not in flydigi_seen:
                flydigi_seen.add(key)
                results.append(dict(entry, kind="flydigi_hid"))
            continue

        # Generic raw/vendor HID (DIY nRF52840, unknown XInput companion HID, etc.)
        if up >= 0xFF00 or (up == 0x01 and us not in (0x04, 0x05)):
            key = (vid, pid, up, us)
            if key not in raw_seen:
                raw_seen.add(key)
                results.append(dict(entry, kind="raw_hid"))

    for _, e in gamesir_best.values():
        results.append(e)
    for _, e in ally_best.values():
        results.append(e)

    # Sort known companion devices first for cleaner dropdowns
    order = {"gamesir_hid": 0, "flydigi_hid": 1, "asus_ally": 2, "raw_hid": 3}
    results.sort(key=lambda e: (order.get(e["kind"], 9), e["name"].lower(), e["vid"], e["pid"]))
    return results


def _open_hid_matching(vid, pid, path="", usage_page=0, usage=0, prefer_up=0, prefer_us=0):
    """Open a physical hidapi device matching path or (vid, pid, usage_page, usage)."""
    import hid
    virt_tokens = drivers.virtual_path_tokens()
    candidates = []
    for d in hid.enumerate(int(vid), int(pid)):
        p_raw = d.get("path")
        p_str = _decode_hid_path(p_raw)
        ser = (d.get("serial_number") or "").upper()
        if ser.startswith("HM-CTL-") or "hidmaestro" in p_str.lower():
            continue
        if any(t and t in p_str.lower() for t in virt_tokens):
            continue
        up = int(d.get("usage_page") or 0)
        us = int(d.get("usage") or 0)
        if path and p_str.lower() == path.lower():
            candidates.append((100, p_raw))
        elif prefer_up and up == prefer_up and (not prefer_us or us == prefer_us):
            candidates.append((50, p_raw))
        elif usage_page and up == usage_page and (not usage or us == usage):
            candidates.append((40, p_raw))
        elif up >= 0xFF00:
            candidates.append((20, p_raw))
        else:
            candidates.append((10, p_raw))

    candidates.sort(key=lambda x: -x[0])
    dev = hid.device()
    if candidates:
        dev.open_path(candidates[0][1])
    else:
        dev.open(int(vid), int(pid))
    dev.set_nonblocking(True)
    return dev


class WindowsSensorGyro:
    """Reads built-in IMU (gyrometer + accelerometer) via the Windows Sensor API (HmBridge.dll)."""

    def __init__(self, sensor_index=0, name="Windows IMU Sensor", ally_matrix=False):
        from . import outputs
        self.sensor_index = int(sensor_index)
        self.name = name or ("Windows IMU #%d" % self.sensor_index)
        self.ally_matrix = bool(ally_matrix)
        self.handle = outputs.open_win_sensor(self.sensor_index)
        self.vid = 0
        self.pid = 0
        self._connected = True
        self.gyro = (0.0, 0.0, 0.0)
        self.accel = None

    def is_connected(self):
        return bool(self._connected and self.handle >= 0)

    def read_motion(self):
        from . import outputs
        if self.handle < 0:
            self._connected = False
            return None, None
        rc, gyro, accel = outputs.read_win_sensor(self.handle)
        if rc < 0:
            self._connected = False
            return None, None
        if rc == 1 and gyro is not None:
            gx, gy, gz = gyro
            if self.ally_matrix:
                # Match HandheldCompanion XboxROGAllyX.json orientation -> SDL pitch/yaw/roll
                self.gyro = (gx, gz, -gy)
            else:
                self.gyro = (gx, gy, gz)
        if rc == 1 and accel is not None:
            ax, ay, az = accel
            if self.ally_matrix:
                self.accel = (-ax, az, -ay)
            else:
                self.accel = (ax, ay, az)
        return self.gyro, self.accel

    def close(self):
        from . import outputs
        self._connected = False
        if getattr(self, "handle", -1) >= 0:
            outputs.close_win_sensor(self.handle)
            self.handle = -1


class GameSirCompanionSource:
    """Reads IMU + extra buttons (L4/R4/L5/R5/Share/C/Z) from GameSir XInput/native vendor HIDs."""

    _G_SCALE = (1.0 / 16.0) * (math.pi / 180.0)
    _A_SCALE = 4.0 * 9.80665 / 32768.0

    def __init__(self, cfg):
        self.cfg = cfg
        self.vid = int(str(cfg.get("vid") or GAMESIR_VID), 0)
        self.pid = int(str(cfg.get("pid") or 0), 0)
        self.path = cfg.get("path") or ""
        self.usage_page = int(cfg.get("usage_page") or 0)
        self.usage = int(cfg.get("usage") or 0)
        self.name = cfg.get("name") or ("GameSir HID %04X:%04X" % (self.vid, self.pid))
        self.dev = _open_hid_matching(
            self.vid, self.pid, path=self.path,
            usage_page=self.usage_page, usage=self.usage,
            prefer_up=0xFFF0, prefer_us=0x0040,
        )
        self._connected = True
        self._last_hb = 0.0
        self._last_poll = 0.0
        self._opened_at = time.perf_counter()
        self._got_telemetry = False
        self._seq = 0
        self._sent_a2 = False
        self.gyro = (0.0, 0.0, 0.0)
        self.accel = None
        self.extras = {}

    @staticmethod
    def _parse_packet(raw):
        """Decode GameSir 0x12 enhanced, 0x43 A1 C8 native SDL, or 0x10/0xE0 telemetry packets.
        Returns (gyro_rad_s | None, accel_mps2 | None, extras_dict | None)."""
        g_scale = GameSirCompanionSource._G_SCALE
        a_scale = GameSirCompanionSource._A_SCALE

        # Case 1: XInput enhanced report 0x12 (G7 Pro 8K, Cyclone 2, Tarantula Pro)
        if len(raw) >= 64 and raw[0] == 0x12:
            gx, gy, gz = struct.unpack_from(">hhh", raw, 14)
            ax, ay, az = struct.unpack_from(">hhh", raw, 20)
            extras = {
                "lp1": bool(raw[60] & 0x08),
                "rp1": bool(raw[60] & 0x10),
                "lp2": bool(raw[63] & 0x01),
                "rp2": bool(raw[63] & 0x02),
            }
            return (gx * g_scale, gy * g_scale, gz * g_scale), (ax * a_scale, ay * a_scale, az * a_scale), extras

        # Case 2: Native SDL report (0x43 A1 C8 ... or A1 C8 ...)
        if len(raw) >= 28 and (raw[0:3] == b"\x43\xa1\xc8" or raw[0:2] == b"\xa1\xc8"):
            off = 3 if raw[0] == 0x43 else 2
            if len(raw) >= off + 26:
                ax, ay, az = struct.unpack_from(">hhh", raw, off + 14)
                gx, gy, gz = struct.unpack_from(">hhh", raw, off + 20)
                extras = {
                    "lp1": bool(raw[off + 2] & 0x40),
                    "rp1": bool(raw[off + 2] & 0x80),
                    "lp2": bool(raw[off + 3] & 0x01),
                    "rp2": bool(raw[off + 3] & 0x02),
                    "c":   bool(raw[off + 3] & 0x04),
                    "z":   bool(raw[off + 3] & 0x08),
                }
                return (gx * g_scale, gy * g_scale, gz * g_scale), (ax * a_scale, ay * a_scale, az * a_scale), extras

        # Case 3: G7 Pro 0x10 / 0xE0 telemetry report
        if len(raw) >= 60 and raw[0] == 0x10 and raw[4] == 0xE0:
            gx, gy, gz = struct.unpack_from("<hhh", raw, 17)
            ax, ay, az = struct.unpack_from("<hhh", raw, 23)
            extras = {
                "lp1":  bool(raw[57] & 0x08),
                "rp1":  bool(raw[57] & 0x10),
                "lp2":  bool(raw[58] & 0x01),
                "rp2":  bool(raw[58] & 0x02),
                "misc": bool(raw[57] & 0x02),
            }
            return (gx * g_scale, gy * g_scale, gz * g_scale), (ax * a_scale, ay * a_scale, az * a_scale), extras

        return None, None, None

    def _send_heartbeat(self, now):
        if self.pid == 0x10B8:
            if not self._sent_a2:
                self._sent_a2 = True
                try:
                    self.dev.write(bytes([0xA2, 0x01]) + bytes(35))
                except Exception:
                    pass
            return

        if now - self._last_hb < 1.0:
            return
        self._last_hb = now
        try:
            self.dev.write(bytes([0x0F, 0xF2]) + bytes(62))
        except Exception:
            pass
        if not self._got_telemetry and (now - self._opened_at) >= 1.5 and self.pid in GAMESIR_GIP_PIDS:
            self._seq = (self._seq + 1) & 0xFF
            try:
                self.dev.write(bytes([0x0F, 0x00, self._seq, 0x02, 0xF2, 0x00]) + bytes(58))
            except Exception:
                pass

    def poll(self):
        if not self._connected:
            return
        now = time.perf_counter()
        if now - self._last_poll < 0.0005:
            return
        self._last_poll = now
        self._send_heartbeat(now)

        while True:
            try:
                data = self.dev.read(128)
            except OSError:
                self._connected = False
                return
            if not data:
                break
            g, a, ex = self._parse_packet(bytes(data))
            if g is not None:
                self._got_telemetry = True
                self.gyro = g
            if a is not None:
                self.accel = a
            if ex is not None:
                self.extras = ex

    def is_connected(self):
        return bool(self._connected)

    def read_motion(self):
        self.poll()
        return self.gyro, self.accel

    def read_extra_buttons(self):
        self.poll()
        return dict(self.extras)

    def close(self):
        self._connected = False
        try:
            self.dev.close()
        except Exception:
            pass


class GameSirGipSource:
    """Reads IMU, L4/R4/L5/R5/Share/Guide, and triggers from GameSir G7 Pro Xbox GIP telemetry."""

    _G_SCALE = math.pi / (180.0 * 16.4)
    _A_SCALE = 9.80665 / 8192.0

    def __init__(self, cfg):
        from . import outputs
        self.cfg = cfg
        self.vid = int(str(cfg.get("vid") or GAMESIR_VID), 0)
        self.pid = int(str(cfg.get("pid") or 0), 0)
        self.mode = (cfg.get("mode") or "gip").lower()
        self.name = cfg.get("name") or ("GameSir G7 Pro GIP (%04X:%04X)" % (self.vid, self.pid))
        open_pid = self.pid
        if self.mode == "xinput_1000hz" or self.pid in GAMESIR_XINPUT_1000HZ_PIDS:
            outputs.switch_gip_from_xinput()
            open_pid = 0
        broker_exe = drivers.resource_path("drivers", "GipBroker.exe")
        if not os.path.exists(broker_exe):
            broker_exe = ""
        self.handle = outputs.open_gip(self.vid, open_pid, broker_exe)
        self._connected = True
        self.gyro = None
        self.accel = None
        self.extras = {}
        self.triggers = (0.0, 0.0)
        self.packets = 0
        self._last_poll_ns = 0

    @staticmethod
    def parse_gip_payload(payload):
        """Pure-Python decoder mirroring native/XboxGip.cs DecodeTelemetry (60-byte 0xE0 payload).
        Returns (gyro_rad_s, accel_mps2, extras_dict, (lt, rt)) or None."""
        if not payload or len(payload) < 60 or payload[0] != 0xE0:
            return None
        raw_gx, raw_gz, raw_gy = struct.unpack_from("<hhh", payload, 13)
        raw_ax, raw_az, raw_ay = struct.unpack_from("<hhh", payload, 19)
        gs = GameSirGipSource._G_SCALE
        asc = GameSirGipSource._A_SCALE
        gyro = (raw_gx * gs, raw_gy * gs, -raw_gz * gs)
        accel = (raw_ax * asc, raw_ay * asc, -raw_az * asc)
        extras = {
            "lp1": bool(payload[53] & 0x08),
            "rp1": bool(payload[53] & 0x10),
            "lp2": bool(payload[54] & 0x01),
            "rp2": bool(payload[54] & 0x02),
            "misc": bool(payload[53] & 0x02),
            "guide": bool(payload[53] & 0x01),
        }
        lt_raw = payload[8] if payload[8] > 0 else (payload[55] if payload[55] > 8 else 0)
        rt_raw = payload[9] if payload[9] > 0 else (payload[56] if payload[56] > 8 else 0)
        return gyro, accel, extras, (lt_raw / 255.0, rt_raw / 255.0)

    @staticmethod
    def parse_gip_pad20(payload):
        """Pure-Python decoder mirroring native/XboxGip.cs DecodePad20 (14+ byte 0x20 payload).
        Returns (buttons_dict, lx, ly, rx, ry, lt, rt) or None."""
        if not payload or len(payload) < 14:
            return None
        b, lt10, rt10, lx, ly, rx, ry = struct.unpack_from("<HHHhhhh", payload, 0)
        if lt10 > 1023 or rt10 > 1023:
            return None
        buttons = {
            "a":     bool(b & 0x0010),
            "b":     bool(b & 0x0020),
            "x":     bool(b & 0x0040),
            "y":     bool(b & 0x0080),
            "lb":    bool(b & 0x1000),
            "rb":    bool(b & 0x2000),
            "back":  bool(b & 0x0008),
            "start": bool(b & 0x0004),
            "ls":    bool(b & 0x4000),
            "rs":    bool(b & 0x8000),
            "up":    bool(b & 0x0100),
            "down":  bool(b & 0x0200),
            "left":  bool(b & 0x0400),
            "right": bool(b & 0x0800),
        }
        return (
            buttons,
            max(-1.0, min(1.0, lx / 32767.0)),
            max(-1.0, min(1.0, ly / 32767.0)),
            max(-1.0, min(1.0, rx / 32767.0)),
            max(-1.0, min(1.0, ry / 32767.0)),
            lt10 / 1023.0,
            rt10 / 1023.0,
        )

    def poll(self):
        from . import outputs
        if not self._connected or self.handle < 0:
            return
        now_ns = time.perf_counter_ns()
        if now_ns - self._last_poll_ns < 250_000:
            return
        self._last_poll_ns = now_ns
        rc, g, a, ex, trig, pkts = outputs.read_gip(self.handle)
        if rc < 0:
            self._connected = False
            return
        self.packets = pkts
        if rc == 1:
            if g is not None:
                self.gyro = g
            if a is not None:
                self.accel = a
            if ex is not None:
                self.extras = ex
            if trig is not None:
                self.triggers = trig

    def has_live_pad(self):
        from . import outputs
        if not self._connected or self.handle < 0:
            return False
        rc, _, _, _, _, _, _, _, _ = outputs.read_gip_pad(self.handle)
        return rc == 1 or self.packets > 0

    def read_pad(self, s: State, deadzone: float = 0.0):
        from . import outputs
        if not self._connected or self.handle < 0:
            return False
        rc, btns, lx, ly, rx, ry, lt, rt, _ = outputs.read_gip_pad(self.handle)
        if rc < 0:
            self._connected = False
            return False
        if rc != 1 or btns is None:
            return False
        for k, val in btns.items():
            if k in s.buttons:
                s.buttons[k] = bool(val)
        if deadzone > 0.0:
            if (lx * lx + ly * ly) ** 0.5 < deadzone:
                lx = ly = 0.0
            if (rx * rx + ry * ry) ** 0.5 < deadzone:
                rx = ry = 0.0
        s.lx, s.ly, s.rx, s.ry = lx, ly, rx, ry
        s.lt, s.rt = lt, rt
        return True

    def is_connected(self):
        return bool(self._connected and self.handle >= 0)

    def read_motion(self):
        self.poll()
        return self.gyro, self.accel

    def read_extra_buttons(self):
        self.poll()
        return dict(self.extras)

    def read_triggers(self):
        self.poll()
        return self.triggers

    def status_text(self):
        from . import outputs
        if self.handle < 0:
            return "XboxGIP closed"
        return outputs.gip_status(self.handle)

    def close(self):
        from . import outputs
        self._connected = False
        if getattr(self, "handle", -1) >= 0:
            outputs.close_gip(self.handle)
            self.handle = -1


class FlydigiCompanionSource:
    """Reads IMU + extra buttons (M1-M4/C/Z/LM/RM/Circle) from Flydigi 0xFFA0 vendor HID."""

    _MAX_RAD = 2000.0 * (math.pi / 180.0)
    _ACC_SCALE = 9.80665 / 4096.0

    def __init__(self, cfg):
        self.cfg = cfg
        self.vid = int(str(cfg.get("vid") or 0x37D7), 0)
        self.pid = int(str(cfg.get("pid") or 0), 0)
        self.path = cfg.get("path") or ""
        self.name = cfg.get("name") or ("Flydigi HID %04X:%04X" % (self.vid, self.pid))
        self.dev = _open_hid_matching(
            self.vid, self.pid, path=self.path,
            prefer_up=0xFFA0,
        )
        self._connected = True
        self._last_poll = 0.0
        self.gyro = (0.0, 0.0, 0.0)
        self.accel = None
        self.extras = {}

    def poll(self):
        if not self._connected:
            return
        now = time.perf_counter()
        if now - self._last_poll < 0.0005:
            return
        self._last_poll = now

        while True:
            try:
                data = self.dev.read(64)
            except OSError:
                self._connected = False
                return
            if not data:
                break
            raw = bytes(data)
            if len(raw) >= 32 and raw[0] == 0x5A and raw[1] == 0xA5 and raw[2] == 0xEF:
                gx, gz_neg, gy = struct.unpack_from("<hhh", raw, 17)
                ax, az_neg, ay = struct.unpack_from("<hhh", raw, 23)
                k = self._MAX_RAD / 32767.0
                self.gyro = (gx * k, gy * k, -gz_neg * k)
                self.accel = (ax * self._ACC_SCALE, ay * self._ACC_SCALE, -az_neg * self._ACC_SCALE)
                b13, b14 = raw[13], raw[14]
                self.extras = {
                    "c":      bool(b13 & 0x01),
                    "z":      bool(b13 & 0x02),
                    "rp1":    bool(b13 & 0x04),
                    "lp1":    bool(b13 & 0x08),
                    "rp2":    bool(b13 & 0x10),
                    "lp2":    bool(b13 & 0x20),
                    "lm":     bool(b13 & 0x40),
                    "rm":     bool(b13 & 0x80),
                    "circle": bool(b14 & 0x01),
                }

    def is_connected(self):
        return bool(self._connected)

    def read_motion(self):
        self.poll()
        return self.gyro, self.accel

    def read_extra_buttons(self):
        self.poll()
        return dict(self.extras)

    def close(self):
        self._connected = False
        try:
            self.dev.close()
        except Exception:
            pass


class AsusAllyExtraSource:
    """Reads ASUS ROG Ally / Ally X / Xbox Ally / Xbox Ally X extra buttons (M1/M2/CC/AC/Library).
    Opens the 0x5A vendor HID best-effort (so Armoury Crate won't block startup) and also polls
    VK_F18 (M1 -> lp1) and VK_F17 (M2 -> rp1) via GetAsyncKeyState on Windows."""

    _M1F18_M2F17 = bytes([
        0x5A, 0xD1, 0x02, 0x08, 0x2C, 0x02, 0x00, 0x28,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x02, 0x00, 0x30,
    ]) + bytes(34)

    _M1M2_DEFAULT = bytes([
        0x5A, 0xD1, 0x02, 0x08, 0x2C, 0x02, 0x00, 0x8E,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x02, 0x00, 0x8E, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x02, 0x00, 0x8F,
    ]) + bytes(34)

    _FLUSH = bytes([0x5A, 0xD1, 0x0A, 0x01]) + bytes(60)

    def __init__(self, cfg):
        self.cfg = cfg
        self.vid = int(str(cfg.get("vid") or ASUS_ALLY_VID), 0)
        self.pid = int(str(cfg.get("pid") or 0x1B4C), 0)
        self.path = cfg.get("path") or ""
        self.name = cfg.get("name") or ("ASUS ROG Ally Extra Buttons (%04X:%04X)" % (self.vid, self.pid))
        self.remap = bool(cfg.get("remap_ally_m1m2", True))
        self.dev = None
        self._remapped = False
        self._connected = True
        self._pulses = {}  # btn_key -> deadline (perf_counter)
        self._rp2_held = False

        try:
            self.dev = _open_hid_matching(self.vid, self.pid, path=self.path, prefer_up=0xFF31)
            if self.remap:
                try:
                    self.dev.send_feature_report(self._M1F18_M2F17)
                    self.dev.send_feature_report(self._FLUSH)
                    self._remapped = True
                except Exception:
                    pass
        except Exception:
            self.dev = None

    def is_connected(self):
        return bool(self._connected)

    def read_extra_buttons(self):
        now = time.perf_counter()
        if self.dev is not None:
            while True:
                try:
                    data = self.dev.read(64)
                except OSError:
                    try:
                        self.dev.close()
                    except Exception:
                        pass
                    self.dev = None
                    break
                if not data:
                    break
                raw = bytes(data)
                if not raw:
                    continue
                code = raw[1] if (len(raw) >= 2 and raw[0] == 0x5A) else raw[0]
                if code == 165:
                    self._pulses["lp1"] = now + 0.08
                elif code == 166:
                    self._pulses["lp2"] = now + 0.08
                elif code == 56:
                    self._pulses["rp2"] = now + 0.08
                elif code == 167:
                    self._rp2_held = True
                elif code == 168:
                    self._rp2_held = False
                elif code in (147, 0xA0, 0xA4):
                    self._pulses["misc"] = now + 0.08

        out = {k: (now < dl) for k, dl in list(self._pulses.items())}
        if self._rp2_held:
            out["rp2"] = True

        if sys.platform == "win32":
            try:
                u32 = ctypes.windll.user32
                if u32.GetAsyncKeyState(0x81) & 0x8000:  # VK_F18 -> M1
                    out["lp1"] = True
                if u32.GetAsyncKeyState(0x80) & 0x8000:  # VK_F17 -> M2
                    out["rp1"] = True
            except Exception:
                pass
        return out

    def close(self):
        self._connected = False
        if self.dev is not None:
            if self._remapped:
                try:
                    self.dev.send_feature_report(self._M1M2_DEFAULT)
                    self.dev.send_feature_report(self._FLUSH)
                except Exception:
                    pass
            try:
                self.dev.close()
            except Exception:
                pass
            self.dev = None


class SdlExtraButtonsSource:
    """Uses any 3rd SDL gamepad/joystick as an extra-button source."""

    _EXTRA_ONLY = ("rp1", "lp1", "rp2", "lp2", "c", "z", "misc", "touchpad")
    _FALLBACK_MAP = {
        "a": "rp1", "b": "lp1", "x": "rp2", "y": "lp2",
        "lb": "c", "rb": "z", "back": "misc", "start": "touchpad",
    }

    def __init__(self, dev_info):
        self.pad = open_pad(dev_info)
        self.name = self.pad.name
        self.vid = self.pad.vid
        self.pid = self.pad.pid
        self.path = self.pad.path
        self._use_native = bool(
            dev_info.get("has_paddles")
            or dev_info.get("has_extra")
            or (not dev_info.get("is_gamepad") and getattr(self.pad, "nb", 0) > 11)
        )
        self._scratch = State()

    def is_connected(self):
        return self.pad.is_connected()

    def read_extra_buttons(self):
        self.pad.read_pad(self._scratch, deadzone=0.0)
        b = self._scratch.buttons
        if self._use_native:
            return {k: bool(b.get(k)) for k in self._EXTRA_ONLY}
        return {dst: bool(b.get(src)) for src, dst in self._FALLBACK_MAP.items()}

    def close(self):
        self.pad.close()


class RawHidExtraButtonsSource:
    """Reads user-learned button bits from any raw/vendor HID device."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.vid = int(str(cfg.get("vid") or 0), 0)
        self.pid = int(str(cfg.get("pid") or 0), 0)
        self.path = cfg.get("path") or ""
        self.usage_page = int(cfg.get("usage_page") or 0)
        self.usage = int(cfg.get("usage") or 0)
        self.name = cfg.get("name") or ("Raw HID Extra %04X:%04X" % (self.vid, self.pid))
        self.bindings = dict(cfg.get("bindings") or {})
        self.heartbeat = b""
        hb_hex = (cfg.get("heartbeat_hex") or "").replace(" ", "").strip()
        if hb_hex:
            try:
                self.heartbeat = bytes.fromhex(hb_hex)
            except ValueError:
                self.heartbeat = b""
        self.dev = _open_hid_matching(
            self.vid, self.pid, path=self.path,
            usage_page=self.usage_page, usage=self.usage,
        )
        self._connected = True
        self._last_hb = 0.0
        self.extras = {}

    @staticmethod
    def eval_bindings(raw, bindings):
        """Evaluate {btn_key: {'rid': int|None, 'offset': int, 'mask': int, 'active_high': bool}}."""
        out = {}
        if not raw or not bindings:
            return out
        rid = raw[0]
        for key, spec in bindings.items():
            if not isinstance(spec, dict):
                continue
            want_rid = spec.get("rid")
            if want_rid is not None and rid != int(want_rid):
                continue
            off = int(spec.get("offset", -1))
            mask = int(spec.get("mask", 0))
            if off < 0 or off >= len(raw) or mask == 0:
                continue
            active_high = bool(spec.get("active_high", True))
            bit_set = bool(raw[off] & mask)
            out[key] = bit_set if active_high else (not bit_set)
        return out

    def is_connected(self):
        return bool(self._connected)

    def read_extra_buttons(self):
        if not self._connected:
            return {}
        if self.heartbeat:
            now = time.perf_counter()
            if now - self._last_hb >= 1.0:
                self._last_hb = now
                try:
                    self.dev.write(self.heartbeat)
                except Exception:
                    pass
        while True:
            try:
                data = self.dev.read(128)
            except OSError:
                self._connected = False
                return {}
            if not data:
                break
            updates = self.eval_bindings(bytes(data), self.bindings)
            if updates:
                self.extras.update(updates)
        return dict(self.extras)

    def close(self):
        self._connected = False
        try:
            self.dev.close()
        except Exception:
            pass


def learn_hid_button_bit(spec, baseline_s=0.45, capture_s=1.2, on_stage=None):
    """Capture baseline vs held packets on a raw HID and return the single cleanest flipped bit:
    {'rid': int, 'offset': int, 'mask': int, 'active_high': bool}, or None."""
    vid = int(str(spec.get("vid") or 0), 0)
    pid = int(str(spec.get("pid") or 0), 0)
    path = spec.get("path") or ""
    up = int(spec.get("usage_page") or 0)
    us = int(spec.get("usage") or 0)
    hb_hex = (spec.get("heartbeat_hex") or "").replace(" ", "").strip()
    hb = b""
    if hb_hex:
        try:
            hb = bytes.fromhex(hb_hex)
        except ValueError:
            hb = b""

    dev = _open_hid_matching(vid, pid, path=path, usage_page=up, usage=us)
    try:
        if hb:
            try:
                dev.write(hb)
            except Exception:
                pass
        if on_stage:
            on_stage("baseline")
        baseline = {}  # rid -> list[bytes]
        t_end = time.perf_counter() + baseline_s
        while time.perf_counter() < t_end:
            data = dev.read(128)
            if data:
                raw = bytes(data)
                baseline.setdefault(raw[0], []).append(raw)
            else:
                time.sleep(0.002)

        # Find bits that stay strictly constant during baseline per report ID
        const_bits = {}  # (rid, off, mask) -> baseline_bit (bool)
        for rid, pkts in baseline.items():
            if not pkts:
                continue
            min_len = min(len(p) for p in pkts)
            for off in range(1, min_len):
                first = pkts[0][off]
                for bit in range(8):
                    mask = 1 << bit
                    val = bool(first & mask)
                    if all(bool(p[off] & mask) == val for p in pkts):
                        const_bits[(rid, off, mask)] = val

        if on_stage:
            on_stage("hold")
        held_counts = {}  # (rid, off, mask) -> [flipped_count, total_count]
        last_hb = time.perf_counter()
        t_end = time.perf_counter() + capture_s
        while time.perf_counter() < t_end:
            if hb and time.perf_counter() - last_hb >= 1.0:
                last_hb = time.perf_counter()
                try:
                    dev.write(hb)
                except Exception:
                    pass
            data = dev.read(128)
            if data:
                raw = bytes(data)
                rid = raw[0]
                for (b_rid, off, mask), base_val in const_bits.items():
                    if b_rid != rid or off >= len(raw):
                        continue
                    cur = bool(raw[off] & mask)
                    rec = held_counts.setdefault((b_rid, off, mask), [0, 0])
                    rec[1] += 1
                    if cur != base_val:
                        rec[0] += 1
            else:
                time.sleep(0.002)

        best = None
        best_score = (0.0, 0)
        for key, (flips, total) in held_counts.items():
            if flips < 3 or total <= 0:
                continue
            ratio = flips / float(total)
            score = (round(ratio, 3), flips)
            if score > best_score:
                best_score = score
                best = (key, const_bits[key])

        if best is None:
            return None
        (rid, off, mask), base_val = best
        return {
            "rid": int(rid),
            "offset": int(off),
            "mask": int(mask),
            "active_high": (not base_val),
        }
    finally:
        try:
            dev.close()
        except Exception:
            pass

