import json
import os

DEFAULT = {
    "pad": {
        "match": "Vader",
        "vid": 0,
        "pid": 0,
        "path": "",
    },
    "gyro": {
        "kind": "auto",
        "match": "nRF52840",
        "vid": 0,
        "pid": 0,
        "path": "",
        "usage_page": 0,
        "usage": 0,
        "sensor_index": 0,
        "ally_matrix": False,
        "raw_hid": None,
        "invert": [False, False, False],
        "swap_xy": False,
        "scale": 1.0,
        "bias": [0.0, 0.0, 0.0],
    },
    # Optional 3rd source for extra buttons (XInput companion HIDs, ROG Ally M1/M2,
    # 3rd SDL controller, or raw HID with learned button bits).
    "extra": {
        "kind": "none",
        "match": "",
        "vid": 0,
        "pid": 0,
        "path": "",
        "usage_page": 0,
        "usage": 0,
        "remap_ally_m1m2": True,
        "bindings": {},
        "heartbeat_hex": "",
    },
    # 'dualsense-edge', 'native_pad', 'native_gyro', 'switch-pro-usb', 'dualsense',
    # 'dualshock-4-v2', 'sinput', 'flydigi-vader-5-pro', 'xbox-elite-v2', 'xbox-360-wired',
    # or 'profile:<any-hidmaestro-profile-id>'
    "output": "dualsense-edge",
    # Extra/paddle button routing:
    # 'native' keeps each paddle/extra button on its native output slot (e.g. DualSense Edge
    # back paddles LB/RB + Fn buttons FL/FR, or Vader 5 Pro M1-M4 + C/Z + LM/RM).
    # For non-Flydigi outputs (like DualSense Edge), mapping 'c' -> 'touchpad' and 'z' -> 'misc'
    # exposes C & Z as Touchpad Click & Mic Mute in Steam Input while keeping native C/Z on Vader 5 Pro.
    "extra_map": {
        "rp1": "native",
        "lp1": "native",
        "rp2": "native",
        "lp2": "native",
        "c": "touchpad",
        "z": "misc",
    },
    "rumble_passthrough": True,
    "hide_physical": True,
    "deadzone": 0.0,
    "rate_hz": 1000,
    "ratchet_enabled": False,
    "ratchet_button": "lp1",
}


def load(path):
    cfg = json.loads(json.dumps(DEFAULT))
    if os.path.exists(path):
        try:
            with open(path, "r") as f:
                user = json.load(f)
            for k, v in user.items():
                if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                    cfg[k].update(v)
                else:
                    cfg[k] = v
        except Exception:
            pass
    # Migrate old v1 paddle_map if present and user hasn't customized extra_map
    if cfg.get("output") in ("ds4", "x360"):
        cfg["output"] = "dualshock-4-v2" if cfg["output"] == "ds4" else "xbox-360-wired"
    return cfg


def save(cfg, path):
    with open(path, "w") as f:
        json.dump(cfg, f, indent=2)
