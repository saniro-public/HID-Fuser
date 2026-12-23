"""Core fusion loop: merges buttons/sticks/triggers/paddles from Pad source + IMU from Gyro source
into a single virtual HID output (DualSense Edge, Switch Pro, or cloned native Pad/Gyro HID)."""
import threading
import time
from . import drivers, outputs, sources
from .state import State

EXTRA_KEYS = ("rp1", "lp1", "rp2", "lp2", "c", "z")


class Fuser:
    def __init__(self, cfg, log=print, on_state=None):
        self.cfg = cfg
        self.log = log
        self.on_state = on_state
        self.stop_evt = threading.Event()
        self.pad = None
        self.gyro = None
        self.out = None
        self.hider = None

    def _open_gyro_source(self, pad_info=None):
        gcfg = self.cfg["gyro"]
        if gcfg.get("raw_hid"):
            g = sources.RawHidGyro(gcfg["raw_hid"])
            return g, {"name": g.name, "vid": g.vid, "pid": g.pid}, False
        gyro_dev = sources.find_device(gcfg, require_gyro=True)
        if gyro_dev is None and gcfg.get("match"):
            # Fall back to name match without require_gyro check in case sensor opens on init
            gyro_dev = sources.find_device(gcfg, require_gyro=False)
        if gyro_dev is not None:
            if pad_info is not None and self.pad is not None and gyro_dev["jid"] == pad_info["jid"]:
                return self.pad, {"name": self.pad.name, "vid": self.pad.vid, "pid": self.pad.pid}, True
            g = sources.open_pad(gyro_dev)
            return g, {"name": g.name, "vid": g.vid, "pid": g.pid}, False
        return None, None, False

    def _resolve_inputs(self):
        c = self.cfg
        pad_info = sources.find_device(c["pad"], require_gyro=False)
        if pad_info is None:
            raise RuntimeError(
                "Pad device '%s' not found. Click 'Refresh devices' and pick a connected controller."
                % (c["pad"].get("match") or "?")
            )
        self.pad = sources.open_pad(pad_info)
        self.pad_info = {"name": self.pad.name, "vid": self.pad.vid, "pid": self.pad.pid}

        self.gyro, self.gyro_info, self._same_device = self._open_gyro_source(pad_info)
        if self.gyro is None or (getattr(self.gyro, "has_gyro", None) is False):
            self.log("WARNING: selected gyro source has no active gyro; falling back to pad's own gyro (if any).")
            if self.gyro is not None and self.gyro is not self.pad:
                try:
                    self.gyro.close()
                except Exception:
                    pass
            self.gyro = self.pad
            self.gyro_info = dict(self.pad_info)
            self._same_device = True

    def _close_inputs(self):
        if self.gyro is not None and self.gyro is not self.pad:
            try:
                self.gyro.close()
            except Exception:
                pass
        if self.pad is not None:
            try:
                self.pad.close()
            except Exception:
                pass
        self.pad = self.gyro = None

    def _open_output(self):
        out_key = outputs.normalize_output_key(self.cfg.get("output", "dualsense-edge"))
        native_target = None
        if out_key == "native_pad":
            native_target = self.pad_info
        elif out_key == "native_gyro":
            native_target = self.gyro_info
        self.out = outputs.MaestroOutput(out_key, native_target=native_target)

    def _fix_gyro(self, gyro):
        g = self.cfg["gyro"]
        x, y, z = gyro
        if g.get("swap_xy"):
            x, y = y, x
        inv = g.get("invert", [False, False, False])
        sc = float(g.get("scale", 1.0))
        return (
            x * sc * (-1.0 if inv[0] else 1.0),
            y * sc * (-1.0 if inv[1] else 1.0),
            z * sc * (-1.0 if inv[2] else 1.0),
        )

    def _apply_extra_map(self, s: State):
        emap = self.cfg.get("extra_map") or {}
        native_extras = self.out.supports_native_flydigi_extras
        for src in EXTRA_KEYS:
            if not s.buttons.get(src):
                continue
            dst = emap.get(src, "native")
            if not dst or dst == "native":
                continue
            if dst == "none":
                s.buttons[src] = False
                continue
            # Keep C and Z as native C/Z buttons when outputting as native Flydigi Vader 5 Pro / SInput
            if src in ("c", "z") and native_extras and dst in ("touchpad", "misc"):
                continue
            s.buttons[dst] = True
            if src not in ("rp1", "lp1", "rp2", "lp2") or dst != src:
                if src != dst:
                    s.buttons[src] = False

    def _zero_pad(self, s: State):
        for k in s.buttons:
            s.buttons[k] = False
        s.lx = s.ly = s.rx = s.ry = s.lt = s.rt = 0.0

    def _try_reconnect_inputs(self, s: State):
        if self.pad is not None and not self.pad.is_connected():
            was_same = self._same_device or (self.gyro is self.pad)
            try:
                self.pad.close()
            except Exception:
                pass
            self.pad = None
            if was_same:
                self.gyro = None
            self._zero_pad(s)
            self.log("Physical pad unplugged — waiting for reconnect (virtual controller stays active)...")

        if self.gyro is not None and self.gyro is not self.pad and not self.gyro.is_connected():
            try:
                self.gyro.close()
            except Exception:
                pass
            self.gyro = None
            self.log("Gyro device unplugged — waiting for reconnect...")

        if self.pad is None:
            try:
                pad_info = sources.find_device(self.cfg["pad"], require_gyro=False)
                if pad_info is not None:
                    self.pad = sources.open_pad(pad_info)
                    self.pad_info = {"name": self.pad.name, "vid": self.pad.vid, "pid": self.pad.pid}
                    if self._same_device:
                        self.gyro = self.pad
                        self.gyro_info = dict(self.pad_info)
                    self.log("Reconnected pad: %s (now hidden from Steam)" % self.pad.name)
            except Exception:
                pass

        if self.gyro is None and not self._same_device:
            try:
                g, g_info, _ = self._open_gyro_source(None)
                if g is not None:
                    self.gyro = g
                    self.gyro_info = g_info
                    self.log("Reconnected gyro: %s" % self.gyro.name)
            except Exception:
                pass

    def run(self):
        drivers.recover_disabled_nodes()
        sources.init()
        # 1. Open physical inputs first and keep them open
        self._resolve_inputs()
        self.hid_status = ""
        try:
            # 2. Cloak physical HID interfaces from Steam/games (without software-disabling USB pads)
            if self.cfg.get("hide_physical", True):
                vid_pids = [
                    (self.pad_info["vid"], self.pad_info["pid"]),
                    (self.gyro_info["vid"], self.gyro_info["pid"]),
                ]
                self.hider = drivers.Hider(vid_pids, log=self.log)
                self.hid_status = self.hider.start(replug=False) or ""
            else:
                self.hid_status = "HidHide: OFF (disabled in UI)"

            # 3. Create virtual fused controller
            self._open_output()
            self.out.prime(State())
            self.log(
                "Active — Pad: %s | Gyro: %s | Output: %s | %s"
                % (self.pad.name, self.gyro.name, self.out.display_name, self.hid_status)
            )

            rate = max(60, min(1000, int(self.cfg.get("rate_hz", 500))))
            period = 1.0 / rate
            dz = float(self.cfg.get("deadzone", 0.0))
            rumble_on = bool(self.cfg.get("rumble_passthrough", True))
            s = State()
            preview_tick = 0
            last_diag = time.perf_counter()
            last_conn = time.perf_counter()

            while not self.stop_evt.is_set():
                t0 = time.perf_counter()
                sources.pump()

                if t0 - last_conn >= 0.25:
                    last_conn = t0
                    self._try_reconnect_inputs(s)

                if self.pad is not None:
                    self.pad.read_pad(s, deadzone=dz)
                    self._apply_extra_map(s)
                else:
                    self._zero_pad(s)

                if self.gyro is not None:
                    gy, ac = self.gyro.read_motion()
                    if gy is not None:
                        s.gyro = self._fix_gyro(gy)
                    if ac is not None:
                        s.accel = ac

                self.out.send(s)

                now = time.perf_counter()
                if now - last_diag > 2.0:
                    last_diag = now
                    if self.pad is not None and (self.gyro is not None or self._same_device):
                        try:
                            self.log("%s | %s" % (self.hid_status, self.out.diagnostics()))
                        except Exception:
                            pass

                if rumble_on and self.pad is not None:
                    rum = self.out.poll_rumble()
                    if rum is not None:
                        self.pad.send_rumble(*rum)

                if self.on_state is not None:
                    preview_tick += 1
                    if preview_tick >= max(1, rate // 25):  # ~25 Hz UI preview update
                        preview_tick = 0
                        try:
                            self.on_state(s)
                        except Exception:
                            pass

                elapsed = time.perf_counter() - t0
                rem = period - elapsed
                if rem > 0.0005:
                    time.sleep(rem)
        finally:
            if self.out is not None:
                self.out.close()
            self._close_inputs()
            if self.hider is not None:
                self.hider.stop()
