import time, threading
from . import sources, outputs, drivers
from .state import State

PADDLES = ["p1", "p2", "p3", "p4"]


class Fuser:
    def __init__(self, cfg, log=print):
        self.cfg, self.log = cfg, log
        self.stop_evt = threading.Event()

    def _open(self):
        c = self.cfg
        i = sources.find(c["pad"]["match"])
        if i is None:
            raise RuntimeError("Pad device '%s' not found. Run: python -m hidfuser list" % c["pad"]["match"])
        self.pad = sources.SdlPad(i)
        g = c["gyro"]
        self.gyro = None
        if g.get("raw_hid"):
            self.gyro = sources.RawHidGyro(g["raw_hid"])
        else:
            j = sources.find(g["match"])
            if j is not None:
                self.gyro = self.pad if j == i else sources.SdlPad(j)
        if self.gyro is None or (isinstance(self.gyro, sources.SdlPad) and not self.gyro.has_gyro):
            self.log("WARNING: no gyro source found; falling back to pad's own gyro (if any)")
            self.gyro = self.pad
        self.log("Pad: %s | Gyro: %s | Output: %s" % (self.pad.name, self.gyro.name, c["output"]))
        self.out = outputs.OUTPUTS[c["output"]]()

    def _fix_gyro(self, gyro):
        g = self.cfg["gyro"]
        x, y, z = gyro
        if g["swap_xy"]:
            x, y = y, x
        inv = g["invert"]
        sc = g["scale"]
        return (x * sc * (-1 if inv[0] else 1), y * sc * (-1 if inv[1] else 1), z * sc * (-1 if inv[2] else 1))

    def run(self):
        sources.init()
        self.hider = drivers.Hider([self.cfg["pad"]["match"], self.cfg["gyro"]["match"]], self.log)
        self.hider.start()          # hide physical devices before Steam sees them
        sources.sdl2.SDL_Quit(); sources.init()
        self._open()
        period = 1.0 / self.cfg["rate_hz"]
        pm = self.cfg["paddle_map"]
        s = State()
        try:
            while not self.stop_evt.is_set():
                t = time.perf_counter()
                sources.sdl2.SDL_PumpEvents()
                self.pad.read_pad(s)
                for p in PADDLES:           # remap paddles to whatever the output can express
                    if s.buttons.get(p) and pm.get(p):
                        s.buttons[pm[p]] = True
                gy, ac = self.gyro.read_motion()
                if gy:
                    s.gyro = self._fix_gyro(gy)
                if ac:
                    s.accel = ac
                self.out.send(s)
                time.sleep(max(0, period - (time.perf_counter() - t)))
        finally:
            self.out.close()
            self.hider.stop()
