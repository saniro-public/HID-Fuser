import argparse, sys
from . import config, sources
from .fuser import Fuser

CFG = "config.json"


def main():
    ap = argparse.ArgumentParser(prog="hidfuser")
    ap.add_argument("cmd", choices=["list", "run", "gui", "selftest"], nargs="?", default="gui")
    ap.add_argument("-c", "--config", default=CFG)
    ap.add_argument("-o", "--output", choices=["ds4", "x360"])
    a = ap.parse_args()
    if a.cmd == "selftest":
        def t(m): open("trace.txt", "a").write(m + "\n")
        t("start")
        import tkinter; t("tkinter")
        import hid; t("hid")
        import sdl2; t("sdl2")
        sources.init(); t("sdl init")
        try:
            import vgamepad; t("vgamepad")
        except RuntimeError as e:   # expected on CI: no ViGEmBus driver installed
            t("vgamepad import reached driver check: %s" % e)
        open("selftest.txt", "w").write("OK %d devices" % len(sources.list_devices()))
        return
    if sys.platform == "win32" and a.cmd not in ("list",):
        from . import drivers
        if drivers.ensure_drivers():
            print("HidHide was just installed; if devices are not hidden, reboot once.")
    cfg = config.load(a.config)
    if a.output: cfg["output"] = a.output
    if a.cmd == "list":
        sources.init()
        for i, n, gc in sources.list_devices():
            print(i, n, "(gamepad)" if gc else "(joystick only)")
    elif a.cmd == "run":
        try: Fuser(cfg).run()
        except KeyboardInterrupt: pass
    else:
        from .gui import run_gui
        run_gui(cfg, a.config)


def safe_main():
    import traceback, tempfile, os
    try:
        main()
    except SystemExit:
        raise
    except BaseException:
        tb = traceback.format_exc()
        path = os.path.join(tempfile.gettempdir(), "HIDFuser_error.log")
        open(path, "w").write(tb)
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, tb[-1500:] + "\n\nSaved to " + path, "HID Fuser crashed", 0x10)
        except Exception:
            print(tb)


if __name__ == "__main__":
    safe_main()
