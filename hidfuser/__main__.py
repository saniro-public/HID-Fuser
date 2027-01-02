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
        for req in (
            "dualsense-edge", "dualsense-edge-composite", "dualsense-edge-usbip",
            "dualsense", "dualsense-composite", "dualsense-usbip",
            "switch-pro-usb", "dualshock-4-v2", "sinput", "flydigi-vader-5-pro", "xbox-360-wired",
        ):
            if req not in ids:
                raise RuntimeError("Missing expected profile in HmBridge: %s" % req)
        t("hmbridge ok (%d embedded, %d catalog)" % (n_prof, len(catalog)))
        outputs.selftest_sony()
        t("sony direct & timestamp wrap ok")
        from . import drivers
        assert drivers._encode_wide_multi([]) == b"\x00\x00\x00\x00"
        assert drivers._parse_wide_multi(drivers._encode_wide_multi(["a", "b"])) == ["a", "b"]
        assert not drivers._is_virtual_marker("HID\\VID_3537&PID_10C6&IG_00\\7&1234")
        assert drivers._is_virtual_marker("SWD\\HIDMAESTRO\\HM_0001")
        assert drivers._is_virtual_marker("ROOT\\USBIP_WIN2\\0000")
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
        gips = outputs.list_gip_devices()
        assert isinstance(gips, list)
        gpay = bytearray(60)
        gpay[0] = 0xE0
        gpay[8] = 0
        gpay[9] = 128
        gpay[13:15] = (164).to_bytes(2, "little", signed=True)
        gpay[15:17] = (-328).to_bytes(2, "little", signed=True)
        gpay[17:19] = (82).to_bytes(2, "little", signed=True)
        gpay[19:21] = (8192).to_bytes(2, "little", signed=True)
        gpay[53] = 0x1B  # guide | misc | lp1 | rp1
        gpay[54] = 0x03  # lp2 | rp2
        gpay[55] = 200   # physical LT fallback when processed byte 8 is 0
        gg, ga, gex, gtr = sources.GameSirGipSource.parse_gip_payload(bytes(gpay))
        assert gg[0] > 0 and gg[1] > 0 and gg[2] > 0 and ga[0] > 0
        assert all(gex[k] for k in ("lp1", "rp1", "lp2", "rp2", "misc", "guide"))
        assert abs(gtr[0] - (200 / 255.0)) < 1e-6 and abs(gtr[1] - (128 / 255.0)) < 1e-6
        assert drivers._match_devnode_vid_pids(
            {"instance_id": "HID\\VID_045E&PID_02FF&IG_00\\7&1", "hardware_ids": ["HID\\VID_045E&PID_02FF"], "ancestor_ids": ["USB\\VID_3537&PID_105D\\0001"]},
            {"VID_3537&PID_105D"},
        )
        assert not drivers._match_devnode_vid_pids(
            {"instance_id": "HID\\VID_045E&PID_02FF&IG_00\\7&2", "hardware_ids": ["HID\\VID_045E&PID_02FF"], "ancestor_ids": ["USB\\VID_045E&PID_0B12\\0002"]},
            {"VID_3537&PID_105D"},
        )
        assert drivers._match_devnode_vid_pids(
            {"instance_id": "USB\\VID_045E&PID_02FF&IG_00\\6&1", "hardware_ids": ["USB\\VID_045E&PID_02FF"], "ancestor_ids": ["USB\\VID_3537&PID_105D\\0001"]},
            {"VID_3537&PID_105D"},
        )
        import struct as _struct
        p20 = _struct.pack("<HHHhhhh", 0x0010 | 0x0004 | 0x0100, 512, 1023, 16384, -16384, 32767, -32767)
        b20, lx20, ly20, rx20, ry20, lt20, rt20 = sources.GameSirGipSource.parse_gip_pad20(p20)
        assert b20["a"] and b20["start"] and b20["up"] and not b20["b"]
        assert abs(lx20 - (16384 / 32767.0)) < 1e-5 and abs(ly20 - (-16384 / 32767.0)) < 1e-5
        assert abs(rx20 - 1.0) < 1e-5 and abs(ry20 - (-1.0)) < 1e-5
        assert abs(lt20 - (512 / 1023.0)) < 1e-5 and abs(rt20 - 1.0) < 1e-5
        # Direct XInputPad & fast SDL pump/flush checks
        assert sources._parse_xinput_slot("XInput#0") == 0
        assert sources._parse_xinput_slot("xinput#3") == 3
        assert sources._parse_xinput_slot("XInput#4") is None
        assert sources._parse_xinput_slot("\\\\?\\hid#vid_3537&pid_105f") is None
        from .state import State as _State
        xs = _State()
        xs.buttons["rp1"] = True
        xs.buttons["c"] = True
        sources.XInputPad.decode_state(
            0x0001 | 0x0010 | 0x0020 | 0x0040 | 0x0080 | 0x0100 | 0x0200 | 0x0400 | 0x1000 | 0x2000 | 0x4000 | 0x8000,
            128, 255, 32767, 32767, -32767, -32767, xs, deadzone=0.0,
        )
        for bk in ("up", "start", "back", "ls", "rs", "lb", "rb", "guide", "a", "b", "x", "y"):
            assert xs.buttons[bk], "Missing XInput button: " + bk
        for dk in ("down", "left", "right", "rp1", "c", "misc", "touchpad"):
            assert not xs.buttons[dk], "Expected cleared button: " + dk
        assert abs(xs.lx - 1.0) < 1e-5 and abs(xs.ly - 1.0) < 1e-5
        assert abs(xs.rx - (-1.0)) < 1e-5 and abs(xs.ry - (-1.0)) < 1e-5
        assert abs(xs.lt - (128 / 255.0)) < 1e-5 and abs(xs.rt - 1.0) < 1e-5
        sources.pump_fast()
        sources.flush_events()
        assert sources.SDL_EVENT_JOYSTICK_UPDATE_COMPLETE == 0x608
        assert sources.SDL_EVENT_GAMEPAD_SENSOR_UPDATE == 0x659
        assert sources.SDL_EVENT_GAMEPAD_UPDATE_COMPLETE == 0x65A
        assert sources.SDL_EVENT_SENSOR_UPDATE == 0x1200
        from .fuser import _is_stale_nonzero_gyro
        assert not _is_stale_nonzero_gyro(10.0, (1.0, 0.0, 0.0))
        assert not _is_stale_nonzero_gyro(50.0, (0.0, 0.0, 0.0))
        assert not _is_stale_nonzero_gyro(50.0, None)
        assert _is_stale_nonzero_gyro(45.0, (0.5, 0.0, 0.0))
        rs = _State()
        rs.buttons["lp1"] = True
        assert Fuser._consume_ratchet_button(rs, "lp1") and not rs.buttons["lp1"]
        assert not Fuser._consume_ratchet_button(rs, "lp1")
        rs.lt = 0.8
        assert Fuser._consume_ratchet_button(rs, "lt") and rs.lt == 0.0
        rs.lt = 0.1
        assert not Fuser._consume_ratchet_button(rs, "lt") and rs.lt == 0.0
        assert outputs.resolve_output_vid_pid("dualsense-edge") == (0x054C, 0x0DF2)
        assert outputs.resolve_output_vid_pid("dualsense-edge-composite") == (0x054C, 0x0DF2)
        assert outputs.resolve_output_vid_pid("dualsense-edge-usbip") == (0x054C, 0x0DF2)
        assert outputs.resolve_output_vid_pid("dualsense-composite") == (0x054C, 0x0CE6)
        assert outputs.resolve_output_vid_pid("dualsense-usbip") == (0x054C, 0x0CE6)
        assert outputs.resolve_output_vid_pid("native_pad") == (0, 0)
        from .fuser import _ForegroundGameNudger
        ng = _ForegroundGameNudger(ignore_pids=(100, 200))
        assert not ng.step(0.0, 100)
        assert not ng.step(10.0, 200)
        assert not ng.step(10.0, 9999)
        assert not ng.step(11.0, 9999)
        assert ng.step(12.6, 9999)
        assert not ng.step(14.0, 9999)
        assert ng.step(16.1, 9999)
        assert not ng.step(30.0, 9999)
        assert not ng.step(40.0, 8888)
        assert not ng.step(42.6, 1234)  # unfocused game should not fire nudge
        sources.set_hidapi_ignore_devices([(0x054C, 0x0DF2)])
        sources.set_hidapi_ignore_devices([])
        from .fuser import _WinWaitTimer
        wt = _WinWaitTimer()
        if wt.available:
            wt.wait(0.0005)
        wt.close()
        t("xbox gip, xinput, wait timer & ancestor cloak ok (%d gip devs)" % len(gips))
        import os
        import subprocess
        broker_exe = drivers.resource_path("drivers", "GipBroker.exe")
        assert os.path.exists(broker_exe), "Missing GipBroker.exe at " + broker_exe
        br = subprocess.run([broker_exe, "--selftest"], timeout=15)
        assert br.returncode == 0, "GipBroker.exe --selftest failed with rc=%d" % br.returncode
        t("gipbroker ok")
        with open("selftest.txt", "w") as sf:
            sf.write("OK sdl3_devices=%d hm_profiles=%d win_sensors=%d gip_devs=%d" % (len(devs), len(catalog), len(ws), len(gips)))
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
