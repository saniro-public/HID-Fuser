"""Bundled driver bootstrap: silently installs ViGEmBus + HidHide on launch (needs admin/UAC)
and hides the physical devices from other apps while the fuser runs."""
import ctypes, json, os, subprocess, sys

HH_DIR = r"C:\Program Files\Nefarius Software Solutions\HidHide\x64"
HH_CLI = os.path.join(HH_DIR, "HidHideCLI.exe")


def _res(name):
    base = getattr(sys, "_MEIPASS", os.path.join(os.path.dirname(__file__), ".."))
    return os.path.join(base, "drivers", name)


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin():
    """Re-run this program elevated (UAC prompt) and exit the current process."""
    if getattr(sys, "frozen", False):
        exe, args = sys.executable, " ".join('"%s"' % a for a in sys.argv[1:])
    else:
        exe, args = sys.executable, " ".join('"%s"' % a for a in sys.argv)
    ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, args, None, 1)
    sys.exit(0)


def _service_exists(name):
    return subprocess.run(["sc", "query", name], capture_output=True).returncode == 0


def _run(path):
    subprocess.run([path, "/qn", "/norestart"], check=False)


def ensure_drivers(log=print):
    need_vigem = not _service_exists("ViGEmBus")
    need_hh = not os.path.exists(HH_CLI)
    if not (need_vigem or need_hh):
        return False
    if not is_admin():
        relaunch_as_admin()
    if need_vigem:
        log("Installing ViGEmBus (bundled)...")
        _run(_res("ViGEmBus_Setup.exe"))
    if need_hh:
        log("Installing HidHide (bundled)...")
        _run(_res("HidHide_Setup.exe"))
    return need_hh  # HidHide may want a reboot before first use


def _cli(*args):
    return subprocess.run([HH_CLI, *args], capture_output=True, text=True)


class Hider:
    """Cloaks the physical devices (matched by name) from every app except ourselves."""
    def __init__(self, names, log=print):
        self.names, self.log, self.hidden = names, log, []

    def start(self):
        if not os.path.exists(HH_CLI):
            self.log("HidHide not available (reboot may be needed); devices not hidden")
            return
        try:
            exe = sys.executable
            _cli("--app-reg", exe)
            out = _cli("--dev-all").stdout
            for grp in json.loads(out):
                for d in grp.get("devices", []):
                    label = (grp.get("friendlyName", "") + " " + d.get("deviceInstancePath", "")).lower()
                    if any(n.lower() in label for n in self.names if n):
                        _cli("--dev-hide", d["deviceInstancePath"])
                        self.hidden.append(d["deviceInstancePath"])
            _cli("--cloak-on")
            self.log("Hidden %d device node(s)" % len(self.hidden))
        except Exception as e:
            self.log("HidHide setup failed: %s" % e)

    def stop(self):
        try:
            for p in self.hidden:
                _cli("--dev-unhide", p)
            if self.hidden:
                _cli("--cloak-off")
        except Exception:
            pass
        self.hidden = []
