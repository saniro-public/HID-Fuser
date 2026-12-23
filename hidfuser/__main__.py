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
        assert not drivers._is_virtual_marker("HID\\VID_3537&PID_10C6&IG_00\\7&1234")
        assert drivers._is_virtual_marker("SWD\\HIDMAESTRO\\HM_0001")
        t("hidhide checks ok")
        ws = outputs.list_win_sensors()
        assert isinstance(ws, list)
        t("win_sensors ok (%d found)" % len(ws))
        # Synthetic GameSir 0x12 packet
        p12 = bytearray(64)
        p12[0] = 0x12
        p12[14:16] = (160).to_bytes(2, "big", signed=True)
        p12[20:22] = (8192).to_bytes(2, "big", signed=True)
        p12[60] = 0x18
        p12[63] = 0x03
        g12, a12, ex12 = sources.GameSirCompanionSource._parse_packet(bytes(p12))
        assert g12 is not None and a12 is not None and ex12["lp1"] and ex12["rp1"] and ex12["lp2"] and ex12["rp2"]
        # Synthetic GameSir 0x43 A1 C8 packet
        p43 = bytearray(37)
        p43[0:3] = b"\x43\xa1\xc8"
        p43[5] = 0xC0
        p43[6] = 0x03
        p43[17:19] = (8192).to_bytes(2, "big", signed=True)
        p43[23:25] = (160).to_bytes(2, "big", signed=True)
        g43, a43, ex43 = sources.GameSirCompanionSource._parse_packet(bytes(p43))
        assert g43 is not None and a43 is not None and ex43["lp1"] and ex43["rp1"] and ex43["lp2"] and ex43["rp2"]
        # Synthetic GameSir 0x10 E0 packet
        p10 = bytearray(64)
        p10[0] = 0x10
        p10[4] = 0xE0
        p10[17:19] = (160).to_bytes(2, "little", signed=True)
        p10[23:25] = (8192).to_bytes(2, "little", signed=True)
        p10[57] = 0x18
        p10[58] = 0x03
        g10, a10, ex10 = sources.GameSirCompanionSource._parse_packet(bytes(p10))
        assert g10 is not None and a10 is not None and ex10["lp1"] and ex10["rp1"] and ex10["lp2"] and ex10["rp2"]
        # Synthetic Raw HID binding evaluation
        rb = sources.RawHidExtraButtonsSource.eval_bindings(
            bytes([0x05, 0x00, 0x04]),
            {"rp1": {"rid": 0x05, "offset": 2, "mask": 0x04, "active_high": True}},
        )
        assert rb == {"rp1": True}
        t("companion parsers ok")
        from . import checkrate
        tfu = Fuser({"gyro": {"bias": [0.1, -0.2, 0.3], "swap_xy": True, "invert": [True, False, False], "scale": 2.0}})
        fx, fy, fz = tfu._fix_gyro((1.1, 1.8, 0.3))
        assert abs(fx - (-4.0)) < 1e-6 and abs(fy - 2.0) < 1e-6 and abs(fz - 0.0) < 1e-6
        cs = checkrate.compute_stats([0.05, 1.0, 2.0, 3.0, 200.0])
        assert cs["count"] == 3 and cs["invalid"] == 2
        assert abs(cs["interval"]["mean"] - 2.0) < 1e-6
        assert abs(cs["interval"]["p50"] - 2.0) < 1e-6
        assert abs(cs["interval"]["min"] - 1.0) < 1e-6
        assert abs(cs["interval"]["max"] - 3.0) < 1e-6
        assert abs(cs["interval"]["sd"] - 1.0) < 1e-6
        assert abs(cs["rate"]["mean"] - 500.0) < 1e-6
        t("gyro bias & checkrate ok")
        with open("selftest.txt", "w") as sf:
            sf.write("OK sdl3_devices=%d hm_profiles=%d win_sensors=%d" % (len(devs), len(catalog), len(ws)))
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
