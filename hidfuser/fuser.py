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

    def _resolve_inputs(self):
        c = self.cfg
        pad_info = sources.find_device(c["pad"], require_gyro=False)
        if pad_info is None:
            raise RuntimeError(
                "Pad device '%s' not found. Click 'Refresh devices' and pick a connected controller."
                % (c["pad"].get("match") or "?")
            )
        self.pad = sources.open_pad(pad_info)

        gcfg = c["gyro"]
        self.gyro = None
        self.gyro_info = None
        if gcfg.get("raw_hid"):
            self.gyro = sources.RawHidGyro(gcfg["raw_hid"])
            self.gyro_info = {
                "name": self.gyro.name,
                "vid": self.gyro.vid,
                "pid": self.gyro.pid,
            }
        else:
            gyro_dev = sources.find_device(gcfg, require_gyro=True)
            if gyro_dev is None and gcfg.get("match"):
                # Fall back to name match without require_gyro check in case sensor opens on init
                gyro_dev = sources.find_device(gcfg, require_gyro=False)
            if gyro_dev is not None:
                if gyro_dev["jid"] == pad_info["jid"]:
                    self.gyro = self.pad
                else:
                    self.gyro = sources.open_pad(gyro_dev)
                self.gyro_info = {
                    "name": self.gyro.name,
                    "vid": self.gyro.vid,
                    "pid": self.gyro.pid,
                }

        if self.gyro is None or (getattr(self.gyro, 'has_gyro', None) is False):
            self.log("WARNING: selected gyro source has no active gyro; falling back to pad's own gyro (if any).")
            self.gyro = self.pad
            self.gyro_info = {"name": self.pad.name, "vid": self.pad.vid, "pid": self.pad.pid}

        self.pad_info = {"name": self.pad.name, "vid": self.pad.vid, "pid": self.pad.pid}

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

    def run(self):
        drivers.recover_disabled_nodes()
        sources.init()
        # 1. Probe physical inputs to learn their VID/PID
        self._resolve_inputs()
        self.hid_status = ""
        try:
            # 2. Cloak physical HID interfaces from Steam/games (our exe is whitelisted,
            #    and virtual HIDMaestro nodes are excluded by hardware ID)
            vid_pids = [
                (self.pad_info["vid"], self.pad_info["pid"]),
                (self.gyro_info["vid"], self.gyro_info["pid"]),
            ]
            self.hider = drivers.Hider(vid_pids, log=self.log)
            # Close our handles, hide + replug the physical nodes (drops Steam's already-open
            # handles), then reopen them as the only whitelisted reader.
            self._close_inputs()
            self.hid_status = self.hider.start(replug=bool(self.cfg.get("replug", True))) or ""
            sources.init(force_reinit=True)
            time.sleep(0.4)
            self._resolve_inputs()

            # 3. Create virtual fused controller
            self._open_output()
            self.log(
                "Active — Pad: %s | Gyro: %s | Output: %s"
                % (self.pad.name, self.gyro.name, self.out.display_name)
            )

            self.out.prime(s0 := State())
            rate = max(60, min(1000, int(self.cfg.get("rate_hz", 500))))
            period = 1.0 / rate
            dz = float(self.cfg.get("deadzone", 0.0))
            rumble_on = bool(self.cfg.get("rumble_passthrough", True))
            s = State()
            preview_tick = 0
            last_diag = 0.0

            while not self.stop_evt.is_set():
                t0 = time.perf_counter()
                sources.pump()
                self.pad.read_pad(s, deadzone=dz)
                self._apply_extra_map(s)

                gy, ac = self.gyro.read_motion()
                if gy is not None:
                    s.gyro = self._fix_gyro(gy)
                if ac is not None:
                    s.accel = ac

                self.out.send(s)

                now = time.perf_counter()
                if now - last_diag > 2.0:
                    last_diag = now
                    try:
                        self.log("%s | %s" % (self.hid_status, self.out.diagnostics()))
                    except Exception:
                        pass

                if rumble_on:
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
            if self.gyro is not None and self.gyro is not self.pad:
                self.gyro.close()
            if self.pad is not None:
                self.pad.close()
            if self.hider is not None:
                self.hider.stop()
