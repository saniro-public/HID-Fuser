using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using HIDMaestro;

namespace HmBridge;

public static unsafe class Exports
{
    private const int MODE_STANDARD = 0;
    private const int MODE_FLYDIGI_V2 = 1;
    private const int MODE_SINPUT = 2;
    private const int MODE_EXTRACTED = 3;
    private const int MODE_SONY = 4;

    // Extra Flydigi V2 button bits passed in extraButtons
    private const uint EXTRA_C      = 1u << 0;
    private const uint EXTRA_Z      = 1u << 1;
    private const uint EXTRA_LM     = 1u << 2;
    private const uint EXTRA_RM     = 1u << 3;
    private const uint EXTRA_CIRCLE = 1u << 4;

    // 32-byte unnumbered vendor HID descriptor (Usage Page 0xFFA0, Usage 0x01)
    private const string FLYDIGI_V2_DESC_HEX =
        "06A0FF0901A1010902150026FF007508952081020903150026FF00750895209102C0";

    private sealed class CtrlSlot
    {
        public required HMController Controller;
        public required HMProfile Profile;
        public required int Mode;
        public byte FlydigiDeviceId;
        public readonly byte[] RawBuf32 = new byte[32];
        public readonly byte[] RawBuf63 = new byte[63];
        public readonly object Sync = new();
        public long HoldInputUntilTicks;
        public volatile int RumbleDirty;
        public ushort RumbleLow;
        public ushort RumbleHigh;
        public ushort RumbleLeftTrig;
        public ushort RumbleRightTrig;
        public bool IsEdge;
        public bool SonyDirect;
        public readonly byte[] Sony = new byte[64];
        public byte SonySeq;
        public uint SonyCounter;
        public uint SonyLastTicks;
        public bool SonyHasTicks;
        public byte SonyTpId;
        public bool SonyTpWasDown;
        public readonly Stopwatch Clock = Stopwatch.StartNew();
        public long Frames;
        public long HostOutputs;
    }

    private static readonly object s_lock = new();
    private static HMContext? s_ctx;
    private static readonly Dictionary<int, CtrlSlot> s_slots = new();
    private static int s_nextHandle = 1;
    private static IntPtr s_lastErrorPtr;
    private static IntPtr s_profilesJsonPtr;
    private static IntPtr s_infoJsonPtr;

    private static void SetError(string msg)
    {
        if (s_lastErrorPtr != IntPtr.Zero)
        {
            Marshal.FreeCoTaskMem(s_lastErrorPtr);
            s_lastErrorPtr = IntPtr.Zero;
        }
        s_lastErrorPtr = Marshal.StringToCoTaskMemUTF8(msg);
    }

    private static IntPtr ReplaceUtf8Buf(ref IntPtr slot, string text)
    {
        if (slot != IntPtr.Zero)
        {
            Marshal.FreeCoTaskMem(slot);
            slot = IntPtr.Zero;
        }
        slot = Marshal.StringToCoTaskMemUTF8(text);
        return slot;
    }

    private static string ReadUtf8(byte* ptr)
    {
        if (ptr == null) return string.Empty;
        return Marshal.PtrToStringUTF8((IntPtr)ptr) ?? string.Empty;
    }

    private static void AppendJsonEscaped(StringBuilder sb, string? s)
    {
        sb.Append('"');
        if (!string.IsNullOrEmpty(s))
        {
            foreach (char c in s)
            {
                switch (c)
                {
                    case '"': sb.Append("\\\""); break;
                    case '\\': sb.Append("\\\\"); break;
                    case '\n': sb.Append("\\n"); break;
                    case '\r': sb.Append("\\r"); break;
                    case '\t': sb.Append("\\t"); break;
                    default:
                        if (c < 0x20) sb.Append($"\\u{(int)c:x4}");
                        else sb.Append(c);
                        break;
                }
            }
        }
        sb.Append('"');
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_last_error")]
    public static IntPtr LastError()
    {
        lock (s_lock)
        {
            if (s_lastErrorPtr == IntPtr.Zero)
                s_lastErrorPtr = Marshal.StringToCoTaskMemUTF8("");
            return s_lastErrorPtr;
        }
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_init")]
    public static int Init(int installDriver)
    {
        lock (s_lock)
        {
            try
            {
                try { HMOemNameOverride.RecoverOrphans(); } catch { }
                try { XboxGip.CleanupStaleService(); } catch { }
                if (s_ctx == null)
                {
                    s_ctx = new HMContext();
                    s_ctx.LoadDefaultProfiles();
                }
                if (installDriver != 0)
                {
                    try { HMContext.RemoveAllVirtualControllers(preserveInstall: true); } catch { }
                    s_ctx.InstallDriver();
                }
                return s_ctx.AllProfiles.Count;
            }
            catch (Exception ex)
            {
                SetError($"{ex.GetType().Name}: {ex.Message}");
                return -1;
            }
        }
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_list_profiles_json")]
    public static IntPtr ListProfilesJson()
    {
        lock (s_lock)
        {
            try
            {
                if (s_ctx == null)
                {
                    s_ctx = new HMContext();
                    s_ctx.LoadDefaultProfiles();
                }
                var sb = new StringBuilder(32768);
                sb.Append('[');
                bool first = true;
                void AddRow(string id, string name, string vendor, ushort vid, ushort pid, string conn, string type)
                {
                    if (!first) sb.Append(',');
                    first = false;
                    sb.Append("{\"id\":"); AppendJsonEscaped(sb, id);
                    sb.Append(",\"name\":"); AppendJsonEscaped(sb, name);
                    sb.Append(",\"vendor\":"); AppendJsonEscaped(sb, vendor);
                    sb.Append($",\"vid\":{vid},\"pid\":{pid}");
                    sb.Append(",\"connection\":"); AppendJsonEscaped(sb, conn);
                    sb.Append(",\"type\":"); AppendJsonEscaped(sb, type);
                    sb.Append('}');
                }

                AddRow("flydigi-vader-5-pro", "Flydigi Vader 5 Pro", "Flydigi", 0x37D7, 0x2401, "usb", "gamepad");
                AddRow("flydigi-apex-5", "Flydigi Apex 5", "Flydigi", 0x37D7, 0x2501, "usb", "gamepad");
                AddRow("dualsense-edge-usbip", "DualSense Edge USB (No Audio)", "Sony", 0x054C, 0x0DF2, "usb", "gamepad");
                AddRow("dualsense-usbip", "DualSense USB (No Audio)", "Sony", 0x054C, 0x0CE6, "usb", "gamepad");

                foreach (var p in s_ctx.AllProfiles)
                {
                    if (p.RequiresUsbipBackend && !IsSonyCompositeProfile(p.Id)) continue;
                    if (p.Type != "gamepad" && p.Type != "joystick") continue;
                    AddRow(p.Id, p.Name, p.Vendor, p.VendorId, p.ProductId, p.Connection, p.Type);
                }
                sb.Append(']');
                return ReplaceUtf8Buf(ref s_profilesJsonPtr, sb.ToString());
            }
            catch (Exception ex)
            {
                SetError($"{ex.GetType().Name}: {ex.Message}");
                return IntPtr.Zero;
            }
        }
    }

    private static HMProfile BuildFlydigiV2Profile(string id, string name, ushort pid)
    {
        return new HMProfileBuilder()
            .Id(id)
            .Name(name)
            .Vendor("Flydigi")
            .Vid(0x37D7)
            .Pid(pid)
            .ProductString(name)
            .ManufacturerString("Flydigi")
            .Type("gamepad")
            .Connection("usb")
            .DescriptorHex(FLYDIGI_V2_DESC_HEX)
            .InputReportSize(32)
            .Build();
    }

    private static byte FlydigiChecksum(ReadOnlySpan<byte> pkt)
    {
        int sum = 0;
        for (int i = 2; i < 31; i++) sum += pkt[i];
        return (byte)(sum & 0xFF);
    }

    private static void HandleFlydigiOutput(CtrlSlot slot, HMOutputPacket packet)
    {
        if (packet.Source != HMOutputSource.HidOutput) return;
        var span = packet.Data.Span;
        // Reconstruct raw packet: [ReportId, ..Data]
        Span<byte> raw = stackalloc byte[Math.Min(64, 1 + span.Length)];
        raw[0] = packet.ReportId;
        span.Slice(0, raw.Length - 1).CopyTo(raw.Slice(1));

        int off = -1;
        if (raw.Length >= 3 && raw[0] == 0x5A && raw[1] == 0xA5) off = 0;
        else if (raw.Length >= 4 && raw[1] == 0x5A && raw[2] == 0xA5) off = 1;
        if (off < 0) return;

        byte cmd = raw[off + 2];
        if (cmd == 0x12) // FLYDIGI_V2_HAPTIC_COMMAND
        {
            if (raw.Length >= off + 8)
            {
                slot.RumbleLow       = (ushort)(raw[off + 4] * 257);
                slot.RumbleHigh      = (ushort)(raw[off + 5] * 257);
                slot.RumbleLeftTrig  = (ushort)(raw[off + 6] * 257);
                slot.RumbleRightTrig = (ushort)(raw[off + 7] * 257);
                slot.RumbleDirty = 1;
            }
            return;
        }

        byte[]? reply = null;
        if (cmd == 0x07) // CHECK_ARCHITECTURE
        {
            reply = new byte[32];
            reply[0] = 0x5A; reply[1] = 0xA5; reply[2] = 0x07;
            reply[3] = 1;    // new architecture = true
            reply[4] = 0;
            reply[31] = FlydigiChecksum(reply);
        }
        else if (cmd == 0x01) // GET_INFO
        {
            reply = new byte[32];
            reply[0] = 0x5A; reply[1] = 0xA5; reply[2] = 0x01;
            reply[5] = slot.FlydigiDeviceId; // 130 = Flydigi Vader 5 Pro, 128 = Apex 5
            reply[6] = 0;    // wired
            reply[11] = 0x25; // charged 100%
            reply[15] = 0x28; // firmware 0x7228 (>= 0x7141 minimum)
            reply[16] = 0x72;
            reply[31] = FlydigiChecksum(reply);
        }
        else if (cmd == 0x10 || cmd == 0x11) // GET_STATUS / SET_STATUS
        {
            reply = new byte[32];
            reply[0] = 0x5A; reply[1] = 0xA5; reply[2] = 0x10;
            reply[9] = 1;    // available for 3rd-party takeover = true
            reply[31] = FlydigiChecksum(reply);
        }
        else if (cmd == 0x1C) // ACQUIRE_CONTROLLER
        {
            reply = new byte[32];
            reply[0] = 0x5A; reply[1] = 0xA5; reply[2] = 0x1C;
            reply[3] = 1;
            reply[31] = FlydigiChecksum(reply);
        }

        if (reply != null)
        {
            lock (slot.Sync)
            {
                // Hold regular 5A A5 EF state packets briefly so SDL's GetReply()
                // reads the command response immediately without overwrite.
                slot.HoldInputUntilTicks = Stopwatch.GetTimestamp() + (Stopwatch.Frequency * 20) / 1000;
                try { slot.Controller.SubmitRawReport(reply); } catch { }
            }
        }
    }

    private static void AttachOutputHandlers(CtrlSlot slot)
    {
        if (slot.Mode == MODE_FLYDIGI_V2)
        {
            slot.Controller.OutputReceived += (_, pkt) => HandleFlydigiOutput(slot, pkt);
            return;
        }

        slot.Controller.OutputReceived += (_, pkt) =>
        {
            Interlocked.Increment(ref slot.HostOutputs);
            if (slot.Mode == MODE_SONY && pkt.Source == HMOutputSource.HidOutput
                && ParseSonyOutputRumble(pkt.ReportId, pkt.Data.Span, out ushort rh, out ushort rl))
            {
                slot.RumbleHigh = rh;
                slot.RumbleLow  = rl;
                slot.RumbleDirty = 1;
            }
            if (pkt.Source == HMOutputSource.XInput && pkt.Data.Length >= 4)
            {
                var d = pkt.Data.Span;
                slot.RumbleLow  = (ushort)(d[2] * 257);
                slot.RumbleHigh = (ushort)(d[3] * 257);
                slot.RumbleDirty = 1;
            }
        };

        slot.Controller.OutputDecoded += (_, e) =>
        {
            bool any = false;
            if (e.Fields.TryGetValue("leftMotor", out var lm) && lm is byte lb)
            {
                slot.RumbleLow = (ushort)(lb * 257);
                any = true;
            }
            if (e.Fields.TryGetValue("rightMotor", out var rm) && rm is byte rb)
            {
                slot.RumbleHigh = (ushort)(rb * 257);
                any = true;
            }
            if (any) slot.RumbleDirty = 1;
        };
    }

    private static bool IsSonyEdgeProfile(string id) =>
        string.Equals(id, "dualsense-edge", StringComparison.OrdinalIgnoreCase) ||
        string.Equals(id, "dualsense-edge-composite", StringComparison.OrdinalIgnoreCase) ||
        string.Equals(id, "dualsense-edge-usbip", StringComparison.OrdinalIgnoreCase);

    private static bool IsSonyCompositeProfile(string id) =>
        string.Equals(id, "dualsense-edge-composite", StringComparison.OrdinalIgnoreCase) ||
        string.Equals(id, "dualsense-composite", StringComparison.OrdinalIgnoreCase);

    private static int ModeForProfile(string id) =>
        (IsSonyEdgeProfile(id) ||
         string.Equals(id, "dualsense", StringComparison.OrdinalIgnoreCase) ||
         string.Equals(id, "dualsense-composite", StringComparison.OrdinalIgnoreCase) ||
         string.Equals(id, "dualsense-usbip", StringComparison.OrdinalIgnoreCase)) ? MODE_SONY : MODE_STANDARD;

    // HIDMaestro's driver strips the Report ID byte into pkt.ReportId before publishing pkt.Data,
    // so payload[0] is valid_flag0, payload[2] is rightMotor, and payload[3] is leftMotor.
    private static bool ParseSonyOutputRumble(byte reportId, ReadOnlySpan<byte> payload, out ushort rumbleHigh, out ushort rumbleLow)
    {
        rumbleHigh = 0;
        rumbleLow = 0;
        if (reportId != 0x02 || payload.Length < 4)
            return false;
        if ((payload[0] & 0x03) == 0)
            return false;
        rumbleHigh = (ushort)(payload[2] * 257);
        rumbleLow  = (ushort)(payload[3] * 257);
        return true;
    }

    // Rebuild Sony profiles without catalog `stream` so HIDMaestro does not spawn HMIdleFrames,
    // which would repeat raw SubmitSony frames verbatim with duplicate SensorTimestamp ticks.
    private static HMProfile BuildSonyDirectProfile(HMProfile src)
    {
        bool isEdge = string.Equals(src.Id, "dualsense-edge", StringComparison.OrdinalIgnoreCase);
        var b = new HMProfileBuilder()
            .Id(src.Id)
            .Name(src.Name)
            .Vendor(src.Vendor)
            .Vid(src.VendorId)
            .Pid(src.ProductId)
            .ProductString(src.ProductString)
            .ManufacturerString(src.ManufacturerString)
            .Type(src.Type)
            .Connection(src.Connection)
            .InputReportSize(src.InputReportSize > 0 ? src.InputReportSize : 64)
            .HidVersionNumber(0x0100)
            .TriggerButtons(new[] { 6, 7 })
            .DeviceModelFrom(isEdge ? "sony-dualsense-edge" : "sony-dualsense");
        if (!string.IsNullOrEmpty(src.DescriptorHex))
            b.DescriptorHex(src.DescriptorHex);
        if (src.ButtonMap != null)
            b.ButtonMap(src.ButtonMap);
        if (src.AxisMap != null)
            b.AxisMap(src.AxisMap);
        return b.Build();
    }

    private static int RegisterSlot(HMProfile profile, int mode, byte flydigiDeviceId = 130, HMBackend backend = HMBackend.Auto)
    {
        if (s_slots.Count == 0)
        {
            try { HMContext.RemoveAllVirtualControllers(preserveInstall: true); } catch { }
        }
        bool useUsbip = backend == HMBackend.Usbip || profile.RequiresUsbipBackend;
        bool sonyDirect = false;
        if (mode == MODE_SONY && !useUsbip)
        {
            try
            {
                profile = BuildSonyDirectProfile(profile);
                sonyDirect = true;
            }
            catch (Exception ex)
            {
                SetError($"BuildSonyDirectProfile fallback: {ex.GetType().Name}: {ex.Message}");
            }
        }
        var ctrl = backend == HMBackend.Auto
            ? s_ctx!.CreateController(profile)
            : s_ctx!.CreateController(profile, null, backend);
        var slot = new CtrlSlot
        {
            Controller = ctrl,
            Profile = profile,
            Mode = mode,
            FlydigiDeviceId = flydigiDeviceId,
        };
        slot.IsEdge = IsSonyEdgeProfile(profile.Id);
        slot.SonyDirect = sonyDirect;
        AttachOutputHandlers(slot);
        if (mode == MODE_SONY)
        {
            // SDL/Steam probe the device with a 16 ms read on arrival to detect 64-byte USB mode.
            try { lock (slot.Sync) SubmitSony(slot, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1.0f, 0); } catch { }
        }
        int h = s_nextHandle++;
        s_slots[h] = slot;
        return h;
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_create_profile")]
    public static int CreateProfile(byte* idUtf8)
    {
        lock (s_lock)
        {
            try
            {
                if (s_ctx == null)
                {
                    SetError("hm_init must be called first");
                    return -1;
                }
                string id = ReadUtf8(idUtf8).Trim();
                if (string.Equals(id, "flydigi-vader-5-pro", StringComparison.OrdinalIgnoreCase))
                {
                    var p = BuildFlydigiV2Profile("flydigi-vader-5-pro", "Flydigi Vader 5 Pro", 0x2401);
                    return RegisterSlot(p, MODE_FLYDIGI_V2, 130);
                }
                if (string.Equals(id, "flydigi-apex-5", StringComparison.OrdinalIgnoreCase))
                {
                    var p = BuildFlydigiV2Profile("flydigi-apex-5", "Flydigi Apex 5", 0x2501);
                    return RegisterSlot(p, MODE_FLYDIGI_V2, 128);
                }
                if (string.Equals(id, "dualsense-edge-usbip", StringComparison.OrdinalIgnoreCase))
                {
                    var p = s_ctx.GetProfile("dualsense-edge");
                    if (p == null) { SetError("Profile 'dualsense-edge' not found"); return -1; }
                    return RegisterSlot(p, MODE_SONY, backend: HMBackend.Usbip);
                }
                if (string.Equals(id, "dualsense-usbip", StringComparison.OrdinalIgnoreCase))
                {
                    var p = s_ctx.GetProfile("dualsense");
                    if (p == null) { SetError("Profile 'dualsense' not found"); return -1; }
                    return RegisterSlot(p, MODE_SONY, backend: HMBackend.Usbip);
                }

                var prof = s_ctx.GetProfile(id);
                if (prof == null)
                {
                    SetError($"Unknown HIDMaestro profile '{id}'");
                    return -1;
                }
                int mode = string.Equals(prof.Id, "sinput", StringComparison.OrdinalIgnoreCase)
                    ? MODE_SINPUT
                    : ModeForProfile(prof.Id);
                return RegisterSlot(prof, mode);
            }
            catch (Exception ex)
            {
                SetError($"{ex.GetType().Name}: {ex.Message}");
                return -1;
            }
        }
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_create_native_clone")]
    public static int CreateNativeClone(ushort vid, ushort pid, byte* preferredNameUtf8)
    {
        lock (s_lock)
        {
            try
            {
                if (s_ctx == null)
                {
                    SetError("hm_init must be called first");
                    return -1;
                }
                string prefName = ReadUtf8(preferredNameUtf8);

                // 1. Flydigi stock V2 vendor protocol ONLY if the live device really is vendor-only (0xFFA0).
                //    Modified firmware that exposes a native HID gamepad is cloned from its real descriptor.
                bool liveStandardPad = false;
                try
                {
                    foreach (var d in HMDeviceExtractor.ListDevices())
                    {
                        if (d.VendorId != vid || d.ProductId != pid) continue;
                        if (d.DevicePath.Contains("hidmaestro", StringComparison.OrdinalIgnoreCase)) continue;
                        if (d.TopLevelUsagePage == 0x01 && (d.TopLevelUsage == 0x04 || d.TopLevelUsage == 0x05)) liveStandardPad = true;
                    }
                }
                catch { }
                bool useFlydigiStock = !liveStandardPad;
                if (useFlydigiStock && vid == 0x37D7 && pid == 0x2401)
                {
                    var p = BuildFlydigiV2Profile("flydigi-vader-5-pro",
                        string.IsNullOrWhiteSpace(prefName) ? "Flydigi Vader 5 Pro" : prefName, 0x2401);
                    return RegisterSlot(p, MODE_FLYDIGI_V2, 130);
                }
                if (useFlydigiStock && vid == 0x37D7 && (pid == 0x2501 || pid == 0x2502))
                {
                    byte devId = pid == 0x2502 ? (byte)133 : (byte)128;
                    var p = BuildFlydigiV2Profile("flydigi-apex-v2",
                        string.IsNullOrWhiteSpace(prefName) ? "Flydigi Apex 5" : prefName, pid);
                    return RegisterSlot(p, MODE_FLYDIGI_V2, devId);
                }
                bool skipCatalog = liveStandardPad && vid == 0x37D7;

                // 2. SInput (OpenPuck / nRF52840 SInput firmware)
                if (vid == 0x2E8A && pid == 0x10C6)
                {
                    var sp = s_ctx.GetProfile("sinput");
                    if (sp != null) return RegisterSlot(sp, MODE_SINPUT);
                }

                // 3. Curated catalog match by VID:PID (prefer USB non-composite gamepad profile)
                HMProfile? bestCatalog = null;
                int bestScore = -1;
                foreach (var p in s_ctx.AllProfiles)
                {
                    if (p.RequiresUsbipBackend) continue;
                    if (p.VendorId != vid || p.ProductId != pid) continue;
                    int score = 10;
                    if (p.Type == "gamepad") score += 20;
                    if (string.Equals(p.Connection, "usb", StringComparison.OrdinalIgnoreCase)) score += 10;
                    if (!p.Id.EndsWith("-full", StringComparison.OrdinalIgnoreCase)) score += 5;
                    if (!string.IsNullOrEmpty(prefName) &&
                        p.Name.Contains(prefName, StringComparison.OrdinalIgnoreCase)) score += 15;
                    if (score > bestScore)
                    {
                        bestScore = score;
                        bestCatalog = p;
                    }
                }
                if (bestCatalog != null && !skipCatalog)
                {
                    int mode = string.Equals(bestCatalog.Id, "sinput", StringComparison.OrdinalIgnoreCase)
                        ? MODE_SINPUT : ModeForProfile(bestCatalog.Id);
                    return RegisterSlot(bestCatalog, mode);
                }

                // 4. Live hardware extraction via HMDeviceExtractor
                var live = HMDeviceExtractor.ListDevices();
                HMHidDeviceInfo? bestDev = null;
                int bestDevScore = -1;
                foreach (var d in live)
                {
                    if (d.VendorId != vid || d.ProductId != pid) continue;
                    if (d.SerialNumberString != null &&
                        d.SerialNumberString.StartsWith("HM-CTL-", StringComparison.OrdinalIgnoreCase))
                        continue;
                    if (d.DevicePath.Contains("hidmaestro", StringComparison.OrdinalIgnoreCase))
                        continue;

                    int score = d.InputReportByteLength;
                    if (d.TopLevelUsagePage == 0x01 && d.TopLevelUsage == 0x05) score += 10000; // Gamepad
                    else if (d.TopLevelUsagePage == 0x01 && d.TopLevelUsage == 0x04) score += 8000; // Joystick
                    else if (d.TopLevelUsagePage == 0x01 && d.TopLevelUsage == 0x08) score += 6000; // Multi-axis
                    else if (d.TopLevelUsagePage >= 0xFF00) score += 2000; // Vendor HID
                    if (score > bestDevScore)
                    {
                        bestDevScore = score;
                        bestDev = d;
                    }
                }

                if (bestDev == null)
                {
                    SetError($"Physical HID {vid:X4}:{pid:X4} not found for descriptor extraction");
                    return -1;
                }

                var extracted = HMDeviceExtractor.Extract(bestDev);
                return RegisterSlot(extracted, MODE_EXTRACTED);
            }
            catch (Exception ex)
            {
                SetError($"{ex.GetType().Name}: {ex.Message}");
                return -1;
            }
        }
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_get_controller_info")]
    public static IntPtr GetControllerInfo(int handle)
    {
        lock (s_lock)
        {
            if (!s_slots.TryGetValue(handle, out var slot))
                return IntPtr.Zero;
            var p = slot.Profile;
            string modeStr = slot.Mode switch
            {
                MODE_FLYDIGI_V2 => "flydigi-v2",
                MODE_SINPUT     => "sinput",
                MODE_EXTRACTED  => "extracted-native",
                MODE_SONY       => "sony-ds5-usb",
                _               => "catalog-profile",
            };
            var sb = new StringBuilder(256);
            sb.Append("{\"id\":"); AppendJsonEscaped(sb, p.Id);
            sb.Append(",\"name\":"); AppendJsonEscaped(sb, p.Name);
            sb.Append($",\"vid\":{p.VendorId},\"pid\":{p.ProductId}");
            sb.Append(",\"mode\":"); AppendJsonEscaped(sb, modeStr);
            sb.Append($",\"inputReportSize\":{p.InputReportSize}");
            sb.Append($",\"frames\":{Interlocked.Read(ref slot.Frames)}");
            sb.Append($",\"hostOutputs\":{Interlocked.Read(ref slot.HostOutputs)}");
            string backendStr = slot.Controller.Backend == HMBackend.Usbip ? "usbip" : "umdf2";
            sb.Append(",\"backend\":"); AppendJsonEscaped(sb, backendStr);
            sb.Append($",\"sonyDirect\":{(slot.SonyDirect ? "true" : "false")}");
            sb.Append("}");
            return ReplaceUtf8Buf(ref s_infoJsonPtr, sb.ToString());
        }
    }

    private static short Clamp16(float v)
    {
        if (float.IsNaN(v)) return 0;
        if (v >= 32767.0f) return 32767;
        if (v <= -32768.0f) return -32768;
        return (short)MathF.Round(v);
    }

    private static byte ClampU8(float v)
    {
        if (float.IsNaN(v) || v <= 0.0f) return 0;
        if (v >= 255.0f) return 255;
        return (byte)MathF.Round(v);
    }

    private static void WriteI16Le(Span<byte> buf, int offset, short val)
    {
        buf[offset] = (byte)(val & 0xFF);
        buf[offset + 1] = (byte)((val >> 8) & 0xFF);
    }

    private static void WriteU32Le(Span<byte> buf, int offset, uint val)
    {
        buf[offset] = (byte)(val & 0xFF);
        buf[offset + 1] = (byte)((val >> 8) & 0xFF);
        buf[offset + 2] = (byte)((val >> 16) & 0xFF);
        buf[offset + 3] = (byte)((val >> 24) & 0xFF);
    }

    private static void SubmitFlydigiV2(
        CtrlSlot slot, HMButton btn, uint extra, HMHat hat,
        float lx, float ly, float rx, float ry, float lt, float rt,
        float gyroRadX, float gyroRadY, float gyroRadZ,
        float accelMps2X, float accelMps2Y, float accelMps2Z)
    {
        lock (slot.Sync)
        {
            if (Stopwatch.GetTimestamp() < slot.HoldInputUntilTicks)
                return;

            var d = slot.RawBuf32;
            Array.Clear(d, 0, d.Length);
            d[0] = 0x5A;
            d[1] = 0xA5;
            d[2] = 0xEF;

            WriteI16Le(d, 3, Clamp16(lx * 32767.0f));
            WriteI16Le(d, 5, Clamp16(ly * 32767.0f)); // SDL negates data[5..6], so +32767 = up (-32767 in SDL)
            WriteI16Le(d, 7, Clamp16(rx * 32767.0f));
            WriteI16Le(d, 9, Clamp16(ry * 32767.0f));

            byte dpadBits = hat switch
            {
                HMHat.North     => 0x01,
                HMHat.NorthEast => 0x03,
                HMHat.East      => 0x02,
                HMHat.SouthEast => 0x06,
                HMHat.South     => 0x04,
                HMHat.SouthWest => 0x0C,
                HMHat.West      => 0x08,
                HMHat.NorthWest => 0x09,
                _               => 0x00,
            };
            byte b11 = dpadBits;
            if ((btn & HMButton.A) != 0)    b11 |= 0x10;
            if ((btn & HMButton.B) != 0)    b11 |= 0x20;
            if ((btn & HMButton.Back) != 0) b11 |= 0x40;
            if ((btn & HMButton.X) != 0)    b11 |= 0x80;
            d[11] = b11;

            byte b12 = 0;
            if ((btn & HMButton.Y) != 0)           b12 |= 0x01;
            if ((btn & HMButton.Start) != 0)       b12 |= 0x02;
            if ((btn & HMButton.LeftBumper) != 0)  b12 |= 0x04;
            if ((btn & HMButton.RightBumper) != 0) b12 |= 0x08;
            if ((btn & HMButton.LeftStick) != 0)   b12 |= 0x40;
            if ((btn & HMButton.RightStick) != 0)  b12 |= 0x80;
            d[12] = b12;

            byte b13 = 0;
            if ((extra & EXTRA_C) != 0)             b13 |= 0x01;
            if ((extra & EXTRA_Z) != 0)             b13 |= 0x02;
            if ((btn & HMButton.RightPaddle) != 0)  b13 |= 0x04; // M1
            if ((btn & HMButton.LeftPaddle) != 0)   b13 |= 0x08; // M2
            if ((btn & HMButton.RightPaddle2) != 0) b13 |= 0x10; // M3
            if ((btn & HMButton.LeftPaddle2) != 0)  b13 |= 0x20; // M4
            if ((extra & EXTRA_LM) != 0)            b13 |= 0x40;
            if ((extra & EXTRA_RM) != 0)            b13 |= 0x80;
            d[13] = b13;

            byte b14 = 0;
            if ((extra & EXTRA_CIRCLE) != 0 || (btn & HMButton.Misc1) != 0) b14 |= 0x01;
            if ((btn & HMButton.Guide) != 0) b14 |= 0x08;
            d[14] = b14;

            d[15] = ClampU8(lt * 255.0f);
            d[16] = ClampU8(rt * 255.0f);

            const float MaxRad = 2000.0f * (MathF.PI / 180.0f);
            WriteI16Le(d, 17, Clamp16((gyroRadX / MaxRad) * 32767.0f));
            WriteI16Le(d, 19, Clamp16((-gyroRadZ / MaxRad) * 32767.0f));
            WriteI16Le(d, 21, Clamp16((gyroRadY / MaxRad) * 32767.0f));

            const float AccScale = 9.80665f / 4096.0f;
            WriteI16Le(d, 23, Clamp16(accelMps2X / AccScale));
            WriteI16Le(d, 25, Clamp16(-accelMps2Z / AccScale));
            WriteI16Le(d, 27, Clamp16(accelMps2Y / AccScale));

            d[31] = FlydigiChecksum(d);
            slot.Controller.SubmitRawReport(d);
            Interlocked.Increment(ref slot.Frames);
        }
    }

    private static void SubmitSInput(
        CtrlSlot slot, HMButton btn, uint extra, HMHat hat,
        float lx, float ly, float rx, float ry, float lt, float rt,
        float gyroDpsX, float gyroDpsY, float gyroDpsZ,
        float accelGX, float accelGY, float accelGZ, uint timestampUs)
    {
        lock (slot.Sync)
        {
            var d = slot.RawBuf63;
            Array.Clear(d, 0, d.Length);
            // Plugged / charged power state (bytes 1..2 on wire -> d[0..1])
            d[0] = 3;   // charged
            d[1] = 100; // 100%

            byte b0 = 0;
            if ((btn & HMButton.B) != 0) b0 |= 0x01; // East
            if ((btn & HMButton.A) != 0) b0 |= 0x02; // South
            if ((btn & HMButton.Y) != 0) b0 |= 0x04; // North
            if ((btn & HMButton.X) != 0) b0 |= 0x08; // West
            if (hat is HMHat.North or HMHat.NorthEast or HMHat.NorthWest) b0 |= 0x10;
            if (hat is HMHat.South or HMHat.SouthEast or HMHat.SouthWest) b0 |= 0x20;
            if (hat is HMHat.West  or HMHat.NorthWest or HMHat.SouthWest) b0 |= 0x40;
            if (hat is HMHat.East  or HMHat.NorthEast or HMHat.SouthEast) b0 |= 0x80;
            d[2] = b0;

            byte b1 = 0;
            if ((btn & HMButton.LeftStick) != 0)   b1 |= 0x01;
            if ((btn & HMButton.RightStick) != 0)  b1 |= 0x02;
            if ((btn & HMButton.LeftBumper) != 0)  b1 |= 0x04;
            if ((btn & HMButton.RightBumper) != 0) b1 |= 0x08;
            if (lt > 0.5f)                         b1 |= 0x10;
            if (rt > 0.5f)                         b1 |= 0x20;
            if ((btn & HMButton.LeftPaddle) != 0)  b1 |= 0x40;
            if ((btn & HMButton.RightPaddle) != 0) b1 |= 0x80;
            d[3] = b1;

            byte b2 = 0;
            if ((btn & HMButton.Start) != 0)        b2 |= 0x01;
            if ((btn & HMButton.Back) != 0)         b2 |= 0x02;
            if ((btn & HMButton.Guide) != 0)        b2 |= 0x04;
            if ((btn & HMButton.Misc1) != 0)        b2 |= 0x08;
            if ((btn & HMButton.LeftPaddle2) != 0)  b2 |= 0x10;
            if ((btn & HMButton.RightPaddle2) != 0) b2 |= 0x20;
            if ((btn & HMButton.Touchpad) != 0)     b2 |= 0x40;
            d[4] = b2;

            byte b3 = 0;
            if ((extra & EXTRA_C) != 0)  b3 |= 0x02;
            if ((extra & EXTRA_Z) != 0)  b3 |= 0x04;
            if ((extra & EXTRA_LM) != 0) b3 |= 0x08;
            d[5] = b3;

            WriteI16Le(d, 6,  Clamp16(lx * 32767.0f));
            WriteI16Le(d, 8,  Clamp16(-ly * 32767.0f));
            WriteI16Le(d, 10, Clamp16(rx * 32767.0f));
            WriteI16Le(d, 12, Clamp16(-ry * 32767.0f));
            WriteI16Le(d, 14, Clamp16(lt * 65535.0f - 32768.0f));
            WriteI16Le(d, 16, Clamp16(rt * 65535.0f - 32768.0f));
            WriteU32Le(d, 18, timestampUs);

            WriteI16Le(d, 22, Clamp16((-accelGX / 8.0f) * 32767.0f));
            WriteI16Le(d, 24, Clamp16((-accelGZ / 8.0f) * 32767.0f));
            WriteI16Le(d, 26, Clamp16((accelGY / 8.0f) * 32767.0f));
            WriteI16Le(d, 28, Clamp16((-gyroDpsX / 2000.0f) * 32767.0f));
            WriteI16Le(d, 30, Clamp16((-gyroDpsZ / 2000.0f) * 32767.0f));
            WriteI16Le(d, 32, Clamp16((gyroDpsY / 2000.0f) * 32767.0f));

            slot.Controller.SubmitRawReport(d);
            Interlocked.Increment(ref slot.Frames);
        }
    }

    private static void PutI16(byte[] r, int o, short v) { r[o] = (byte)v; r[o + 1] = (byte)(v >> 8); }
    private static void PutU32(byte[] r, int o, uint v)
    {
        r[o] = (byte)v; r[o + 1] = (byte)(v >> 8); r[o + 2] = (byte)(v >> 16); r[o + 3] = (byte)(v >> 24);
    }

    private static byte Axis8(float v, bool invert)
    {
        if (invert) v = -v;
        return (byte)Math.Clamp((int)MathF.Round((v + 1.0f) * 127.5f), 0, 255);
    }

    // Pure 64-bit integer conversion to Sony's 3 MHz wrapping 32-bit sensor clock.
    // Avoids unchecked((uint)(double)) saturation in .NET 9/10 NativeAOT after 23m 51.655s
    // and enforces strict forward progression across sub-tick calls and 32-bit wrap.
    private static uint ComputeSonyTicks(ulong elapsedTicks, ulong freq, ref uint lastTicks, ref bool hasTicks)
    {
        if (freq == 0) freq = 1;
        ulong totalTicks = (elapsedTicks / freq) * 3_000_000UL
                         + ((elapsedTicks % freq) * 3_000_000UL) / freq;
        uint ticks = unchecked((uint)totalTicks);
        if (hasTicks && unchecked((int)(ticks - lastTicks)) <= 0)
            ticks = unchecked(lastTicks + 1u);
        lastTicks = ticks;
        hasTicks = true;
        return ticks;
    }

    // Steam Input DualSense Edge layout maps bit 0x10/0x20 (Left/Right Fn) to L4/R4
    // and bit 0x40/0x80 (Left/Right Back Paddle) to L5/R5.
    private static byte EncodeSonyEdgeExtraBits(uint m)
    {
        byte b = 0;
        if ((m & (1u << 14)) != 0) b |= 0x10; // lp1 (L4) -> Edge Left Fn  (Steam L4)
        if ((m & (1u << 13)) != 0) b |= 0x20; // rp1 (R4) -> Edge Right Fn (Steam R4)
        if ((m & (1u << 17)) != 0) b |= 0x40; // lp2 (L5) -> Edge Left Paddle  (Steam L5)
        if ((m & (1u << 16)) != 0) b |= 0x80; // rp2 (R5) -> Edge Right Paddle (Steam R5)
        return b;
    }

    // On DualSense Edge (0x0DF2), bytes 49..52 carry activeProfile (0x80 = normal mode)
    // and trigger/stick-module status (0x00, 0x00, 0x00); writing a spinning counter there
    // corrupts activeProfile and raises stick-module-lost flags on native readers.
    private static void FillSonyTrailer(byte[] r, bool isEdge, uint ticks)
    {
        if (isEdge)
        {
            r[49] = 0x80;
            r[50] = 0x00;
            r[51] = 0x00;
            r[52] = 0x00;
        }
        else
        {
            PutU32(r, 49, unchecked(ticks + 6000u));
        }
        r[53] = 0x2A; // battery 100%, state Full
        r[54] = 0x18; // USB data + power present
    }

    // Builds a hardware-faithful 64-byte DualSense (Edge) USB input report 0x01 and submits it
    // through the extended-report path (no inputDefaults clobbering).
    private static void SubmitSony(CtrlSlot s, uint m, byte hat,
        float lx, float ly, float rx, float ry, float lt, float rt,
        float dpsX, float dpsY, float dpsZ, float gX, float gY, float gZ)
    {
        var r = s.Sony;
        Array.Clear(r, 0, r.Length);
        r[0] = 0x01;
        r[1] = Axis8(lx, false);
        r[2] = Axis8(ly, true);
        r[3] = Axis8(rx, false);
        r[4] = Axis8(ry, true);
        byte lt8 = ClampU8(lt * 255.0f), rt8 = ClampU8(rt * 255.0f);
        r[5] = lt8; r[6] = rt8;
        r[7] = unchecked(s.SonySeq++);

        byte h = hat == 0 || hat > 8 ? (byte)8 : (byte)(hat - 1);
        byte b8 = h;
        if ((m & (1u << 2)) != 0) b8 |= 0x10; // X  -> Square
        if ((m & (1u << 0)) != 0) b8 |= 0x20; // A  -> Cross
        if ((m & (1u << 1)) != 0) b8 |= 0x40; // B  -> Circle
        if ((m & (1u << 3)) != 0) b8 |= 0x80; // Y  -> Triangle
        r[8] = b8;

        byte b9 = 0;
        if ((m & (1u << 4)) != 0) b9 |= 0x01;  // L1
        if ((m & (1u << 5)) != 0) b9 |= 0x02;  // R1
        if (lt8 > 0) b9 |= 0x04;
        if (rt8 > 0) b9 |= 0x08;
        if ((m & (1u << 6)) != 0) b9 |= 0x10;  // Create (Back)
        if ((m & (1u << 7)) != 0) b9 |= 0x20;  // Options (Start)
        if ((m & (1u << 8)) != 0) b9 |= 0x40;  // L3
        if ((m & (1u << 9)) != 0) b9 |= 0x80;  // R3
        r[9] = b9;

        bool tp = (m & (1u << 11)) != 0;
        byte b10 = 0;
        if ((m & (1u << 10)) != 0) b10 |= 0x01; // PS
        if (tp) b10 |= 0x02;                    // touchpad click
        if ((m & (1u << 15)) != 0) b10 |= 0x04; // mic mute
        if (s.IsEdge)
            b10 |= EncodeSonyEdgeExtraBits(m);
        r[10] = b10;

        PutU32(r, 12, ++s.SonyCounter);

        PutI16(r, 16, Clamp16(dpsX * 16.0f));
        PutI16(r, 18, Clamp16(dpsY * 16.0f));
        PutI16(r, 20, Clamp16(dpsZ * 16.0f));
        PutI16(r, 22, Clamp16(gX * 8192.0f));
        PutI16(r, 24, Clamp16(gY * 8192.0f));
        PutI16(r, 26, Clamp16(gZ * 8192.0f));

        uint ticks = ComputeSonyTicks(
            (ulong)s.Clock.ElapsedTicks,
            (ulong)Stopwatch.Frequency,
            ref s.SonyLastTicks,
            ref s.SonyHasTicks);
        PutU32(r, 28, ticks);
        r[32] = 0x18;

        if (tp && !s.SonyTpWasDown) s.SonyTpId = (byte)((s.SonyTpId + 1) & 0x7F);
        s.SonyTpWasDown = tp;
        r[33] = (byte)((tp ? 0x00 : 0x80) | s.SonyTpId);
        if (tp) { r[34] = 960 & 0xFF; r[35] = (byte)(((960 >> 8) & 0x0F) | ((540 & 0x0F) << 4)); r[36] = (byte)(540 >> 4); }
        r[37] = 0x80;
        if (s.SonyDirect) { r[42] = 0x09; r[43] = 0x09; }
        FillSonyTrailer(r, s.IsEdge, ticks);

        s.Controller.SubmitRawExtendedReport(r);
        Interlocked.Increment(ref s.Frames);
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_submit_state")]
    public static int SubmitState(
        int handle,
        uint hmButtons,
        uint extraButtons,
        byte hat,
        float lx, float ly, float rx, float ry,
        float lt, float rt,
        float gyroRadX, float gyroRadY, float gyroRadZ,
        float accelMps2X, float accelMps2Y, float accelMps2Z,
        uint timestampUs)
    {
        CtrlSlot? slot;
        lock (s_lock)
        {
            if (!s_slots.TryGetValue(handle, out slot))
                return -1;
        }

        try
        {
            var btn = (HMButton)hmButtons;
            var hmHat = hat <= 8 ? (HMHat)hat : HMHat.None;

            const float RadToDeg = 180.0f / MathF.PI;
            float dpsX = gyroRadX * RadToDeg;
            float dpsY = gyroRadY * RadToDeg;
            float dpsZ = gyroRadZ * RadToDeg;

            float gX = accelMps2X / 9.80665f;
            float gY = accelMps2Y / 9.80665f;
            float gZ = accelMps2Z / 9.80665f;

            if (slot.Mode == MODE_FLYDIGI_V2)
            {
                SubmitFlydigiV2(slot, btn, extraButtons, hmHat,
                    lx, ly, rx, ry, lt, rt,
                    gyroRadX, gyroRadY, gyroRadZ,
                    accelMps2X, accelMps2Y, accelMps2Z);
                return 0;
            }

            if (slot.Mode == MODE_SINPUT)
            {
                SubmitSInput(slot, btn, extraButtons, hmHat,
                    lx, ly, rx, ry, lt, rt,
                    dpsX, dpsY, dpsZ, gX, gY, gZ, timestampUs);
                return 0;
            }

            if (slot.Mode == MODE_SONY)
            {
                lock (slot.Sync)
                {
                    SubmitSony(slot, hmButtons, hat, lx, ly, rx, ry, lt, rt,
                        dpsX, dpsY, dpsZ, gX, gY, gZ);
                }
                return 0;
            }

            float nlx = Math.Clamp((lx + 1.0f) * 0.5f, 0.0f, 1.0f);
            float nly = Math.Clamp((1.0f - ly) * 0.5f, 0.0f, 1.0f); // +ly = up -> 0.0 in HID
            float nrx = Math.Clamp((rx + 1.0f) * 0.5f, 0.0f, 1.0f);
            float nry = Math.Clamp((1.0f - ry) * 0.5f, 0.0f, 1.0f);
            float nlt = Math.Clamp(lt, 0.0f, 1.0f);
            float nrt = Math.Clamp(rt, 0.0f, 1.0f);

            lock (slot.Sync)
            {
                var axes = HMGamepadStateHelpers.StandardAxes(
                    slot.Profile, nlx, nly, nrx, nry, nlt, nrt);

                var st = new HMGamepadState
                {
                    Axes            = axes,
                    Buttons         = btn,
                    Hat             = hmHat,
                    GyroPitch       = Clamp16(dpsX * 16.0f),
                    GyroYaw         = Clamp16(dpsY * 16.0f),
                    GyroRoll        = Clamp16(dpsZ * 16.0f),
                    AccelX          = Clamp16(gX * 8192.0f),
                    AccelY          = Clamp16(gY * 8192.0f),
                    AccelZ          = Clamp16(gZ * 8192.0f),
                    SensorTimestamp = unchecked(timestampUs * 3u),
                    GyroDpsX        = dpsX,
                    GyroDpsY        = dpsY,
                    GyroDpsZ        = dpsZ,
                    AccelGX         = gX,
                    AccelGY         = gY,
                    AccelGZ         = gZ,
                    BatteryLevel    = 10,
                    BatteryCharging = true,
                    BatteryFull     = true,
                };
                slot.Controller.SubmitState(in st);
                Interlocked.Increment(ref slot.Frames);
            }
            return 0;
        }
        catch (Exception ex)
        {
            lock (s_lock) { SetError($"{ex.GetType().Name}: {ex.Message}"); }
            return -1;
        }
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_submit_raw")]
    public static int SubmitRaw(int handle, byte* data, int len)
    {
        if (data == null || len <= 0) return -1;
        CtrlSlot? slot;
        lock (s_lock)
        {
            if (!s_slots.TryGetValue(handle, out slot))
                return -1;
        }
        try
        {
            lock (slot.Sync)
            {
                slot.Controller.SubmitRawReport(new ReadOnlySpan<byte>(data, len));
            }
            return 0;
        }
        catch (Exception ex)
        {
            lock (s_lock) { SetError($"{ex.GetType().Name}: {ex.Message}"); }
            return -1;
        }
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_poll_rumble")]
    public static int PollRumble(int handle, ushort* outLow, ushort* outHigh, ushort* outLeftTrig, ushort* outRightTrig)
    {
        CtrlSlot? slot;
        lock (s_lock)
        {
            if (!s_slots.TryGetValue(handle, out slot))
                return 0;
        }
        if (Interlocked.Exchange(ref slot.RumbleDirty, 0) == 0)
            return 0;
        if (outLow != null) *outLow = slot.RumbleLow;
        if (outHigh != null) *outHigh = slot.RumbleHigh;
        if (outLeftTrig != null) *outLeftTrig = slot.RumbleLeftTrig;
        if (outRightTrig != null) *outRightTrig = slot.RumbleRightTrig;
        return 1;
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_close_controller")]
    public static int CloseController(int handle)
    {
        CtrlSlot? slot;
        lock (s_lock)
        {
            if (!s_slots.Remove(handle, out slot))
                return 0;
        }
        try { slot.Controller.Dispose(); } catch { }
        return 0;
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_selftest_sony")]
    public static int SelfTestSony()
    {
        lock (s_lock)
        {
            try
            {
                if (s_ctx == null)
                {
                    SetError("hm_init must be called first");
                    return -1;
                }

                foreach (var id in new[] { "dualsense-edge", "dualsense" })
                {
                    var p = s_ctx.GetProfile(id);
                    if (p == null)
                    {
                        SetError($"Profile '{id}' not found in catalog");
                        return -1;
                    }
                    var built = BuildSonyDirectProfile(p);
                    if (built.VendorId != p.VendorId || built.ProductId != p.ProductId || built.InputReportSize != 64)
                    {
                        SetError($"BuildSonyDirectProfile mismatch for '{id}': {built.VendorId:X4}:{built.ProductId:X4} size={built.InputReportSize}");
                        return -1;
                    }
                }

                foreach (var (cid, expectedPid) in new[] { ("dualsense-edge-composite", (ushort)0x0DF2), ("dualsense-composite", (ushort)0x0CE6) })
                {
                    var cp = s_ctx.GetProfile(cid);
                    if (cp == null)
                    {
                        SetError($"Composite profile '{cid}' not found in catalog");
                        return -1;
                    }
                    if (!cp.RequiresUsbipBackend || cp.VendorId != 0x054C || cp.ProductId != expectedPid)
                    {
                        SetError($"Composite profile '{cid}' mismatch: usbip={cp.RequiresUsbipBackend} {cp.VendorId:X4}:{cp.ProductId:X4}");
                        return -1;
                    }
                }

                if (!IsSonyEdgeProfile("dualsense-edge-usbip") ||
                    ModeForProfile("dualsense-edge-usbip") != MODE_SONY ||
                    ModeForProfile("dualsense-usbip") != MODE_SONY)
                {
                    SetError("USB/IP no-audio DualSense profile helper check failed");
                    return -1;
                }

                const ulong freq = 10_000_000UL;
                uint last = 0;
                bool has = false;

                uint a0 = ComputeSonyTicks(0UL, freq, ref last, ref has);
                uint a1 = ComputeSonyTicks(0UL, freq, ref last, ref has);
                uint a2 = ComputeSonyTicks(0UL, freq, ref last, ref has);
                if (a0 != 0u || a1 != 1u || a2 != 2u)
                {
                    SetError($"ComputeSonyTicks monotonic fail: {a0}, {a1}, {a2}");
                    return -1;
                }

                last = 0u;
                has = false;
                uint w1 = ComputeSonyTicks(14_316_550_000UL, freq, ref last, ref has);
                uint w2 = ComputeSonyTicks(14_316_560_000UL, freq, ref last, ref has);
                if (w1 != 0xFFFFF708u || w2 != 704u || unchecked(w2 - w1) != 3000u)
                {
                    SetError($"ComputeSonyTicks wrap fail: w1=0x{w1:X8} w2=0x{w2:X8} dt={unchecked(w2 - w1)}");
                    return -1;
                }

                last = 0xFFFFFFFFu;
                has = true;
                uint m1 = ComputeSonyTicks(14_316_557_650UL, freq, ref last, ref has);
                uint m2 = ComputeSonyTicks(14_316_557_650UL, freq, ref last, ref has);
                if (m1 != 0u || m2 != 1u)
                {
                    SetError($"ComputeSonyTicks uint.MaxValue wrap fail: m1=0x{m1:X8} m2=0x{m2:X8}");
                    return -1;
                }

                last = 0u;
                has = false;
                uint h1 = ComputeSonyTicks(36_000_000_000UL, freq, ref last, ref has);
                uint h2 = ComputeSonyTicks(36_000_010_000UL, freq, ref last, ref has);
                if (unchecked(h2 - h1) != 3000u)
                {
                    SetError($"ComputeSonyTicks 1h delta fail: h1=0x{h1:X8} h2=0x{h2:X8} dt={unchecked(h2 - h1)}");
                    return -1;
                }

                if (EncodeSonyEdgeExtraBits(1u << 14) != 0x10 ||
                    EncodeSonyEdgeExtraBits(1u << 13) != 0x20 ||
                    EncodeSonyEdgeExtraBits(1u << 17) != 0x40 ||
                    EncodeSonyEdgeExtraBits(1u << 16) != 0x80)
                {
                    SetError("EncodeSonyEdgeExtraBits L4/R4/L5/R5 mapping check failed");
                    return -1;
                }

                var edgeRpt = new byte[64];
                FillSonyTrailer(edgeRpt, isEdge: true, ticks: 0x12345678u);
                if (edgeRpt[49] != 0x80 || edgeRpt[50] != 0x00 || edgeRpt[51] != 0x00 || edgeRpt[52] != 0x00 ||
                    edgeRpt[53] != 0x2A || edgeRpt[54] != 0x18)
                {
                    SetError($"FillSonyTrailer Edge fail: {edgeRpt[49]:X2} {edgeRpt[50]:X2} {edgeRpt[51]:X2} {edgeRpt[52]:X2} {edgeRpt[53]:X2} {edgeRpt[54]:X2}");
                    return -1;
                }

                var stdRpt = new byte[64];
                FillSonyTrailer(stdRpt, isEdge: false, ticks: 1000u);
                uint stdT2 = (uint)(stdRpt[49] | (stdRpt[50] << 8) | (stdRpt[51] << 16) | (stdRpt[52] << 24));
                if (stdT2 != 7000u || stdRpt[53] != 0x2A || stdRpt[54] != 0x18)
                {
                    SetError($"FillSonyTrailer DS5 fail: timer2={stdT2} status={stdRpt[53]:X2} {stdRpt[54]:X2}");
                    return -1;
                }

                if (!ParseSonyOutputRumble(0x02, stackalloc byte[] { 0x02, 0x15, 0x00, 0x00, 0x7F }, out ushort rh1, out ushort rl1)
                    || rh1 != 0 || rl1 != 0)
                {
                    SetError($"ParseSonyOutputRumble flag0=0x02 fail: rh={rh1} rl={rl1}");
                    return -1;
                }
                if (!ParseSonyOutputRumble(0x02, stackalloc byte[] { 0x03, 0x00, 0x40, 0x80, 0x7F }, out ushort rh2, out ushort rl2)
                    || rh2 != (ushort)(0x40 * 257) || rl2 != (ushort)(0x80 * 257))
                {
                    SetError($"ParseSonyOutputRumble flag0=0x03 fail: rh={rh2} rl={rl2}");
                    return -1;
                }
                if (ParseSonyOutputRumble(0x02, stackalloc byte[] { 0x00, 0x15, 0xAA, 0xBB, 0x7F }, out _, out _))
                {
                    SetError("ParseSonyOutputRumble flag0=0x00 should return false");
                    return -1;
                }
                if (ParseSonyOutputRumble(0x05, stackalloc byte[] { 0x03, 0x00, 0x40, 0x80 }, out _, out _))
                {
                    SetError("ParseSonyOutputRumble reportId=0x05 should return false");
                    return -1;
                }

                return 0;
            }
            catch (Exception ex)
            {
                SetError($"{ex.GetType().Name}: {ex.Message}");
                return -1;
            }
        }
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_shutdown")]
    public static void Shutdown()
    {
        lock (s_lock)
        {
            foreach (var kv in s_slots)
            {
                try { kv.Value.Controller.Dispose(); } catch { }
            }
            s_slots.Clear();
            try { HMContext.RemoveAllVirtualControllers(preserveInstall: true); } catch { }
            try { XboxGip.Shutdown(); } catch { }
            try { s_ctx?.Dispose(); } catch { }
            s_ctx = null;
        }
    }
}
