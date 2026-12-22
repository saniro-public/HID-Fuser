"""Virtual output controllers (ViGEmBus via vgamepad)."""
import time
import importlib


class _Lazy:
    """Import vgamepad only when an output is created (it talks to the ViGEmBus driver on import)."""
    def __getattr__(self, n):
        return getattr(importlib.import_module("vgamepad"), n)


vg = _Lazy()
RAD_TO_DS4 = 16.0 * 180.0 / 3.14159265   # DS4 gyro: 16 LSB per deg/s (matches default calibration)
ACCEL_TO_DS4 = 8192.0 / 9.80665          # 8192 LSB per g


def _clamp16(v):
    return int(max(-32768, min(32767, v)))


def _u8(v):  # -1..1 -> 0..255
    return int(max(0, min(255, round((v + 1) * 127.5))))


class X360Output:
    name = "x360"
    def __init__(self):
        self.pad = vg.VX360Gamepad()
    def send(self, s):
        B = vg.XUSB_BUTTON
        m = {"a": B.XUSB_GAMEPAD_A, "b": B.XUSB_GAMEPAD_B, "x": B.XUSB_GAMEPAD_X, "y": B.XUSB_GAMEPAD_Y,
             "back": B.XUSB_GAMEPAD_BACK, "start": B.XUSB_GAMEPAD_START, "guide": B.XUSB_GAMEPAD_GUIDE,
             "ls": B.XUSB_GAMEPAD_LEFT_THUMB, "rs": B.XUSB_GAMEPAD_RIGHT_THUMB,
             "lb": B.XUSB_GAMEPAD_LEFT_SHOULDER, "rb": B.XUSB_GAMEPAD_RIGHT_SHOULDER,
             "up": B.XUSB_GAMEPAD_DPAD_UP, "down": B.XUSB_GAMEPAD_DPAD_DOWN,
             "left": B.XUSB_GAMEPAD_DPAD_LEFT, "right": B.XUSB_GAMEPAD_DPAD_RIGHT}
        mask = 0
        for k, bit in m.items():
            if s.buttons.get(k):
                mask |= bit
        r = self.pad.report
        r.wButtons = mask
        r.sThumbLX, r.sThumbLY = int(s.lx * 32767), int(s.ly * 32767)
        r.sThumbRX, r.sThumbRY = int(s.rx * 32767), int(s.ry * 32767)
        r.bLeftTrigger, r.bRightTrigger = int(s.lt * 255), int(s.rt * 255)
        self.pad.update()   # no gyro on Xbox 360 devices
    def close(self):
        del self.pad


class DS4Output:
    """Virtual DualShock 4 with gyro/accel. Steam Input reads it as a PS4 controller."""
    name = "ds4"
    def __init__(self):
        self.pad = vg.VDS4Gamepad()
        self.t0 = time.perf_counter()
    def send(self, s):
        rep = vg.DS4_REPORT_EX()
        importlib.import_module('vgamepad.api').DS4_REPORT_INIT(rep.Report)
        R = rep.Report
        b = s.buttons
        hat = {(0, 1): 0, (1, 1): 1, (1, 0): 2, (1, -1): 3, (0, -1): 4, (-1, -1): 5, (-1, 0): 6, (-1, 1): 7}
        dx = int(b["right"]) - int(b["left"]); dy = int(b["up"]) - int(b["down"])
        btn = hat.get((dx, dy), 8)
        for k, bit in (("x", vg.DS4_BUTTONS.DS4_BUTTON_SQUARE), ("a", vg.DS4_BUTTONS.DS4_BUTTON_CROSS), ("b", vg.DS4_BUTTONS.DS4_BUTTON_CIRCLE),
                       ("y", vg.DS4_BUTTONS.DS4_BUTTON_TRIANGLE), ("lb", vg.DS4_BUTTONS.DS4_BUTTON_SHOULDER_LEFT),
                       ("rb", vg.DS4_BUTTONS.DS4_BUTTON_SHOULDER_RIGHT), ("back", vg.DS4_BUTTONS.DS4_BUTTON_SHARE),
                       ("start", vg.DS4_BUTTONS.DS4_BUTTON_OPTIONS), ("ls", vg.DS4_BUTTONS.DS4_BUTTON_THUMB_LEFT),
                       ("rs", vg.DS4_BUTTONS.DS4_BUTTON_THUMB_RIGHT)):
            if b[k]:
                btn |= bit
        if s.lt > 0.5: btn |= vg.DS4_BUTTONS.DS4_BUTTON_TRIGGER_LEFT
        if s.rt > 0.5: btn |= vg.DS4_BUTTONS.DS4_BUTTON_TRIGGER_RIGHT
        R.wButtons = btn
        special = 0
        if b["guide"]: special |= vg.DS4_SPECIAL_BUTTONS.DS4_SPECIAL_BUTTON_PS
        if b["touchpad"]: special |= vg.DS4_SPECIAL_BUTTONS.DS4_SPECIAL_BUTTON_TOUCHPAD
        R.bSpecial = special
        R.bThumbLX, R.bThumbLY = _u8(s.lx), _u8(-s.ly)
        R.bThumbRX, R.bThumbRY = _u8(s.rx), _u8(-s.ry)
        R.bTriggerL, R.bTriggerR = int(s.lt * 255), int(s.rt * 255)
        R.wTimestamp = int((time.perf_counter() - self.t0) * 1e6 / 5.33) & 0xFFFF
        R.wGyroX, R.wGyroY, R.wGyroZ = (_clamp16(v * RAD_TO_DS4) for v in s.gyro)
        R.wAccelX, R.wAccelY, R.wAccelZ = (_clamp16(v * ACCEL_TO_DS4) for v in s.accel)
        R.bBatteryLvlSpecial = 0x1B
        self.pad.update_from_extended_report(rep)
    def close(self):
        del self.pad


OUTPUTS = {"x360": X360Output, "ds4": DS4Output}
