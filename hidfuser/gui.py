"""Tk GUI: detects devices, probes capabilities, only offers devices that can do each role."""
import threading, tkinter as tk
from tkinter import ttk
import sdl2
from . import sources, config
from .fuser import Fuser


def probe():
    """Returns dict(pads=[...], gyros=[...]) of display-label -> info."""
    pads, gyros = {}, {}
    for i, name, is_gc in sources.list_devices():
        if not is_gc:
            continue
        gc = sdl2.SDL_GameControllerOpen(i)
        if not gc:
            continue
        has = lambda b: bool(sdl2.SDL_GameControllerHasButton(gc, b))
        gyro = bool(sdl2.SDL_GameControllerHasSensor(gc, sdl2.SDL_SENSOR_GYRO))
        paddles = has(sdl2.SDL_CONTROLLER_BUTTON_PADDLE1)
        caps = ["sticks+buttons"] + (["paddles"] if paddles else []) + (["gyro"] if gyro else [])
        label = "%s  [%s]" % (name, ", ".join(caps))
        pads[label] = {"match": name}
        if gyro:
            gyros[label] = {"match": name}
        sdl2.SDL_GameControllerClose(gc)
    # raw HID devices that are not SDL gamepads (e.g. custom nRF52840 firmware)
    try:
        import hid
        gc_names = {n.lower() for _, n, g in sources.list_devices()}
        seen = set()
        for d in hid.enumerate():
            key = (d["vendor_id"], d["product_id"])
            nm = d.get("product_string") or "HID %04X:%04X" % key
            if key in seen or nm.lower() in gc_names or d.get("usage_page") in (1,) and d.get("usage") in (2, 6):
                continue
            seen.add(key)
            gyros["%s  [raw HID %04X:%04X, needs offset]" % (nm, *key)] = {
                "raw": {"vid": hex(key[0]), "pid": hex(key[1])}}
    except Exception:
        pass
    return pads, gyros


def run_gui(cfg, cfg_path):
    sources.init()
    root = tk.Tk()
    root.title("HID Fuser")
    st = {"f": None, "pads": {}, "gyros": {}}
    pad_v, gyro_v = tk.StringVar(), tk.StringVar()
    out_v = tk.StringVar(value=cfg["output"])
    off_v = tk.StringVar(value="1"); scale_v = tk.StringVar(value="0.001064")
    status = tk.StringVar(value="Stopped")

    f = ttk.Frame(root, padding=10); f.grid()
    ttk.Label(f, text="Buttons / sticks / triggers from").grid(row=0, column=0, sticky="w", pady=3)
    pad_cb = ttk.Combobox(f, textvariable=pad_v, width=60, state="readonly"); pad_cb.grid(row=0, column=1)
    ttk.Label(f, text="Gyro from (only gyro-capable)").grid(row=1, column=0, sticky="w", pady=3)
    gyro_cb = ttk.Combobox(f, textvariable=gyro_v, width=60, state="readonly"); gyro_cb.grid(row=1, column=1)
    raw = ttk.Frame(f); raw.grid(row=2, column=1, sticky="w")
    ttk.Label(raw, text="Raw gyro byte offset").pack(side="left"); ttk.Entry(raw, textvariable=off_v, width=5).pack(side="left", padx=4)
    ttk.Label(raw, text="rad/s per unit").pack(side="left"); ttk.Entry(raw, textvariable=scale_v, width=10).pack(side="left", padx=4)
    ttk.Label(f, text="Fused output as").grid(row=3, column=0, sticky="w", pady=3)
    ttk.Combobox(f, textvariable=out_v, values=["ds4", "x360"], width=10, state="readonly").grid(row=3, column=1, sticky="w")
    ttk.Label(f, textvariable=status, wraplength=520).grid(row=5, column=0, columnspan=2, pady=6)

    def refresh():
        st["pads"], st["gyros"] = probe()
        pad_cb["values"], gyro_cb["values"] = list(st["pads"]), list(st["gyros"])
        for v, cb, key in ((pad_v, st["pads"], "pad"), (gyro_v, st["gyros"], "gyro")):
            if v.get() not in cb:
                v.set(next((k for k, i in cb.items() if i.get("match") == cfg[key]["match"]), next(iter(cb), "")))
        status.set("Found %d pad(s), %d gyro-capable device(s)" % (len(st["pads"]), len(st["gyros"])))

    def start():
        stop()
        if not pad_v.get():
            status.set("No controller selected"); return
        cfg["pad"]["match"] = st["pads"][pad_v.get()]["match"]
        g = st["gyros"].get(gyro_v.get())
        if g and "raw" in g:
            r = dict(g["raw"]); r["offset"] = int(off_v.get()); r["units_to_rads"] = float(scale_v.get())
            cfg["gyro"]["raw_hid"] = r
        else:
            cfg["gyro"]["raw_hid"] = None
            if g: cfg["gyro"]["match"] = g["match"]
        cfg["output"] = out_v.get()
        config.save(cfg, cfg_path)
        fu = Fuser(cfg, log=lambda m: status.set(m)); st["f"] = fu
        def go():
            try: fu.run()
            except Exception as e: status.set("Error: %s" % e)
        threading.Thread(target=go, daemon=True).start()

    def stop():
        if st["f"]: st["f"].stop_evt.set(); st["f"] = None
        status.set("Stopped")

    bar = ttk.Frame(f); bar.grid(row=4, column=0, columnspan=2, pady=6)
    for t, c in (("Refresh devices", refresh), ("Start", start), ("Stop", stop)):
        ttk.Button(bar, text=t, command=c).pack(side="left", padx=6)
    refresh()
    root.protocol("WM_DELETE_WINDOW", lambda: (stop(), root.destroy()))
    root.mainloop()
