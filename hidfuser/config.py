import json, os

DEFAULT = {
    "pad":  {"match": "Vader", "comment": "substring of SDL device name: buttons/sticks/triggers/paddles"},
    "gyro": {"match": "nRF52840", "comment": "SDL device with a sensor, OR set raw_hid below",
             "raw_hid": None,
             "invert": [False, False, False], "swap_xy": False, "scale": 1.0},
    "output": "ds4",
    "paddle_map": {"p1": "ls", "p2": "rs", "p3": "touchpad", "p4": "misc"},
    "deadzone": 0.0,
    "rate_hz": 250,
}
# raw_hid example: {"vid": "0x239A", "pid": "0x8029", "report_id": 0,
#   "offset": 1, "units_to_rads": 0.0010642}  (3x little-endian int16 gyro x,y,z at offset)


def load(path):
    cfg = json.loads(json.dumps(DEFAULT))
    if os.path.exists(path):
        with open(path) as f:
            user = json.load(f)
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    return cfg


def save(cfg, path):
    with open(path, "w") as f:
        json.dump(cfg, f, indent=2)
