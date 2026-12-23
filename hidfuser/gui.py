"""Tk GUI for HID Fuser:
- Probes physical controllers and capabilities via SDL3 + hidapi
- Filters each dropdown so only devices capable of that role appear
- Dynamically includes the fused HIDs themselves ('Native (Pad)' & 'Native (Gyro)') at the top of the output dropdown,
  followed by DualSense Edge (with back paddles + Fn buttons), Switch Pro, DualSense, DS4, SInput, Vader 5 Pro, Xbox,
  plus access to HIDMaestro's full 344-profile catalog
- Provides gyro axis tuning, extra-button / paddle routing, and a live fused input & gyro readout
"""
from collections import OrderedDict
import math
import threading
import tkinter as tk
from tkinter import ttk
from . import config, drivers, outputs, sources
from .fuser import Fuser

EXTRA_ROUTE_CHOICES = [
    "native", "touchpad", "misc", "rp1", "lp1", "rp2", "lp2",
    "ls", "rs", "lb", "rb", "a", "b", "x", "y", "back", "start", "none",
]


def probe_devices():
    """Return (pads_dict, gyros_dict) mapping display label -> device spec dict.
    Only controllers with buttons/sticks appear in pads_dict;
    only controllers with a gyro sensor (or non-keyboard/mouse raw HID sensors) appear in gyros_dict.
    """
    pads = OrderedDict()
    gyros = OrderedDict()
    sdl_devs = sources.list_devices(include_virtual=False)
    sdl_vid_pids = set()

    for d in sdl_devs:
        if not d["is_gamepad"] and sources._is_noise_joystick(d):
            continue
        vid, pid = d["vid"], d["pid"]
        if vid or pid:
            sdl_vid_pids.add((vid, pid))

        caps = ["sticks+buttons"]
        if d["has_paddles"]:
            caps.append("paddles")
        if d["has_extra"]:
            caps.append("extra btns")
        if d["has_gyro"]:
            caps.append("gyro")

        id_tag = " (%04X:%04X)" % (vid, pid) if (vid or pid) else ""
        label = "%s%s  [%s]" % (d["name"], id_tag, ", ".join(caps))
        # Ensure unique label if two identical controllers are plugged in
        if label in pads:
            label = "%s #%d" % (label, d["jid"])

        entry = {
            "match": d["name"],
            "name": d["name"],
            "vid": vid,
            "pid": pid,
            "path": d["path"],
            "has_gyro": d["has_gyro"],
        }
        pads[label] = entry
        if d["has_gyro"]:
            gyros[label] = dict(entry)

    # Also list raw HID devices that are not SDL gamepads and not keyboards/mice/virtuals
    # (for example, a DIY nRF52840 board streaming raw IMU reports over custom HID).
    try:
        import hid
        virt_tokens = drivers.virtual_path_tokens()
        seen_raw = set()
        for hd in hid.enumerate():
            vid = hd.get("vendor_id") or 0
            pid = hd.get("product_id") or 0
            if not (vid or pid) or (vid, pid) in sdl_vid_pids or (vid, pid) in seen_raw:
                continue
            up = hd.get("usage_page") or 0
            us = hd.get("usage") or 0
            # Exclude Mice (0x01:0x02), Keyboards (0x01:0x06), System Control (0x01:0x80), Consumer audio/media (0x0C)
            if (up == 0x01 and us in (0x02, 0x06, 0x80)) or up in (0x0C, 0x0D):
                continue
            p_raw = hd.get("path")
            p_str = p_raw.decode(errors="replace") if isinstance(p_raw, (bytes, bytearray)) else str(p_raw or "")
            ser = (hd.get("serial_number") or "").upper()
            if ser.startswith("HM-CTL-") or "hidmaestro" in p_str.lower():
                continue
            if any(t and t in p_str.lower() for t in virt_tokens):
                continue

            seen_raw.add((vid, pid))
            nm = (hd.get("product_string") or "").strip() or ("HID %04X:%04X" % (vid, pid))
            label = "%s (%04X:%04X)  [raw HID gyro]" % (nm, vid, pid)
            gyros[label] = {
                "name": nm,
                "vid": vid,
                "pid": pid,
                "raw": {"vid": hex(vid), "pid": hex(pid), "name": nm},
            }
    except Exception:
        pass

    return pads, gyros


def run_gui(cfg, cfg_path):
    sources.init()
    root = tk.Tk()
    root.title("HID Fuser — Steam Input & SDL Controller Merger")
    root.resizable(True, False)

    st = {
        "fuser": None,
        "thread": None,
        "pads": OrderedDict(),
        "gyros": OrderedDict(),
        "out_label_to_key": OrderedDict(),
        "out_key_to_label": {},
        "custom_profiles": {},  # 'profile:<id>' -> display label
    }

    pad_v = tk.StringVar()
    gyro_v = tk.StringVar()
    out_v = tk.StringVar()

    # Raw HID gyro options (shown only when a [raw HID gyro] source is selected)
    gcfg = cfg.get("gyro", {})
    raw_init = gcfg.get("raw_hid") or {}
    off_v = tk.StringVar(value=str(raw_init.get("offset", 1)))
    units_v = tk.StringVar(value=str(raw_init.get("units_to_rads", 0.0010642)))

    # Gyro axis options
    inv = gcfg.get("invert", [False, False, False])
    inv_x_v = tk.BooleanVar(value=bool(inv[0]))
    inv_y_v = tk.BooleanVar(value=bool(inv[1]))
    inv_z_v = tk.BooleanVar(value=bool(inv[2]))
    swap_xy_v = tk.BooleanVar(value=bool(gcfg.get("swap_xy", False)))
    scale_v = tk.StringVar(value=str(gcfg.get("scale", 1.0)))
    rate_v = tk.StringVar(value=str(cfg.get("rate_hz", 500)))
    dz_v = tk.StringVar(value=str(cfg.get("deadzone", 0.0)))
    rumble_v = tk.BooleanVar(value=bool(cfg.get("rumble_passthrough", True)))
    hide_v = tk.BooleanVar(value=bool(cfg.get("hide_physical", True)))

    # Extra / back button routing
    emap_cfg = cfg.get("extra_map", {})
    extra_vars = {
        k: tk.StringVar(value=emap_cfg.get(k, "native"))
        for k in ("rp1", "lp1", "rp2", "lp2", "c", "z")
    }

    status_v = tk.StringVar(value="Ready — pick devices and click Start")
    live_btns_v = tk.StringVar(value="Buttons: (idle)")
    live_axes_v = tk.StringVar(value="Sticks: LX +0.00 LY +0.00 | RX +0.00 RY +0.00 | LT 0.00 RT 0.00")
    live_gyro_v = tk.StringVar(value="Gyro (deg/s): Pitch +0.0 | Yaw +0.0 | Roll +0.0")

    main = ttk.Frame(root, padding=12)
    main.grid(row=0, column=0, sticky="nsew")
    root.columnconfigure(0, weight=1)
    main.columnconfigure(1, weight=1)

    # ── 1. Input & Output Device Selection ──
    dev_box = ttk.LabelFrame(main, text="1. Devices & Fused Output", padding=10)
    dev_box.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
    dev_box.columnconfigure(1, weight=1)

    ttk.Label(dev_box, text="Buttons / Sticks / Paddles from:").grid(row=0, column=0, sticky="w", pady=4, padx=(0, 8))
    pad_cb = ttk.Combobox(dev_box, textvariable=pad_v, width=62, state="readonly")
    pad_cb.grid(row=0, column=1, columnspan=2, sticky="ew", pady=4)

    ttk.Label(dev_box, text="Gyro / Motion from:").grid(row=1, column=0, sticky="w", pady=4, padx=(0, 8))
    gyro_cb = ttk.Combobox(dev_box, textvariable=gyro_v, width=62, state="readonly")
    gyro_cb.grid(row=1, column=1, columnspan=2, sticky="ew", pady=4)

    raw_frame = ttk.Frame(dev_box)
    raw_frame.grid(row=2, column=1, columnspan=2, sticky="w", pady=(0, 4))
    ttk.Label(raw_frame, text="Raw HID gyro int16 byte offset:").pack(side="left")
    ttk.Entry(raw_frame, textvariable=off_v, width=6).pack(side="left", padx=(4, 12))
    ttk.Label(raw_frame, text="rad/s per LSB:").pack(side="left")
    ttk.Entry(raw_frame, textvariable=units_v, width=11).pack(side="left", padx=4)

    ttk.Label(dev_box, text="Fused output as:").grid(row=3, column=0, sticky="w", pady=4, padx=(0, 8))
    out_cb = ttk.Combobox(dev_box, textvariable=out_v, width=50, state="readonly")
    out_cb.grid(row=3, column=1, sticky="ew", pady=4)

    def browse_all_profiles():
        try:
            catalog = outputs.list_catalog_profiles()
        except Exception as e:
            status_v.set("Could not load HIDMaestro catalog: %s" % e)
            return
        win = tk.Toplevel(root)
        win.title("Select Any Emulated HID Profile (%d available)" % len(catalog))
        win.geometry("560x420")
        win.transient(root)

        q_v = tk.StringVar()
        top = ttk.Frame(win, padding=8)
        top.pack(fill="x")
        ttk.Label(top, text="Search:").pack(side="left")
        q_entry = ttk.Entry(top, textvariable=q_v)
        q_entry.pack(side="left", fill="x", expand=True, padx=6)

        lb_frame = ttk.Frame(win, padding=(8, 0, 8, 8))
        lb_frame.pack(fill="both", expand=True)
        sb = ttk.Scrollbar(lb_frame, orient="vertical")
        lb = tk.Listbox(lb_frame, yscrollcommand=sb.set, font=("Segoe UI", 9))
        sb.config(command=lb.yview)
        lb.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        shown = []

        def populate(*_):
            q = q_v.get().strip().lower()
            lb.delete(0, "end")
            shown.clear()
            for p in catalog:
                line = "%s — %s (%04X:%04X, %s) [%s]" % (
                    p["vendor"], p["name"], p["vid"], p["pid"], p["connection"], p["id"]
                )
                if not q or q in line.lower():
                    shown.append(p)
                    lb.insert("end", line)

        def choose(*_):
            sel = lb.curselection()
            if not sel:
                return
            p = shown[sel[0]]
            pkey = "profile:%s" % p["id"]
            plabel = "%s (%04X:%04X) [Catalog: %s]" % (p["name"], p["vid"], p["pid"], p["id"])
            st["custom_profiles"][pkey] = plabel
            cfg["output"] = pkey
            rebuild_output_dropdown(select_key=pkey)
            win.destroy()

        q_v.trace_add("write", populate)
        lb.bind("<Double-Button-1>", choose)
        ttk.Button(win, text="Use Selected Output Profile", command=choose).pack(pady=(0, 8))
        populate()
        q_entry.focus_set()

    ttk.Button(dev_box, text="More HIDs (344)...", command=browse_all_profiles).grid(
        row=3, column=2, sticky="e", padx=(6, 0), pady=4
    )

    # ── 2. Gyro & Extra / Back Button Options ──
    opt_box = ttk.LabelFrame(main, text="2. Gyro Calibration & Back-Button Routing (Steam Input)", padding=10)
    opt_box.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 8))

    g_row = ttk.Frame(opt_box)
    g_row.grid(row=0, column=0, sticky="w", pady=(0, 6))
    ttk.Checkbutton(g_row, text="Invert Pitch (X)", variable=inv_x_v).pack(side="left", padx=(0, 8))
    ttk.Checkbutton(g_row, text="Invert Yaw (Y)", variable=inv_y_v).pack(side="left", padx=(0, 8))
    ttk.Checkbutton(g_row, text="Invert Roll (Z)", variable=inv_z_v).pack(side="left", padx=(0, 8))
    ttk.Checkbutton(g_row, text="Swap X/Y", variable=swap_xy_v).pack(side="left", padx=(0, 12))
    ttk.Label(g_row, text="Gyro scale:").pack(side="left")
    ttk.Entry(g_row, textvariable=scale_v, width=6).pack(side="left", padx=(4, 12))
    ttk.Label(g_row, text="Hz:").pack(side="left")
    ttk.Entry(g_row, textvariable=rate_v, width=5).pack(side="left", padx=(4, 12))
    ttk.Label(g_row, text="Stick DZ:").pack(side="left")
    ttk.Entry(g_row, textvariable=dz_v, width=5).pack(side="left", padx=(4, 12))
    ttk.Checkbutton(g_row, text="Rumble to Pad", variable=rumble_v).pack(side="left")

    b_row = ttk.Frame(opt_box)
    b_row.grid(row=1, column=0, sticky="w")
    route_labels = [
        ("rp1", "Right Back (M1/RB):"),
        ("lp1", "Left Back (M2/LB):"),
        ("rp2", "Right Fn/M3:"),
        ("lp2", "Left Fn/M4:"),
        ("c",   "Extra C:"),
        ("z",   "Extra Z:"),
    ]
    for idx, (k, title) in enumerate(route_labels):
        r, c = divmod(idx, 3)
        ttk.Label(b_row, text=title).grid(row=r, column=c * 2, sticky="w", padx=(0 if c == 0 else 12, 4), pady=2)
        ttk.Combobox(b_row, textvariable=extra_vars[k], values=EXTRA_ROUTE_CHOICES, width=10, state="readonly").grid(
            row=r, column=c * 2 + 1, sticky="w", pady=2
        )

    h_row = ttk.Frame(opt_box)
    h_row.grid(row=2, column=0, sticky="w", pady=(6, 0))
    ttk.Checkbutton(h_row, text="Hide physical pads (HidHide)", variable=hide_v).pack(side="left", padx=(0, 10))
    ttk.Label(
        h_row,
        text="(if Steam still shows 2 controllers after Start, unplug & replug the physical pad once)",
        foreground="#555555",
    ).pack(side="left")

    ttk.Label(
        opt_box,
        text="Tip: 'native' sends real DualSense Edge Back Paddles (RB/LB) & Fn Buttons (FR/FL), or real Vader 5 Pro M1-M4, directly to Steam Input.",
        foreground="#555555",
    ).grid(row=3, column=0, sticky="w", pady=(4, 0))

    # ── 3. Action Bar & Live Fused Monitor ──
    bar = ttk.Frame(main)
    bar.grid(row=2, column=0, columnspan=2, pady=(0, 8))

    mon_box = ttk.LabelFrame(main, text="3. Live Fused Output Preview", padding=8)
    mon_box.grid(row=3, column=0, columnspan=2, sticky="ew")
    ttk.Label(mon_box, textvariable=status_v, wraplength=660, font=("Segoe UI", 9, "bold")).grid(
        row=0, column=0, sticky="w", pady=(0, 4)
    )
    ttk.Label(mon_box, textvariable=live_btns_v, font=("Consolas", 9)).grid(row=1, column=0, sticky="w")
    ttk.Label(mon_box, textvariable=live_axes_v, font=("Consolas", 9)).grid(row=2, column=0, sticky="w")
    ttk.Label(mon_box, textvariable=live_gyro_v, font=("Consolas", 9)).grid(row=3, column=0, sticky="w")

    def update_raw_visibility(*_):
        g = st["gyros"].get(gyro_v.get())
        if g and "raw" in g:
            raw_frame.grid()
        else:
            raw_frame.grid_remove()

    def rebuild_output_dropdown(select_key=None):
        prev_key = select_key or st["out_label_to_key"].get(out_v.get()) or outputs.normalize_output_key(cfg.get("output"))
        l2k = OrderedDict()
        k2l = {}

        pad_entry = st["pads"].get(pad_v.get())
        gyro_entry = st["gyros"].get(gyro_v.get())

        pad_name = pad_entry["name"] if pad_entry else (cfg["pad"].get("match") or "Selected Pad")
        pad_lbl = "Native (Pad): %s  [keep native HID, replace gyro]" % pad_name
        l2k[pad_lbl] = "native_pad"
        k2l["native_pad"] = pad_lbl

        if gyro_entry:
            gname = gyro_entry["name"]
            gyro_lbl = "Native (Gyro): %s  [keep native HID, replace buttons/sticks]" % gname
            l2k[gyro_lbl] = "native_gyro"
            k2l["native_gyro"] = gyro_lbl

        for key, label in outputs.PRESET_OUTPUTS.items():
            l2k[label] = key
            k2l[key] = label

        for key, label in st["custom_profiles"].items():
            l2k[label] = key
            k2l[key] = label

        if prev_key and prev_key.startswith("profile:") and prev_key not in k2l:
            pid = prev_key.split(":", 1)[1]
            lbl = "Catalog Profile: %s" % pid
            l2k[lbl] = prev_key
            k2l[prev_key] = lbl

        st["out_label_to_key"] = l2k
        st["out_key_to_label"] = k2l
        out_cb["values"] = list(l2k.keys())

        chosen_label = k2l.get(prev_key) or k2l.get("dualsense-edge") or next(iter(l2k.keys()))
        out_v.set(chosen_label)

    def on_input_selection_changed(*_):
        update_raw_visibility()
        rebuild_output_dropdown()

    pad_cb.bind("<<ComboboxSelected>>", on_input_selection_changed)
    gyro_cb.bind("<<ComboboxSelected>>", on_input_selection_changed)

    def refresh():
        if st["fuser"] is not None:
            status_v.set("Stop fusing first before refreshing devices.")
            return
        st["pads"], st["gyros"] = probe_devices()
        pad_cb["values"] = list(st["pads"].keys())
        gyro_cb["values"] = list(st["gyros"].keys())

        # Match previously configured pad
        if pad_v.get() not in st["pads"]:
            want_pad = (cfg["pad"].get("match") or "").lower()
            want_vp = (cfg["pad"].get("vid") or 0, cfg["pad"].get("pid") or 0)
            pick = next(
                (k for k, d in st["pads"].items()
                 if (want_vp != (0, 0) and (d["vid"], d["pid"]) == want_vp)
                 or (want_pad and want_pad in d["name"].lower())),
                next(iter(st["pads"].keys()), ""),
            )
            pad_v.set(pick)

        # Match previously configured gyro (prefer a different device from pad if multiple exist)
        if gyro_v.get() not in st["gyros"]:
            want_gyro = (cfg["gyro"].get("match") or "").lower()
            want_vp = (cfg["gyro"].get("vid") or 0, cfg["gyro"].get("pid") or 0)
            pick = next(
                (k for k, d in st["gyros"].items()
                 if (want_vp != (0, 0) and (d["vid"], d["pid"]) == want_vp)
                 or (want_gyro and want_gyro in d["name"].lower())),
                None,
            )
            if pick is None:
                pick = next((k for k in st["gyros"] if k != pad_v.get()), next(iter(st["gyros"].keys()), ""))
            gyro_v.set(pick)

        update_raw_visibility()
        rebuild_output_dropdown()
        status_v.set(
            "Detected %d controller(s) and %d gyro-capable device(s)."
            % (len(st["pads"]), len(st["gyros"]))
        )

    def on_live_state(s):
        pressed = [k.upper() for k, val in s.buttons.items() if val]
        btns_txt = "Buttons: " + (", ".join(pressed) if pressed else "(none)")
        axes_txt = "Sticks: LX %+.2f LY %+.2f | RX %+.2f RY %+.2f | LT %.2f RT %.2f" % (
            s.lx, s.ly, s.rx, s.ry, s.lt, s.rt
        )
        r2d = 180.0 / math.pi
        gx, gy, gz = s.gyro[0] * r2d, s.gyro[1] * r2d, s.gyro[2] * r2d
        gyro_txt = "Gyro (deg/s): Pitch %+6.1f | Yaw %+6.1f | Roll %+6.1f" % (gx, gy, gz)
        root.after(0, lambda: (live_btns_v.set(btns_txt), live_axes_v.set(axes_txt), live_gyro_v.set(gyro_txt)))

    def start():
        stop()
        p_entry = st["pads"].get(pad_v.get())
        if not p_entry:
            status_v.set("No Pad controller selected. Plug in a controller and click Refresh.")
            return
        g_entry = st["gyros"].get(gyro_v.get())

        cfg["pad"] = {
            "match": p_entry["name"],
            "vid": p_entry["vid"],
            "pid": p_entry["pid"],
            "path": p_entry["path"],
        }
        cfg["gyro"]["invert"] = [bool(inv_x_v.get()), bool(inv_y_v.get()), bool(inv_z_v.get())]
        cfg["gyro"]["swap_xy"] = bool(swap_xy_v.get())
        try:
            cfg["gyro"]["scale"] = float(scale_v.get())
            cfg["rate_hz"] = max(60, min(1000, int(rate_v.get())))
            cfg["deadzone"] = max(0.0, min(0.5, float(dz_v.get())))
        except ValueError as e:
            status_v.set("Invalid numeric setting: %s" % e)
            return

        if g_entry and "raw" in g_entry:
            raw_spec = dict(g_entry["raw"])
            try:
                raw_spec["offset"] = int(off_v.get())
                raw_spec["units_to_rads"] = float(units_v.get())
            except ValueError as e:
                status_v.set("Invalid raw HID offset/scale: %s" % e)
                return
            cfg["gyro"]["raw_hid"] = raw_spec
            cfg["gyro"]["match"] = g_entry["name"]
            cfg["gyro"]["vid"] = g_entry["vid"]
            cfg["gyro"]["pid"] = g_entry["pid"]
        else:
            cfg["gyro"]["raw_hid"] = None
            if g_entry:
                cfg["gyro"]["match"] = g_entry["name"]
                cfg["gyro"]["vid"] = g_entry["vid"]
                cfg["gyro"]["pid"] = g_entry["pid"]
                cfg["gyro"]["path"] = g_entry.get("path", "")

        out_key = st["out_label_to_key"].get(out_v.get(), "dualsense-edge")
        cfg["output"] = out_key
        cfg["extra_map"] = {k: v.get() for k, v in extra_vars.items()}
        cfg["rumble_passthrough"] = bool(rumble_v.get())
        cfg["hide_physical"] = bool(hide_v.get())
        config.save(cfg, cfg_path)

        status_v.set("Starting virtual output (%s)..." % out_v.get())
        fu = Fuser(
            cfg,
            log=lambda m: (root.after(0, lambda msg=m: status_v.set(msg) if st["fuser"] is fu else None) if not fu.stop_evt.is_set() else None),
            on_state=lambda s: on_live_state(s) if not fu.stop_evt.is_set() else None,
        )
        st["fuser"] = fu

        def worker():
            try:
                fu.run()
            except Exception as e:
                if not fu.stop_evt.is_set():
                    root.after(0, lambda err=str(e): status_v.set("Error: %s" % err) if st["fuser"] is fu else None)

        t = threading.Thread(target=worker, daemon=True)
        st["thread"] = t
        t.start()

    def stop():
        fu = st["fuser"]
        t = st["thread"]
        st["fuser"] = None
        st["thread"] = None
        if fu is not None:
            fu.stop_evt.set()
        if t is not None and t.is_alive():
            t.join(timeout=3.0)
        status_v.set("Stopped")

    def reset_hh():
        if st["fuser"] is not None:
            status_v.set("Stop fusing first before resetting HidHide.")
            return
        msg = drivers.reset_hidhide()
        refresh()
        status_v.set(msg)

    ttk.Button(bar, text="Refresh Devices", command=refresh).pack(side="left", padx=6)
    ttk.Button(bar, text="Start Fusing", command=start).pack(side="left", padx=6)
    ttk.Button(bar, text="Stop", command=stop).pack(side="left", padx=6)
    ttk.Button(bar, text="Reset HidHide", command=reset_hh).pack(side="left", padx=6)

    refresh()
    root.protocol("WM_DELETE_WINDOW", lambda: (stop(), root.destroy()))
    root.mainloop()
