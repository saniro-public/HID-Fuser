# HID Fuser (Windows)

Simple, low-latency HID merger built for **Steam Input** and **SDL** games.
Fuses **buttons, sticks, triggers, and paddles/extra buttons from Device A** (e.g. **Flydigi Vader 5 Pro**) with **gyro / motion from Device B** (e.g. **nRF52840** / OpenPuck / external IMU) into a single virtual controller.

## Key Features

- **Capability-filtered GUI**: Detects connected controllers via **SDL3** (`v3.4.22`) + `hidapi`. Devices without buttons/sticks are omitted from the Pad dropdown, and devices without gyro are omitted from the Gyro dropdown.
- **Output as Either Fused Native HID**:
  - **Native (Pad)**: Clones/emulates the selected Pad's native HID identity (including native **Flydigi Vader 5 Pro `37D7:2401`** protocol with M1–M4, C/Z, LM/RM, Circle, or live HID descriptor extraction via `HMDeviceExtractor`), replacing **only** its gyro with the Gyro device.
  - **Native (Gyro)**: Clones/emulates the selected Gyro device's native HID identity (e.g. `SInput` / `OpenPuck`, `Switch Pro`, `DualSense`, or custom HID), replacing its buttons/sticks/triggers with the Pad device.
- **DualSense Edge, Switch Pro & 344 Emulated Outputs** (via [HIDMaestro](https://github.com/hifihedgehog/HIDMaestro) user-mode UMDF2 driver, bundled inside the `.exe` — no EV kernel driver or ViGEmBus install needed):
  - **DualSense Edge (`054C:0DF2`)**: Steam Input natively detects **both rear back paddles (`RB`/`LB`)**, **both front `Fn` buttons (`FR`/`FL`)**, Touchpad click, Mic Mute, and calibrated Gyro + Accelerometer.
  - **DualSense (`054C:0CE6`)**, **Nintendo Switch Pro Controller (`057E:2009`)**, **DualShock 4 v2 (`054C:09CC`)**, **SInput / OpenPuck (`2E8A:10C6`)**, **Flydigi Vader 5 Pro (`37D7:2401`)**, **Flydigi Vader 4 Pro**, **Xbox Elite Series 2**, **Xbox 360**, plus a searchable picker for all **344** HIDMaestro profiles.
- **Automatic Physical Device Cloaking**: Uses direct Win32 `\\.\HidHide` IOCTLs + SetupAPI hardware-ID filtering so Steam only sees the single fused controller—never hiding the virtual controller even when it shares the exact `VID:PID` of the physical device.
- **Rumble Passthrough & Live Preview**: Forwards rumble from the virtual controller back to the physical Pad and displays live button, stick, and gyro (deg/s) values in the GUI.

## Quick Start

1. Download and run `Test/HIDFuser.exe` (prompts for Administrator/UAC so it can deploy the user-mode virtual HID driver and cloak physical devices via HidHide).
2. Pick your **Buttons / Sticks / Paddles** device and **Gyro / Motion** device from the dropdowns.
3. Choose **Fused output as** — e.g. `DualSense Edge (PS5) [Gyro + Back Buttons + Fn]`, `Native (Pad)`, `Native (Gyro)`, or `Nintendo Switch Pro Controller [Gyro]`.
4. Click **Start Fusing**, then open **Steam → Settings → Controller**.

## CLI Usage (from source)

```bash
python -m hidfuser          # Launch GUI
python -m hidfuser list     # List detected physical controllers & capabilities
python -m hidfuser profiles # List all 346 available virtual HID output profiles
python -m hidfuser run -o dualsense-edge
python -m hidfuser run -o native_pad
```
