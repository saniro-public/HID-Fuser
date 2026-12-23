#define WIN32_LEAN_AND_MEAN
#include <windows.h>

typedef int (__cdecl *fn_run_service)(const char *pipe_name, unsigned short vid, unsigned short pid);

static const WCHAR *skip_spaces(const WCHAR *p) {
    while (*p == L' ' || *p == L'\t') p++;
    return p;
}

static const WCHAR *next_arg(const WCHAR *p, WCHAR *out, DWORD out_cap) {
    p = skip_spaces(p);
    if (!*p) {
        if (out && out_cap > 0) out[0] = L'\0';
        return p;
    }
    DWORD n = 0;
    BOOL quoted = FALSE;
    if (*p == L'"') {
        quoted = TRUE;
        p++;
    }
    while (*p) {
        if (quoted && *p == L'"') {
            p++;
            break;
        }
        if (!quoted && (*p == L' ' || *p == L'\t')) {
            break;
        }
        if (out && n + 1 < out_cap) {
            out[n++] = *p;
        }
        p++;
    }
    if (out && out_cap > 0) out[n] = L'\0';
    return p;
}

static unsigned short parse_u16_dec(const WCHAR *s, unsigned short fallback) {
    if (!s || !*s) return fallback;
    unsigned int val = 0;
    BOOL any = FALSE;
    while (*s >= L'0' && *s <= L'9') {
        any = TRUE;
        val = val * 10u + (unsigned int)(*s - L'0');
        if (val > 65535u) return fallback;
        s++;
    }
    return any ? (unsigned short)val : fallback;
}

static BOOL build_sibling_dll_path(WCHAR *buf, DWORD cap) {
    DWORD len = GetModuleFileNameW(NULL, buf, cap);
    if (len == 0 || len >= cap) return FALSE;
    DWORD cut = 0;
    BOOL found = FALSE;
    for (DWORD i = 0; i < len; i++) {
        if (buf[i] == L'\\' || buf[i] == L'/') {
            cut = i + 1;
            found = TRUE;
        }
    }
    if (!found) return FALSE;
    const WCHAR *name = L"HmBridge.dll";
    DWORD j = 0;
    while (name[j] != L'\0') {
        if (cut + j + 1 >= cap) return FALSE;
        buf[cut + j] = name[j];
        j++;
    }
    buf[cut + j] = L'\0';
    return TRUE;
}

int WINAPI wWinMain(HINSTANCE hInst, HINSTANCE hPrev, LPWSTR lpCmdLine, int nCmdShow) {
    (void)hInst;
    (void)hPrev;
    (void)lpCmdLine;
    (void)nCmdShow;

    WCHAR arg1[256];
    WCHAR arg2[32];
    WCHAR arg3[32];
    const WCHAR *p = GetCommandLineW();
    p = next_arg(p, NULL, 0);              /* skip argv[0] */
    p = next_arg(p, arg1, 256);            /* pipe name or --selftest */
    p = next_arg(p, arg2, 32);             /* vid (decimal) */
    (void)next_arg(p, arg3, 32);           /* pid (decimal) */

    if (arg1[0] == L'\0') {
        return 2;
    }

    WCHAR dll_path[1024];
    if (!build_sibling_dll_path(dll_path, 1024)) {
        return 3;
    }

    HMODULE mod = LoadLibraryW(dll_path);
    if (!mod) {
        return 3;
    }

    fn_run_service run = (fn_run_service)GetProcAddress(mod, "hm_gip_run_service");
    if (!run) {
        FreeLibrary(mod);
        return 4;
    }

    if (lstrcmpW(arg1, L"--selftest") == 0) {
        FreeLibrary(mod);
        return 0;
    }

    char pipe_utf8[512];
    if (WideCharToMultiByte(CP_UTF8, 0, arg1, -1, pipe_utf8, (int)sizeof(pipe_utf8), NULL, NULL) <= 0) {
        FreeLibrary(mod);
        return 5;
    }

    unsigned short vid = parse_u16_dec(arg2, 0x3537u);
    unsigned short pid = parse_u16_dec(arg3, 0u);
    int rc = run(pipe_utf8, vid, pid);
    FreeLibrary(mod);
    return rc;
}
