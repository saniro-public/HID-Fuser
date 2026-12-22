# HID Fuser (Windows, Python)

Merges two controllers into one virtual controller that Steam Input / SDL games see:
buttons, sticks, triggers, paddles from device A + gyro from device B (e.g. Vader 5 Pro + nRF52840).

## Setup
1. (Source runs only) drivers are installed automatically from `drivers/` if present; the exe bundles them.
2. `pip install -r requirements.txt`
3. `python -m hidfuser list` – find device names. Edit `config.json` (see `hidfuser/config.py`).
4. `python -m hidfuser` (GUI with dropdowns) or `python -m hidfuser run -o ds4`.

## Important
- ViGEmBus and HidHide installers are bundled inside the exe and installed silently on first run (UAC prompt). Physical devices are hidden while the fuser runs and unhidden on Stop. Windows drivers cannot run without being installed; they stay installed afterwards.
- Output `ds4` = virtual DualShock 4 incl. gyro/accel (Steam Input gyro works). `x360` = no gyro.
- If the nRF52840 is not an SDL gamepad, set `gyro.raw_hid` (vid/pid/offset/units_to_rads) to parse its raw reports.
- Not supported yet: **DualSense Edge / Switch Pro outputs and Edge back buttons**. ViGEmBus can only emulate X360 and DS4, and DS4 has no paddle bits. Paddles are remapped via `paddle_map` to DS4 buttons Steam can bind (L3/R3, touchpad click). Real DualSense Edge emulation needs a custom virtual HID driver (VHF/UMDF); the `outputs.OUTPUTS` registry is where such a backend would plug in.
- Untested on hardware: written without access to a Windows machine/your devices.

## Build the .exe
Pushing to GitHub runs the `build-exe` workflow; download `HIDFuser.exe` from the Actions run artifacts. Locally on Windows: `pip install pyinstaller` then the pyinstaller command in `.github/workflows/build.yml`. ViGEmBus must still be installed.
