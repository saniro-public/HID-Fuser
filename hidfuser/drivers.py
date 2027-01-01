"""Driver bootstrap and direct Win32 HidHide + SetupAPI integration.

- HIDMaestro installs its own user-mode UMDF2 virtual-HID driver automatically via HmBridge.dll.
- HidHide is installed silently on first run (if missing) from the bundled HidHide_Setup.exe,
  and controlled directly via \\\\.\\HidHide IOCTLs + SetupAPI so physical devices are hidden
  from Steam/games while virtual HIDMaestro outputs (even with identical VID:PID!) stay visible.
"""
import ctypes
from ctypes import wintypes
import json
import os
import subprocess
import sys
import tempfile

HH_CLI = r"C:\Program Files\Nefarius Software Solutions\HidHide\x64\HidHideCLI.exe"
STATE_FILE = os.path.join(tempfile.gettempdir(), "HIDFuser_hidhide_state.json")

# HidHide IOCTL codes: CTL_CODE(0x8001, fn, METHOD_BUFFERED=0, FILE_READ_DATA=1)
IOCTL_GET_WHITELIST = 0x80016000
IOCTL_SET_WHITELIST = 0x80016004
IOCTL_GET_BLACKLIST = 0x80016008
IOCTL_SET_BLACKLIST = 0x8001600C
IOCTL_GET_ACTIVE    = 0x80016010
IOCTL_SET_ACTIVE    = 0x80016014
IOCTL_GET_WLINVERSE = 0x80016018
IOCTL_SET_WLINVERSE = 0x8001601C

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x80
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

DIGCF_PRESENT = 0x00000002
DIGCF_ALLCLASSES = 0x00000004
SPDRP_HARDWAREID = 0x00000001
SPDRP_CLASS = 0x00000007
CM_LOCATE_DEVNODE_PHANTOM = 0x00000001
CM_DRP_HARDWAREID = 0x00000002


def resource_path(*parts):
    base = getattr(sys, "_MEIPASS", os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
    return os.path.join(base, *parts)


def is_admin():
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin():
    if sys.platform != "win32":
        return
    if getattr(sys, "frozen", False):
        exe, args = sys.executable, " ".join('"%s"' % a for a in sys.argv[1:])
    else:
        exe, args = sys.executable, " ".join('"%s"' % a for a in sys.argv)
    ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, args, None, 1)
    sys.exit(0)


def _hidhide_installed():
    if sys.platform != "win32":
        return False
    if os.path.exists(HH_CLI):
        return True
    return subprocess.run(["sc", "query", "HidHide"], capture_output=True).returncode == 0


def ensure_drivers(log=print):
    """Ensure HidHide is installed (HIDMaestro driver is deployed automatically by HmBridge)."""
    if sys.platform != "win32":
        return False
    recover_orphan_hiding()
    recover_disabled_nodes()
    need_hh = not _hidhide_installed()
    if not need_hh:
        return False
    if not is_admin():
        relaunch_as_admin()
    installer = resource_path("drivers", "HidHide_Setup.exe")
    if os.path.exists(installer):
        log("Installing HidHide (bundled)...")
        subprocess.run([installer, "/qn", "/norestart"], check=False)
        return True
    return False


# ── SetupAPI HID device enumeration (distinguishes physical vs virtual HIDMaestro/ViGEm) ──

class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _SP_DEVINFO_DATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("ClassGuid", _GUID),
        ("DevInst", wintypes.DWORD),
        ("Reserved", ctypes.c_size_t),
    ]


def _parse_wide_multi(raw_bytes):
    if not raw_bytes:
        return []
    text = raw_bytes.decode("utf-16-le", errors="ignore")
    return [s for s in text.split("\x00") if s]


def _encode_wide_multi(items):
    joined = "\x00".join(items) + "\x00\x00" if items else "\x00\x00"
    return joined.encode("utf-16-le")



def _is_virtual_marker(text):
    up = text.upper()
    return (
        "HIDMAESTRO" in up
        or "\\HM_" in up
        or "HID\\HIDCLASS\\" in up
        or "VIGEM" in up
        or "NEFARIUS" in up
        or "USBIP" in up
    )


def _walk_devnode_ancestors(dev_inst, inst_id, hw_ids, max_depth=8):
    """Return (is_virtual, ancestor_ids) walking up to max_depth parent devnodes."""
    ancestors = []
    is_virt = _is_virtual_marker(inst_id) or any(_is_virtual_marker(h) for h in hw_ids)
    if not dev_inst:
        return is_virt, ancestors
    try:
        cm = _cfgmgr()
        cur = dev_inst
        id_buf = ctypes.create_unicode_buffer(512)
        prop_buf = (ctypes.c_ubyte * 2048)()
        for _ in range(max_depth):
            parent = wintypes.DWORD(0)
            if cm.CM_Get_Parent(ctypes.byref(parent), cur, 0) != 0:
                break
            cur = parent.value
            if cm.CM_Get_Device_IDW(cur, id_buf, 512, 0) == 0:
                pid_val = id_buf.value
                if pid_val:
                    ancestors.append(pid_val.upper())
                    if _is_virtual_marker(pid_val):
                        is_virt = True
            reg_type = wintypes.ULONG(0)
            buf_len = wintypes.ULONG(ctypes.sizeof(prop_buf))
            if cm.CM_Get_DevNode_Registry_PropertyW(
                cur, CM_DRP_HARDWAREID, ctypes.byref(reg_type),
                prop_buf, ctypes.byref(buf_len), 0,
            ) == 0 and buf_len.value >= 2:
                p_hw = _parse_wide_multi(bytes(prop_buf[:buf_len.value]))
                for h in p_hw:
                    if h:
                        ancestors.append(h.upper())
                        if _is_virtual_marker(h):
                            is_virt = True
    except Exception:
        pass
    return is_virt, ancestors


def _is_virtual_devnode_tree(dev_inst, inst_id, hw_ids):
    is_virt, _ = _walk_devnode_ancestors(dev_inst, inst_id, hw_ids)
    return is_virt


def enumerate_hid_devnodes():
    """Return list of dicts: {instance_id, path_token, hardware_ids, ancestor_ids, setup_class, is_virtual} for present HIDClass nodes."""
    if sys.platform != "win32":
        return []
    setupapi = ctypes.windll.setupapi
    setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD]
    setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    setupapi.SetupDiEnumDeviceInfo.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_SP_DEVINFO_DATA)]
    setupapi.SetupDiEnumDeviceInfo.restype = wintypes.BOOL
    setupapi.SetupDiGetDeviceInstanceIdW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(_SP_DEVINFO_DATA),
        wintypes.LPWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
    ]
    setupapi.SetupDiGetDeviceInstanceIdW.restype = wintypes.BOOL
    setupapi.SetupDiGetDeviceRegistryPropertyW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(_SP_DEVINFO_DATA),
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
    ]
    setupapi.SetupDiGetDeviceRegistryPropertyW.restype = wintypes.BOOL
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

    hdev = setupapi.SetupDiGetClassDevsW(None, None, None, DIGCF_PRESENT | DIGCF_ALLCLASSES)
    if not hdev or hdev == INVALID_HANDLE_VALUE:
        return []

    out = []
    try:
        idx = 0
        id_buf = ctypes.create_unicode_buffer(512)
        prop_buf = (ctypes.c_ubyte * 2048)()
        while True:
            info = _SP_DEVINFO_DATA()
            info.cbSize = ctypes.sizeof(_SP_DEVINFO_DATA)
            if not setupapi.SetupDiEnumDeviceInfo(hdev, idx, ctypes.byref(info)):
                break
            idx += 1

            reg_type = wintypes.DWORD(0)
            req = wintypes.DWORD(0)
            cls_name = ""
            if setupapi.SetupDiGetDeviceRegistryPropertyW(
                hdev, ctypes.byref(info), SPDRP_CLASS, ctypes.byref(reg_type),
                prop_buf, ctypes.sizeof(prop_buf), ctypes.byref(req)
            ) and req.value >= 2:
                cls_name = bytes(prop_buf[:req.value]).decode("utf-16-le", errors="ignore").rstrip("\x00")
            if cls_name.upper() not in ("HIDCLASS", "XNACOMPOSITE", "XBOXCOMPOSITE"):
                continue

            if not setupapi.SetupDiGetDeviceInstanceIdW(
                hdev, ctypes.byref(info), id_buf, 512, ctypes.byref(req)
            ):
                continue
            inst_id = id_buf.value

            hw_ids = []
            if setupapi.SetupDiGetDeviceRegistryPropertyW(
                hdev, ctypes.byref(info), SPDRP_HARDWAREID, ctypes.byref(reg_type),
                prop_buf, ctypes.sizeof(prop_buf), ctypes.byref(req)
            ) and req.value >= 2:
                hw_ids = _parse_wide_multi(bytes(prop_buf[:req.value]))

            is_virt, ancestors = _walk_devnode_ancestors(info.DevInst, inst_id, hw_ids)
            out.append({
                "instance_id": inst_id,
                "path_token": inst_id.replace("\\", "#").lower(),
                "hardware_ids": hw_ids,
                "ancestor_ids": ancestors,
                "setup_class": cls_name,
                "is_virtual": is_virt,
            })
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)
    return out


def virtual_path_tokens():
    """Lowercased '#'-delimited instance tokens belonging to virtual HIDMaestro/ViGEm controllers."""
    return {d["path_token"] for d in enumerate_hid_devnodes() if d["is_virtual"]}


def is_virtual_device_path(path_str):
    if not path_str:
        return False
    low = path_str.lower()
    if "hidmaestro" in low or "#hm_" in low:
        return True
    for tok in virtual_path_tokens():
        if tok and tok in low:
            return True
    return False


def _match_devnode_vid_pids(devnode, needles):
    """Return True if a devnode's own ID, hardware IDs, or parent ancestor IDs match any VID/PID needle.
    Ancestor matching ensures Xbox GIP child nodes (e.g. HID\\VID_045E&PID_02FF&IG_00) spawned by
    xboxgip.sys under USB\\VID_3537&PID_105D are cloaked without hiding unrelated Xbox pads."""
    parts = [devnode.get("instance_id", "")]
    parts.extend(devnode.get("hardware_ids") or ())
    parts.extend(devnode.get("ancestor_ids") or ())
    hay = " ".join(parts).upper()
    return any(n in hay for n in needles)


def gip_legacy_child_instances(vid_pid_pairs):
    """Return synthesized legacy XInput/HID child nodes (&IG_) under the target GameSir GIP root(s).
    Explicitly NEVER returns the parent USB\\VID_3537&PID_105D/105E GIP root itself so xboxgip.sys stays running."""
    needles = set()
    include_gamesir_vid = False
    for vid, pid in vid_pid_pairs:
        if vid == 0x3537 and not pid:
            include_gamesir_vid = True
        elif vid or pid:
            needles.add("VID_%04X&PID_%04X" % (vid, pid))
            if vid == 0x3537:
                include_gamesir_vid = True
    if not needles and not include_gamesir_vid:
        return []

    matched = []
    seen = set()
    for d in enumerate_hid_devnodes():
        if d.get("is_virtual"):
            continue
        inst_id = d.get("instance_id") or ""
        inst_up = inst_id.upper()
        if "&IG_" not in inst_up:
            continue
        is_legacy_prefix = (
            inst_up.startswith("HID\\VID_045E&PID_02FF&IG_")
            or inst_up.startswith("USB\\VID_045E&PID_02FF&IG_")
            or inst_up.startswith("HID\\VID_3537&")
            or inst_up.startswith("USB\\VID_3537&")
        )
        if not is_legacy_prefix:
            continue
        anc_hay = " ".join(d.get("ancestor_ids") or ()).upper()
        if any(n in anc_hay for n in needles) or (include_gamesir_vid and "VID_3537" in anc_hay):
            if inst_up not in seen:
                seen.add(inst_up)
                matched.append(inst_id)
    return matched


def physical_instances_for_vid_pids(vid_pid_pairs):
    """Find all physical (non-HIDMaestro/non-ViGEm) HID\\ / BTHHID\\ / USB\\...&IG_ instance IDs matching {(vid, pid), ...}."""
    needles = set()
    for vid, pid in vid_pid_pairs:
        if not vid and not pid:
            continue
        needles.add("VID_%04X&PID_%04X" % (vid, pid))
        needles.add("VID&02%04X_PID&%04X" % (vid, pid))
        needles.add("VID&0002%04X_PID&%04X" % (vid, pid))
    if not needles:
        return []
    matched = []
    seen = set()
    for d in enumerate_hid_devnodes():
        if d["is_virtual"]:
            continue
        if d.get("setup_class", "").upper() in ("KEYBOARD", "MOUSE"):
            continue
        inst_id = d["instance_id"]
        inst_up = inst_id.upper()
        is_hid = inst_up.startswith("HID\\") or inst_up.startswith("BTHHID\\")
        is_usb_ig = inst_up.startswith("USB\\") and "&IG_" in inst_up
        if not (is_hid or is_usb_ig):
            continue
        if _match_devnode_vid_pids(d, needles):
            if inst_up not in seen:
                seen.add(inst_up)
                matched.append(inst_id)
    return matched


# ── Direct \\.\HidHide IOCTL client ──

class _HidHideDevice:
    def __init__(self):
        self.handle = None
        if sys.platform != "win32":
            return
        k32 = ctypes.windll.kernel32
        k32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        ]
        k32.CreateFileW.restype = ctypes.c_void_p
        k32.DeviceIoControl.argtypes = [
            ctypes.c_void_p, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
        ]
        k32.DeviceIoControl.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = wintypes.BOOL
        self._k32 = k32

        for access in (GENERIC_READ | GENERIC_WRITE, GENERIC_READ):
            h = k32.CreateFileW(
                r"\\.\HidHide", access, FILE_SHARE_READ | FILE_SHARE_WRITE,
                None, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None,
            )
            if h and h != INVALID_HANDLE_VALUE:
                self.handle = h
                break

    @property
    def available(self):
        return self.handle is not None

    def close(self):
        if self.handle is not None:
            self._k32.CloseHandle(self.handle)
            self.handle = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _get_multi(self, code):
        needed = wintypes.DWORD(0)
        if not self._k32.DeviceIoControl(self.handle, code, None, 0, None, 0, ctypes.byref(needed), None):
            return []
        if needed.value == 0:
            return []
        buf = (ctypes.c_ubyte * needed.value)()
        ret = wintypes.DWORD(0)
        if not self._k32.DeviceIoControl(self.handle, code, None, 0, buf, needed.value, ctypes.byref(ret), None):
            return []
        return _parse_wide_multi(bytes(buf[:ret.value]))

    def _set_multi(self, code, items):
        raw = _encode_wide_multi(items)
        buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
        ret = wintypes.DWORD(0)
        return bool(self._k32.DeviceIoControl(self.handle, code, buf, len(raw), None, 0, ctypes.byref(ret), None))

    def get_whitelist(self):
        return self._get_multi(IOCTL_GET_WHITELIST)

    def set_whitelist(self, items):
        return self._set_multi(IOCTL_SET_WHITELIST, items)

    def get_blacklist(self):
        return self._get_multi(IOCTL_GET_BLACKLIST)

    def set_blacklist(self, items):
        return self._set_multi(IOCTL_SET_BLACKLIST, items)

    def get_active(self):
        val = ctypes.c_ubyte(0)
        ret = wintypes.DWORD(0)
        ok = self._k32.DeviceIoControl(self.handle, IOCTL_GET_ACTIVE, None, 0, ctypes.byref(val), 1, ctypes.byref(ret), None)
        return bool(ok and val.value != 0)

    def set_active(self, active):
        val = ctypes.c_ubyte(1 if active else 0)
        ret = wintypes.DWORD(0)
        return bool(self._k32.DeviceIoControl(self.handle, IOCTL_SET_ACTIVE, ctypes.byref(val), 1, None, 0, ctypes.byref(ret), None))

    def get_inverse(self):
        val = ctypes.c_ubyte(0)
        ret = wintypes.DWORD(0)
        ok = self._k32.DeviceIoControl(self.handle, IOCTL_GET_WLINVERSE, None, 0, ctypes.byref(val), 1, ctypes.byref(ret), None)
        return bool(ok and val.value != 0)

    def set_inverse(self, inverse):
        val = ctypes.c_ubyte(1 if inverse else 0)
        ret = wintypes.DWORD(0)
        return bool(self._k32.DeviceIoControl(self.handle, IOCTL_SET_WLINVERSE, ctypes.byref(val), 1, None, 0, ctypes.byref(ret), None))


def _current_nt_image_path():
    """Return NT device image path (\\Device\\HarddiskVolumeX\\...) required by HidHide's whitelist."""
    if sys.platform != "win32":
        return None
    k32 = ctypes.windll.kernel32
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    k32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    ]
    k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    buf = ctypes.create_unicode_buffer(4096)
    sz = wintypes.DWORD(4096)
    if k32.QueryFullProcessImageNameW(k32.GetCurrentProcess(), 1, buf, ctypes.byref(sz)):
        return buf.value
    return None


def recover_orphan_hiding():
    """Undo any device blacklist entries left behind if a previous session exited abnormally."""
    if sys.platform != "win32" or not os.path.exists(STATE_FILE):
        return
    try:
        with open(STATE_FILE, "r") as f:
            saved = json.load(f)
        added = {s.upper() for s in saved.get("added", [])}
        was_active = saved.get("was_active", False)
        was_inverse = saved.get("was_inverse", False)
        with _HidHideDevice() as hh:
            if hh.available:
                cur = hh.get_blacklist()
                if added:
                    cur = [s for s in cur if s.upper() not in added]
                    hh.set_blacklist(cur)
                if not cur and not was_active:
                    hh.set_active(False)
                if not cur and was_inverse:
                    hh.set_inverse(True)
        os.remove(STATE_FILE)
    except Exception:
        pass


DISABLED_FILE = os.path.join(tempfile.gettempdir(), "HIDFuser_disabled_nodes.json")


def _cfgmgr():
    cm = ctypes.windll.cfgmgr32
    cm.CM_Locate_DevNodeW.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.LPCWSTR, wintypes.ULONG]
    cm.CM_Locate_DevNodeW.restype = wintypes.DWORD
    cm.CM_Get_Parent.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, wintypes.ULONG]
    cm.CM_Get_Parent.restype = wintypes.DWORD
    cm.CM_Get_Device_IDW.argtypes = [wintypes.DWORD, wintypes.LPWSTR, wintypes.ULONG, wintypes.ULONG]
    cm.CM_Get_Device_IDW.restype = wintypes.DWORD
    cm.CM_Get_DevNode_Registry_PropertyW.argtypes = [
        wintypes.DWORD, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG),
        ctypes.c_void_p, ctypes.POINTER(wintypes.ULONG), wintypes.ULONG,
    ]
    cm.CM_Get_DevNode_Registry_PropertyW.restype = wintypes.DWORD
    cm.CM_Disable_DevNode.argtypes = [wintypes.DWORD, wintypes.ULONG]
    cm.CM_Disable_DevNode.restype = wintypes.DWORD
    cm.CM_Enable_DevNode.argtypes = [wintypes.DWORD, wintypes.ULONG]
    cm.CM_Enable_DevNode.restype = wintypes.DWORD
    cm.CM_Reenumerate_DevNode.argtypes = [wintypes.DWORD, wintypes.ULONG]
    cm.CM_Reenumerate_DevNode.restype = wintypes.DWORD
    return cm


def _enable_nodes(ids):
    cm = _cfgmgr()
    for inst in ids:
        dn = wintypes.DWORD(0)
        if cm.CM_Locate_DevNodeW(ctypes.byref(dn), inst, CM_LOCATE_DEVNODE_PHANTOM) == 0:
            cm.CM_Enable_DevNode(dn.value, 0)
            parent = wintypes.DWORD(0)
            if cm.CM_Get_Parent(ctypes.byref(parent), dn.value, 0) == 0:
                cm.CM_Reenumerate_DevNode(parent.value, 0)


def recover_disabled_nodes():
    """Re-enable any HID nodes (including phantom devnodes) left disabled by a previous session."""
    if sys.platform != "win32" or not os.path.exists(DISABLED_FILE):
        return
    try:
        with open(DISABLED_FILE, "r") as f:
            ids = json.load(f)
        _enable_nodes(ids)
        os.remove(DISABLED_FILE)
    except Exception:
        pass


def reset_hidhide(log=print):
    """Undo HIDFuser's HidHide blacklist entries, disable hiding & inverse mode, and revive disabled nodes."""
    if sys.platform != "win32":
        msg = "HidHide unavailable on this OS"
        log(msg)
        return msg
    recover_disabled_nodes()
    with _HidHideDevice() as hh:
        if not hh.available:
            msg = "HidHide driver not available (reboot once if just installed)."
            log(msg)
            return msg
        try:
            saved_added = set()
            if os.path.exists(STATE_FILE):
                try:
                    with open(STATE_FILE, "r") as f:
                        saved = json.load(f)
                    saved_added = {s.upper() for s in saved.get("added", [])}
                except Exception:
                    pass
            cur = hh.get_blacklist()
            if saved_added:
                cur = [s for s in cur if s.upper() not in saved_added]
                hh.set_blacklist(cur)
            hh.set_inverse(False)
            hh.set_active(False)
            try:
                if os.path.exists(STATE_FILE):
                    os.remove(STATE_FILE)
            except Exception:
                pass
            msg = "HidHide reset: hiding OFF, inverse OFF, %d blacklist entry(s) cleared." % len(saved_added)
            log(msg)
            return msg
        except Exception as e:
            msg = "HidHide reset warning: %s" % e
            log(msg)
            return msg


def replug_instances(instance_ids, log=print):
    """Opt-in software-replug of HID nodes (disable -> enable).
    Disabled by default because wired USB gamepads often drop out until physically replugged."""
    if sys.platform != "win32" or not instance_ids:
        return
    import time
    cm = _cfgmgr()
    try:
        with open(DISABLED_FILE, "w") as f:
            json.dump(list(instance_ids), f)
    except Exception:
        pass
    try:
        for inst in instance_ids:
            dn = wintypes.DWORD(0)
            if cm.CM_Locate_DevNodeW(ctypes.byref(dn), inst, 0) != 0:
                continue
            r = cm.CM_Disable_DevNode(dn.value, 0)
            if r != 0:
                log("PnP disable failed for %s (code %d; run as Administrator)" % (inst, r))
        time.sleep(0.35)
    finally:
        _enable_nodes(instance_ids)
        time.sleep(0.6)
        try:
            os.remove(DISABLED_FILE)
        except Exception:
            pass


class Hider:
    """Cloaks physical input HID devices from Steam/games while keeping our process whitelisted
    and leaving virtual HIDMaestro devices completely visible."""

    def __init__(self, vid_pid_pairs, log=print):
        self.vid_pid_pairs = [(v, p) for v, p in vid_pid_pairs if v or p]
        self.log = log
        self.added = []
        self.was_active = False
        self.was_inverse = False
        self._changed_inverse = False

    def start(self, replug=False):
        """Verify our exe is whitelisted and inverse mode is off, then blacklist physical HID nodes.
        Does NOT software-replug by default so wired USB controllers never drop out."""
        if sys.platform != "win32":
            return "HidHide unavailable on this OS"
        with _HidHideDevice() as hh:
            if not hh.available:
                msg = "HidHide driver not active yet (reboot once if just installed) - physical pads NOT hidden."
                self.log(msg)
                return msg
            try:
                self.was_active = hh.get_active()
                self.was_inverse = hh.get_inverse()
                self._changed_inverse = False
                if self.was_inverse:
                    hh.set_inverse(False)
                    self._changed_inverse = True

                nt_exe = _current_nt_image_path()
                extra_wl = []
                staged_broker = os.path.join(
                    os.environ.get("PROGRAMDATA", r"C:\ProgramData"),
                    "HIDFuser", "broker", "GipBroker.exe",
                )
                if len(staged_broker) >= 3 and staged_broker[1] == ":":
                    try:
                        vol_buf = ctypes.create_unicode_buffer(1024)
                        if ctypes.windll.kernel32.QueryDosDeviceW(staged_broker[:2], vol_buf, 1024):
                            extra_wl.append(vol_buf.value + staged_broker[2:])
                    except Exception:
                        pass
                if nt_exe:
                    wl = hh.get_whitelist()
                    changed_wl = False
                    for path_nt in [nt_exe] + extra_wl:
                        if path_nt and not any(x.upper() == path_nt.upper() for x in wl):
                            wl.append(path_nt)
                            changed_wl = True
                    if changed_wl:
                        hh.set_whitelist(wl)

                wl_check = {x.upper() for x in hh.get_whitelist()}
                inv_now = hh.get_inverse()
                if not nt_exe or nt_exe.upper() not in wl_check or inv_now:
                    if self._changed_inverse:
                        try:
                            hh.set_inverse(self.was_inverse)
                        except Exception:
                            pass
                        self._changed_inverse = False
                    msg = "HidHide skipped: could not verify HIDFuser.exe whitelist (leaving physical pad unhidden so it keeps working)"
                    self.log(msg)
                    return msg

                targets = physical_instances_for_vid_pids(self.vid_pid_pairs)
                if not targets:
                    if self._changed_inverse:
                        try:
                            hh.set_inverse(self.was_inverse)
                        except Exception:
                            pass
                        self._changed_inverse = False
                    msg = "HidHide: no matching physical HID nodes found to hide"
                    self.log(msg)
                    return msg

                bl = hh.get_blacklist()
                existing = {x.upper() for x in bl}
                for inst in targets:
                    if inst.upper() not in existing:
                        bl.append(inst)
                        existing.add(inst.upper())
                        self.added.append(inst)

                hh.set_blacklist(bl)
                hh.set_active(True)
                try:
                    with open(STATE_FILE, "w") as f:
                        json.dump({
                            "added": self.added,
                            "was_active": self.was_active,
                            "was_inverse": self.was_inverse,
                        }, f)
                except Exception:
                    pass

                ok_active = hh.get_active()
                got = {x.upper() for x in hh.get_blacklist()}
                hidden = [t for t in targets if t.upper() in got]
                if replug and hidden:
                    replug_instances(hidden, self.log)

                if ok_active and hidden:
                    msg = (
                        "HidHide: ACTIVE (%d/%d physical HID node(s) hidden) — "
                        "if Steam still shows 2 pads, unplug & replug physical pad once"
                        % (len(hidden), len(targets))
                    )
                else:
                    msg = "HidHide: %s (%d/%d physical HID node(s) hidden)" % (
                        "ACTIVE" if ok_active else "NOT ACTIVE", len(hidden), len(targets)
                    )
                self.log(msg)
                return msg
            except Exception as e:
                if self._changed_inverse:
                    try:
                        hh.set_inverse(self.was_inverse)
                    except Exception:
                        pass
                    self._changed_inverse = False
                msg = "HidHide warning: %s" % e
                self.log(msg)
                return msg

    def stop(self):
        if sys.platform != "win32":
            return
        try:
            with _HidHideDevice() as hh:
                if hh.available:
                    bl = hh.get_blacklist()
                    if self.added:
                        rm = {x.upper() for x in self.added}
                        bl = [x for x in bl if x.upper() not in rm]
                        hh.set_blacklist(bl)
                    if not bl and not self.was_active:
                        hh.set_active(False)
                    if not bl and self.was_inverse and self._changed_inverse:
                        hh.set_inverse(True)
        except Exception:
            pass
        self.added = []
        self._changed_inverse = False
        try:
            if os.path.exists(STATE_FILE):
                os.remove(STATE_FILE)
        except Exception:
            pass


class SoftwareHider:
    """Disables synthesized legacy XInput/HID child nodes (&IG_) via CM_Disable_DevNode
    once live Xbox GIP packets are confirmed flowing. Always records nodes in DISABLED_FILE
    first so crashes recover cleanly on next launch or via Reset HidHide."""

    def __init__(self, instance_ids, log=print):
        self.instance_ids = [s for s in (instance_ids or []) if "&IG_" in s.upper()]
        self.log = log
        self.disabled = []

    def start(self):
        if sys.platform != "win32" or not self.instance_ids:
            return (0, len(self.instance_ids))
        cm = _cfgmgr()
        try:
            with open(DISABLED_FILE, "w") as f:
                json.dump(list(self.instance_ids), f)
        except Exception:
            pass
        self.disabled = []
        for inst in self.instance_ids:
            dn = wintypes.DWORD(0)
            if cm.CM_Locate_DevNodeW(ctypes.byref(dn), inst, 0) != 0:
                continue
            r = cm.CM_Disable_DevNode(dn.value, 0)
            if r == 0:
                self.disabled.append(inst)
            else:
                self.log("Software hide failed for %s (code %d; run as Administrator)" % (inst, r))
        if not self.disabled:
            try:
                if os.path.exists(DISABLED_FILE):
                    os.remove(DISABLED_FILE)
            except Exception:
                pass
        return (len(self.disabled), len(self.instance_ids))

    def stop(self):
        if sys.platform != "win32":
            return
        ids = list(self.disabled or self.instance_ids)
        if ids:
            try:
                _enable_nodes(ids)
            except Exception:
                pass
        self.disabled = []
        try:
            if os.path.exists(DISABLED_FILE):
                os.remove(DISABLED_FILE)
        except Exception:
            pass
