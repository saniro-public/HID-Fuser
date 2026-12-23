using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

namespace HmBridge;

/// <summary>
/// NativeAOT-safe Xbox GIP reader and ephemeral LocalSystem broker for GameSir G7 Pro
/// (ZZZ 105D/105E, Shadow Ember 109B/109C, Amazon 10BA/10BB, Black &amp; Yellow 106A/106B,
/// White Trimode 1003/1004, Wuchang 10A7/10A8, plus 100A XInput-to-GIP mode switch).
/// Uses direct Win32 P/Invoke and COM vtable calls with zero reflection.
/// </summary>
public static unsafe class XboxGip
{
    private const string ServiceName = "HIDFuserGipBroker";
    private const ushort GAMESIR_VID = 0x3537;

    private static readonly Guid GUID_DEVINTERFACE_GIP =
        new("020BC73C-0DCA-4EE3-96D5-AB006ADA5938");
    private static readonly Guid GUID_DEVINTERFACE_USB_DEVICE =
        new("A5DCBF10-6530-11D2-901F-00C04FB951ED");

    private static readonly Guid IID_GamingDeviceFactory =
        new("10975CAB-3FB1-4F98-8B5F-58B8446B5EE4");
    private static readonly Guid IID_GamingDeviceBroker =
        new("538DAD8E-3925-457B-ADB4-1FFABB45F014");
    private static readonly Guid CLSID_LegacyBroker =
        new("ACC56A05-E277-4B1E-A43E-7A73E3CD6E6C");
    // Legacy broker {8604b268-34a6-4b1a-a59f-cdbd8379fd98}
    private static readonly Guid IID_LegacyBroker =
        new("8604B268-34A6-4B1A-A59F-CDBD8379FD98");

    private const uint DIGCF_PRESENT = 0x02;
    private const uint DIGCF_DEVICEINTERFACE = 0x10;
    private const uint DN_STARTED = 0x00000008;
    private const int CR_SUCCESS = 0;

    private const uint GENERIC_READ = 0x80000000;
    private const uint GENERIC_WRITE = 0x40000000;
    private const uint FILE_SHARE_READ = 0x01;
    private const uint FILE_SHARE_WRITE = 0x02;
    private const uint OPEN_EXISTING = 3;
    private const uint FILE_FLAG_NO_BUFFERING = 0x20000000;
    private const uint FILE_FLAG_OVERLAPPED = 0x40000000;

    private const uint PIPE_ACCESS_OUTBOUND = 0x00000002;
    private const uint PIPE_TYPE_BYTE = 0x00000000;
    private const uint PIPE_WAIT = 0x00000000;

    private const uint MEM_COMMIT = 0x1000;
    private const uint MEM_RESERVE = 0x2000;
    private const uint MEM_RELEASE = 0x8000;
    private const uint PAGE_READWRITE = 0x04;

    private const uint IOCTL_GIP_SUBSCRIPTION = 0x40001C10;
    private const uint IOCTL_GIP_ENUMERATE = 0x40001CD0;

    private const uint ERROR_NO_MORE_ITEMS = 259;
    private const uint ERROR_IO_PENDING = 997;
    private const uint ERROR_PIPE_CONNECTED = 535;
    private const uint ERROR_ACCESS_DENIED = 5;
    private const uint ERROR_SERVICE_DOES_NOT_EXIST = 1060;
    private const uint ERROR_SERVICE_ALREADY_RUNNING = 1056;
    private const uint ERROR_SERVICE_MARKED_FOR_DELETE = 1072;
    private const uint ERROR_SERVICE_EXISTS = 1073;
    private const uint WAIT_OBJECT_0 = 0;
    private const uint WAIT_TIMEOUT = 258;
    private const uint WAIT_FAILED = 0xFFFFFFFF;
    private const uint INFINITE = 0xFFFFFFFF;

    private const uint SC_MANAGER_ALL_ACCESS = 0xF003F;
    private const uint SERVICE_ALL_ACCESS = 0xF01FF;
    private const uint SERVICE_WIN32_OWN_PROCESS = 0x10;
    private const uint SERVICE_DEMAND_START = 3;
    private const uint SERVICE_ERROR_NORMAL = 1;
    private const uint SERVICE_CONTROL_STOP = 1;
    private const uint SERVICE_STOPPED = 1;
    private const uint SERVICE_START_PENDING = 2;
    private const uint SERVICE_STOP_PENDING = 3;
    private const uint SERVICE_RUNNING = 4;
    private const uint SERVICE_ACCEPT_STOP = 1;

    private const uint LOAD_LIBRARY_SEARCH_SYSTEM32 = 0x00000800;
    private const uint COINIT_MULTITHREADED = 0x0;
    private const uint CLSCTX_INPROC_SERVER = 0x1;
    private const int RPC_E_CHANGED_MODE = unchecked((int)0x80010106);

    private const float G_SCALE = MathF.PI / (180.0f * 16.4f);
    private const float A_SCALE = 9.80665f / 8192.0f;

    [StructLayout(LayoutKind.Sequential, Pack = 1)]
    private struct GipHeader
    {
        public ulong Device;
        public byte Command;
        public byte Flags;
        public byte Sequence;
        public byte Padding;
        public uint Length;
        public uint Reserved;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct SP_DEVICE_INTERFACE_DATA
    {
        public uint cbSize;
        public Guid InterfaceClassGuid;
        public uint Flags;
        public IntPtr Reserved;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct SP_DEVINFO_DATA
    {
        public uint cbSize;
        public Guid ClassGuid;
        public uint DevInst;
        public IntPtr Reserved;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct NativeOverlapped
    {
        public UIntPtr Internal;
        public UIntPtr InternalHigh;
        public uint Offset;
        public uint OffsetHigh;
        public IntPtr hEvent;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct SECURITY_ATTRIBUTES
    {
        public uint nLength;
        public IntPtr lpSecurityDescriptor;
        public int bInheritHandle;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct SERVICE_STATUS
    {
        public uint dwServiceType;
        public uint dwCurrentState;
        public uint dwControlsAccepted;
        public uint dwWin32ExitCode;
        public uint dwServiceSpecificExitCode;
        public uint dwCheckPoint;
        public uint dwWaitHint;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct SERVICE_TABLE_ENTRYW
    {
        public IntPtr lpServiceName;
        public delegate* unmanaged[Stdcall]<uint, IntPtr*, void> lpServiceProc;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct XINPUT_GAMEPAD
    {
        public ushort wButtons;
        public byte bLeftTrigger;
        public byte bRightTrigger;
        public short sThumbLX;
        public short sThumbLY;
        public short sThumbRX;
        public short sThumbRY;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct XINPUT_STATE
    {
        public uint dwPacketNumber;
        public XINPUT_GAMEPAD Gamepad;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct XINPUT_VIBRATION
    {
        public ushort wLeftMotorSpeed;
        public ushort wRightMotorSpeed;
    }

    private sealed class GipSlot
    {
        public ushort Vid;
        public ushort Pid;
        public volatile bool Connected = true;
        public volatile bool StopRequested;
        public volatile bool OwnsService;
        public int Packets;
        public int HasTelemetry;
        public float Gx, Gy, Gz;
        public float Ax, Ay, Az;
        public uint ExtraMask;
        public float Lt, Rt;
        public int HasPad;
        public int PadPackets;
        public uint PadButtons;
        public float PadLx, PadLy, PadRx, PadRy;
        public float PadLt, PadRt;
        public long LastHighResPadTick;
        public long LastTelemetryTick;
        public string Status = "Initializing Xbox GIP...";
        public readonly object Sync = new();
        public Thread? Worker;
    }

    public static string StagedBrokerPath => Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
        "HIDFuser", "broker", "GipBroker.exe");

    private static string s_lastSvcErr = "";

    // ── Win32 imports ──

    [DllImport("setupapi.dll", SetLastError = true)]
    private static extern IntPtr SetupDiGetClassDevsW(ref Guid classGuid, IntPtr enumerator, IntPtr hwndParent, uint flags);

    [DllImport("setupapi.dll", SetLastError = true)]
    private static extern int SetupDiEnumDeviceInterfaces(
        IntPtr deviceInfoSet, IntPtr deviceInfoData, ref Guid interfaceClassGuid,
        uint memberIndex, ref SP_DEVICE_INTERFACE_DATA deviceInterfaceData);

    [DllImport("setupapi.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern int SetupDiGetDeviceInterfaceDetailW(
        IntPtr deviceInfoSet, ref SP_DEVICE_INTERFACE_DATA deviceInterfaceData,
        IntPtr detailData, uint detailDataSize, out uint requiredSize, ref SP_DEVINFO_DATA deviceInfoData);

    [DllImport("setupapi.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern int SetupDiGetDeviceInstanceIdW(
        IntPtr deviceInfoSet, ref SP_DEVINFO_DATA deviceInfoData,
        char* deviceInstanceId, uint deviceInstanceIdSize, out uint requiredSize);

    [DllImport("setupapi.dll")]
    private static extern int SetupDiDestroyDeviceInfoList(IntPtr deviceInfoSet);

    [DllImport("cfgmgr32.dll")]
    private static extern int CM_Get_DevNode_Status(out uint status, out uint problemNumber, uint devInst, uint flags);

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr CreateFileW(
        string lpFileName, uint dwDesiredAccess, uint dwShareMode,
        IntPtr lpSecurityAttributes, uint dwCreationDisposition,
        uint dwFlagsAndAttributes, IntPtr hTemplateFile);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern int CloseHandle(IntPtr hObject);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern int ReadFile(
        IntPtr hFile, byte* lpBuffer, uint nNumberOfBytesToRead,
        out uint lpNumberOfBytesRead, NativeOverlapped* lpOverlapped);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern int ReadFile(
        IntPtr hFile, byte* lpBuffer, uint nNumberOfBytesToRead,
        out uint lpNumberOfBytesRead, IntPtr lpOverlapped);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern int WriteFile(
        IntPtr hFile, byte* lpBuffer, uint nNumberOfBytesToWrite,
        out uint lpNumberOfBytesWritten, NativeOverlapped* lpOverlapped);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern int WriteFile(
        IntPtr hFile, byte* lpBuffer, uint nNumberOfBytesToWrite,
        out uint lpNumberOfBytesWritten, IntPtr lpOverlapped);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern int DeviceIoControl(
        IntPtr hDevice, uint dwIoControlCode, void* lpInBuffer, uint nInBufferSize,
        void* lpOutBuffer, uint nOutBufferSize, out uint lpBytesReturned, NativeOverlapped* lpOverlapped);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern int GetOverlappedResult(
        IntPtr hFile, NativeOverlapped* lpOverlapped, out uint lpNumberOfBytesTransferred, int bWait);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern int CancelIoEx(IntPtr hFile, NativeOverlapped* lpOverlapped);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr CreateEventW(IntPtr lpEventAttributes, int bManualReset, int bInitialState, IntPtr lpName);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern int SetEvent(IntPtr hEvent);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern int ResetEvent(IntPtr hEvent);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern uint WaitForSingleObject(IntPtr hHandle, uint dwMilliseconds);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern uint WaitForMultipleObjects(uint nCount, IntPtr* lpHandles, int bWaitAll, uint dwMilliseconds);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr VirtualAlloc(IntPtr lpAddress, UIntPtr dwSize, uint flAllocationType, uint flProtect);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern int VirtualFree(IntPtr lpAddress, UIntPtr dwSize, uint dwFreeType);

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr CreateNamedPipeW(
        string lpName, uint dwOpenMode, uint dwPipeMode, uint nMaxInstances,
        uint nOutBufferSize, uint nInBufferSize, uint nDefaultTimeOut,
        ref SECURITY_ATTRIBUTES lpSecurityAttributes);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern int ConnectNamedPipe(IntPtr hNamedPipe, NativeOverlapped* lpOverlapped);

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr LoadLibraryExW(string lpLibFileName, IntPtr hFile, uint dwFlags);

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Ansi)]
    private static extern IntPtr GetProcAddress(IntPtr hModule, string procName);

    [DllImport("kernel32.dll")]
    private static extern int FreeLibrary(IntPtr hModule);

    [DllImport("winmm.dll")]
    private static extern uint timeBeginPeriod(uint uPeriod);

    [DllImport("winmm.dll")]
    private static extern uint timeEndPeriod(uint uPeriod);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern int ConvertStringSecurityDescriptorToSecurityDescriptorW(
        string stringSecurityDescriptor, uint stringSDRevision, out IntPtr securityDescriptor, out uint securityDescriptorSize);

    [DllImport("kernel32.dll")]
    private static extern IntPtr LocalFree(IntPtr hMem);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr OpenSCManagerW(string? lpMachineName, string? lpDatabaseName, uint dwDesiredAccess);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr CreateServiceW(
        IntPtr hSCManager, string lpServiceName, string lpDisplayName, uint dwDesiredAccess,
        uint dwServiceType, uint dwStartType, uint dwErrorControl, string lpBinaryPathName,
        string? lpLoadOrderGroup, IntPtr lpdwTagId, string? lpDependencies,
        string? lpServiceStartName, string? lpPassword);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr OpenServiceW(IntPtr hSCManager, string lpServiceName, uint dwDesiredAccess);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern int StartServiceW(IntPtr hService, uint dwNumServiceArgs, IntPtr lpServiceArgVectors);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern int ControlService(IntPtr hService, uint dwControl, out SERVICE_STATUS lpServiceStatus);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern int DeleteService(IntPtr hService);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern int CloseServiceHandle(IntPtr hSCObject);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern int StartServiceCtrlDispatcherW(SERVICE_TABLE_ENTRYW* lpServiceStartTable);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr RegisterServiceCtrlHandlerW(
        string lpServiceName, delegate* unmanaged[Stdcall]<uint, void> lpHandlerProc);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern int SetServiceStatus(IntPtr hServiceStatus, ref SERVICE_STATUS lpServiceStatus);

    [DllImport("ole32.dll")]
    private static extern int CoInitializeEx(IntPtr pvReserved, uint dwCoInit);

    [DllImport("ole32.dll")]
    private static extern void CoUninitialize();

    [DllImport("ole32.dll")]
    private static extern int CoCreateInstance(
        ref Guid rclsid, IntPtr pUnkOuter, uint dwClsContext, ref Guid riid, out IntPtr ppv);

    [DllImport("combase.dll")]
    private static extern int RoInitialize(uint initType);

    [DllImport("combase.dll")]
    private static extern void RoUninitialize();

    [DllImport("combase.dll")]
    private static extern int RoGetActivationFactory(IntPtr activatableClassId, ref Guid iid, out IntPtr factory);

    [DllImport("combase.dll", CharSet = CharSet.Unicode)]
    private static extern int WindowsCreateString(string sourceString, uint length, out IntPtr hstring);

    [DllImport("combase.dll")]
    private static extern int WindowsDeleteString(IntPtr hstring);

    private static readonly IntPtr INVALID_HANDLE_VALUE = new(-1);
    private static readonly object s_lock = new();
    private static readonly Dictionary<int, GipSlot> s_slots = new();
    private static int s_nextHandle = 1;
    private static IntPtr s_listJsonPtr;
    private static IntPtr s_statusPtr;

    // Service state (only used inside ephemeral `gipservice` child process)
    private static IntPtr s_svcStatusHandle;
    private static IntPtr s_svcStopEvent;
    private static string s_svcPipeName = "";
    private static ushort s_svcVid = GAMESIR_VID;
    private static ushort s_svcPid;

    private static string ReadUtf8(byte* ptr) =>
        ptr == null ? string.Empty : (Marshal.PtrToStringUTF8((IntPtr)ptr) ?? string.Empty);

    private static IntPtr ReplaceUtf8(ref IntPtr slot, string text)
    {
        if (slot != IntPtr.Zero)
        {
            Marshal.FreeCoTaskMem(slot);
            slot = IntPtr.Zero;
        }
        slot = Marshal.StringToCoTaskMemUTF8(text);
        return slot;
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

    private static string FriendlyGameSirName(ushort pid) => pid switch
    {
        0x105D => "GameSir G7 Pro ZZZ Edition (wired)",
        0x105E => "GameSir G7 Pro ZZZ Edition (2.4G dongle)",
        0x109B => "GameSir G7 Pro (wired)",
        0x109C => "GameSir G7 Pro (2.4G dongle)",
        0x10BA => "GameSir G7 Pro Amazon Edition (wired)",
        0x10BB => "GameSir G7 Pro Amazon Edition (2.4G dongle)",
        0x106A => "GameSir G7 Pro Black & Yellow (wired)",
        0x106B => "GameSir G7 Pro Black & Yellow (2.4G dongle)",
        0x1003 => "GameSir G7 Pro White Trimode (wired)",
        0x1004 => "GameSir G7 Pro White Trimode (dock/dongle)",
        0x10A7 => "GameSir G7 Pro Wuchang (wired)",
        0x10A8 => "GameSir G7 Pro Wuchang (2.4G dongle)",
        0x100A => "GameSir G7 Pro (1000Hz XInput mode)",
        0x105F => "GameSir G7 Pro ZZZ Edition (1000Hz XInput mode)",
        0x1022 => "GameSir G7 Pro (HID/Android mode)",
        _ => $"GameSir Controller ({GAMESIR_VID:X4}:{pid:X4})",
    };

    private static bool TryParseVidPid(string instanceId, out ushort vid, out ushort pid)
    {
        vid = 0;
        pid = 0;
        string up = instanceId.ToUpperInvariant();
        int vi = up.IndexOf("VID_", StringComparison.Ordinal);
        int pi = up.IndexOf("PID_", StringComparison.Ordinal);
        if (vi < 0 || pi < 0 || vi + 8 > up.Length || pi + 8 > up.Length)
            return false;
        return ushort.TryParse(up.AsSpan(vi + 4, 4), System.Globalization.NumberStyles.HexNumber, null, out vid)
            && ushort.TryParse(up.AsSpan(pi + 4, 4), System.Globalization.NumberStyles.HexNumber, null, out pid);
    }

    private sealed record EnumDev(ushort Vid, ushort Pid, string Mode, string InstanceId, string Path);

    private static List<EnumDev> EnumerateGameSirInterfaces(Guid ifaceGuid, string defaultMode)
    {
        var list = new List<EnumDev>();
        Guid g = ifaceGuid;
        IntPtr hdev = SetupDiGetClassDevsW(ref g, IntPtr.Zero, IntPtr.Zero, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE);
        if (hdev == IntPtr.Zero || hdev == INVALID_HANDLE_VALUE)
            return list;
        try
        {
            char* idBuf = stackalloc char[512];
            for (uint idx = 0; ; idx++)
            {
                SP_DEVICE_INTERFACE_DATA ifData = new() { cbSize = (uint)sizeof(SP_DEVICE_INTERFACE_DATA) };
                if (SetupDiEnumDeviceInterfaces(hdev, IntPtr.Zero, ref g, idx, ref ifData) == 0)
                {
                    if (Marshal.GetLastWin32Error() == ERROR_NO_MORE_ITEMS) break;
                    break;
                }
                SP_DEVINFO_DATA devInfo = new() { cbSize = (uint)sizeof(SP_DEVINFO_DATA) };
                uint req = 0;
                SetupDiGetDeviceInterfaceDetailW(hdev, ref ifData, IntPtr.Zero, 0, out req, ref devInfo);
                if (req < 8 || req > 16384) continue;
                IntPtr mem = Marshal.AllocHGlobal((int)req);
                try
                {
                    Marshal.WriteInt32(mem, IntPtr.Size == 8 ? 8 : 6);
                    if (SetupDiGetDeviceInterfaceDetailW(hdev, ref ifData, mem, req, out _, ref devInfo) == 0)
                        continue;
                    if (CM_Get_DevNode_Status(out uint status, out uint problem, devInfo.DevInst, 0) != CR_SUCCESS)
                        continue;
                    if ((status & DN_STARTED) == 0 || problem != 0)
                        continue;
                    if (SetupDiGetDeviceInstanceIdW(hdev, ref devInfo, idBuf, 512, out _) == 0)
                        continue;
                    string inst = new(idBuf);
                    if (!TryParseVidPid(inst, out ushort vid, out ushort pid) || vid != GAMESIR_VID)
                        continue;
                    string path = Marshal.PtrToStringUni(mem + 4) ?? "";
                    list.Add(new EnumDev(vid, pid, defaultMode, inst, path));
                }
                finally
                {
                    Marshal.FreeHGlobal(mem);
                }
            }
        }
        finally
        {
            SetupDiDestroyDeviceInfoList(hdev);
        }
        return list;
    }

    private static List<EnumDev> EnumerateAllGameSirDevices()
    {
        var gip = EnumerateGameSirInterfaces(GUID_DEVINTERFACE_GIP, "gip");
        var usb = EnumerateGameSirInterfaces(GUID_DEVINTERFACE_USB_DEVICE, "usb");
        var result = new List<EnumDev>();
        var seen = new HashSet<(ushort, ushort, string)>();
        var gipPids = new HashSet<ushort>();

        foreach (var d in gip)
        {
            gipPids.Add(d.Pid);
            if (seen.Add((d.Vid, d.Pid, "gip")))
                result.Add(d);
        }
        foreach (var d in usb)
        {
            if ((d.Pid == 0x100A || d.Pid == 0x105F) && !gipPids.Contains(d.Pid))
            {
                if (seen.Add((d.Vid, d.Pid, "xinput_1000hz")))
                    result.Add(d with { Mode = "xinput_1000hz" });
            }
            else if (d.Pid == 0x1022)
            {
                if (seen.Add((d.Vid, d.Pid, "hid_1022")))
                    result.Add(d with { Mode = "hid_1022" });
            }
        }
        return result;
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_gip_list_json")]
    public static IntPtr ListJson()
    {
        lock (s_lock)
        {
            try
            {
                var devs = EnumerateAllGameSirDevices();
                var sb = new StringBuilder(1024);
                sb.Append('[');
                for (int i = 0; i < devs.Count; i++)
                {
                    var d = devs[i];
                    if (i > 0) sb.Append(',');
                    sb.Append($"{{\"vid\":{d.Vid},\"pid\":{d.Pid},\"mode\":");
                    AppendJsonEscaped(sb, d.Mode);
                    sb.Append(",\"name\":");
                    AppendJsonEscaped(sb, FriendlyGameSirName(d.Pid));
                    sb.Append(",\"instanceId\":");
                    AppendJsonEscaped(sb, d.InstanceId);
                    sb.Append('}');
                }
                sb.Append(']');
                return ReplaceUtf8(ref s_listJsonPtr, sb.ToString());
            }
            catch
            {
                return ReplaceUtf8(ref s_listJsonPtr, "[]");
            }
        }
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_gip_switch_from_xinput")]
    public static int SwitchFromXInput() => SwitchFromXInputCore();

    private static int SwitchFromXInputCore()
    {
        try
        {
            if (EnumerateGameSirInterfaces(GUID_DEVINTERFACE_GIP, "gip").Count > 0)
                return 0; // already in GIP mode

            IntPtr mod = LoadLibraryExW("xinput1_4.dll", IntPtr.Zero, LOAD_LIBRARY_SEARCH_SYSTEM32);
            if (mod == IntPtr.Zero) return -1;
            try
            {
                IntPtr pGet = GetProcAddress(mod, "XInputGetState");
                IntPtr pSet = GetProcAddress(mod, "XInputSetState");
                if (pGet == IntPtr.Zero || pSet == IntPtr.Zero) return -2;
                var getState = (delegate* unmanaged[Stdcall]<uint, XINPUT_STATE*, uint>)pGet;
                var setState = (delegate* unmanaged[Stdcall]<uint, XINPUT_VIBRATION*, uint>)pSet;

                var slots = new List<uint>(4);
                for (uint i = 0; i < 4; i++)
                {
                    XINPUT_STATE st = default;
                    if (getState(i, &st) == 0) slots.Add(i);
                }
                if (slots.Count == 0) return -3;

                // Exact GameSir "gamesirapp" mode-switch sequence used by GameSir Nexus & G7Bridge
                ReadOnlySpan<byte> pairs = [(byte)'g', (byte)'a', 0, 0, (byte)'m', (byte)'e', 0, 0,
                                            (byte)'s', (byte)'i', 0, 0, (byte)'r', (byte)'a', 0, 0,
                                            (byte)'p', (byte)'p', 0, 0];
                bool timerOk = timeBeginPeriod(1) == 0;
                try
                {
                    foreach (uint slot in slots)
                    {
                        for (int k = 0; k < pairs.Length; k += 2)
                        {
                            XINPUT_VIBRATION vib = new()
                            {
                                wLeftMotorSpeed = (ushort)(pairs[k] * 0x0101),
                                wRightMotorSpeed = (ushort)(pairs[k + 1] * 0x0101),
                            };
                            if (setState(slot, &vib) != 0) break;
                            Thread.Sleep(15);
                        }
                    }
                }
                finally
                {
                    if (timerOk) timeEndPeriod(1);
                }
            }
            finally
            {
                FreeLibrary(mod);
            }

            long deadline = Environment.TickCount64 + 6000;
            while (Environment.TickCount64 < deadline)
            {
                if (EnumerateGameSirInterfaces(GUID_DEVINTERFACE_GIP, "gip").Count > 0)
                    return 1;
                Thread.Sleep(250);
            }
            return -4;
        }
        catch
        {
            return -5;
        }
    }

    // ── Shared GIP overlapped IO helpers ──

    private static bool FinishOverlapped(IntPtr device, NativeOverlapped* op, uint timeoutMs, out uint transferred)
    {
        transferred = 0;
        uint wait = WaitForSingleObject(op->hEvent, timeoutMs);
        if (wait != WAIT_OBJECT_0)
        {
            CancelIoEx(device, op);
            GetOverlappedResult(device, op, out transferred, 1);
            return false;
        }
        return GetOverlappedResult(device, op, out transferred, 0) != 0;
    }

    private static bool GipControl(IntPtr device, uint ioctl, void* inBuf, uint inSize)
    {
        IntPtr ev = CreateEventW(IntPtr.Zero, 1, 0, IntPtr.Zero);
        if (ev == IntPtr.Zero) return false;
        try
        {
            NativeOverlapped op = new() { hEvent = ev };
            uint transferred = 0;
            if (DeviceIoControl(device, ioctl, inBuf, inSize, null, 0, out transferred, &op) != 0)
                return true;
            return Marshal.GetLastWin32Error() == ERROR_IO_PENDING && FinishOverlapped(device, &op, 1000, out _);
        }
        finally
        {
            CloseHandle(ev);
        }
    }

    private static bool SendGipCmd0F(IntPtr device, ulong target, bool beginSession)
    {
        IntPtr buf = VirtualAlloc(IntPtr.Zero, 4096, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
        if (buf == IntPtr.Zero) return false;
        IntPtr ev = CreateEventW(IntPtr.Zero, 1, 0, IntPtr.Zero);
        if (ev == IntPtr.Zero)
        {
            VirtualFree(buf, UIntPtr.Zero, MEM_RELEASE);
            return false;
        }
        try
        {
            byte* p = (byte*)buf;
            uint len = beginSession ? 1u : 2u;
            GipHeader hdr = new() { Device = target, Command = 0x0F, Flags = 0, Sequence = 0, Padding = 0, Length = len, Reserved = 0 };
            *(GipHeader*)p = hdr;
            p[20] = 0xF2;
            if (!beginSession) p[21] = 0x00;
            NativeOverlapped op = new() { hEvent = ev };
            uint transferred = 0;
            int started = WriteFile(device, p, 20u + len, out transferred, &op);
            if (started == 0 && Marshal.GetLastWin32Error() != ERROR_IO_PENDING)
                return false;
            return FinishOverlapped(device, &op, 1000, out _);
        }
        finally
        {
            CloseHandle(ev);
            VirtualFree(buf, UIntPtr.Zero, MEM_RELEASE);
        }
    }

    private static IntPtr TryOpenAdminWithBroker()
    {
        int co = RoInitialize(COINIT_MULTITHREADED);
        bool roOk = co >= 0;
        bool needCoUninit = false;
        if (!roOk && co == RPC_E_CHANGED_MODE)
            roOk = false;

        try
        {
            if (roOk && WindowsCreateString("Windows.Internal.Gaming.GamingDevice.GamingDeviceStatics",
                (uint)"Windows.Internal.Gaming.GamingDevice.GamingDeviceStatics".Length, out IntPtr hstr) >= 0)
            {
                try
                {
                    Guid fId = IID_GamingDeviceFactory;
                    if (RoGetActivationFactory(hstr, ref fId, out IntPtr factory) >= 0 && factory != IntPtr.Zero)
                    {
                        try
                        {
                            Guid bId = IID_GamingDeviceBroker;
                            void** fVtbl = *(void***)factory;
                            var qi = (delegate* unmanaged[Stdcall]<IntPtr, Guid*, IntPtr*, int>)fVtbl[0];
                            IntPtr broker = IntPtr.Zero;
                            if (qi(factory, &bId, &broker) >= 0 && broker != IntPtr.Zero)
                            {
                                try
                                {
                                    void** bVtbl = *(void***)broker;
                                    var openFn = (delegate* unmanaged[Stdcall]<IntPtr, char*, IntPtr*, int>)bVtbl[3];
                                    IntPtr res = INVALID_HANDLE_VALUE;
                                    fixed (char* pathPtr = @"\\.\XboxGIP_Admin")
                                    {
                                        if (openFn(broker, pathPtr, &res) >= 0 && res != IntPtr.Zero && res != INVALID_HANDLE_VALUE)
                                            return res;
                                    }
                                }
                                finally
                                {
                                    ((delegate* unmanaged[Stdcall]<IntPtr, uint>)(*(void***)broker)[2])(broker);
                                }
                            }
                        }
                        finally
                        {
                            ((delegate* unmanaged[Stdcall]<IntPtr, uint>)(*(void***)factory)[2])(factory);
                        }
                    }
                }
                finally
                {
                    WindowsDeleteString(hstr);
                }
            }

            if (!roOk)
            {
                int ci = CoInitializeEx(IntPtr.Zero, COINIT_MULTITHREADED);
                needCoUninit = ci >= 0;
            }
            Guid clsid = CLSID_LegacyBroker;
            Guid liid = IID_LegacyBroker;
            if (CoCreateInstance(ref clsid, IntPtr.Zero, CLSCTX_INPROC_SERVER, ref liid, out IntPtr legacy) >= 0 && legacy != IntPtr.Zero)
            {
                try
                {
                    void** lVtbl = *(void***)legacy;
                    var openFn = (delegate* unmanaged[Stdcall]<IntPtr, char*, uint, uint, uint, IntPtr*, int>)lVtbl[3];
                    IntPtr res = INVALID_HANDLE_VALUE;
                    fixed (char* pathPtr = @"\\.\XboxGIP_Admin")
                    {
                        if (openFn(legacy, pathPtr, GENERIC_READ | GENERIC_WRITE,
                            FILE_SHARE_READ | FILE_SHARE_WRITE, FILE_FLAG_OVERLAPPED, &res) >= 0
                            && res != IntPtr.Zero && res != INVALID_HANDLE_VALUE)
                            return res;
                    }
                }
                finally
                {
                    ((delegate* unmanaged[Stdcall]<IntPtr, uint>)(*(void***)legacy)[2])(legacy);
                }
            }
        }
        catch { }
        finally
        {
            if (needCoUninit) CoUninitialize();
            if (roOk) RoUninitialize();
        }
        return INVALID_HANDLE_VALUE;
    }

    private static IntPtr OpenXboxGipDirect(out string label)
    {
        uint flags = FILE_FLAG_OVERLAPPED | FILE_FLAG_NO_BUFFERING;
        IntPtr h = CreateFileW(@"\\.\XboxGIP_Admin", GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE, IntPtr.Zero, OPEN_EXISTING, flags, IntPtr.Zero);
        if (h != INVALID_HANDLE_VALUE && h != IntPtr.Zero)
        {
            label = "XboxGIP_Admin (direct)";
            return h;
        }
        if (Marshal.GetLastWin32Error() == ERROR_ACCESS_DENIED)
        {
            h = TryOpenAdminWithBroker();
            if (h != INVALID_HANDLE_VALUE && h != IntPtr.Zero)
            {
                label = "XboxGIP_Admin (COM broker)";
                return h;
            }
        }
        h = CreateFileW(@"\\.\XboxGIP", GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE, IntPtr.Zero, OPEN_EXISTING, flags, IntPtr.Zero);
        if (h != INVALID_HANDLE_VALUE && h != IntPtr.Zero)
        {
            label = "XboxGIP (direct)";
            return h;
        }
        foreach (var d in EnumerateGameSirInterfaces(GUID_DEVINTERFACE_GIP, "gip"))
        {
            if (string.IsNullOrEmpty(d.Path)) continue;
            h = CreateFileW(d.Path, GENERIC_READ | GENERIC_WRITE,
                FILE_SHARE_READ | FILE_SHARE_WRITE, IntPtr.Zero, OPEN_EXISTING, flags, IntPtr.Zero);
            if (h != INVALID_HANDLE_VALUE && h != IntPtr.Zero)
            {
                label = $"GIP iface ({d.Vid:X4}:{d.Pid:X4})";
                return h;
            }
        }
        label = "unavailable";
        return INVALID_HANDLE_VALUE;
    }

    private static float Axis8ToNorm(byte b) =>
        b < 128 ? Math.Clamp((b - 128) / 128.0f, -1.0f, 1.0f) : Math.Clamp((b - 128) / 127.0f, -1.0f, 1.0f);

    private static void DecodePad20(GipSlot slot, byte* payload, uint len)
    {
        if (len < 14) return;
        ushort b = *(ushort*)payload;
        ushort lt10 = *(ushort*)(payload + 2);
        ushort rt10 = *(ushort*)(payload + 4);
        if (lt10 > 1023 || rt10 > 1023) return;
        short lx = *(short*)(payload + 6);
        short ly = *(short*)(payload + 8);
        short rx = *(short*)(payload + 10);
        short ry = *(short*)(payload + 12);

        uint std = 0;
        if ((b & 0x0010) != 0) std |= 1u << 0;  // a
        if ((b & 0x0020) != 0) std |= 1u << 1;  // b
        if ((b & 0x0040) != 0) std |= 1u << 2;  // x
        if ((b & 0x0080) != 0) std |= 1u << 3;  // y
        if ((b & 0x1000) != 0) std |= 1u << 4;  // lb
        if ((b & 0x2000) != 0) std |= 1u << 5;  // rb
        if ((b & 0x0008) != 0) std |= 1u << 6;  // back (View)
        if ((b & 0x0004) != 0) std |= 1u << 7;  // start (Menu)
        if ((b & 0x4000) != 0) std |= 1u << 8;  // ls
        if ((b & 0x8000) != 0) std |= 1u << 9;  // rs
        if ((b & 0x0100) != 0) std |= 1u << 10; // up
        if ((b & 0x0200) != 0) std |= 1u << 11; // down
        if ((b & 0x0400) != 0) std |= 1u << 12; // left
        if ((b & 0x0800) != 0) std |= 1u << 13; // right

        const uint HighBitsMask = 0xFC000u; // bits 14..19
        lock (slot.Sync)
        {
            slot.PadButtons = (slot.PadButtons & HighBitsMask) | std;
            slot.PadLx = Math.Clamp(lx / 32767.0f, -1.0f, 1.0f);
            slot.PadLy = Math.Clamp(ly / 32767.0f, -1.0f, 1.0f);
            slot.PadRx = Math.Clamp(rx / 32767.0f, -1.0f, 1.0f);
            slot.PadRy = Math.Clamp(ry / 32767.0f, -1.0f, 1.0f);
            slot.PadLt = lt10 / 1023.0f;
            slot.PadRt = rt10 / 1023.0f;
            slot.HasPad = 1;
            slot.PadPackets++;
            slot.LastHighResPadTick = Environment.TickCount64;
        }
    }

    private static void DecodeTelemetry(GipSlot slot, byte* payload)
    {
        short rawGx = (short)(payload[13] | (payload[14] << 8));
        short rawGz = (short)(payload[15] | (payload[16] << 8));
        short rawGy = (short)(payload[17] | (payload[18] << 8));
        short rawAx = (short)(payload[19] | (payload[20] << 8));
        short rawAz = (short)(payload[21] | (payload[22] << 8));
        short rawAy = (short)(payload[23] | (payload[24] << 8));

        uint ex = 0;
        if ((payload[53] & 0x08) != 0) ex |= 1u << 0; // lp1 (L4)
        if ((payload[53] & 0x10) != 0) ex |= 1u << 1; // rp1 (R4)
        if ((payload[54] & 0x01) != 0) ex |= 1u << 2; // lp2 (L5)
        if ((payload[54] & 0x02) != 0) ex |= 1u << 3; // rp2 (R5)
        if ((payload[53] & 0x02) != 0) ex |= 1u << 4; // misc (Share)
        if ((payload[53] & 0x01) != 0) ex |= 1u << 5; // guide (Xbox)

        uint hi = 0;
        if ((payload[53] & 0x01) != 0) hi |= 1u << 14; // guide
        if ((payload[53] & 0x02) != 0) hi |= 1u << 15; // misc (Share)
        if ((payload[53] & 0x08) != 0) hi |= 1u << 16; // lp1 (L4)
        if ((payload[53] & 0x10) != 0) hi |= 1u << 17; // rp1 (R4)
        if ((payload[54] & 0x01) != 0) hi |= 1u << 18; // lp2 (L5)
        if ((payload[54] & 0x02) != 0) hi |= 1u << 19; // rp2 (R5)

        uint std = (payload[51] & 0x0F) switch
        {
            0 => (1u << 10),
            1 => (1u << 10) | (1u << 13),
            2 => (1u << 13),
            3 => (1u << 11) | (1u << 13),
            4 => (1u << 11),
            5 => (1u << 11) | (1u << 12),
            6 => (1u << 12),
            7 => (1u << 10) | (1u << 12),
            _ => 0u,
        };
        if ((payload[51] & 0x10) != 0) std |= 1u << 2; // x
        if ((payload[51] & 0x20) != 0) std |= 1u << 0; // a
        if ((payload[51] & 0x40) != 0) std |= 1u << 1; // b
        if ((payload[51] & 0x80) != 0) std |= 1u << 3; // y
        if ((payload[52] & 0x01) != 0) std |= 1u << 4; // lb
        if ((payload[52] & 0x02) != 0) std |= 1u << 5; // rb
        if ((payload[52] & 0x10) != 0) std |= 1u << 6; // back (View)
        if ((payload[52] & 0x20) != 0) std |= 1u << 7; // start (Menu)
        if ((payload[52] & 0x40) != 0) std |= 1u << 8; // ls
        if ((payload[52] & 0x80) != 0) std |= 1u << 9; // rs

        byte ltRaw = payload[8] > 0 ? payload[8] : (payload[55] > 8 ? payload[55] : (byte)0);
        byte rtRaw = payload[9] > 0 ? payload[9] : (payload[56] > 8 ? payload[56] : (byte)0);
        float lt = ltRaw / 255.0f;
        float rt = rtRaw / 255.0f;
        long now = Environment.TickCount64;

        lock (slot.Sync)
        {
            slot.Gx = rawGx * G_SCALE;
            slot.Gy = rawGy * G_SCALE;
            slot.Gz = -rawGz * G_SCALE;
            slot.Ax = rawAx * A_SCALE;
            slot.Ay = rawAy * A_SCALE;
            slot.Az = -rawAz * A_SCALE;
            slot.ExtraMask = ex;
            slot.Lt = lt;
            slot.Rt = rt;
            slot.Packets++;
            slot.HasTelemetry = 1;
            slot.LastTelemetryTick = now;
            if (now - slot.LastHighResPadTick >= 150)
            {
                slot.PadButtons = std | hi;
                slot.PadLx = Axis8ToNorm(payload[1]);
                slot.PadLy = -Axis8ToNorm(payload[2]);
                slot.PadRx = Axis8ToNorm(payload[3]);
                slot.PadRy = -Axis8ToNorm(payload[4]);
                slot.PadLt = lt;
                slot.PadRt = rt;
                slot.HasPad = 1;
                slot.PadPackets++;
            }
            else
            {
                slot.PadButtons = (slot.PadButtons & 0x3FFFu) | hi;
            }
        }
    }

    private static void RunGipPump(
        IntPtr device, ushort wantVid, ushort wantPid,
        Func<bool> shouldStop,
        Action<ushort, byte[]>? onFrame,
        GipSlot? directSlot,
        string transportLabel)
    {
        IntPtr mem = VirtualAlloc(IntPtr.Zero, 4 * 4096, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
        if (mem == IntPtr.Zero) return;
        NativeOverlapped* ops = (NativeOverlapped*)NativeMemory.AllocZeroed(4, (nuint)sizeof(NativeOverlapped));
        IntPtr* events = stackalloc IntPtr[4];
        bool* pending = stackalloc bool[4];
        byte[] frameBuf = new byte[64];
        bool timerOk = timeBeginPeriod(1) == 0;

        try
        {
            byte* basePtr = (byte*)mem;
            for (int i = 0; i < 4; i++)
            {
                events[i] = CreateEventW(IntPtr.Zero, 1, 0, IntPtr.Zero);
                ops[i] = new NativeOverlapped { hEvent = events[i] };
                uint tr = 0;
                if (ReadFile(device, basePtr + i * 4096, 4096, out tr, &ops[i]) != 0 ||
                    Marshal.GetLastWin32Error() == ERROR_IO_PENDING)
                {
                    pending[i] = true;
                }
            }

            uint subFlags = 0x0F38;
            GipControl(device, IOCTL_GIP_SUBSCRIPTION, &subFlags, 4);
            GipControl(device, IOCTL_GIP_ENUMERATE, null, 0);

            ulong target = 0;
            ushort matchedPid = wantPid;
            long startedAt = Environment.TickCount64;
            long lastTelemetry = startedAt;
            long nextHeartbeat = 0;
            long nextReprime = startedAt + 1500;
            ulong fallbackTarget = 0;
            ushort fallbackPid = 0;
            bool beginPending = true;
            int hbFails = 0;

            if (directSlot != null)
            {
                lock (directSlot.Sync)
                    directSlot.Status = $"{transportLabel} — waiting for GameSir GIP arrival...";
            }

            while (!shouldStop())
            {
                uint wait = WaitForMultipleObjects(4, events, 0, 10);
                if (wait >= WAIT_OBJECT_0 && wait < WAIT_OBJECT_0 + 4)
                {
                    int idx = (int)(wait - WAIT_OBJECT_0);
                    uint transferred = 0;
                    pending[idx] = false;
                    if (GetOverlappedResult(device, &ops[idx], out transferred, 0) == 0)
                        break;

                    byte* buf = basePtr + idx * 4096;
                    uint off = 0;
                    while (off + (uint)sizeof(GipHeader) <= transferred)
                    {
                        GipHeader hdr = *(GipHeader*)(buf + off);
                        uint avail = transferred - off - (uint)sizeof(GipHeader);
                        if (hdr.Length > avail) break;
                        byte* payload = buf + off + (uint)sizeof(GipHeader);

                        if (hdr.Command == 2 && (hdr.Flags & 0x20) != 0 && hdr.Length >= 12)
                        {
                            ulong arrival = *(ulong*)payload;
                            ushort av = *(ushort*)(payload + 8);
                            ushort ap = *(ushort*)(payload + 10);
                            if (av == wantVid && arrival == hdr.Device)
                            {
                                if (wantPid == 0 || ap == wantPid)
                                {
                                    target = hdr.Device;
                                    matchedPid = ap;
                                    beginPending = true;
                                    nextHeartbeat = 0;
                                    lastTelemetry = Environment.TickCount64;
                                    if (directSlot != null)
                                    {
                                        lock (directSlot.Sync)
                                            directSlot.Status = $"{transportLabel} ({av:X4}:{ap:X4}) — streaming";
                                    }
                                }
                                else if (fallbackTarget == 0)
                                {
                                    fallbackTarget = hdr.Device;
                                    fallbackPid = ap;
                                }
                            }
                        }
                        else if (target != 0 && hdr.Device == target && hdr.Command == 0x10 &&
                                 hdr.Length == 60 && payload[0] == 0xE0)
                        {
                            lastTelemetry = Environment.TickCount64;
                            if (directSlot != null)
                                DecodeTelemetry(directSlot, payload);
                            if (onFrame != null)
                            {
                                frameBuf[0] = 0xE0;
                                frameBuf[1] = 0x01;
                                frameBuf[2] = (byte)(matchedPid & 0xFF);
                                frameBuf[3] = (byte)((matchedPid >> 8) & 0xFF);
                                Marshal.Copy((IntPtr)payload, frameBuf, 4, 60);
                                onFrame(matchedPid, frameBuf);
                            }
                        }
                        else if (target != 0 && hdr.Device == target && hdr.Command == 0x20 &&
                                 hdr.Length >= 14 && (hdr.Flags & 0xC0) == 0)
                        {
                            uint copyLen = Math.Min(32u, hdr.Length);
                            if (directSlot != null)
                                DecodePad20(directSlot, payload, copyLen);
                            if (onFrame != null)
                            {
                                Array.Clear(frameBuf, 0, frameBuf.Length);
                                frameBuf[0] = 0x20;
                                frameBuf[1] = (byte)copyLen;
                                frameBuf[2] = (byte)(matchedPid & 0xFF);
                                frameBuf[3] = (byte)((matchedPid >> 8) & 0xFF);
                                Marshal.Copy((IntPtr)payload, frameBuf, 4, (int)copyLen);
                                onFrame(matchedPid, frameBuf);
                            }
                        }

                        off += (uint)sizeof(GipHeader) + hdr.Length;
                    }

                    ResetEvent(events[idx]);
                    ops[idx] = new NativeOverlapped { hEvent = events[idx] };
                    uint tr2 = 0;
                    if (ReadFile(device, basePtr + idx * 4096, 4096, out tr2, &ops[idx]) != 0 ||
                        Marshal.GetLastWin32Error() == ERROR_IO_PENDING)
                    {
                        pending[idx] = true;
                    }
                }
                else if (wait == WAIT_FAILED)
                {
                    break;
                }

                long now = Environment.TickCount64;
                if (target == 0 && fallbackTarget != 0 && now - startedAt >= 1000)
                {
                    target = fallbackTarget;
                    matchedPid = fallbackPid;
                    beginPending = true;
                    nextHeartbeat = 0;
                    lastTelemetry = now;
                }
                if (target != 0 && now - lastTelemetry >= 1500 && now >= nextReprime)
                {
                    GipControl(device, IOCTL_GIP_ENUMERATE, null, 0);
                    beginPending = true;
                    nextHeartbeat = 0;
                    nextReprime = now + 1500;
                }
                if (target != 0 && now >= nextHeartbeat)
                {
                    bool ok = true;
                    if (beginPending)
                    {
                        ok = SendGipCmd0F(device, target, beginSession: true);
                        beginPending = false;
                    }
                    if (ok)
                        ok = SendGipCmd0F(device, target, beginSession: false);

                    if (ok)
                    {
                        hbFails = 0;
                    }
                    else
                    {
                        hbFails++;
                        if (hbFails >= 8)
                            break;
                    }
                    nextHeartbeat = now + 250;
                }
            }
        }
        finally
        {
            CancelIoEx(device, null);
            for (int i = 0; i < 4; i++)
            {
                if (pending[i])
                    GetOverlappedResult(device, &ops[i], out _, 1);
                if (events[i] != IntPtr.Zero)
                    CloseHandle(events[i]);
            }
            NativeMemory.Free(ops);
            VirtualFree(mem, UIntPtr.Zero, MEM_RELEASE);
            if (timerOk) timeEndPeriod(1);
        }
    }

    // ── Ephemeral LocalSystem Service Broker ──

    public static void CleanupStaleService()
    {
        IntPtr scm = OpenSCManagerW(null, null, SC_MANAGER_ALL_ACCESS);
        if (scm == IntPtr.Zero) return;
        try
        {
            IntPtr svc = OpenServiceW(scm, ServiceName, SERVICE_ALL_ACCESS);
            if (svc == IntPtr.Zero) return;
            try
            {
                ControlService(svc, SERVICE_CONTROL_STOP, out _);
                DeleteService(svc);
            }
            finally
            {
                CloseServiceHandle(svc);
            }
        }
        finally
        {
            CloseServiceHandle(scm);
        }
    }

    private static string StageBrokerExecutable(string srcBrokerExe)
    {
        try
        {
            string dir = Path.GetDirectoryName(StagedBrokerPath) ?? "";
            if (string.IsNullOrEmpty(dir)) return srcBrokerExe;
            Directory.CreateDirectory(dir);
            static void CopyIfNeeded(string src, string dst)
            {
                if (!File.Exists(src)) return;
                bool need = !File.Exists(dst);
                if (!need)
                {
                    var si = new FileInfo(src);
                    var di = new FileInfo(dst);
                    need = si.Length != di.Length || si.LastWriteTimeUtc != di.LastWriteTimeUtc;
                }
                if (need)
                    File.Copy(src, dst, overwrite: true);
            }
            string srcDir = Path.GetDirectoryName(srcBrokerExe) ?? "";
            CopyIfNeeded(srcBrokerExe, StagedBrokerPath);
            string srcDll = Path.Combine(srcDir, "HmBridge.dll");
            string dstDll = Path.Combine(dir, "HmBridge.dll");
            CopyIfNeeded(srcDll, dstDll);
            return File.Exists(StagedBrokerPath) ? StagedBrokerPath : srcBrokerExe;
        }
        catch (Exception ex)
        {
            s_lastSvcErr = $"stage:{ex.Message}";
            return srcBrokerExe;
        }
    }

    private static bool TryStartBrokerService(string exePath, string pipeShort, ushort vid, ushort pid)
    {
        s_lastSvcErr = "";
        if (string.IsNullOrWhiteSpace(exePath) || !File.Exists(exePath))
        {
            s_lastSvcErr = "broker missing";
            return false;
        }

        CleanupStaleService();
        // Give SCM/process a brief moment to release file locks before overwriting staged binaries
        Thread.Sleep(50);
        string launchPath = StageBrokerExecutable(exePath);

        IntPtr scm = OpenSCManagerW(null, null, SC_MANAGER_ALL_ACCESS);
        if (scm == IntPtr.Zero)
        {
            s_lastSvcErr = $"OpenSCManager err={Marshal.GetLastWin32Error()}";
            return false;
        }
        try
        {
            string cmd = $"\"{launchPath}\" {pipeShort} {vid} {pid}";
            IntPtr svc = IntPtr.Zero;
            for (int attempt = 0; attempt < 20; attempt++)
            {
                svc = CreateServiceW(
                    scm, ServiceName, "HID Fuser Xbox GIP Telemetry Broker",
                    SERVICE_ALL_ACCESS, SERVICE_WIN32_OWN_PROCESS, SERVICE_DEMAND_START,
                    SERVICE_ERROR_NORMAL, cmd, null, IntPtr.Zero, null, null, null);
                if (svc != IntPtr.Zero)
                    break;
                uint err = (uint)Marshal.GetLastWin32Error();
                if (err == ERROR_SERVICE_EXISTS)
                {
                    CleanupStaleService();
                    Thread.Sleep(100);
                }
                else if (err == ERROR_SERVICE_MARKED_FOR_DELETE)
                {
                    Thread.Sleep(100);
                }
                else
                {
                    s_lastSvcErr = $"CreateService err={err}";
                    return false;
                }
            }
            if (svc == IntPtr.Zero)
            {
                s_lastSvcErr = $"CreateService timeout err={Marshal.GetLastWin32Error()}";
                return false;
            }
            try
            {
                if (StartServiceW(svc, 0, IntPtr.Zero) == 0)
                {
                    uint serr = (uint)Marshal.GetLastWin32Error();
                    if (serr != ERROR_SERVICE_ALREADY_RUNNING)
                    {
                        s_lastSvcErr = $"StartService err={serr}";
                        DeleteService(svc);
                        return false;
                    }
                }
                return true;
            }
            finally
            {
                CloseServiceHandle(svc);
            }
        }
        finally
        {
            CloseServiceHandle(scm);
        }
    }

    private static void ReportSvcStatus(uint state, uint exitCode = 0)
    {
        if (s_svcStatusHandle == IntPtr.Zero) return;
        SERVICE_STATUS st = new()
        {
            dwServiceType = SERVICE_WIN32_OWN_PROCESS,
            dwCurrentState = state,
            dwControlsAccepted = state == SERVICE_RUNNING ? SERVICE_ACCEPT_STOP : 0,
            dwWin32ExitCode = exitCode,
        };
        SetServiceStatus(s_svcStatusHandle, ref st);
    }

    [UnmanagedCallersOnly(CallConvs = [typeof(CallConvStdcall)])]
    private static void ServiceCtrlHandler(uint control)
    {
        if (control == SERVICE_CONTROL_STOP)
        {
            ReportSvcStatus(SERVICE_STOP_PENDING);
            if (s_svcStopEvent != IntPtr.Zero)
                SetEvent(s_svcStopEvent);
        }
    }

    [UnmanagedCallersOnly(CallConvs = [typeof(CallConvStdcall)])]
    private static void ServiceMain(uint argc, IntPtr* argv)
    {
        s_svcStopEvent = CreateEventW(IntPtr.Zero, 1, 0, IntPtr.Zero);
        s_svcStatusHandle = RegisterServiceCtrlHandlerW(ServiceName, &ServiceCtrlHandler);
        if (s_svcStatusHandle == IntPtr.Zero) return;

        ReportSvcStatus(SERVICE_START_PENDING);
        ReportSvcStatus(SERVICE_RUNNING);

        bool timerOk = timeBeginPeriod(1) == 0;
        uint exitCode = 0;
        IntPtr pipe = INVALID_HANDLE_VALUE;
        IntPtr sd = IntPtr.Zero;
        IntPtr gip = INVALID_HANDLE_VALUE;
        try
        {
            if (ConvertStringSecurityDescriptorToSecurityDescriptorW(
                    "D:(A;;GA;;;SY)(A;;GA;;;BA)", 1, out sd, out _) == 0)
            {
                exitCode = 1;
                return;
            }
            SECURITY_ATTRIBUTES sa = new() { nLength = (uint)sizeof(SECURITY_ATTRIBUTES), lpSecurityDescriptor = sd };
            string pipePath = @"\\.\pipe\" + s_svcPipeName;
            pipe = CreateNamedPipeW(
                pipePath, PIPE_ACCESS_OUTBOUND | FILE_FLAG_OVERLAPPED,
                PIPE_TYPE_BYTE | PIPE_WAIT, 1, 65536, 4096, 0, ref sa);
            if (pipe == INVALID_HANDLE_VALUE || pipe == IntPtr.Zero)
            {
                exitCode = 2;
                return;
            }

            IntPtr connEv = CreateEventW(IntPtr.Zero, 1, 0, IntPtr.Zero);
            bool connected = false;
            try
            {
                NativeOverlapped connOp = new() { hEvent = connEv };
                if (ConnectNamedPipe(pipe, &connOp) != 0)
                {
                    connected = true;
                }
                else
                {
                    uint err = (uint)Marshal.GetLastWin32Error();
                    if (err == ERROR_PIPE_CONNECTED)
                    {
                        connected = true;
                    }
                    else if (err == ERROR_IO_PENDING)
                    {
                        IntPtr* hs = stackalloc IntPtr[2];
                        hs[0] = connEv;
                        hs[1] = s_svcStopEvent;
                        if (WaitForMultipleObjects(2, hs, 0, 15000) == WAIT_OBJECT_0)
                            connected = GetOverlappedResult(pipe, &connOp, out _, 0) != 0;
                        else
                            CancelIoEx(pipe, &connOp);
                    }
                }
            }
            finally
            {
                if (connEv != IntPtr.Zero) CloseHandle(connEv);
            }
            if (!connected)
            {
                exitCode = 3;
                return;
            }

            gip = CreateFileW(@"\\.\XboxGIP_Admin", GENERIC_READ | GENERIC_WRITE,
                FILE_SHARE_READ | FILE_SHARE_WRITE, IntPtr.Zero, OPEN_EXISTING,
                FILE_FLAG_OVERLAPPED | FILE_FLAG_NO_BUFFERING, IntPtr.Zero);
            if (gip == INVALID_HANDLE_VALUE || gip == IntPtr.Zero)
            {
                exitCode = 4;
                return;
            }

            bool pipeAlive = true;
            IntPtr writeEv = CreateEventW(IntPtr.Zero, 1, 0, IntPtr.Zero);
            try
            {
                IntPtr* writeWait = stackalloc IntPtr[2];
                writeWait[0] = writeEv;
                writeWait[1] = s_svcStopEvent;
                RunGipPump(
                    gip, s_svcVid, s_svcPid,
                    () => !pipeAlive || WaitForSingleObject(s_svcStopEvent, 0) == WAIT_OBJECT_0,
                    (_, frame) =>
                    {
                        fixed (byte* fp = frame)
                        {
                            ResetEvent(writeEv);
                            NativeOverlapped wop = new() { hEvent = writeEv };
                            uint written = 0;
                            if (WriteFile(pipe, fp, (uint)frame.Length, out written, &wop) != 0)
                                return;
                            if (Marshal.GetLastWin32Error() != ERROR_IO_PENDING)
                            {
                                pipeAlive = false;
                                return;
                            }
                            uint w = WaitForMultipleObjects(2, writeWait, 0, 250);
                            if (w == WAIT_OBJECT_0 && GetOverlappedResult(pipe, &wop, out written, 0) != 0 && written == frame.Length)
                                return;
                            CancelIoEx(pipe, &wop);
                            GetOverlappedResult(pipe, &wop, out written, 1);
                            pipeAlive = false;
                        }
                    },
                    null,
                    "XboxGIP_Admin (SYSTEM)");
            }
            finally
            {
                if (writeEv != IntPtr.Zero) CloseHandle(writeEv);
            }
        }
        finally
        {
            if (gip != INVALID_HANDLE_VALUE && gip != IntPtr.Zero) CloseHandle(gip);
            if (pipe != INVALID_HANDLE_VALUE && pipe != IntPtr.Zero) CloseHandle(pipe);
            if (sd != IntPtr.Zero) LocalFree(sd);
            if (s_svcStopEvent != IntPtr.Zero) { CloseHandle(s_svcStopEvent); s_svcStopEvent = IntPtr.Zero; }
            if (timerOk) timeEndPeriod(1);
            ReportSvcStatus(SERVICE_STOPPED, exitCode);
        }
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_gip_run_service")]
    public static int RunService(byte* pipeShortNameUtf8, ushort vid, ushort pid)
    {
        s_svcPipeName = ReadUtf8(pipeShortNameUtf8);
        s_svcVid = vid == 0 ? GAMESIR_VID : vid;
        s_svcPid = pid;
        if (string.IsNullOrWhiteSpace(s_svcPipeName))
            return -1;

        IntPtr namePtr = Marshal.StringToCoTaskMemUni(ServiceName);
        try
        {
            SERVICE_TABLE_ENTRYW* table = stackalloc SERVICE_TABLE_ENTRYW[2];
            table[0] = new SERVICE_TABLE_ENTRYW { lpServiceName = namePtr, lpServiceProc = &ServiceMain };
            table[1] = default;
            return StartServiceCtrlDispatcherW(table) != 0 ? 0 : -Marshal.GetLastWin32Error();
        }
        finally
        {
            Marshal.FreeCoTaskMem(namePtr);
        }
    }

    // ── Client worker (persistent auto-reconnecting pipe broker or direct fallback) ──

    private static bool HasXInput1000HzGameSir()
    {
        foreach (var d in EnumerateAllGameSirDevices())
        {
            if (d.Mode == "xinput_1000hz")
                return true;
        }
        return false;
    }

    private static void RunClientWorker(GipSlot slot, string exePath)
    {
        byte* buf = stackalloc byte[4096];
        int attempt = 0;
        try
        {
            while (!slot.StopRequested)
            {
                attempt++;
                string pipeShort = $"HIDFuserGip_{Environment.ProcessId}_{attempt}_{Environment.TickCount64 & 0xFFFF}";
                string pipeFull = @"\\.\pipe\" + pipeShort;

                bool startedBroker = false;
                if (!string.IsNullOrWhiteSpace(exePath) && File.Exists(exePath))
                {
                    startedBroker = TryStartBrokerService(exePath, pipeShort, slot.Vid, slot.Pid);
                }

                if (startedBroker)
                {
                    slot.OwnsService = true;
                    IntPtr pipe = INVALID_HANDLE_VALUE;
                    long deadline = Environment.TickCount64 + 8000;
                    while (!slot.StopRequested && Environment.TickCount64 < deadline)
                    {
                        pipe = CreateFileW(pipeFull, GENERIC_READ, 0, IntPtr.Zero, OPEN_EXISTING, FILE_FLAG_OVERLAPPED, IntPtr.Zero);
                        if (pipe != INVALID_HANDLE_VALUE && pipe != IntPtr.Zero)
                            break;
                        Thread.Sleep(100);
                    }

                    if (pipe != INVALID_HANDLE_VALUE && pipe != IntPtr.Zero)
                    {
                        IntPtr readEv = CreateEventW(IntPtr.Zero, 1, 0, IntPtr.Zero);
                        try
                        {
                            lock (slot.Sync)
                                slot.Status = "XboxGIP_Admin (SYSTEM) — waiting for telemetry...";
                            bool gotAnyInRun = false;
                            uint carry = 0;
                            long lastProgress = Environment.TickCount64;
                            while (!slot.StopRequested)
                            {
                                long stallMs = gotAnyInRun ? 4000 : 6000;
                                ResetEvent(readEv);
                                NativeOverlapped op = new() { hEvent = readEv };
                                uint n = 0;
                                int ok = ReadFile(pipe, buf + carry, 4096 - carry, out n, &op);
                                if (ok == 0)
                                {
                                    uint err = (uint)Marshal.GetLastWin32Error();
                                    if (err != ERROR_IO_PENDING)
                                        break;
                                    bool ready = false;
                                    while (!slot.StopRequested)
                                    {
                                        uint w = WaitForSingleObject(readEv, 250);
                                        if (w == WAIT_OBJECT_0)
                                        {
                                            if (GetOverlappedResult(pipe, &op, out n, 0) == 0 || n == 0)
                                                break;
                                            ready = true;
                                            break;
                                        }
                                        if (w != WAIT_TIMEOUT || Environment.TickCount64 - lastProgress >= stallMs)
                                        {
                                            CancelIoEx(pipe, &op);
                                            GetOverlappedResult(pipe, &op, out _, 1);
                                            break;
                                        }
                                    }
                                    if (!ready)
                                        break;
                                }
                                else if (n == 0)
                                {
                                    break;
                                }

                                lastProgress = Environment.TickCount64;
                                uint total = carry + n;
                                uint off = 0;
                                bool updated = false;
                                while (off + 64 <= total)
                                {
                                    byte* f = buf + off;
                                    if (f[0] == 0xE0 && f[1] == 0x01 && f[4] == 0xE0)
                                    {
                                        gotAnyInRun = true;
                                        DecodeTelemetry(slot, f + 4);
                                        updated = true;
                                    }
                                    else if (f[0] == 0x20 && f[1] >= 14 && f[1] <= 32)
                                    {
                                        gotAnyInRun = true;
                                        DecodePad20(slot, f + 4, f[1]);
                                        updated = true;
                                    }
                                    off += 64;
                                }
                                if (updated)
                                {
                                    lock (slot.Sync)
                                        slot.Status = $"XboxGIP_Admin (SYSTEM), {slot.Packets} gyro / {slot.PadPackets} pad pkts";
                                }
                                carry = total - off;
                                if (carry > 0 && off > 0)
                                {
                                    Buffer.MemoryCopy(buf + off, buf, 4096, carry);
                                }
                            }
                        }
                        finally
                        {
                            if (readEv != IntPtr.Zero) CloseHandle(readEv);
                            CloseHandle(pipe);
                        }
                    }

                    CleanupStaleService();
                    slot.OwnsService = false;
                    if (slot.StopRequested) break;

                    lock (slot.Sync)
                        slot.Status = "XboxGIP_Admin (SYSTEM) reconnecting...";
                    Thread.Sleep(400);
                    if (HasXInput1000HzGameSir())
                    {
                        SwitchFromXInputCore();
                        Thread.Sleep(400);
                    }
                    continue;
                }

                // Broker could not start -> try direct handle
                IntPtr direct = OpenXboxGipDirect(out string label);
                if (direct == INVALID_HANDLE_VALUE || direct == IntPtr.Zero)
                {
                    lock (slot.Sync)
                        slot.Status = $"XboxGIP retry ({s_lastSvcErr}); close GameSir Nexus";
                    Thread.Sleep(750);
                    continue;
                }
                try
                {
                    RunGipPump(direct, slot.Vid, slot.Pid, () => slot.StopRequested, null, slot, label);
                }
                finally
                {
                    CloseHandle(direct);
                }
                if (slot.StopRequested) break;
                lock (slot.Sync)
                    slot.Status = $"{label} reconnecting...";
                Thread.Sleep(400);
                if (HasXInput1000HzGameSir())
                {
                    SwitchFromXInputCore();
                    Thread.Sleep(400);
                }
            }
        }
        catch (Exception ex)
        {
            lock (slot.Sync)
                slot.Status = $"XboxGIP error: {ex.Message}";
        }
        finally
        {
            slot.Connected = false;
            if (slot.OwnsService)
            {
                try { CleanupStaleService(); } catch { }
                slot.OwnsService = false;
            }
        }
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_gip_open")]
    public static int Open(ushort vid, ushort pid, byte* exePathUtf8)
    {
        string exePath = ReadUtf8(exePathUtf8);
        var slot = new GipSlot
        {
            Vid = vid == 0 ? GAMESIR_VID : vid,
            Pid = pid,
        };
        int handle;
        lock (s_lock)
        {
            handle = s_nextHandle++;
            s_slots[handle] = slot;
        }
        var t = new Thread(() => RunClientWorker(slot, exePath))
        {
            IsBackground = true,
            Name = "HIDFuser.XboxGip",
        };
        slot.Worker = t;
        t.Start();
        return handle;
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_gip_read")]
    public static int Read(
        int handle,
        float* gx, float* gy, float* gz,
        float* ax, float* ay, float* az,
        uint* extraMask,
        float* lt, float* rt,
        uint* packets)
    {
        GipSlot? slot;
        lock (s_lock)
        {
            if (!s_slots.TryGetValue(handle, out slot))
                return -1;
        }
        lock (slot.Sync)
        {
            if (slot.HasTelemetry != 0)
            {
                if (gx != null) *gx = slot.Gx;
                if (gy != null) *gy = slot.Gy;
                if (gz != null) *gz = slot.Gz;
                if (ax != null) *ax = slot.Ax;
                if (ay != null) *ay = slot.Ay;
                if (az != null) *az = slot.Az;
                if (extraMask != null) *extraMask = slot.ExtraMask;
                if (lt != null) *lt = slot.Lt;
                if (rt != null) *rt = slot.Rt;
                if (packets != null) *packets = (uint)slot.Packets;
                return 1;
            }
            if (packets != null) *packets = 0;
        }
        return slot.Connected ? 0 : -1;
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_gip_read_pad")]
    public static int ReadPad(
        int handle,
        uint* buttonsMask,
        float* lx, float* ly, float* rx, float* ry,
        float* lt, float* rt,
        uint* padPackets)
    {
        GipSlot? slot;
        lock (s_lock)
        {
            if (!s_slots.TryGetValue(handle, out slot))
                return -1;
        }
        lock (slot.Sync)
        {
            if (slot.HasPad != 0)
            {
                if (buttonsMask != null) *buttonsMask = slot.PadButtons;
                if (lx != null) *lx = slot.PadLx;
                if (ly != null) *ly = slot.PadLy;
                if (rx != null) *rx = slot.PadRx;
                if (ry != null) *ry = slot.PadRy;
                if (lt != null) *lt = slot.PadLt;
                if (rt != null) *rt = slot.PadRt;
                if (padPackets != null) *padPackets = (uint)slot.PadPackets;
                return 1;
            }
            if (padPackets != null) *padPackets = 0;
        }
        return slot.Connected ? 0 : -1;
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_gip_status")]
    public static IntPtr Status(int handle)
    {
        GipSlot? slot;
        lock (s_lock)
        {
            if (!s_slots.TryGetValue(handle, out slot))
                return ReplaceUtf8(ref s_statusPtr, "XboxGIP closed");
        }
        string st;
        lock (slot.Sync) st = slot.Status;
        return ReplaceUtf8(ref s_statusPtr, st);
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_gip_close")]
    public static int Close(int handle)
    {
        GipSlot? slot;
        lock (s_lock)
        {
            if (!s_slots.Remove(handle, out slot))
                return 0;
        }
        slot.StopRequested = true;
        if (slot.OwnsService)
        {
            try { CleanupStaleService(); } catch { }
            slot.OwnsService = false;
        }
        try { slot.Worker?.Join(1500); } catch { }
        return 0;
    }

    public static void Shutdown()
    {
        List<GipSlot> all;
        lock (s_lock)
        {
            all = new List<GipSlot>(s_slots.Values);
            s_slots.Clear();
        }
        foreach (var s in all)
        {
            s.StopRequested = true;
        }
        try { CleanupStaleService(); } catch { }
        foreach (var s in all)
        {
            try { s.Worker?.Join(1000); } catch { }
        }
    }
}
