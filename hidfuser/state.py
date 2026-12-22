"""Normalized controller state shared by sources and outputs."""
from dataclasses import dataclass, field

BUTTONS = ["a", "b", "x", "y", "back", "guide", "start", "ls", "rs", "lb", "rb",
           "up", "down", "left", "right", "misc", "p1", "p2", "p3", "p4", "touchpad"]


@dataclass
class State:
    buttons: dict = field(default_factory=lambda: {b: False for b in BUTTONS})
    lx: float = 0.0   # -1..1, +y = up
    ly: float = 0.0
    rx: float = 0.0
    ry: float = 0.0
    lt: float = 0.0   # 0..1
    rt: float = 0.0
    gyro: tuple = (0.0, 0.0, 0.0)    # rad/s  (x=pitch, y=yaw, z=roll)
    accel: tuple = (0.0, 9.81, 0.0)  # m/s^2
