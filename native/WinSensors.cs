using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

namespace HmBridge;

/// <summary>
/// NativeAOT-safe Windows Sensor API (ISensorManager / ISensor / ISensorDataReport)
/// wrapper using direct COM vtable function pointers (no reflection, no [ComImport]).
/// Used to read built-in IMUs on Windows handhelds like the ASUS ROG Xbox Ally X.
/// </summary>
public static unsafe class WinSensors
{
    private const uint COINIT_MULTITHREADED = 0x0;
    private const uint CLSCTX_INPROC_SERVER = 0x1;
    private const int RPC_E_CHANGED_MODE = unchecked((int)0x80010106);

    private static readonly Guid CLSID_SensorManager = new("77A1C827-FCD2-4689-8915-9D613CC5FA3E");
    private static readonly Guid IID_ISensorManager = new("BD77DB67-45A8-42DC-8D00-6DCF15F8377A");
    private static readonly Guid SENSOR_TYPE_GYROMETER_3D = new("09485F5A-759E-42C2-BD4B-A349B75C8643");
    private static readonly Guid SENSOR_TYPE_ACCELEROMETER_3D = new("C2FB0F5F-E2D2-4C78-BCD0-352A9582819D");
    private static readonly Guid SENSOR_CATEGORY_ALL = new("C317C286-C468-4288-9975-D4C4587C442C");
    private static readonly Guid MOTION_FMT = new("3F8A69A2-07C5-4E48-A965-CD797AAB56D5");

    private static readonly PROPERTYKEY KEY_ACCEL_X = new(MOTION_FMT, 2);
    private static readonly PROPERTYKEY KEY_ACCEL_Y = new(MOTION_FMT, 3);
    private static readonly PROPERTYKEY KEY_ACCEL_Z = new(MOTION_FMT, 4);
    private static readonly PROPERTYKEY KEY_GYRO_X = new(MOTION_FMT, 10);
    private static readonly PROPERTYKEY KEY_GYRO_Y = new(MOTION_FMT, 11);
    private static readonly PROPERTYKEY KEY_GYRO_Z = new(MOTION_FMT, 12);

    private const float DEG_TO_RAD = MathF.PI / 180.0f;
    private const float G_TO_MPS2 = 9.80665f;

    [StructLayout(LayoutKind.Sequential)]
    private struct PROPERTYKEY
    {
        public Guid fmtid;
        public uint pid;

        public PROPERTYKEY(Guid f, uint p)
        {
            fmtid = f;
            pid = p;
        }
    }

    [StructLayout(LayoutKind.Explicit, Size = 24)]
    private struct PROPVARIANT
    {
        [FieldOffset(0)] public ushort vt;
        [FieldOffset(8)] public int iVal;
        [FieldOffset(8)] public uint uVal;
        [FieldOffset(8)] public float fltVal;
        [FieldOffset(8)] public double dblVal;

        public bool TryAsDouble(out double value)
        {
            switch (vt)
            {
                case 3:  value = iVal; return true;   // VT_I4
                case 19: value = uVal; return true;   // VT_UI4
                case 4:  value = fltVal; return true; // VT_R4
                case 5:  value = dblVal; return true; // VT_R8
                default: value = 0.0; return false;
            }
        }
    }

    [DllImport("ole32.dll")]
    private static extern int CoInitializeEx(IntPtr pvReserved, uint dwCoInit);

    [DllImport("ole32.dll")]
    private static extern int CoCreateInstance(
        ref Guid rclsid,
        IntPtr pUnkOuter,
        uint dwClsContext,
        ref Guid riid,
        out IntPtr ppv);

    [DllImport("ole32.dll")]
    private static extern int PropVariantClear(ref PROPVARIANT pvar);

    [DllImport("oleaut32.dll")]
    private static extern void SysFreeString(IntPtr bstr);

    private sealed class SensorSlot
    {
        public IntPtr Gyro;
        public IntPtr Accel;
    }

    private static readonly object s_lock = new();
    private static readonly Dictionary<int, SensorSlot> s_sensorSlots = new();
    private static int s_nextHandle = 1;
    private static IntPtr s_jsonPtr;

    private static void EnsureCom()
    {
        int hr = CoInitializeEx(IntPtr.Zero, COINIT_MULTITHREADED);
        // Ignore S_OK, S_FALSE, and RPC_E_CHANGED_MODE (thread already initialized STA/MTA).
        _ = hr == RPC_E_CHANGED_MODE;
    }

    private static void* VtblSlot(IntPtr obj, int slot)
    {
        void** vtbl = *(void***)obj;
        return vtbl[slot];
    }

    private static void ComRelease(IntPtr obj)
    {
        if (obj == IntPtr.Zero) return;
        var fn = (delegate* unmanaged[Stdcall]<IntPtr, uint>)VtblSlot(obj, 2);
        fn(obj);
    }

    private static int MgrGetSensorsByCategory(IntPtr mgr, Guid cat, out IntPtr collection)
    {
        collection = IntPtr.Zero;
        IntPtr col = IntPtr.Zero;
        var fn = (delegate* unmanaged[Stdcall]<IntPtr, Guid*, IntPtr*, int>)VtblSlot(mgr, 3);
        int hr = fn(mgr, &cat, &col);
        collection = col;
        return hr;
    }

    private static int MgrGetSensorsByType(IntPtr mgr, Guid type, out IntPtr collection)
    {
        collection = IntPtr.Zero;
        IntPtr col = IntPtr.Zero;
        var fn = (delegate* unmanaged[Stdcall]<IntPtr, Guid*, IntPtr*, int>)VtblSlot(mgr, 4);
        int hr = fn(mgr, &type, &col);
        collection = col;
        return hr;
    }

    private static int ColGetAt(IntPtr col, uint index, out IntPtr sensor)
    {
        sensor = IntPtr.Zero;
        IntPtr s = IntPtr.Zero;
        var fn = (delegate* unmanaged[Stdcall]<IntPtr, uint, IntPtr*, int>)VtblSlot(col, 3);
        int hr = fn(col, index, &s);
        sensor = s;
        return hr;
    }

    private static int ColGetCount(IntPtr col, out uint count)
    {
        uint c = 0;
        var fn = (delegate* unmanaged[Stdcall]<IntPtr, uint*, int>)VtblSlot(col, 4);
        int hr = fn(col, &c);
        count = c;
        return hr;
    }

    private static int SensorGetType(IntPtr sensor, out Guid type)
    {
        Guid g = Guid.Empty;
        var fn = (delegate* unmanaged[Stdcall]<IntPtr, Guid*, int>)VtblSlot(sensor, 5);
        int hr = fn(sensor, &g);
        type = g;
        return hr;
    }

    private static string SensorGetFriendlyName(IntPtr sensor)
    {
        IntPtr bstr = IntPtr.Zero;
        var fn = (delegate* unmanaged[Stdcall]<IntPtr, IntPtr*, int>)VtblSlot(sensor, 6);
        int hr = fn(sensor, &bstr);
        if (hr < 0 || bstr == IntPtr.Zero) return string.Empty;
        try
        {
            return Marshal.PtrToStringUni(bstr) ?? string.Empty;
        }
        finally
        {
            SysFreeString(bstr);
        }
    }

    private static bool SensorSupportsField(IntPtr sensor, PROPERTYKEY key)
    {
        short supported = 0;
        var fn = (delegate* unmanaged[Stdcall]<IntPtr, PROPERTYKEY*, short*, int>)VtblSlot(sensor, 11);
        int hr = fn(sensor, &key, &supported);
        return hr >= 0 && supported != 0;
    }

    private static bool SupportsTriplet(IntPtr sensor, PROPERTYKEY kx, PROPERTYKEY ky, PROPERTYKEY kz)
        => SensorSupportsField(sensor, kx) && SensorSupportsField(sensor, ky) && SensorSupportsField(sensor, kz);

    private static bool SensorReadTriplet(
        IntPtr sensor,
        PROPERTYKEY kx, PROPERTYKEY ky, PROPERTYKEY kz,
        out double x, out double y, out double z)
    {
        x = y = z = 0.0;
        if (sensor == IntPtr.Zero) return false;

        IntPtr report = IntPtr.Zero;
        var getData = (delegate* unmanaged[Stdcall]<IntPtr, IntPtr*, int>)VtblSlot(sensor, 13);
        int hr = getData(sensor, &report);
        if (hr < 0 || report == IntPtr.Zero) return false;

        try
        {
            return ReadPropDouble(report, kx, out x)
                && ReadPropDouble(report, ky, out y)
                && ReadPropDouble(report, kz, out z);
        }
        finally
        {
            ComRelease(report);
        }
    }

    private static bool ReadPropDouble(IntPtr report, PROPERTYKEY key, out double val)
    {
        val = 0.0;
        PROPVARIANT pv = default;
        var getVal = (delegate* unmanaged[Stdcall]<IntPtr, PROPERTYKEY*, PROPVARIANT*, int>)VtblSlot(report, 4);
        int hr = getVal(report, &key, &pv);
        try
        {
            if (hr < 0) return false;
            return pv.TryAsDouble(out val);
        }
        finally
        {
            _ = PropVariantClear(ref pv);
        }
    }

    private static IntPtr CreateSensorManager()
    {
        Guid clsid = CLSID_SensorManager;
        Guid iid = IID_ISensorManager;
        int hr = CoCreateInstance(ref clsid, IntPtr.Zero, CLSCTX_INPROC_SERVER, ref iid, out IntPtr mgr);
        return hr >= 0 ? mgr : IntPtr.Zero;
    }

    private static List<IntPtr> CollectSensors(
        IntPtr mgr,
        Guid targetType,
        string nameHint,
        PROPERTYKEY kx, PROPERTYKEY ky, PROPERTYKEY kz)
    {
        var result = new List<IntPtr>();
        IntPtr col = IntPtr.Zero;
        int hr = MgrGetSensorsByType(mgr, targetType, out col);
        if (hr < 0 || col == IntPtr.Zero)
        {
            if (col != IntPtr.Zero) { ComRelease(col); col = IntPtr.Zero; }
            hr = MgrGetSensorsByCategory(mgr, SENSOR_CATEGORY_ALL, out col);
            if (hr < 0 || col == IntPtr.Zero)
            {
                if (col != IntPtr.Zero) ComRelease(col);
                return result;
            }
        }

        try
        {
            if (ColGetCount(col, out uint count) < 0) return result;
            for (uint i = 0; i < count; i++)
            {
                if (ColGetAt(col, i, out IntPtr s) < 0 || s == IntPtr.Zero) continue;
                bool keep = false;
                try
                {
                    bool typeMatch = SensorGetType(s, out Guid sType) >= 0 && sType == targetType;
                    if (!typeMatch)
                    {
                        string fname = SensorGetFriendlyName(s);
                        typeMatch = fname.Contains(nameHint, StringComparison.OrdinalIgnoreCase);
                    }
                    if (typeMatch && SupportsTriplet(s, kx, ky, kz))
                    {
                        result.Add(s);
                        keep = true;
                    }
                }
                finally
                {
                    if (!keep) ComRelease(s);
                }
            }
        }
        finally
        {
            ComRelease(col);
        }

        return result;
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
                    case '\b': sb.Append("\\b"); break;
                    case '\f': sb.Append("\\f"); break;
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

    private static IntPtr SetJson(string json)
    {
        if (s_jsonPtr != IntPtr.Zero)
        {
            Marshal.FreeCoTaskMem(s_jsonPtr);
            s_jsonPtr = IntPtr.Zero;
        }
        s_jsonPtr = Marshal.StringToCoTaskMemUTF8(json);
        return s_jsonPtr;
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_win_sensors_json")]
    public static IntPtr WinSensorsJson()
    {
        lock (s_lock)
        {
            try
            {
                EnsureCom();
                IntPtr mgr = CreateSensorManager();
                if (mgr == IntPtr.Zero) return SetJson("[]");

                var gyros = new List<IntPtr>();
                var accels = new List<IntPtr>();
                try
                {
                    gyros = CollectSensors(mgr, SENSOR_TYPE_GYROMETER_3D, "gyro", KEY_GYRO_X, KEY_GYRO_Y, KEY_GYRO_Z);
                    accels = CollectSensors(mgr, SENSOR_TYPE_ACCELEROMETER_3D, "accel", KEY_ACCEL_X, KEY_ACCEL_Y, KEY_ACCEL_Z);
                    bool hasAccel = accels.Count > 0;

                    var sb = new StringBuilder(256);
                    sb.Append('[');
                    for (int i = 0; i < gyros.Count; i++)
                    {
                        if (i > 0) sb.Append(',');
                        string name = SensorGetFriendlyName(gyros[i]);
                        if (string.IsNullOrWhiteSpace(name)) name = $"Windows Gyrometer #{i}";
                        sb.Append("{\"index\":");
                        sb.Append(i);
                        sb.Append(",\"name\":");
                        AppendJsonEscaped(sb, name);
                        sb.Append(",\"hasAccel\":");
                        sb.Append(hasAccel ? "true" : "false");
                        sb.Append('}');
                    }
                    sb.Append(']');
                    return SetJson(sb.ToString());
                }
                finally
                {
                    foreach (var s in gyros) ComRelease(s);
                    foreach (var s in accels) ComRelease(s);
                    ComRelease(mgr);
                }
            }
            catch
            {
                return SetJson("[]");
            }
        }
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_win_sensor_open")]
    public static int WinSensorOpen(int index)
    {
        if (index < 0) return -1;
        lock (s_lock)
        {
            try
            {
                EnsureCom();
                IntPtr mgr = CreateSensorManager();
                if (mgr == IntPtr.Zero) return -1;

                var gyros = new List<IntPtr>();
                var accels = new List<IntPtr>();
                IntPtr chosenGyro = IntPtr.Zero;
                IntPtr chosenAccel = IntPtr.Zero;
                try
                {
                    gyros = CollectSensors(mgr, SENSOR_TYPE_GYROMETER_3D, "gyro", KEY_GYRO_X, KEY_GYRO_Y, KEY_GYRO_Z);
                    if (index >= gyros.Count) return -1;
                    chosenGyro = gyros[index];
                    gyros[index] = IntPtr.Zero;

                    accels = CollectSensors(mgr, SENSOR_TYPE_ACCELEROMETER_3D, "accel", KEY_ACCEL_X, KEY_ACCEL_Y, KEY_ACCEL_Z);
                    if (accels.Count > 0)
                    {
                        chosenAccel = accels[0];
                        accels[0] = IntPtr.Zero;
                    }

                    int h = s_nextHandle++;
                    s_sensorSlots[h] = new SensorSlot { Gyro = chosenGyro, Accel = chosenAccel };
                    chosenGyro = IntPtr.Zero;
                    chosenAccel = IntPtr.Zero;
                    return h;
                }
                finally
                {
                    if (chosenGyro != IntPtr.Zero) ComRelease(chosenGyro);
                    if (chosenAccel != IntPtr.Zero) ComRelease(chosenAccel);
                    foreach (var s in gyros) ComRelease(s);
                    foreach (var s in accels) ComRelease(s);
                    ComRelease(mgr);
                }
            }
            catch
            {
                return -1;
            }
        }
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_win_sensor_read")]
    public static int WinSensorRead(
        int handle,
        float* gx, float* gy, float* gz,
        float* ax, float* ay, float* az,
        int* hasAccel)
    {
        SensorSlot? slot;
        lock (s_lock)
        {
            if (!s_sensorSlots.TryGetValue(handle, out slot))
                return -1;
        }
        try
        {
            EnsureCom();
            if (!SensorReadTriplet(slot.Gyro, KEY_GYRO_X, KEY_GYRO_Y, KEY_GYRO_Z, out double rx, out double ry, out double rz))
                return 0;

            if (gx != null) *gx = (float)(rx * DEG_TO_RAD);
            if (gy != null) *gy = (float)(ry * DEG_TO_RAD);
            if (gz != null) *gz = (float)(rz * DEG_TO_RAD);

            bool gotAccel = false;
            if (slot.Accel != IntPtr.Zero &&
                SensorReadTriplet(slot.Accel, KEY_ACCEL_X, KEY_ACCEL_Y, KEY_ACCEL_Z, out double alx, out double aly, out double alz))
            {
                if (ax != null) *ax = (float)(alx * G_TO_MPS2);
                if (ay != null) *ay = (float)(aly * G_TO_MPS2);
                if (az != null) *az = (float)(alz * G_TO_MPS2);
                gotAccel = true;
            }
            if (hasAccel != null) *hasAccel = gotAccel ? 1 : 0;
            return 1;
        }
        catch
        {
            return 0;
        }
    }

    [UnmanagedCallersOnly(EntryPoint = "hm_win_sensor_close")]
    public static int WinSensorClose(int handle)
    {
        SensorSlot? slot;
        lock (s_lock)
        {
            if (!s_sensorSlots.Remove(handle, out slot))
                return 0;
        }
        try
        {
            if (slot.Gyro != IntPtr.Zero) ComRelease(slot.Gyro);
            if (slot.Accel != IntPtr.Zero) ComRelease(slot.Accel);
        }
        catch { }
        return 0;
    }
}
