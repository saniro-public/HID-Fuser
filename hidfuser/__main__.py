import argparse, sys
from . import config, sources
from .fuser import Fuser

CFG = "config.json"


def gui(cfg):
    import tkinter as tk
    from tkinter import ttk
    import threading
    sources.init()
    names = [n for _, n, gc in sources.list_devices() if gc] or ["(none)"]
    root = tk.Tk(); root.title("HID Fuser")
    vars_ = {k: tk.StringVar(value=v) for k, v in
             (("pad", cfg["pad"]["match"]), ("gyro", cfg["gyro"]["match"]), ("output", cfg["output"]))}
    for r, (label, key, vals) in enumerate((("Buttons/sticks from", "pad", names),
                                            ("Gyro from", "gyro", names),
                                            ("Fused output as", "output", ["ds4", "x360"]))):
        ttk.Label(root, text=label).grid(row=r, column=0, padx=6, pady=4, sticky="w")
        ttk.Combobox(root, textvariable=vars_[key], values=vals, width=40,
                     state="readonly" if key == "output" else "normal").grid(row=r, column=1, padx=6)
    status = tk.StringVar(value="Stopped")
    ttk.Label(root, textvariable=status).grid(row=4, column=0, columnspan=2)
    st = {"f": None}

    def start():
        stop()
        cfg["pad"]["match"], cfg["gyro"]["match"], cfg["output"] = (vars_[k].get() for k in ("pad", "gyro", "output"))
        config.save(cfg, CFG)
        f = Fuser(cfg, log=lambda m: status.set(m)); st["f"] = f
        def go():
            try: f.run()
            except Exception as e: status.set("Error: %s" % e)
        threading.Thread(target=go, daemon=True).start()

    def stop():
        if st["f"]: st["f"].stop_evt.set()
        status.set("Stopped")
    ttk.Button(root, text="Start", command=start).grid(row=3, column=0, pady=8)
    ttk.Button(root, text="Stop", command=stop).grid(row=3, column=1, pady=8)
    root.mainloop(); stop()


def main():
    ap = argparse.ArgumentParser(prog="hidfuser")
    ap.add_argument("cmd", choices=["list", "run", "gui"], nargs="?", default="gui")
    ap.add_argument("-c", "--config", default=CFG)
    ap.add_argument("-o", "--output", choices=["ds4", "x360"])
    a = ap.parse_args()
    if sys.platform == "win32" and a.cmd != "list":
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
        gui(cfg)


if __name__ == "__main__":
    main()
