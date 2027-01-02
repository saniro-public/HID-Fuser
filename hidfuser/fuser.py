"""Core fusion loop: merges buttons/sticks/triggers/paddles from Pad source + IMU from Gyro source
into a single virtual HID output (DualSense Edge, Switch Pro, or cloned native Pad/Gyro HID)."""
from collections import deque
import ctypes
import os
import sys
import threading
import time
from . import drivers, outputs, sources
from .state import State

_HWND_BROADCAST = 0xFFFF
_WM_DEVICECHANGE = 0x0219
_DBT_DEVNODES_CHANGED = 0x0007


def _get_window_pid(hwnd):
    if sys.platform != "win32" or not hwnd:
        return 0
    try:
        pid = ctypes.c_uint32(0)
        ctypes.windll.user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
        return int(pid.value)
    except Exception:
        return 0


def _get_foreground_pid():
    if sys.platform != "win32":
        return 0
    try:
        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        return _get_window_pid(user32.GetForegroundWindow())
    except Exception:
        return 0


def _get_shell_pid():
    if sys.platform != "win32":
        return 0
    try:
        user32 = ctypes.windll.user32
        user32.GetShellWindow.restype = ctypes.c_void_p
        return _get_window_pid(user32.GetShellWindow())
    except Exception:
        return 0


def _broadcast_device_change():
    """Send an async non-blocking DBT_DEVNODES_CHANGED broadcast so games re-scan controllers."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        user32.SendNotifyMessageW.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_size_t, ctypes.c_ssize_t,
        ]
        user32.SendNotifyMessageW.restype = ctypes.c_int
        return bool(user32.SendNotifyMessageW(
            ctypes.c_void_p(_HWND_BROADCAST), _WM_DEVICECHANGE, _DBT_DEVNODES_CHANGED, 0
        ))
    except Exception:
        return False


class _ForegroundGameNudger:
    """Schedules one-shot device-change nudges shortly after a newly launched process takes focus."""

    def __init__(self, ignore_pids=(), delays=(2.5, 6.0)):
        self._base_ignore = {int(p) for p in ignore_pids if p}
        self._seen = set(self._base_ignore)
        self._delays = tuple(float(d) for d in delays)
        self._pending = []

    def step(self, now, fg_pid):
        fg_pid = int(fg_pid or 0)
        if fg_pid > 0 and fg_pid not in self._seen:
            if len(self._seen) > 256:
                self._seen = set(self._base_ignore)
            self._seen.add(fg_pid)
            for d in self._delays:
                self._pending.append((now + d, fg_pid))
        fire = False
        remaining = []
        for due, pid in self._pending:
            if now >= due:
                if pid == fg_pid:
                    fire = True
            else:
                remaining.append((due, pid))
        self._pending = remaining
        return fire


EXTRA_KEYS = ("rp1", "lp1", "rp2", "lp2", "c", "z")

_GYRO_STALE_ZERO_MS = 40.0
_GYRO_NONZERO_RADS = 0.035  # ~2 deg/s


def _is_stale_nonzero_gyro(stale_ms, gy):
    """True when the IMU has produced the exact same non-trivial gyro rate for >40ms (packet dropout)."""
    if gy is None or stale_ms <= _GYRO_STALE_ZERO_MS:
        return False
    return (abs(gy[0]) + abs(gy[1]) + abs(gy[2])) > _GYRO_NONZERO_RADS

_PROCESS_POWER_THROTTLING = 4
_EXECUTION_SPEED = 0x1
_IGNORE_TIMER_RESOLUTION = 0x4
_ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000
_THREAD_PRIORITY_ABOVE_NORMAL = 1
_THREAD_PRIORITY_NORMAL = 0
_CREATE_WAITABLE_TIMER_HIGH_RESOLUTION = 0x00000002
_TIMER_ALL_ACCESS = 0x001F0003


class _PROCESS_POWER_THROTTLING_STATE(ctypes.Structure):
    _fields_ = [
        ("Version", ctypes.c_uint32),
        ("ControlMask", ctypes.c_uint32),
        ("StateMask", ctypes.c_uint32),
    ]


class _WinWaitTimer:
    """High-resolution Windows waitable timer that yields the CPU and GIL during sub-millisecond waits."""

    def __init__(self):
        self._handle = None
        self._k32 = None
        self._due = ctypes.c_int64(0)
        if sys.platform != "win32":
            return
        try:
            k32 = ctypes.windll.kernel32
            k32.CreateWaitableTimerExW.argtypes = [
                ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32
            ]
            k32.CreateWaitableTimerExW.restype = ctypes.c_void_p
            k32.SetWaitableTimer.argtypes = [
                ctypes.c_void_p, ctypes.POINTER(ctypes.c_int64),
                ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
            ]
            k32.SetWaitableTimer.restype = ctypes.c_int
            k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            k32.WaitForSingleObject.restype = ctypes.c_uint32
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            k32.CloseHandle.restype = ctypes.c_int
            h = k32.CreateWaitableTimerExW(
                None, None, _CREATE_WAITABLE_TIMER_HIGH_RESOLUTION, _TIMER_ALL_ACCESS
            )
            if h:
                self._handle = h
                self._k32 = k32
        except Exception:
            self._handle = None
            self._k32 = None

    @property
    def available(self):
        return self._handle is not None

    def wait(self, seconds):
        if self._handle is None or seconds <= 0.0:
            return False
        self._due.value = -max(1, int(seconds * 10_000_000))
        if not self._k32.SetWaitableTimer(self._handle, ctypes.byref(self._due), 0, None, None, 0):
            return False
        self._k32.WaitForSingleObject(self._handle, 100)
        return True

    def close(self):
        if self._handle is not None:
            try:
                self._k32.CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None


def _set_high_perf_priority():
    """Disable Windows 11 EcoQoS/background timer throttling and raise fusion thread priority."""
    if sys.platform != "win32":
        return False
    try:
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        k32.GetCurrentThread.restype = ctypes.c_void_p
        proc = k32.GetCurrentProcess()
        thr = k32.GetCurrentThread()
        try:
            k32.SetProcessInformation.argtypes = [
                ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32
            ]
            k32.SetProcessInformation.restype = ctypes.c_int
            st = _PROCESS_POWER_THROTTLING_STATE(
                Version=1,
                ControlMask=_EXECUTION_SPEED | _IGNORE_TIMER_RESOLUTION,
                StateMask=0,
            )
            k32.SetProcessInformation(proc, _PROCESS_POWER_THROTTLING, ctypes.byref(st), ctypes.sizeof(st))
        except Exception:
            pass
        try:
            k32.SetPriorityClass(proc, _ABOVE_NORMAL_PRIORITY_CLASS)
        except Exception:
            pass
        try:
            k32.SetThreadPriority(thr, _THREAD_PRIORITY_ABOVE_NORMAL)
            return True
        except Exception:
            return False
    except Exception:
        return False


def _restore_thread_priority():
    if sys.platform != "win32":
        return
    try:
        k32 = ctypes.windll.kernel32
        k32.GetCurrentThread.restype = ctypes.c_void_p
        k32.SetThreadPriority(k32.GetCurrentThread(), _THREAD_PRIORITY_NORMAL)
    except Exception:
        pass


class Fuser:
    def __init__(self, cfg, log=print, on_state=None):
        self.cfg = cfg
        self.log = log
        self.on_state = on_state
        self.stop_evt = threading.Event()
        self.pad = None
        self.gyro = None
        self.extra = None
        self.pad_info = None
        self.gyro_info = None
        self.extra_info = None
        self._same_device = False
        self._shared_gyro_extra = False
        self.out = None
        self.hider = None
        self.sw_hider = None
        self._gip_owns_pad = False
        self._gip_pad_src = None
        self._cal_lock = threading.Lock()
        self._cal_active = False
        self._cal_end = 0.0
        self._cal_samples = []
        self._cal_cb = None
        self._send_ts_ns = deque(maxlen=4096)
        self._rumble_lock = threading.Lock()
        self._rumble_evt = threading.Event()
        self._rumble_pending = None
        self._rumble_thread = None
        self._replug_out_evt = threading.Event()

    def request_replug_output(self):
        self._replug_out_evt.set()

    def _replug_output(self, s: State):
        old = self.out
        self.out = None
        if old is not None:
            try:
                old.close()
            except Exception:
                pass
        if self.stop_evt.wait(0.25):
            return
        try:
            self._open_output()
            self.out.prime(s)
            _broadcast_device_change()
            self.log("Replugged virtual output: %s" % self.out.display_name)
        except Exception as e:
            self.log("Replug output failed: %s" % e)

    def _queue_rumble(self, rum):
        with self._rumble_lock:
            self._rumble_pending = rum
        self._rumble_evt.set()

    def _rumble_worker(self):
        last_sent = None
        last_t = 0.0
        fail_streak = 0
        slow_streak = 0
        unsupported_pad_id = None
        while not self.stop_evt.is_set():
            if not self._rumble_evt.wait(0.1):
                continue
            self._rumble_evt.clear()
            with self._rumble_lock:
                rum = self._rumble_pending
                self._rumble_pending = None
            if rum is None or self.stop_evt.is_set():
                continue
            if rum == last_sent:
                continue
            wait_s = 0.015 - (time.perf_counter() - last_t)
            if wait_s > 0.0:
                if self.stop_evt.wait(wait_s):
                    break
                with self._rumble_lock:
                    if self._rumble_pending is not None:
                        rum = self._rumble_pending
                        self._rumble_pending = None
                if rum == last_sent:
                    continue
            pad = self.pad
            if pad is None:
                continue
            pid = id(pad)
            if unsupported_pad_id is not None and pid != unsupported_pad_id:
                unsupported_pad_id = None
                fail_streak = 0
                slow_streak = 0
            if unsupported_pad_id == pid:
                continue
            try:
                t_r0 = time.perf_counter()
                ok = pad.send_rumble(*rum)
                t_r1 = time.perf_counter()
                rum_ms = (t_r1 - t_r0) * 1000.0
                last_sent = rum
                last_t = t_r1
                if rum_ms > 25.0:
                    slow_streak += 1
                    if slow_streak >= 2:
                        unsupported_pad_id = pid
                        self.log("Rumble disabled for %s (blocking %.0fms)" % (getattr(pad, "name", "pad"), rum_ms))
                        continue
                elif ok is not False:
                    slow_streak = 0
                if ok is False and any(rum):
                    fail_streak += 1
                    if fail_streak >= 3:
                        unsupported_pad_id = pid
                else:
                    fail_streak = 0
            except Exception:
                pass
        if last_sent is not None and any(last_sent):
            pad = self.pad
            if pad is not None:
                try:
                    pad.send_rumble(0, 0, 0, 0)
                except Exception:
                    pass

    def _needs_sdl_pump(self):
        return bool(
            (not self._gip_owns_pad and isinstance(self.pad, (sources.SdlPad, sources.SdlJoystickPad)))
            or isinstance(self.gyro, (sources.SdlPad, sources.SdlJoystickPad))
            or isinstance(self.extra, sources.SdlExtraButtonsSource)
        )

    def _open_gyro_source(self, pad_info=None):
        gcfg = self.cfg.get("gyro") or {}
        kind = (gcfg.get("kind") or "auto").lower()
        if kind == "win_sensor":
            g = sources.WindowsSensorGyro(
                sensor_index=gcfg.get("sensor_index", 0),
                name=gcfg.get("match") or "Windows IMU Sensor",
                ally_matrix=bool(gcfg.get("ally_matrix", False)),
            )
            return g, {"name": g.name, "vid": 0, "pid": 0}, False
        if kind == "gamesir_gip":
            g = sources.GameSirGipSource(gcfg)
            return g, {"name": g.name, "vid": g.vid, "pid": g.pid}, False
        if kind == "gamesir_hid":
            g = sources.GameSirCompanionSource(gcfg)
            return g, {"name": g.name, "vid": g.vid, "pid": g.pid}, False
        if kind == "flydigi_hid":
            g = sources.FlydigiCompanionSource(gcfg)
            return g, {"name": g.name, "vid": g.vid, "pid": g.pid}, False
        if kind == "raw_hid" or gcfg.get("raw_hid"):
            g = sources.RawHidGyro(gcfg.get("raw_hid") or gcfg)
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

    def _same_companion(self, a_cfg, b_cfg):
        ak = (a_cfg.get("kind") or "").lower()
        bk = (b_cfg.get("kind") or "").lower()
        if ak not in ("gamesir_hid", "gamesir_gip", "flydigi_hid") or ak != bk:
            return False
        if ak == "gamesir_gip":
            av, apid = int(a_cfg.get("vid") or 0), int(a_cfg.get("pid") or 0)
            bv, bpid = int(b_cfg.get("vid") or 0), int(b_cfg.get("pid") or 0)
            return (av == bv) and (apid == bpid or apid == 0 or bpid == 0)
        ap = (a_cfg.get("path") or "").lower()
        bp = (b_cfg.get("path") or "").lower()
        if ap and bp:
            return ap == bp
        av, apid = int(a_cfg.get("vid") or 0), int(a_cfg.get("pid") or 0)
        bv, bpid = int(b_cfg.get("vid") or 0), int(b_cfg.get("pid") or 0)
        return bool((av or apid) and (av, apid) == (bv, bpid))

    def _open_extra_source(self):
        ecfg = self.cfg.get("extra") or {}
        kind = (ecfg.get("kind") or "none").lower()
        if not kind or kind == "none":
            return None, None, False

        gcfg = self.cfg.get("gyro") or {}
        if self.gyro is not None and self._same_companion(gcfg, ecfg):
            return self.gyro, {"name": self.gyro.name, "vid": self.gyro.vid, "pid": self.gyro.pid}, True

        if kind == "gamesir_gip":
            ex = sources.GameSirGipSource(ecfg)
            return ex, {"name": ex.name, "vid": ex.vid, "pid": ex.pid}, False
        if kind == "gamesir_hid":
            ex = sources.GameSirCompanionSource(ecfg)
            return ex, {"name": ex.name, "vid": ex.vid, "pid": ex.pid}, False
        if kind == "flydigi_hid":
            ex = sources.FlydigiCompanionSource(ecfg)
            return ex, {"name": ex.name, "vid": ex.vid, "pid": ex.pid}, False
        if kind == "asus_ally":
            ex = sources.AsusAllyExtraSource(ecfg)
            return ex, {"name": ex.name, "vid": ex.vid, "pid": ex.pid}, False
        if kind == "sdl":
            ex_dev = sources.find_device(ecfg, require_gyro=False)
            if ex_dev is None:
                return None, None, False
            ex = sources.SdlExtraButtonsSource(ex_dev)
            return ex, {"name": ex.name, "vid": ex.vid, "pid": ex.pid}, False
        if kind == "raw_hid":
            ex = sources.RawHidExtraButtonsSource(ecfg)
            return ex, {"name": ex.name, "vid": ex.vid, "pid": ex.pid}, False
        return None, None, False

    def _find_pad_with_gamesir_fallback(self, pad_cfg):
        pad_info = sources.find_device(pad_cfg, require_gyro=False)
        if pad_info is None and int(str(pad_cfg.get("vid") or 0), 0) == sources.GAMESIR_VID:
            pad_info = sources.find_device(
                {"vid": sources.GAMESIR_VID, "pid": 0, "match": ""},
                require_gyro=False,
            )
            if pad_info is None:
                for d in sources.list_devices(include_virtual=False):
                    if not d.get("is_gamepad"):
                        continue
                    nm = (d.get("name") or "").lower()
                    if d.get("vid") == 0x045E or "xbox" in nm or "gamesir" in nm or "g7" in nm:
                        pad_info = d
                        break
        return pad_info

    def _resolve_inputs(self):
        c = self.cfg
        gcfg = c.get("gyro") or {}
        ecfg = c.get("extra") or {}
        need_gip_switch = False
        for scfg in (gcfg, ecfg):
            skind = (scfg.get("kind") or "").lower()
            smode = (scfg.get("mode") or "").lower()
            spid = int(str(scfg.get("pid") or 0), 0)
            if skind == "gamesir_gip" and (smode == "xinput_1000hz" or spid in sources.GAMESIR_XINPUT_1000HZ_PIDS):
                need_gip_switch = True
                break
        if need_gip_switch:
            self.log("Switching GameSir G7 Pro from 1000Hz XInput to Xbox GIP mode...")
            outputs.switch_gip_from_xinput()
            deadline = time.perf_counter() + 5.0
            while time.perf_counter() < deadline:
                sources.pump()
                cand = sources.find_device(
                    {"vid": sources.GAMESIR_VID, "pid": 0, "match": ""},
                    require_gyro=False,
                )
                if cand is not None and cand.get("pid") not in sources.GAMESIR_XINPUT_1000HZ_PIDS:
                    break
                time.sleep(0.05)

        pad_info = self._find_pad_with_gamesir_fallback(c["pad"])
        if pad_info is None:
            raise RuntimeError(
                "Pad device '%s' not found. Click 'Refresh devices' and pick a connected controller."
                % (c["pad"].get("match") or "?")
            )
        self.pad = sources.open_pad(pad_info, enable_sensors=False)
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
        if self._same_device or self.gyro is self.pad:
            if hasattr(self.pad, "enable_sensors"):
                self.pad.enable_sensors()

        self.extra = None
        self.extra_info = None
        self._shared_gyro_extra = False
        try:
            self.extra, self.extra_info, self._shared_gyro_extra = self._open_extra_source()
        except Exception as e:
            self.log("WARNING: could not open extra-button source (%s); continuing without it." % e)

    def _close_inputs(self):
        if self.extra is not None and self.extra is not self.gyro and self.extra is not self.pad:
            try:
                self.extra.close()
            except Exception:
                pass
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
        self.pad = self.gyro = self.extra = None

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
        bias = g.get("bias") or (0.0, 0.0, 0.0)
        bx = float(bias[0]) if len(bias) > 0 else 0.0
        by = float(bias[1]) if len(bias) > 1 else 0.0
        bz = float(bias[2]) if len(bias) > 2 else 0.0
        x, y, z = gyro[0] - bx, gyro[1] - by, gyro[2] - bz
        if g.get("swap_xy"):
            x, y = y, x
        inv = g.get("invert", [False, False, False])
        sc = float(g.get("scale", 1.0))
        return (
            x * sc * (-1.0 if inv[0] else 1.0),
            y * sc * (-1.0 if inv[1] else 1.0),
            z * sc * (-1.0 if inv[2] else 1.0),
        )

    def start_gyro_calibration(self, duration_s=2.0, on_done=None):
        """Sample raw gyro readings inside the active run loop and compute mean resting bias."""
        with self._cal_lock:
            self._cal_active = True
            self._cal_end = time.perf_counter() + float(duration_s)
            self._cal_samples = []
            self._cal_cb = on_done

    def _maybe_finish_gyro_cal(self, force_cancel=False):
        cal_done = None
        with self._cal_lock:
            if self._cal_active and (force_cancel or time.perf_counter() >= self._cal_end):
                samples = self._cal_samples
                cb = self._cal_cb
                self._cal_active = False
                self._cal_samples = []
                self._cal_cb = None
                cal_done = (samples, cb)
        if cal_done is None:
            return
        samples, cb = cal_done
        if force_cancel:
            bias = list((self.cfg.get("gyro") or {}).get("bias") or [0.0, 0.0, 0.0])
            err = "Stopped before calibration finished."
            n = len(samples)
        else:
            n = len(samples)
            if n > 0:
                bias = [
                    sum(p[0] for p in samples) / n,
                    sum(p[1] for p in samples) / n,
                    sum(p[2] for p in samples) / n,
                ]
                self.cfg.setdefault("gyro", {})["bias"] = bias
                err = None
            else:
                bias = [0.0, 0.0, 0.0]
                err = "No gyro samples received during calibration."
        if cb is not None:
            try:
                cb(bias, n, err)
            except Exception:
                pass

    def get_output_info(self):
        """Return (vid, pid, display_name) for the active virtual output device."""
        out = self.out
        if out is None:
            return (0, 0, "")
        info = getattr(out, "info", None) or {}
        return (int(info.get("vid", 0) or 0), int(info.get("pid", 0) or 0), getattr(out, "display_name", ""))

    def get_send_timestamps_ns(self):
        """Return a snapshot list of monotonic perf_counter_ns timestamps for each output send()."""
        return list(self._send_ts_ns)

    @staticmethod
    def _consume_ratchet_button(s: State, btn_key: str) -> bool:
        """Check if the dedicated ratcheting button is pressed and suppress it from the virtual output."""
        if not btn_key:
            return False
        if btn_key == "lt":
            active = s.lt > 0.25
            s.lt = 0.0
            return active
        if btn_key == "rt":
            active = s.rt > 0.25
            s.rt = 0.0
            return active
        if s.buttons.get(btn_key):
            s.buttons[btn_key] = False
            return True
        return False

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
        if not self._gip_owns_pad and self.pad is not None and not self.pad.is_connected():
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
            was_shared = self._shared_gyro_extra or (self.extra is self.gyro)
            try:
                self.gyro.close()
            except Exception:
                pass
            self.gyro = None
            if was_shared:
                self.extra = None
            self.log("Gyro device unplugged — waiting for reconnect...")

        if self.extra is not None and self.extra is not self.gyro and self.extra is not self.pad and not self.extra.is_connected():
            try:
                self.extra.close()
            except Exception:
                pass
            self.extra = None
            self.log("Extra-button device unplugged — waiting for reconnect...")

        if not self._gip_owns_pad and self.pad is None:
            try:
                pad_info = self._find_pad_with_gamesir_fallback(self.cfg["pad"])
                if pad_info is not None:
                    self.pad = sources.open_pad(pad_info, enable_sensors=self._same_device)
                    self.pad_info = {"name": self.pad.name, "vid": self.pad.vid, "pid": self.pad.pid}
                    if self._same_device:
                        self.gyro = self.pad
                        self.gyro_info = dict(self.pad_info)
                        if hasattr(self.pad, "enable_sensors"):
                            self.pad.enable_sensors()
                    self.log("Reconnected pad: %s (now hidden from Steam)" % self.pad.name)
            except Exception:
                pass

        if self.gyro is None and not self._same_device:
            try:
                g, g_info, _ = self._open_gyro_source(None)
                if g is not None:
                    self.gyro = g
                    self.gyro_info = g_info
                    if self._shared_gyro_extra:
                        self.extra = g
                        self.extra_info = dict(g_info)
                    self.log("Reconnected gyro: %s" % self.gyro.name)
            except Exception:
                pass

        ecfg = self.cfg.get("extra") or {}
        if self.extra is None and (ecfg.get("kind") or "none").lower() != "none" and not self._shared_gyro_extra:
            try:
                ex, ex_info, _ = self._open_extra_source()
                if ex is not None:
                    self.extra = ex
                    self.extra_info = ex_info
                    self.log("Reconnected extra buttons: %s" % self.extra.name)
            except Exception:
                pass

        self._gip_pad_src = (
            self.gyro if isinstance(self.gyro, sources.GameSirGipSource)
            else (self.extra if isinstance(self.extra, sources.GameSirGipSource) else None)
        )

    def _collect_hide_targets(self):
        """Return physical (vid, pid) pairs to cloak via HidHide.
        Never includes (0, 0) Windows Sensors or ASUS 0x0B05 MCU extra-button interfaces."""
        pairs = []
        if self.pad_info and (self.pad_info["vid"] or self.pad_info["pid"]):
            pairs.append((self.pad_info["vid"], self.pad_info["pid"]))
        gkind = ((self.cfg.get("gyro") or {}).get("kind") or "auto").lower()
        if gkind not in ("win_sensor",) and self.gyro_info:
            vp = (self.gyro_info["vid"], self.gyro_info["pid"])
            if vp != (0, 0) and vp not in pairs:
                pairs.append(vp)
        ekind = ((self.cfg.get("extra") or {}).get("kind") or "none").lower()
        if ekind == "sdl" and self.extra_info:
            vp = (self.extra_info["vid"], self.extra_info["pid"])
            if vp != (0, 0) and vp[0] != sources.ASUS_ALLY_VID and vp not in pairs:
                pairs.append(vp)
        return pairs

    def run(self):
        drivers.recover_disabled_nodes()
        sources.init()
        # 1. Open physical inputs first and keep them open
        self._resolve_inputs()
        self.hid_status = ""
        self._gip_owns_pad = False
        self._gip_pad_src = (
            self.gyro if isinstance(self.gyro, sources.GameSirGipSource)
            else (self.extra if isinstance(self.extra, sources.GameSirGipSource) else None)
        )
        self.sw_hider = None
        timer_set = False
        prio_set = False
        ignored_out_vp = False
        wait_timer = None
        try:
            # 2. Cloak physical HID/XInput interfaces from Steam/games
            if self.cfg.get("hide_physical", True):
                vid_pids = self._collect_hide_targets()
                self.hider = drivers.Hider(vid_pids, log=self.log)
                hh_status = self.hider.start(replug=False) or ""
                sw_status = ""
                gip_src = self._gip_pad_src
                if gip_src is not None:
                    deadline = time.perf_counter() + 3.0
                    while not self.stop_evt.is_set() and time.perf_counter() < deadline:
                        gip_src.poll()
                        if gip_src.has_live_pad():
                            break
                        time.sleep(0.05)
                    if gip_src.has_live_pad():
                        gip_pairs = [(sources.GAMESIR_VID, 0)]
                        for info in (self.pad_info, self.gyro_info, self.extra_info):
                            if info and info.get("vid") == sources.GAMESIR_VID:
                                gip_pairs.append((sources.GAMESIR_VID, info.get("pid", 0)))
                        child_ids = drivers.gip_legacy_child_instances(gip_pairs)
                        if child_ids:
                            self.sw_hider = drivers.SoftwareHider(child_ids, log=self.log)
                            dis_n, tot_n = self.sw_hider.start()
                            sw_status = "Software-hidden %d/%d legacy XInput/HID child node(s)" % (dis_n, tot_n)
                            self.log(sw_status)
                        if self.pad_info and self.pad_info.get("vid") in (sources.GAMESIR_VID, 0x045E):
                            self._gip_owns_pad = True
                if sw_status and hh_status:
                    self.hid_status = sw_status + " | " + hh_status
                else:
                    self.hid_status = sw_status or hh_status
            else:
                self.hid_status = "HidHide: OFF (disabled in UI)"

            # 3. Ignore our own virtual output in HIDFuser's SDL3 before creating it so we never
            #    open and drain 1000Hz reports back out of WUDFHost.exe on the fusion thread.
            input_vps = {
                (int(i["vid"]), int(i["pid"]))
                for i in (self.pad_info, self.gyro_info, self.extra_info)
                if i and (i.get("vid") or i.get("pid"))
            }
            out_vp = outputs.resolve_output_vid_pid(self.cfg.get("output", "dualsense-edge"))
            if out_vp != (0, 0) and out_vp not in input_vps:
                try:
                    sources.set_hidapi_ignore_devices([out_vp])
                    ignored_out_vp = True
                except Exception:
                    pass

            # 4. Create virtual fused controller
            self._open_output()
            self.out.prime(State())
            nudger = _ForegroundGameNudger(
                ignore_pids=(os.getpid(), _get_shell_pid(), _get_foreground_pid())
            )
            extra_txt = (" | Extra: %s" % self.extra.name) if self.extra is not None else ""
            self.log(
                "Active — Pad: %s | Gyro: %s%s | Output: %s | %s"
                % (self.pad.name, self.gyro.name, extra_txt, self.out.display_name, self.hid_status)
            )

            rate = max(60, min(1000, int(self.cfg.get("rate_hz", 1000))))
            period = 1.0 / rate
            dz = float(self.cfg.get("deadzone", 0.0))
            rumble_on = bool(self.cfg.get("rumble_passthrough", True))
            ratchet_on = bool(self.cfg.get("ratchet_enabled", False))
            ratchet_btn = str(self.cfg.get("ratchet_button") or "").lower()
            if not ratchet_btn:
                ratchet_on = False
            if rumble_on:
                self._rumble_evt.clear()
                with self._rumble_lock:
                    self._rumble_pending = None
                self._rumble_thread = threading.Thread(
                    target=self._rumble_worker, name="HIDFuser-Rumble", daemon=True
                )
                self._rumble_thread.start()
            s = State()
            preview_tick = 0
            if sys.platform == "win32":
                try:
                    ctypes.windll.winmm.timeBeginPeriod(1)
                    timer_set = True
                except Exception:
                    pass
                prio_set = _set_high_perf_priority()
                wait_timer = _WinWaitTimer()
            last_diag = time.perf_counter()
            last_conn = time.perf_counter()
            next_t = time.perf_counter()
            prev_loop_t = next_t
            win_max_ms = 0.0
            stall_count = 0
            max_stall_ms = 0.0
            last_stall_detail = ""
            prev_sdl_ms = 0.0
            prev_out_ms = 0.0
            prev_imu_sig = None
            last_imu_change_t = next_t
            win_gyro_gap_ms = 0.0
            gyro_drop_count = 0
            max_gyro_drop_ms = 0.0
            in_gyro_drop = False
            iter_idx = 0

            while not self.stop_evt.is_set():
                t0 = time.perf_counter()
                iter_idx += 1
                gap_ms = (t0 - prev_loop_t) * 1000.0
                prev_loop_t = t0
                if iter_idx > 5:
                    if gap_ms > win_max_ms:
                        win_max_ms = gap_ms
                    if gap_ms > 10.0:
                        stall_count += 1
                        if gap_ms > max_stall_ms:
                            max_stall_ms = gap_ms
                        last_stall_detail = "sdl %.1fms, out %.1fms" % (prev_sdl_ms, prev_out_ms)

                needs_sdl = self._needs_sdl_pump()
                t_sdl_0 = time.perf_counter()
                if needs_sdl:
                    sources.pump_fast()

                if t0 - last_conn >= 0.25:
                    last_conn = t0
                    if not needs_sdl:
                        sources.pump_fast()
                    sources.flush_events()
                    self._try_reconnect_inputs(s)
                    if self._replug_out_evt.is_set():
                        self._replug_out_evt.clear()
                        self._replug_output(s)
                        if self.stop_evt.is_set() or self.out is None:
                            break
                    if nudger.step(t0, _get_foreground_pid()):
                        _broadcast_device_change()
                prev_sdl_ms = (time.perf_counter() - t_sdl_0) * 1000.0

                gip_read_ok = False
                gip_src = self._gip_pad_src
                if self._gip_owns_pad and gip_src is not None and hasattr(gip_src, "read_pad"):
                    gip_read_ok = bool(gip_src.read_pad(s, deadzone=dz))
                if not gip_read_ok:
                    if self.pad is not None:
                        self.pad.read_pad(s, deadzone=dz)
                    else:
                        self._zero_pad(s)

                if self.extra is not None:
                    ex_btns = self.extra.read_extra_buttons()
                    if ex_btns:
                        for k, val in ex_btns.items():
                            if val and k in s.buttons:
                                s.buttons[k] = True

                ratchet_active = False
                if ratchet_on and ratchet_btn in EXTRA_KEYS:
                    ratchet_active = self._consume_ratchet_button(s, ratchet_btn)

                self._apply_extra_map(s)

                if self.gyro is not None:
                    gy, ac = self.gyro.read_motion()
                    imu_sig = (gy, ac) if (gy is not None or ac is not None) else None
                    if imu_sig is not None and imu_sig != prev_imu_sig:
                        prev_imu_sig = imu_sig
                        last_imu_change_t = t0
                        in_gyro_drop = False
                    stale_ms = (t0 - last_imu_change_t) * 1000.0
                    if iter_idx > 5 and prev_imu_sig is not None:
                        if stale_ms > win_gyro_gap_ms:
                            win_gyro_gap_ms = stale_ms
                        if _is_stale_nonzero_gyro(stale_ms, gy) or (stale_ms > 100.0 and ac is not None):
                            if not in_gyro_drop:
                                gyro_drop_count += 1
                                in_gyro_drop = True
                            if stale_ms > max_gyro_drop_ms:
                                max_gyro_drop_ms = stale_ms
                    if gy is not None:
                        with self._cal_lock:
                            if self._cal_active:
                                self._cal_samples.append((float(gy[0]), float(gy[1]), float(gy[2])))
                        if _is_stale_nonzero_gyro(stale_ms, gy):
                            s.gyro = (0.0, 0.0, 0.0)
                        else:
                            s.gyro = self._fix_gyro(gy)
                    elif stale_ms > _GYRO_STALE_ZERO_MS:
                        s.gyro = (0.0, 0.0, 0.0)
                    if ac is not None:
                        s.accel = ac

                # Merge analog trigger fallback from Xbox GIP telemetry (never lowers working SDL triggers)
                trig_sources = (self.gyro,) if self.extra is self.gyro else (self.gyro, self.extra)
                for src_obj in trig_sources:
                    if src_obj is not None and hasattr(src_obj, "read_triggers"):
                        try:
                            glt, grt = src_obj.read_triggers()
                            if glt > s.lt:
                                s.lt = glt
                            if grt > s.rt:
                                s.rt = grt
                        except Exception:
                            pass

                if ratchet_on and ratchet_btn not in EXTRA_KEYS:
                    ratchet_active = self._consume_ratchet_button(s, ratchet_btn)
                s.ratchet_active = ratchet_active
                if ratchet_active:
                    s.gyro = (0.0, 0.0, 0.0)

                self._maybe_finish_gyro_cal()

                t_out_0 = time.perf_counter()
                self.out.send(s)
                t_out_1 = time.perf_counter()
                prev_out_ms = (t_out_1 - t_out_0) * 1000.0
                self._send_ts_ns.append(time.perf_counter_ns())

                now = t_out_1
                if now - last_diag > 2.0:
                    last_diag = now
                    cur_max_ms = win_max_ms
                    win_max_ms = 0.0
                    cur_gyro_gap_ms = win_gyro_gap_ms
                    win_gyro_gap_ms = 0.0
                    if self.pad is not None and (self.gyro is not None or self._same_device):
                        try:
                            diag_msg = "%s | %s" % (self.hid_status, self.out.diagnostics())
                            seen_status = set()
                            for src_obj in (self.gyro, self.extra):
                                if src_obj is not None and hasattr(src_obj, "status_text") and id(src_obj) not in seen_status:
                                    seen_status.add(id(src_obj))
                                    st_txt = src_obj.status_text()
                                    if st_txt:
                                        diag_msg += " | " + st_txt
                            stall_txt = " | loop max %.1fms, stalls %d" % (cur_max_ms, stall_count)
                            if stall_count > 0:
                                stall_txt += " (max %.1fms, last: %s)" % (max_stall_ms, last_stall_detail)
                            if self.gyro is not None:
                                stall_txt += " | gyro gap %.0fms, drops %d" % (cur_gyro_gap_ms, gyro_drop_count)
                                if gyro_drop_count > 0:
                                    stall_txt += " (max %.0fms)" % max_gyro_drop_ms
                            diag_msg += stall_txt
                            self.log(diag_msg)
                        except Exception:
                            pass

                if rumble_on and self.pad is not None:
                    rum = self.out.poll_rumble()
                    if rum is not None:
                        self._queue_rumble(rum)

                if self.on_state is not None:
                    preview_tick += 1
                    if preview_tick >= max(1, rate // 25):  # ~25 Hz UI preview update
                        preview_tick = 0
                        try:
                            self.on_state(s)
                        except Exception:
                            pass

                next_t += period
                rem = next_t - time.perf_counter()
                if rem < -period:
                    next_t = time.perf_counter()
                elif wait_timer is not None and wait_timer.available:
                    if rem > 0.00045:
                        wait_timer.wait(rem - 0.00030)
                    while time.perf_counter() < next_t:
                        pass
                else:
                    if rem > 0.002:
                        time.sleep(rem - 0.0015)
                    while time.perf_counter() < next_t:
                        pass
        finally:
            self._rumble_evt.set()
            if self._rumble_thread is not None:
                try:
                    self._rumble_thread.join(timeout=0.5)
                except Exception:
                    pass
                self._rumble_thread = None
            if wait_timer is not None:
                wait_timer.close()
                wait_timer = None
            if prio_set:
                _restore_thread_priority()
            if timer_set:
                try:
                    ctypes.windll.winmm.timeEndPeriod(1)
                except Exception:
                    pass
            self._maybe_finish_gyro_cal(force_cancel=True)
            if self.out is not None:
                self.out.close()
            if ignored_out_vp:
                try:
                    sources.set_hidapi_ignore_devices([])
                except Exception:
                    pass
            self._close_inputs()
            if self.sw_hider is not None:
                self.sw_hider.stop()
                self.sw_hider = None
            if self.hider is not None:
                self.hider.stop()


def calibrate_gyro_standalone(cfg, duration_s=2.0):
    """Open the configured gyro source temporarily, sample while stationary, and return (bias, n_samples)."""
    sources.init()
    tmp = Fuser(cfg)
    g = None
    try:
        g, _, _ = tmp._open_gyro_source(None)
        if g is None:
            raise RuntimeError("Selected gyro source could not be found or opened.")
        samples = []
        end_t = time.perf_counter() + float(duration_s)
        while time.perf_counter() < end_t:
            sources.pump()
            gy, _ = g.read_motion()
            if gy is not None:
                samples.append((float(gy[0]), float(gy[1]), float(gy[2])))
            time.sleep(0.004)
        n = len(samples)
        if n == 0:
            return [0.0, 0.0, 0.0], 0
        bias = [
            sum(p[0] for p in samples) / n,
            sum(p[1] for p in samples) / n,
            sum(p[2] for p in samples) / n,
        ]
        return bias, n
    finally:
        if g is not None:
            try:
                g.close()
            except Exception:
                pass
