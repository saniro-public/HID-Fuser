"""In-app output polling rate monitor modeled after ceski-1/checkrate.

Computes descriptive interval (ms) and rate (Hz) statistics from either:
  1. Actual OS-delivered HID reports read from the virtual HIDMaestro device via hidapi, or
  2. Output submission timestamps from Fuser's send loop (automatic fallback for XInput-only
     outputs or if the virtual HID node cannot be opened for reading).
"""
from collections import deque
import math
import threading
import time
from . import drivers

MIN_RATE_HZ = 10.0
MAX_RATE_HZ = 10000.0
MIN_INTERVAL_MS = 1000.0 / MAX_RATE_HZ   # 0.1 ms
MAX_INTERVAL_MS = 1000.0 / MIN_RATE_HZ   # 100.0 ms


def _percentile(sorted_vals, pct):
    n = len(sorted_vals)
    if n == 0:
        return 0.0
    if n == 1:
        return sorted_vals[0]
    pos = (n - 1) * (pct / 100.0)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def compute_stats(intervals_ms):
    """Compute checkrate-style interval (ms) and polling rate (Hz) statistics.

    Filters valid intervals in [0.1, 100.0] ms (10 Hz to 10,000 Hz), matching ceski-1/checkrate.
    """
    valid = []
    invalid = 0
    for dt in intervals_ms:
        if MIN_INTERVAL_MS <= dt <= MAX_INTERVAL_MS:
            valid.append(float(dt))
        else:
            invalid += 1

    n = len(valid)
    if n == 0:
        zero_iv = {
            "mean": 0.0, "sd": 0.0, "min": 0.0,
            "p1": 0.0, "p5": 0.0, "p25": 0.0, "p50": 0.0,
            "p75": 0.0, "p95": 0.0, "p99": 0.0, "max": 0.0,
        }
        return {
            "count": 0,
            "invalid": invalid,
            "interval": zero_iv,
            "rate": {"mean": 0.0, "p50": 0.0, "min": 0.0, "max": 0.0, "live": 0.0},
        }

    mean_iv = sum(valid) / n
    if n > 1:
        var = sum((x - mean_iv) ** 2 for x in valid) / (n - 1)
        sd_iv = math.sqrt(var)
    else:
        sd_iv = 0.0

    svals = sorted(valid)
    iv_min = svals[0]
    iv_max = svals[-1]
    iv_p50 = _percentile(svals, 50.0)

    recent = valid[-50:]
    recent_mean = sum(recent) / len(recent)

    iv = {
        "mean": mean_iv,
        "sd": sd_iv,
        "min": iv_min,
        "p1": _percentile(svals, 1.0),
        "p5": _percentile(svals, 5.0),
        "p25": _percentile(svals, 25.0),
        "p50": iv_p50,
        "p75": _percentile(svals, 75.0),
        "p95": _percentile(svals, 95.0),
        "p99": _percentile(svals, 99.0),
        "max": iv_max,
    }
    rate = {
        "mean": 1000.0 / mean_iv if mean_iv > 0.0 else 0.0,
        "p50": 1000.0 / iv_p50 if iv_p50 > 0.0 else 0.0,
        "min": 1000.0 / iv_max if iv_max > 0.0 else 0.0,
        "max": 1000.0 / iv_min if iv_min > 0.0 else 0.0,
        "live": 1000.0 / recent_mean if recent_mean > 0.0 else 0.0,
    }
    return {
        "count": n,
        "invalid": invalid,
        "interval": iv,
        "rate": rate,
    }


def _find_virtual_hid_path(vid, pid):
    """Locate the virtual HIDMaestro device path for (vid, pid) via hidapi."""
    if not (vid or pid):
        return None
    try:
        import hid
    except Exception:
        return None

    try:
        entries = hid.enumerate(int(vid), int(pid)) or []
    except Exception:
        return None

    candidates = []
    for d in entries:
        raw_path = d.get("path")
        if not raw_path:
            continue
        pstr = raw_path.decode("utf-8", errors="ignore") if isinstance(raw_path, (bytes, bytearray)) else str(raw_path)
        if not drivers.is_virtual_device_path(pstr):
            continue
        up = int(d.get("usage_page", 0) or 0)
        us = int(d.get("usage", 0) or 0)
        score = 0
        if up == 0x01 and us in (0x04, 0x05):
            score = 2
        elif up == 0x01:
            score = 1
        candidates.append((score, raw_path))

    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


class OutputRateMonitor:
    """Background polling-rate monitor for the active virtual controller output."""

    def __init__(self, vid, pid, display_name, fallback_ts_fn=None):
        self.vid = int(vid or 0)
        self.pid = int(pid or 0)
        self.display_name = display_name or "Virtual Output"
        self.fallback_ts_fn = fallback_ts_fn
        self._lock = threading.Lock()
        self._intervals_ms = deque(maxlen=4000)
        self._start_t = time.perf_counter()
        self._source_label = "Initializing..."
        self._stop_evt = threading.Event()
        self._reset_flag = False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def reset(self):
        with self._lock:
            self._intervals_ms.clear()
            self._start_t = time.perf_counter()
            self._reset_flag = True

    def stop(self):
        self._stop_evt.set()
        if self._thread.is_alive():
            self._thread.join(timeout=1.0)

    def snapshot(self):
        with self._lock:
            ivs = list(self._intervals_ms)
            elapsed = max(0.0, time.perf_counter() - self._start_t)
            src = self._source_label
        stats = compute_stats(ivs)
        stats["device"] = self.display_name
        stats["source"] = src
        stats["elapsed_s"] = elapsed
        return stats

    def _run_hid(self):
        """Try reading OS-delivered HID reports from the virtual HIDMaestro node.
        Returns True if we successfully ran on HID reports until stopped, False to fall back."""
        path = _find_virtual_hid_path(self.vid, self.pid)
        if path is None:
            return False

        try:
            import hid
            dev = hid.device()
            dev.open_path(path)
        except Exception:
            return False

        with self._lock:
            self._source_label = "Virtual HID Output (OS reports)"

        prev_ns = None
        got_any = False
        opened_at = time.perf_counter()
        try:
            while not self._stop_evt.is_set():
                try:
                    data = dev.read(64, timeout_ms=25)
                except Exception:
                    return got_any

                now_ns = time.perf_counter_ns()
                with self._lock:
                    if self._reset_flag:
                        self._reset_flag = False
                        prev_ns = None

                if data:
                    got_any = True
                    if prev_ns is not None:
                        dt_ms = (now_ns - prev_ns) * 1e-6
                        with self._lock:
                            self._intervals_ms.append(dt_ms)
                    prev_ns = now_ns
                elif not got_any and (time.perf_counter() - opened_at) >= 0.5:
                    # Virtual HID node opened but delivered no readable input reports.
                    return False
        finally:
            try:
                dev.close()
            except Exception:
                pass
        return True

    def _run_fallback(self):
        if self.fallback_ts_fn is None:
            with self._lock:
                self._source_label = "Unavailable (no readable output)"
            return

        with self._lock:
            self._source_label = "Output Send Loop (fallback)"
            self._reset_flag = False

        last_ts = 0
        try:
            ts_init = self.fallback_ts_fn()
            if ts_init:
                last_ts = ts_init[-1]
        except Exception:
            pass

        while not self._stop_evt.is_set():
            with self._lock:
                if self._reset_flag:
                    self._reset_flag = False
                    last_ts = 0
                    try:
                        ts_now = self.fallback_ts_fn()
                        if ts_now:
                            last_ts = ts_now[-1]
                    except Exception:
                        pass

            try:
                ts_list = self.fallback_ts_fn()
            except Exception:
                ts_list = []

            if ts_list:
                new_ivs = []
                for t in ts_list:
                    if t <= last_ts:
                        continue
                    if last_ts > 0:
                        new_ivs.append((t - last_ts) * 1e-6)
                    last_ts = t
                if new_ivs:
                    with self._lock:
                        self._intervals_ms.extend(new_ivs)

            self._stop_evt.wait(0.05)

    def _run(self):
        used_hid = self._run_hid()
        if not used_hid and not self._stop_evt.is_set():
            with self._lock:
                self._intervals_ms.clear()
                self._start_t = time.perf_counter()
            self._run_fallback()
