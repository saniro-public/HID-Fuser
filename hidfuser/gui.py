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
import os
import threading
import tkinter as tk
from tkinter import ttk
from . import checkrate, config, drivers, outputs, sources
from .fuser import Fuser, calibrate_gyro_standalone

EXTRA_ROUTE_CHOICES = [
    "native", "touchpad", "misc", "rp1", "lp1", "rp2", "lp2",
    "ls", "rs", "lb", "rb", "a", "b", "x", "y", "back", "start", "none",
]

RATCHET_BUTTON_CHOICES = OrderedDict([
    ("L4 / Left Back (M2)", "lp1"),
    ("R4 / Right Back (M1)", "rp1"),
    ("L5 / Left Extra (M4)", "lp2"),
    ("R5 / Right Extra (M3)", "rp2"),
    ("Extra C", "c"),
    ("Extra Z", "z"),
    ("Extra LM (Left Shoulder)", "lm"),
    ("Extra RM (Right Shoulder)", "rm"),
    ("Extra Circle", "circle"),
    ("Touchpad Click", "touchpad"),
    ("Mic Mute / Share (Misc)", "misc"),
    ("LB / L1", "lb"),
    ("RB / R1", "rb"),
    ("LT / L2", "lt"),
    ("RT / R2", "rt"),
    ("L3 / Left Stick Click", "ls"),
    ("R3 / Right Stick Click", "rs"),
    ("A / Cross", "a"),
    ("B / Circle", "b"),
    ("X / Square", "x"),
    ("Y / Triangle", "y"),
    ("Back / Create", "back"),
    ("Start / Options", "start"),
    ("D-Pad Up", "up"),
    ("D-Pad Down", "down"),
    ("D-Pad Left", "left"),
    ("D-Pad Right", "right"),
])


def probe_devices():
    """Return (pads_dict, gyros_dict, extras_dict) mapping display label -> device spec dict.
    - pads_dict: SDL gamepads/joysticks (including XInput devices like G7 Pro & ROG Xbox Ally X).
    - gyros_dict: SDL gyros, Windows built-in IMU sensors, GameSir/Flydigi XInput companions, and raw HID gyros.
    - extras_dict: None + XInput companion HIDs (GameSir/ASUS ROG Ally/Flydigi) + raw HIDs + 3rd SDL controllers.
    """
    pads = OrderedDict()
    gyros = OrderedDict()
    extras = OrderedDict()
    extras["(None — use pad's own extra buttons)"] = {
        "kind": "none",
        "name": "None",
        "vid": 0,
        "pid": 0,
        "path": "",
    }

    sdl_devs = sources.list_devices(include_virtual=False)
    for d in sdl_devs:
        if not d["is_gamepad"] and sources._is_noise_joystick(d):
            continue
        vid, pid = d["vid"], d["pid"]

        caps = ["sticks+buttons"]
        if d["has_paddles"]:
            caps.append("paddles")
        if d["has_extra"]:
            caps.append("extra btns")
        if d["has_gyro"]:
            caps.append("gyro")

        id_tag = " (%04X:%04X)" % (vid, pid) if (vid or pid) else ""
        label = "%s%s  [%s]" % (d["name"], id_tag, ", ".join(caps))
        if label in pads:
            label = "%s #%d" % (label, d["jid"])

        entry = {
            "kind": "sdl",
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

        ex_label = "%s%s  [3rd HID controller buttons]" % (d["name"], id_tag)
        if ex_label in extras:
            ex_label = "%s #%d" % (ex_label, d["jid"])
        extras[ex_label] = dict(entry)

    # Windows built-in IMU sensors (e.g. ROG Xbox Ally X, ROG Ally / Ally X, Legion Go, etc.)
    ally_present = sources.is_asus_ally_present()
    for s in outputs.list_win_sensors():
        idx = int(s.get("index", 0))
        sname = s.get("name") or ("Windows IMU #%d" % idx)
        if ally_present:
            lbl = "Windows IMU (ROG Ally / Handheld): %s  [XInput IMU gyro + accel]" % sname
        else:
            lbl = "Windows IMU: %s  [system gyro + accel]" % sname
        if lbl in gyros:
            lbl = "%s #%d" % (lbl, idx)
        gyros[lbl] = {
            "kind": "win_sensor",
            "name": sname,
            "match": sname,
            "vid": 0,
            "pid": 0,
            "path": "",
            "sensor_index": idx,
            "ally_matrix": ally_present,
            "has_gyro": True,
        }

    # GameSir Xbox GIP devices (e.g. G7 Pro ZZZ 105D/105E, Shadow Ember 109B/109C, Amazon 10BA/10BB, 100A XInput)
    for gd in outputs.list_gip_devices():
        mode = (gd.get("mode") or "").lower()
        if mode not in ("gip", "xinput_1000hz"):
            continue
        vid = int(gd.get("vid") or sources.GAMESIR_VID)
        pid = int(gd.get("pid") or 0)
        gname = gd.get("name") or ("GameSir G7 Pro (%04X:%04X)" % (vid, pid))
        tag = "auto-switches from 1000Hz XInput" if mode == "xinput_1000hz" else "Xbox GIP gyro + accel"
        entry = {
            "kind": "gamesir_gip",
            "mode": mode,
            "name": gname,
            "match": gname,
            "vid": vid,
            "pid": pid,
            "path": "",
            "has_gyro": True,
        }
        glbl = "GameSir G7 Pro GIP IMU: %s (%04X:%04X)  [%s]" % (gname, vid, pid, tag)
        if glbl in gyros:
            glbl = "%s (%s)" % (glbl, mode)
        gyros[glbl] = dict(entry)

        elbl = "GameSir G7 Pro GIP Extra Buttons: %s (%04X:%04X)  [L4/R4/L5/R5/Share; 500Hz GIP mode]" % (gname, vid, pid)
        if elbl in extras:
            elbl = "%s (%s)" % (elbl, mode)
        extras[elbl] = dict(entry)

    # Companion & raw HID interfaces (does NOT skip VID:PIDs already opened by SDL/XInput!)
    for c in sources.enumerate_companion_hids():
        kind = c["kind"]
        nm, vid, pid = c["name"], c["vid"], c["pid"]
        up, us = c["usage_page"], c["usage"]
        id_tag = "(%04X:%04X)" % (vid, pid)
        base = {
            "kind": kind,
            "name": nm,
            "match": nm,
            "vid": vid,
            "pid": pid,
            "path": c["path"],
            "usage_page": up,
            "usage": us,
        }

        if kind == "gamesir_hid":
            glbl = "GameSir IMU: %s %s  [XInput companion gyro]" % (nm, id_tag)
            if glbl in gyros:
                glbl = "%s (0x%04X)" % (glbl, up)
            gyros[glbl] = dict(base, has_gyro=True)

            elbl = "GameSir Extra Buttons: %s %s  [L4/R4/L5/R5/Share]" % (nm, id_tag)
            if elbl in extras:
                elbl = "%s (0x%04X)" % (elbl, up)
            extras[elbl] = dict(base)
        elif kind == "flydigi_hid":
            glbl = "Flydigi IMU: %s %s  [XInput companion gyro]" % (nm, id_tag)
            if glbl in gyros:
                glbl = "%s (0x%04X)" % (glbl, up)
            gyros[glbl] = dict(base, has_gyro=True)

            elbl = "Flydigi Extra Buttons: %s %s  [M1-M4/C/Z/LM/RM]" % (nm, id_tag)
            if elbl in extras:
                elbl = "%s (0x%04X)" % (elbl, up)
            extras[elbl] = dict(base)
        elif kind == "asus_ally":
            # Ally's IMU comes from Windows Sensor API above; its 0x5A HID exposes M1/M2/CC/AC.
            elbl = "ASUS ROG Ally / Xbox Ally X Extra Buttons %s  [M1/M2/CC/AC]" % id_tag
            if elbl in extras:
                elbl = "%s (0x%04X)" % (elbl, up)
            extras[elbl] = dict(base)
        else:
            glbl = "%s %s  [raw HID gyro]" % (nm, id_tag)
            if glbl in gyros:
                glbl = "%s (0x%04X:%04X)" % (glbl, up, us)
            gyros[glbl] = dict(
                base,
                has_gyro=True,
                raw={"vid": hex(vid), "pid": hex(pid), "name": nm, "path": c["path"], "usage_page": up, "usage": us},
            )

            elbl = "%s (%04X:%04X, page 0x%04X)  [Raw HID extra btns]" % (nm, vid, pid, up)
            if elbl in extras:
                elbl = "%s (0x%04X)" % (elbl, us)
            extras[elbl] = dict(base)

    return pads, gyros, extras


def run_gui(cfg, cfg_path):
    sources.init()
    ratcheting_ui = os.environ.get("HIDFUSER_RATCHETING") == "1"
    root = tk.Tk()
    root.title(
        "HID Fuser (Ratcheting) — Steam Input & SDL Controller Merger"
        if ratcheting_ui
        else "HID Fuser — Steam Input & SDL Controller Merger"
    )
    root.resizable(True, False)

    st = {
        "fuser": None,
        "thread": None,
        "pads": OrderedDict(),
        "gyros": OrderedDict(),
        "extras": OrderedDict(),
        "out_label_to_key": OrderedDict(),
        "out_key_to_label": {},
        "custom_profiles": {},  # 'profile:<id>' -> display label
        "cr_mon": None,
        "cr_after": None,
        "cr_visible": False,
        "calibrating": False,
        "prev_gyro_kind": None,
        "ui_after": None,
        "latest_preview": None,
        "latest_status": None,
        "last_drawn_preview": None,
        "last_drawn_status": None,
    }

    pad_v = tk.StringVar()
    gyro_v = tk.StringVar()
    extra_v = tk.StringVar()
    out_v = tk.StringVar()

    # Raw HID gyro options (shown only when a [raw HID gyro] source is selected)
    gcfg = cfg.get("gyro", {})
    ecfg_init = cfg.get("extra", {}) or {}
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
    rate_v = tk.StringVar(value=str(cfg.get("rate_hz", 1000)))
    dz_v = tk.StringVar(value=str(cfg.get("deadzone", 0.0)))
    rumble_v = tk.BooleanVar(value=bool(cfg.get("rumble_passthrough", True)))
    hide_v = tk.BooleanVar(value=bool(cfg.get("hide_physical", True)))
    ratchet_en_v = tk.StringVar(value="Yes" if cfg.get("ratchet_enabled", False) else "No")
    _r_btn_key = str(cfg.get("ratchet_button") or "lp1").lower()
    _r_btn_default = next(
        (lbl for lbl, k in RATCHET_BUTTON_CHOICES.items() if k == _r_btn_key),
        next(iter(RATCHET_BUTTON_CHOICES.keys())),
    )
    ratchet_btn_v = tk.StringVar(value=_r_btn_default)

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
    cr_hdr_v = tk.StringVar(value="Output: (stopped) | 0 samples | 0.0s")
    cr_rate_v = tk.StringVar(value="Rate (Hz):     Avg   --.- | Median   --.- | Min   --.- | Max   --.- | Live   --.-")
    cr_iv_v = tk.StringVar(value="Interval (ms): Avg --.--- | SD -.--- | Min --.--- | P50 --.--- | P95 --.--- | P99 --.--- | Max --.---")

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

    ttk.Label(dev_box, text="Extra buttons (optional, XInput / 3rd HID):").grid(row=3, column=0, sticky="w", pady=4, padx=(0, 8))
    extra_cb = ttk.Combobox(dev_box, textvariable=extra_v, width=50, state="readonly")
    extra_cb.grid(row=3, column=1, sticky="ew", pady=4)

    def open_learn_buttons_dialog():
        e_entry = st["extras"].get(extra_v.get())
        if not e_entry or e_entry.get("kind") != "raw_hid":
            status_v.set("Select a [Raw HID extra btns] device first to learn button bits.")
            return
        if st["fuser"] is not None:
            status_v.set("Stop fusing first before learning buttons.")
            return

        win = tk.Toplevel(root)
        win.title("Learn Raw HID Extra Buttons — %s" % e_entry["name"])
        win.geometry("490x320")
        win.transient(root)

        cur_bindings = dict((cfg.get("extra") or {}).get("bindings") or {})
        hb_v = tk.StringVar(value=(cfg.get("extra") or {}).get("heartbeat_hex", ""))
        info_v = tk.StringVar(value="Click Learn next to a button, keep idle for 0.5s, then hold the button.")

        top = ttk.Frame(win, padding=8)
        top.pack(fill="x")
        ttk.Label(top, text="Optional heartbeat hex (e.g. 0f f2):").pack(side="left")
        ttk.Entry(top, textvariable=hb_v, width=22).pack(side="left", padx=6)

        ttk.Label(win, textvariable=info_v, wraplength=460, padding=(8, 0, 8, 6)).pack(anchor="w")

        grid = ttk.Frame(win, padding=8)
        grid.pack(fill="both", expand=True)

        btn_labels = [
            ("rp1", "Right Back (R4/M1)"),
            ("lp1", "Left Back (L4/M2)"),
            ("rp2", "Right Extra (R5/M3)"),
            ("lp2", "Left Extra (L5/M4)"),
            ("c",   "Extra C"),
            ("z",   "Extra Z"),
        ]
        row_vars = {}

        def fmt_binding(b):
            if not b:
                return "(not learned)"
            return "RID 0x%02X off %d mask 0x%02X (%s)" % (
                b.get("rid", 0), b.get("offset", 0), b.get("mask", 0),
                "high" if b.get("active_high", True) else "low",
            )

        def start_learn(key, title):
            info_v.set("Sampling baseline for '%s' — do NOT press any buttons yet..." % title)
            spec = dict(e_entry, heartbeat_hex=hb_v.get().strip())

            def worker():
                try:
                    found = sources.learn_hid_button_bit(
                        spec,
                        on_stage=lambda stg: win.after(
                            0,
                            lambda: info_v.set(
                                "NOW PRESS & HOLD '%s'..." % title if stg == "hold"
                                else "Sampling baseline for '%s' — keep buttons released..." % title
                            ),
                        ),
                    )
                except Exception as exc:
                    win.after(0, lambda err=str(exc): info_v.set("Error: %s" % err))
                    return
                if found is None:
                    win.after(0, lambda: info_v.set("No button bit change detected for '%s'. Try holding longer or add heartbeat hex." % title))
                else:
                    cur_bindings[key] = found
                    win.after(0, lambda: (row_vars[key].set(fmt_binding(found)), info_v.set("Learned '%s': %s" % (title, fmt_binding(found)))))

            threading.Thread(target=worker, daemon=True).start()

        for r, (k, title) in enumerate(btn_labels):
            ttk.Label(grid, text=title).grid(row=r, column=0, sticky="w", pady=3, padx=(0, 8))
            sv = tk.StringVar(value=fmt_binding(cur_bindings.get(k)))
            row_vars[k] = sv
            ttk.Label(grid, textvariable=sv, width=32, font=("Consolas", 8)).grid(row=r, column=1, sticky="w", pady=3)
            ttk.Button(grid, text="Learn", command=lambda kk=k, tt=title: start_learn(kk, tt)).grid(row=r, column=2, padx=4, pady=2)
            ttk.Button(
                grid, text="Clear",
                command=lambda kk=k: (cur_bindings.pop(kk, None), row_vars[kk].set("(not learned)")),
            ).grid(row=r, column=3, padx=2, pady=2)

        def save_and_close():
            cfg.setdefault("extra", {})
            cfg["extra"]["bindings"] = cur_bindings
            cfg["extra"]["heartbeat_hex"] = hb_v.get().strip()
            config.save(cfg, cfg_path)
            status_v.set("Saved %d learned raw HID button binding(s)." % len(cur_bindings))
            win.destroy()

        ttk.Button(win, text="Save Bindings & Close", command=save_and_close).pack(pady=(0, 10))

    learn_btn = ttk.Button(dev_box, text="Learn Buttons...", command=open_learn_buttons_dialog, state="disabled")
    learn_btn.grid(row=3, column=2, sticky="e", padx=(6, 0), pady=4)

    ttk.Label(dev_box, text="Fused output as:").grid(row=4, column=0, sticky="w", pady=4, padx=(0, 8))
    out_cb = ttk.Combobox(dev_box, textvariable=out_v, width=50, state="readonly")
    out_cb.grid(row=4, column=1, sticky="ew", pady=4)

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
        row=4, column=2, sticky="e", padx=(6, 0), pady=4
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

    opt_row = 1
    if ratcheting_ui:
        r_row = ttk.Frame(opt_box)
        r_row.grid(row=opt_row, column=0, sticky="w", pady=(0, 6))
        ttk.Label(r_row, text="Dedicated ratcheting button:").pack(side="left", padx=(0, 6))
        ratchet_en_cb = ttk.Combobox(r_row, textvariable=ratchet_en_v, values=("No", "Yes"), width=6, state="readonly")
        ratchet_en_cb.pack(side="left", padx=(0, 12))
        ttk.Label(r_row, text="Ratcheting button:").pack(side="left", padx=(0, 6))
        ratchet_btn_cb = ttk.Combobox(
            r_row,
            textvariable=ratchet_btn_v,
            values=list(RATCHET_BUTTON_CHOICES.keys()),
            width=26,
            state="readonly" if ratchet_en_v.get() == "Yes" else "disabled",
        )
        ratchet_btn_cb.pack(side="left", padx=(0, 8))
        ttk.Label(
            r_row,
            text="(hold to suppress gyro; button is not sent to game)",
            foreground="#555555",
        ).pack(side="left")

        def _update_ratchet_state(*_):
            ratchet_btn_cb.config(state="readonly" if ratchet_en_v.get() == "Yes" else "disabled")

        ratchet_en_v.trace_add("write", _update_ratchet_state)
        opt_row += 1

    b_row = ttk.Frame(opt_box)
    b_row.grid(row=opt_row, column=0, sticky="w")
    route_labels = [
        ("rp1", "Right Back (R4/M1):"),
        ("lp1", "Left Back (L4/M2):"),
        ("rp2", "Right Extra (R5/M3):"),
        ("lp2", "Left Extra (L5/M4):"),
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
    h_row.grid(row=opt_row + 1, column=0, sticky="w", pady=(6, 0))
    ttk.Checkbutton(h_row, text="Hide physical pads (HidHide)", variable=hide_v).pack(side="left", padx=(0, 10))
    ttk.Label(
        h_row,
        text="(if Steam still shows 2 controllers after Start, unplug & replug the physical pad once)",
        foreground="#555555",
    ).pack(side="left")

    ttk.Label(
        opt_box,
        text="Tip: 'native' sends real DualSense Edge L4/R4/L5/R5, or real Vader 5 Pro M1-M4, directly to Steam Input.",
        foreground="#555555",
    ).grid(row=opt_row + 2, column=0, sticky="w", pady=(4, 0))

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

    cr_box = ttk.LabelFrame(main, text="4. Output Polling Rate (Checkrate)", padding=8)
    cr_box.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(8, 0))
    cr_box.columnconfigure(0, weight=1)
    cr_top = ttk.Frame(cr_box)
    cr_top.grid(row=0, column=0, sticky="ew", pady=(0, 4))
    cr_top.columnconfigure(0, weight=1)
    ttk.Label(cr_top, textvariable=cr_hdr_v, font=("Segoe UI", 9)).grid(row=0, column=0, sticky="w")
    ttk.Button(
        cr_top, text="Reset Stats",
        command=lambda: st["cr_mon"].reset() if st["cr_mon"] is not None else None,
    ).grid(row=0, column=1, sticky="e", padx=(8, 0))
    ttk.Label(cr_box, textvariable=cr_rate_v, font=("Consolas", 9, "bold")).grid(row=1, column=0, sticky="w")
    ttk.Label(cr_box, textvariable=cr_iv_v, font=("Consolas", 9)).grid(row=2, column=0, sticky="w")
    cr_box.grid_remove()

    def update_raw_visibility(*_):
        g = st["gyros"].get(gyro_v.get())
        if g and "raw" in g:
            raw_frame.grid()
        else:
            raw_frame.grid_remove()

    def update_extra_ui(*_):
        ex = st["extras"].get(extra_v.get())
        if ex and ex.get("kind") == "raw_hid":
            learn_btn.config(state="normal")
        else:
            learn_btn.config(state="disabled")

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
        sel_g = st["gyros"].get(gyro_v.get())
        new_gkind = (sel_g.get("kind") or "").lower() if sel_g else None
        prev_gkind = st.get("prev_gyro_kind")
        st["prev_gyro_kind"] = new_gkind
        if prev_gkind == "gamesir_gip" and new_gkind != "gamesir_gip":
            sel_ex = st["extras"].get(extra_v.get())
            if sel_ex and (sel_ex.get("kind") or "").lower() == "gamesir_gip":
                none_lbl = next((k for k, d in st["extras"].items() if d.get("kind") == "none"), "")
                if none_lbl:
                    extra_v.set(none_lbl)
                    status_v.set(
                        "Switched Extra buttons to (None) to keep 1000Hz XInput stick polling "
                        "(re-select GameSir GIP Extra Buttons if you want L4/R4/L5/R5 in 500Hz GIP mode)."
                    )
        update_raw_visibility()
        update_extra_ui()
        rebuild_output_dropdown()

    pad_cb.bind("<<ComboboxSelected>>", on_input_selection_changed)
    gyro_cb.bind("<<ComboboxSelected>>", on_input_selection_changed)
    extra_cb.bind("<<ComboboxSelected>>", update_extra_ui)

    def refresh():
        if st["fuser"] is not None:
            status_v.set("Stop fusing first before refreshing devices.")
            return
        st["pads"], st["gyros"], st["extras"] = probe_devices()
        pad_cb["values"] = list(st["pads"].keys())
        gyro_cb["values"] = list(st["gyros"].keys())
        extra_cb["values"] = list(st["extras"].keys())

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
        sel_pad_entry = st["pads"].get(pad_v.get())
        pad_is_gamesir = bool(sel_pad_entry and sel_pad_entry.get("vid") == sources.GAMESIR_VID)
        if gyro_v.get() not in st["gyros"]:
            want_kind = (cfg["gyro"].get("kind") or "auto").lower()
            want_gyro = (cfg["gyro"].get("match") or "").lower()
            want_vp = (cfg["gyro"].get("vid") or 0, cfg["gyro"].get("pid") or 0)
            pick = next(
                (k for k, d in st["gyros"].items()
                 if (want_kind == "win_sensor" and d.get("kind") == "win_sensor" and d.get("sensor_index") == cfg["gyro"].get("sensor_index", 0))
                 or (want_kind == "gamesir_gip" and d.get("kind") == "gamesir_gip" and (d["vid"], d["pid"]) == want_vp)
                 or (want_vp != (0, 0) and (d["vid"], d["pid"]) == want_vp)
                 or (want_gyro and want_gyro in d["name"].lower())),
                None,
            )
            if pick is None and pad_is_gamesir:
                pick = next((k for k, d in st["gyros"].items() if d.get("kind") == "gamesir_gip"), None)
            if pick is None:
                pick = next((k for k in st["gyros"] if k != pad_v.get()), next(iter(st["gyros"].keys()), ""))
            gyro_v.set(pick)

        sel_gyro_entry = st["gyros"].get(gyro_v.get())
        gyro_is_gip = bool(sel_gyro_entry and (sel_gyro_entry.get("kind") or "").lower() == "gamesir_gip")
        st["prev_gyro_kind"] = (sel_gyro_entry.get("kind") or "").lower() if sel_gyro_entry else None

        # Match previously configured extra-button source (default None; auto-select GIP only with GIP gyro)
        if extra_v.get() not in st["extras"]:
            ec = cfg.get("extra") or {}
            want_ekind = (ec.get("kind") or "none").lower()
            want_epath = (ec.get("path") or "").lower()
            want_evp = (ec.get("vid") or 0, ec.get("pid") or 0)
            pick = None
            if want_ekind and want_ekind != "none":
                pick = next(
                    (k for k, d in st["extras"].items()
                     if d.get("kind") == want_ekind and (
                         (want_epath and (d.get("path") or "").lower() == want_epath)
                         or (want_evp != (0, 0) and (d["vid"], d["pid"]) == want_evp)
                     )),
                    None,
                )
            if pick is None and pad_is_gamesir and gyro_is_gip:
                pick = next((k for k, d in st["extras"].items() if d.get("kind") == "gamesir_gip"), None)
            extra_v.set(pick or next(iter(st["extras"].keys()), ""))

        update_raw_visibility()
        update_extra_ui()
        rebuild_output_dropdown()
        n_extra = max(0, len(st["extras"]) - 1)
        msg = "Detected %d controller(s), %d gyro source(s), %d extra-button source(s)." % (
            len(st["pads"]), len(st["gyros"]), n_extra
        )
        has_g7_1022 = any(
            d.get("vid") == sources.GAMESIR_VID and d.get("pid") == 0x1022
            for d in st["pads"].values()
        )
        has_g7_gip = any(d.get("kind") == "gamesir_gip" for d in st["gyros"].values())
        if has_g7_1022:
            msg += "  Tip: GameSir G7 Pro is in HID mode (3537:1022 — no gyro/back buttons). Hold Share+Menu ~4s (or Xbox+M) to return to Xbox/GIP mode for full gyro + L4/R4/L5/R5."
        elif has_g7_gip:
            msg += "  Tip: Close GameSir Nexus while fusing so HID Fuser can read G7 Pro GIP gyro & L4/R4/L5/R5."
        status_v.set(msg)

    def stop_ui_poll():
        aid = st["ui_after"]
        st["ui_after"] = None
        if aid is not None:
            try:
                root.after_cancel(aid)
            except Exception:
                pass

    def poll_ui():
        if st["fuser"] is None:
            st["ui_after"] = None
            return
        ls = st["latest_status"]
        if ls is not None and ls != st["last_drawn_status"]:
            st["last_drawn_status"] = ls
            status_v.set(ls)
        lp = st["latest_preview"]
        if lp is not None and lp != st["last_drawn_preview"]:
            try:
                minimized = (root.state() == "iconic")
            except Exception:
                minimized = False
            if not minimized:
                st["last_drawn_preview"] = lp
                live_btns_v.set(lp[0])
                live_axes_v.set(lp[1])
                live_gyro_v.set(lp[2])
        st["ui_after"] = root.after(50, poll_ui)

    def on_live_state(s):
        pressed = [k.upper() for k, val in s.buttons.items() if val]
        btns_txt = "Buttons: " + (", ".join(pressed) if pressed else "(none)")
        axes_txt = "Sticks: LX %+.2f LY %+.2f | RX %+.2f RY %+.2f | LT %.2f RT %.2f" % (
            s.lx, s.ly, s.rx, s.ry, s.lt, s.rt
        )
        r2d = 180.0 / math.pi
        gx, gy, gz = s.gyro[0] * r2d, s.gyro[1] * r2d, s.gyro[2] * r2d
        gyro_txt = "Gyro (deg/s): Pitch %+6.1f | Yaw %+6.1f | Roll %+6.1f" % (gx, gy, gz)
        if getattr(s, "ratchet_active", False):
            gyro_txt += "  [RATCHET - GYRO OFF]"
        st["latest_preview"] = (btns_txt, axes_txt, gyro_txt)

    def _sync_gyro_cfg():
        g_entry = st["gyros"].get(gyro_v.get())
        if g_entry and "raw" in g_entry:
            raw_spec = dict(g_entry["raw"])
            raw_spec["offset"] = int(off_v.get())
            raw_spec["units_to_rads"] = float(units_v.get())
            cfg["gyro"]["kind"] = "raw_hid"
            cfg["gyro"]["raw_hid"] = raw_spec
            cfg["gyro"]["match"] = g_entry["name"]
            cfg["gyro"]["vid"] = g_entry["vid"]
            cfg["gyro"]["pid"] = g_entry["pid"]
            cfg["gyro"]["path"] = g_entry.get("path", "")
            cfg["gyro"]["usage_page"] = g_entry.get("usage_page", 0)
            cfg["gyro"]["usage"] = g_entry.get("usage", 0)
        else:
            cfg["gyro"]["raw_hid"] = None
            if g_entry:
                cfg["gyro"]["kind"] = g_entry.get("kind", "sdl")
                cfg["gyro"]["match"] = g_entry["name"]
                cfg["gyro"]["vid"] = g_entry["vid"]
                cfg["gyro"]["pid"] = g_entry["pid"]
                cfg["gyro"]["path"] = g_entry.get("path", "")
                cfg["gyro"]["usage_page"] = g_entry.get("usage_page", 0)
                cfg["gyro"]["usage"] = g_entry.get("usage", 0)
                cfg["gyro"]["sensor_index"] = int(g_entry.get("sensor_index", 0))
                cfg["gyro"]["ally_matrix"] = bool(g_entry.get("ally_matrix", False))
                cfg["gyro"]["mode"] = g_entry.get("mode", "")

    def start():
        stop()
        p_entry = st["pads"].get(pad_v.get())
        if not p_entry:
            status_v.set("No Pad controller selected. Plug in a controller and click Refresh.")
            return
        e_entry = st["extras"].get(extra_v.get())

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

        try:
            _sync_gyro_cfg()
        except ValueError as e:
            status_v.set("Invalid raw HID offset/scale: %s" % e)
            return

        prev_extra = cfg.get("extra") or {}
        if e_entry and e_entry.get("kind", "none") != "none":
            cfg["extra"] = {
                "kind": e_entry.get("kind", "none"),
                "mode": e_entry.get("mode", ""),
                "match": e_entry.get("name", ""),
                "vid": e_entry.get("vid", 0),
                "pid": e_entry.get("pid", 0),
                "path": e_entry.get("path", ""),
                "usage_page": e_entry.get("usage_page", 0),
                "usage": e_entry.get("usage", 0),
                "remap_ally_m1m2": bool(prev_extra.get("remap_ally_m1m2", True)),
                "bindings": dict(prev_extra.get("bindings") or {}),
                "heartbeat_hex": prev_extra.get("heartbeat_hex", ""),
            }
        else:
            cfg["extra"] = {
                "kind": "none",
                "mode": "",
                "match": "",
                "vid": 0,
                "pid": 0,
                "path": "",
                "usage_page": 0,
                "usage": 0,
                "remap_ally_m1m2": bool(prev_extra.get("remap_ally_m1m2", True)),
                "bindings": dict(prev_extra.get("bindings") or {}),
                "heartbeat_hex": prev_extra.get("heartbeat_hex", ""),
            }

        out_key = st["out_label_to_key"].get(out_v.get(), "dualsense-edge")
        cfg["output"] = out_key
        cfg["extra_map"] = {k: v.get() for k, v in extra_vars.items()}
        cfg["rumble_passthrough"] = bool(rumble_v.get())
        cfg["hide_physical"] = bool(hide_v.get())
        if ratcheting_ui:
            cfg["ratchet_enabled"] = (ratchet_en_v.get() == "Yes")
            cfg["ratchet_button"] = RATCHET_BUTTON_CHOICES.get(ratchet_btn_v.get(), "lp1")
        else:
            cfg["ratchet_enabled"] = False
        config.save(cfg, cfg_path)

        status_v.set("Starting virtual output (%s)..." % out_v.get())
        st["latest_preview"] = None
        st["latest_status"] = None
        st["last_drawn_preview"] = None
        st["last_drawn_status"] = None
        fu = Fuser(
            cfg,
            log=lambda m: (st.__setitem__("latest_status", m) if (st["fuser"] is fu and not fu.stop_evt.is_set()) else None),
            on_state=lambda s: on_live_state(s) if not fu.stop_evt.is_set() else None,
        )
        st["fuser"] = fu

        def worker():
            try:
                fu.run()
            except Exception as e:
                if not fu.stop_evt.is_set() and st["fuser"] is fu:
                    st["latest_status"] = "Error: %s" % e

        t = threading.Thread(target=worker, daemon=True)
        st["thread"] = t
        t.start()
        poll_ui()

    def stop_checkrate(hide=False):
        aid = st["cr_after"]
        st["cr_after"] = None
        if aid is not None:
            try:
                root.after_cancel(aid)
            except Exception:
                pass
        mon = st["cr_mon"]
        st["cr_mon"] = None
        if mon is not None:
            try:
                mon.stop()
            except Exception:
                pass
        if hide:
            st["cr_visible"] = False
            cr_box.grid_remove()
            cr_hdr_v.set("Output: (stopped) | 0 samples | 0.0s")
            cr_rate_v.set("Rate (Hz):     Avg   --.- | Median   --.- | Min   --.- | Max   --.- | Live   --.-")
            cr_iv_v.set("Interval (ms): Avg --.--- | SD -.--- | Min --.--- | P50 --.--- | P95 --.--- | P99 --.--- | Max --.---")

    def poll_checkrate():
        mon = st["cr_mon"]
        if mon is None or not st["cr_visible"]:
            st["cr_after"] = None
            return
        snap = mon.snapshot()
        cnt = snap["count"]
        inv_cnt = snap["invalid"]
        hdr = "Output: %s | %s | %d samples%s | %.1fs" % (
            snap["device"],
            snap["source"],
            cnt,
            (" (%d dropped)" % inv_cnt) if inv_cnt else "",
            snap["elapsed_s"],
        )
        cr_hdr_v.set(hdr)
        if cnt > 0:
            r = snap["rate"]
            iv = snap["interval"]
            cr_rate_v.set(
                "Rate (Hz):     Avg %6.1f | Median %6.1f | Min %6.1f | Max %6.1f | Live %6.1f"
                % (r["mean"], r["p50"], r["min"], r["max"], r["live"])
            )
            cr_iv_v.set(
                "Interval (ms): Avg %6.3f | SD %5.3f | Min %6.3f | P50 %6.3f | P95 %6.3f | P99 %6.3f | Max %6.3f"
                % (iv["mean"], iv["sd"], iv["min"], iv["p50"], iv["p95"], iv["p99"], iv["max"])
            )
        else:
            cr_rate_v.set("Rate (Hz):     Avg   --.- | Median   --.- | Min   --.- | Max   --.- | Live   --.-")
            cr_iv_v.set("Interval (ms): Avg --.--- | SD -.--- | Min --.--- | P50 --.--- | P95 --.--- | P99 --.--- | Max --.---")
        st["cr_after"] = root.after(200, poll_checkrate)

    def toggle_checkrate():
        if st["cr_visible"]:
            stop_checkrate(hide=True)
            return
        fu = st["fuser"]
        if fu is None:
            status_v.set("Start Fusing first to measure the output device's polling rate.")
            return
        vid, pid, dname = fu.get_output_info()
        if not dname:
            status_v.set("Virtual output is still initializing — try Checkrate again in a moment.")
            return
        stop_checkrate(hide=False)
        st["cr_visible"] = True
        cr_box.grid()
        st["cr_mon"] = checkrate.OutputRateMonitor(
            vid, pid, dname, fallback_ts_fn=fu.get_send_timestamps_ns
        )
        poll_checkrate()

    def calibrate_gyro():
        if st["calibrating"]:
            return
        fu = st["fuser"]

        def finish_ui(bias, n_samples, err):
            st["calibrating"] = False
            try:
                cal_btn.config(state="normal")
            except Exception:
                return
            if err or n_samples == 0:
                status_v.set("Gyro calibration failed: %s" % (err or "no samples received."))
                return
            cfg.setdefault("gyro", {})["bias"] = [float(bias[0]), float(bias[1]), float(bias[2])]
            config.save(cfg, cfg_path)
            r2d = 180.0 / math.pi
            status_v.set(
                "Gyro calibrated (%d samples) — bias: X %+.2f, Y %+.2f, Z %+.2f deg/s"
                % (n_samples, bias[0] * r2d, bias[1] * r2d, bias[2] * r2d)
            )

        if fu is not None:
            st["calibrating"] = True
            cal_btn.config(state="disabled")
            status_v.set("Hold controller still — calibrating gyro (2.0s)...")
            fu.start_gyro_calibration(
                2.0,
                on_done=lambda bias, n, err: root.after(0, lambda: finish_ui(bias, n, err)),
            )
            return

        g_entry = st["gyros"].get(gyro_v.get())
        if not g_entry:
            status_v.set("No gyro source selected. Plug in a gyro device and click Refresh.")
            return
        try:
            _sync_gyro_cfg()
        except ValueError as e:
            status_v.set("Invalid raw HID offset/scale: %s" % e)
            return

        st["calibrating"] = True
        cal_btn.config(state="disabled")
        status_v.set("Hold controller still — calibrating gyro (2.0s)...")
        cfg_snap = dict(cfg, gyro=dict(cfg.get("gyro", {})))

        def worker():
            try:
                bias, n = calibrate_gyro_standalone(cfg_snap, 2.0)
                root.after(0, lambda: finish_ui(bias, n, None))
            except Exception as e:
                err_msg = str(e)
                root.after(0, lambda: finish_ui([0.0, 0.0, 0.0], 0, err_msg))

        threading.Thread(target=worker, daemon=True).start()

    def stop():
        stop_checkrate(hide=True)
        stop_ui_poll()
        st["latest_preview"] = None
        st["latest_status"] = None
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

    def replug_output():
        fu = st["fuser"]
        if fu is None:
            status_v.set("Start fusing first to replug the virtual output.")
            return
        fu.request_replug_output()
        status_v.set("Replugging virtual controller so the active game detects it...")

    ttk.Button(bar, text="Refresh Devices", command=refresh).pack(side="left", padx=6)
    ttk.Button(bar, text="Start Fusing", command=start).pack(side="left", padx=6)
    ttk.Button(bar, text="Stop", command=stop).pack(side="left", padx=6)
    ttk.Button(bar, text="Replug Output", command=replug_output).pack(side="left", padx=6)
    cal_btn = ttk.Button(bar, text="Calibrate Gyro", command=calibrate_gyro)
    cal_btn.pack(side="left", padx=6)
    ttk.Button(bar, text="Checkrate", command=toggle_checkrate).pack(side="left", padx=6)
    ttk.Button(bar, text="Reset HidHide", command=reset_hh).pack(side="left", padx=6)

    refresh()
    root.protocol("WM_DELETE_WINDOW", lambda: (stop(), root.destroy()))
    root.mainloop()
