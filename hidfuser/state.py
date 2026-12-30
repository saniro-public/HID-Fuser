"""Normalized controller state shared by input sources and virtual outputs."""
from dataclasses import dataclass, field

BUTTONS = [
    "a", "b", "x", "y",
    "back", "guide", "start",
    "ls", "rs", "lb", "rb",
    "up", "down", "left", "right",
    "misc", "touchpad",
    # Rear paddles / DualSense Edge back buttons (rp1/lp1) & Fn buttons (rp2/lp2) / Flydigi M1-M4
    "rp1", "lp1", "rp2", "lp2",
    # Extra vendor buttons (e.g. Flydigi Vader 5 Pro C, Z, LM, RM, Circle / SDL Misc2..Misc6)
    "c", "z", "lm", "rm", "circle",
]


@dataclass
class State:
    buttons: dict = field(default_factory=lambda: {b: False for b in BUTTONS})
    lx: float = 0.0   # -1..1 (+x = right)
    ly: float = 0.0   # -1..1 (+y = up)
    rx: float = 0.0   # -1..1 (+x = right)
    ry: float = 0.0   # -1..1 (+y = up)
    lt: float = 0.0   # 0..1
    rt: float = 0.0   # 0..1
    gyro: tuple = (0.0, 0.0, 0.0)    # rad/s  (SDL standard frame: x=pitch, y=yaw, z=roll)
    accel: tuple = (0.0, 9.80665, 0.0)  # m/s^2  (SDL standard frame: +Y up ~1g at rest)
    ratchet_active: bool = False
