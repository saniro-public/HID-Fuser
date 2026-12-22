"""Input sources: SDL2 (any gamepad, incl. its gyro) and raw HID gyro fallback."""
import ctypes, struct, threading
import sdl2
from .state import State

_BTN = {
    sdl2.SDL_CONTROLLER_BUTTON_A: "a", sdl2.SDL_CONTROLLER_BUTTON_B: "b",
    sdl2.SDL_CONTROLLER_BUTTON_X: "x", sdl2.SDL_CONTROLLER_BUTTON_Y: "y",
    sdl2.SDL_CONTROLLER_BUTTON_BACK: "back", sdl2.SDL_CONTROLLER_BUTTON_GUIDE: "guide",
    sdl2.SDL_CONTROLLER_BUTTON_START: "start", sdl2.SDL_CONTROLLER_BUTTON_LEFTSTICK: "ls",
    sdl2.SDL_CONTROLLER_BUTTON_RIGHTSTICK: "rs", sdl2.SDL_CONTROLLER_BUTTON_LEFTSHOULDER: "lb",
    sdl2.SDL_CONTROLLER_BUTTON_RIGHTSHOULDER: "rb", sdl2.SDL_CONTROLLER_BUTTON_DPAD_UP: "up",
    sdl2.SDL_CONTROLLER_BUTTON_DPAD_DOWN: "down", sdl2.SDL_CONTROLLER_BUTTON_DPAD_LEFT: "left",
    sdl2.SDL_CONTROLLER_BUTTON_DPAD_RIGHT: "right", sdl2.SDL_CONTROLLER_BUTTON_MISC1: "misc",
    sdl2.SDL_CONTROLLER_BUTTON_PADDLE1: "p1", sdl2.SDL_CONTROLLER_BUTTON_PADDLE2: "p2",
    sdl2.SDL_CONTROLLER_BUTTON_PADDLE3: "p3", sdl2.SDL_CONTROLLER_BUTTON_PADDLE4: "p4",
    sdl2.SDL_CONTROLLER_BUTTON_TOUCHPAD: "touchpad",
}


def init():
    sdl2.SDL_SetHint(b"SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", b"1")
    sdl2.SDL_SetHint(b"SDL_JOYSTICK_HIDAPI", b"1")
    if sdl2.SDL_Init(sdl2.SDL_INIT_GAMECONTROLLER | sdl2.SDL_INIT_JOYSTICK | sdl2.SDL_INIT_SENSOR) != 0:
        raise RuntimeError(sdl2.SDL_GetError().decode())


def list_devices():
    out = []
    for i in range(sdl2.SDL_NumJoysticks()):
        out.append((i, sdl2.SDL_JoystickNameForIndex(i).decode(errors="replace"),
                    bool(sdl2.SDL_IsGameController(i))))
    return out


def find(match):
    m = match.lower()
    for i, name, is_gc in list_devices():
        if m in name.lower() and is_gc:
            return i
    return None


class SdlPad:
    """Reads a game controller through SDL (buttons, axes, optional sensors)."""
    def __init__(self, index):
        self.gc = sdl2.SDL_GameControllerOpen(index)
        if not self.gc:
            raise RuntimeError(sdl2.SDL_GetError().decode())
        self.name = sdl2.SDL_GameControllerName(self.gc).decode(errors="replace")
        self.has_gyro = bool(sdl2.SDL_GameControllerHasSensor(self.gc, sdl2.SDL_SENSOR_GYRO))
        self.has_accel = bool(sdl2.SDL_GameControllerHasSensor(self.gc, sdl2.SDL_SENSOR_ACCEL))
        if self.has_gyro:
            sdl2.SDL_GameControllerSetSensorEnabled(self.gc, sdl2.SDL_SENSOR_GYRO, 1)
        if self.has_accel:
            sdl2.SDL_GameControllerSetSensorEnabled(self.gc, sdl2.SDL_SENSOR_ACCEL, 1)

    def _axis(self, a):
        v = sdl2.SDL_GameControllerGetAxis(self.gc, a)
        return max(-1.0, v / 32767.0)

    def read_pad(self, s: State):
        for sdlb, name in _BTN.items():
            s.buttons[name] = bool(sdl2.SDL_GameControllerGetButton(self.gc, sdlb))
        s.lx, s.ly = self._axis(sdl2.SDL_CONTROLLER_AXIS_LEFTX), -self._axis(sdl2.SDL_CONTROLLER_AXIS_LEFTY)
        s.rx, s.ry = self._axis(sdl2.SDL_CONTROLLER_AXIS_RIGHTX), -self._axis(sdl2.SDL_CONTROLLER_AXIS_RIGHTY)
        s.lt = max(0.0, self._axis(sdl2.SDL_CONTROLLER_AXIS_TRIGGERLEFT))
        s.rt = max(0.0, self._axis(sdl2.SDL_CONTROLLER_AXIS_TRIGGERRIGHT))

    def read_motion(self):
        g = (ctypes.c_float * 3)()
        a = (ctypes.c_float * 3)()
        gyro = accel = None
        if self.has_gyro and sdl2.SDL_GameControllerGetSensorData(self.gc, sdl2.SDL_SENSOR_GYRO, g, 3) == 0:
            gyro = tuple(g)
        if self.has_accel and sdl2.SDL_GameControllerGetSensorData(self.gc, sdl2.SDL_SENSOR_ACCEL, a, 3) == 0:
            accel = tuple(a)
        return gyro, accel


class RawHidGyro:
    """Fallback for a custom HID device (e.g. nRF52840 firmware) that isn't an SDL gamepad."""
    def __init__(self, cfg):
        import hid
        self.cfg = cfg
        self.dev = hid.device()
        self.dev.open(int(str(cfg["vid"]), 0), int(str(cfg["pid"]), 0))
        self.dev.set_nonblocking(True)
        self.gyro = (0.0, 0.0, 0.0)
        self.accel = None
        self.name = "raw HID %s:%s" % (cfg["vid"], cfg["pid"])

    def read_motion(self):
        off, k = self.cfg.get("offset", 1), self.cfg.get("units_to_rads", 1.0)
        while True:  # drain, keep newest
            data = self.dev.read(64)
            if not data:
                break
            if len(data) >= off + 6:
                self.gyro = tuple(v * k for v in struct.unpack_from("<hhh", bytes(data), off))
        return self.gyro, self.accel
