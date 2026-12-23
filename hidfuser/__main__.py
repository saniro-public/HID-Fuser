import argparse
import sys
from . import config, outputs, sources
from .fuser import Fuser

CFG = "config.json"


def main():
    ap = argparse.ArgumentParser(prog="hidfuser")
    ap.add_argument("cmd", choices=["list", "profiles", "run", "gui", "selftest"], nargs="?", default="gui")
    ap.add_argument("-c", "--config", default=CFG)
    ap.add_argument(
        "-o", "--output",
        help="Output profile: dualsense-edge, native_pad, native_gyro, switch-pro-usb, dualsense, dualshock-4-v2, sinput, flydigi-vader-5-pro, xbox-elite-v2, xbox-360-wired, or profile:<id>",
    )
    a = ap.parse_args()

    if a.cmd == "selftest":
        def t(m):
            with open("trace.txt", "a") as tf:
                tf.write(m + "\n")

        t("start")
        import tkinter  # noqa: F401
        t("tkinter")
        import hid  # noqa: F401
        t("hid")
        sources.init()
        devs = sources.list_devices()
        t("sdl3 init (%d devices)" % len(devs))
        n_prof = outputs.init_bridge(install_driver=False)
        catalog = outputs.list_catalog_profiles()
        ids = {p["id"] for p in catalog}
        for req in ("dualsense-edge", "dualsense", "switch-pro-usb", "dualshock-4-v2", "sinput", "flydigi-vader-5-pro", "xbox-360-wired"):
            if req not in ids:
                raise RuntimeError("Missing expected profile in HmBridge: %s" % req)
        t("hmbridge ok (%d embedded, %d catalog)" % (n_prof, len(catalog)))
        from . import drivers
        assert drivers._encode_wide_multi([]) == b"\x00\x00\x00\x00"
        assert drivers._parse_wide_multi(drivers._encode_wide_multi(["a", "b"])) == ["a", "b"]
        t("hidhide multi-sz ok")
        with open("selftest.txt", "w") as sf:
            sf.write("OK sdl3_devices=%d hm_profiles=%d" % (len(devs), len(catalog)))
        return

    if sys.platform == "win32" and a.cmd not in ("list", "profiles"):
        from . import drivers
        if drivers.ensure_drivers():
            print("HidHide was just installed; if physical devices are still visible to Steam, reboot once.")

    cfg = config.load(a.config)
    if a.output:
        cfg["output"] = a.output

    if a.cmd == "list":
        sources.init()
        for d in sources.list_devices():
            kind = "gamepad" if d["is_gamepad"] else "joystick"
            extras = []
            if d["has_paddles"]:
                extras.append("paddles")
            if d["has_gyro"]:
                extras.append("gyro")
            print("%s (%04X:%04X) [%s%s]" % (
                d["name"], d["vid"], d["pid"], kind,
                (", " + ", ".join(extras)) if extras else ""
            ))
    elif a.cmd == "profiles":
        for p in outputs.list_catalog_profiles():
            print("%-28s  %04X:%04X  %-10s  %s — %s" % (
                p["id"], p["vid"], p["pid"], p["connection"], p["vendor"], p["name"]
            ))
    elif a.cmd == "run":
        try:
            Fuser(cfg).run()
        except KeyboardInterrupt:
            pass
    else:
        from .gui import run_gui
        run_gui(cfg, a.config)


def safe_main():
    import os
    import tempfile
    import traceback
    try:
        main()
    except SystemExit:
        raise
    except BaseException:
        tb = traceback.format_exc()
        path = os.path.join(tempfile.gettempdir(), "HIDFuser_error.log")
        try:
            with open(path, "w") as f:
                f.write(tb)
        except Exception:
            pass
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                0, tb[-1500:] + "\n\nSaved to " + path, "HID Fuser crashed", 0x10
            )
        except Exception:
            print(tb)


if __name__ == "__main__":
    safe_main()
