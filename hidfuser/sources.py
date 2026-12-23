"""Input sources: SDL3 (supports Flydigi Vader 5 Pro paddles/C/Z/LM/RM, OpenPuck/SInput,
DualSense Edge, Switch Pro/2, Xbox, DirectInput) plus Raw HID gyro & raw passthrough."""
import ctypes
import os
import struct
import sys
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
    if not lib.SDL_Init(SDL_INIT_GAMEPAD | SDL_INIT_JOYSTICK | SDL_INIT_SENSOR | SDL_INIT_EVENTS):
        err = lib.SDL_GetError()
        raise RuntimeError("SDL3 init failed: %s" % (err.decode(errors="replace") if err else "unknown"))
    _initialized = True
    lib.SDL_PumpEvents()
    lib.SDL_UpdateGamepads()


def pump():
    lib = _load_sdl3()
    lib.SDL_PumpEvents()
    lib.SDL_UpdateGamepads()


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
    if match:
        for d in devs:
            if match in d["name"].lower():
                return d
    return None


class SdlPad:
    """Reads a physical game controller through SDL3 (buttons, paddles, extra buttons, sticks, triggers, IMU)."""

    def __init__(self, dev_info):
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
        if self.has_gyro:
            self.lib.SDL_SetGamepadSensorEnabled(self.gc, SDL_SENSOR_GYRO, True)
        if self.has_accel:
            self.lib.SDL_SetGamepadSensorEnabled(self.gc, SDL_SENSOR_ACCEL, True)
        self._gbuf = (ctypes.c_float * 3)()
        self._abuf = (ctypes.c_float * 3)()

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
            self.lib.SDL_RumbleGamepad(self.gc, int(low16) & 0xFFFF, int(high16) & 0xFFFF, 200)
            if lt16 or rt16:
                self.lib.SDL_RumbleGamepadTriggers(self.gc, int(lt16) & 0xFFFF, int(rt16) & 0xFFFF, 200)
        except Exception:
            pass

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

    def read_motion(self):
        return None, None

    def send_rumble(self, low16, high16, lt16=0, rt16=0):
        try:
            self.lib.SDL_RumbleJoystick(self.js, int(low16) & 0xFFFF, int(high16) & 0xFFFF, 200)
        except Exception:
            pass

    def is_connected(self):
        return bool(self.js and self.lib.SDL_JoystickConnected(self.js))

    def close(self):
        if self.js:
            self.lib.SDL_CloseJoystick(self.js)
            self.js = None


def open_pad(dev_info):
    return SdlPad(dev_info) if dev_info.get("is_gamepad") else SdlJoystickPad(dev_info)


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
