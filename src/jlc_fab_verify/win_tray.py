"""Zero-dependency Windows system tray controller for jlc-verify-bridge."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Any, Callable


AUTOSTART_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = "FabVerifyBridge"


def build_autostart_command(
    *,
    executable: str | None = None,
    is_frozen: bool | None = None,
) -> str:
    """Build the Windows HKCU Run command to launch jlc-verify-bridge silently in tray."""
    frozen = bool(getattr(sys, "frozen", False)) if is_frozen is None else bool(is_frozen)
    exe = str(executable if executable is not None else sys.executable).strip()
    if not exe:
        raise ValueError("Executable path must not be empty.")
    if frozen:
        return f'"{exe}" serve --tray --silent'
    return f'"{exe}" -m jlc_fab_verify.eda_bridge serve --tray --silent'


def get_autostart_status(
    *,
    platform: str | None = None,
    reg_mod: Any = None,
) -> dict[str, Any]:
    """Read current-user Windows autostart status without requiring elevation."""
    plat = sys.platform if platform is None else platform
    if plat != "win32":
        return {
            "supported": False,
            "enabled": False,
            "command": None,
            "reason": "开机自启仅支持 Windows 系统。",
        }
    if reg_mod is None:
        import winreg as reg_mod  # type: ignore[no-redef]
    try:
        with reg_mod.OpenKey(reg_mod.HKEY_CURRENT_USER, AUTOSTART_REG_PATH, 0, reg_mod.KEY_READ) as key:
            val, _val_type = reg_mod.QueryValueEx(key, AUTOSTART_VALUE_NAME)
            cmd = str(val or "").strip()
            return {
                "supported": True,
                "enabled": bool(cmd),
                "command": cmd or None,
            }
    except FileNotFoundError:
        return {"supported": True, "enabled": False, "command": None}
    except OSError as exc:
        return {
            "supported": True,
            "enabled": False,
            "command": None,
            "error": str(exc),
        }


def set_autostart_enabled(
    enabled: bool,
    *,
    executable: str | None = None,
    is_frozen: bool | None = None,
    platform: str | None = None,
    reg_mod: Any = None,
) -> dict[str, Any]:
    """Enable or disable current-user Windows autostart via HKCU Run registry key."""
    if not isinstance(enabled, bool):
        raise ValueError("Field 'enabled' must be a boolean.")
    plat = sys.platform if platform is None else platform
    if plat != "win32":
        raise RuntimeError("开机自启仅支持 Windows 系统。")
    if reg_mod is None:
        import winreg as reg_mod  # type: ignore[no-redef]
    if enabled:
        exe = str(executable if executable is not None else sys.executable).strip()
        if not exe or not Path(exe).exists():
            raise ValueError(f"Executable path does not exist: {exe!r}")
        cmd = build_autostart_command(executable=exe, is_frozen=is_frozen)
        with reg_mod.CreateKeyEx(
            reg_mod.HKEY_CURRENT_USER,
            AUTOSTART_REG_PATH,
            0,
            reg_mod.KEY_SET_VALUE,
        ) as key:
            reg_mod.SetValueEx(key, AUTOSTART_VALUE_NAME, 0, reg_mod.REG_SZ, cmd)
        return {"supported": True, "enabled": True, "command": cmd}

    try:
        with reg_mod.OpenKey(
            reg_mod.HKEY_CURRENT_USER,
            AUTOSTART_REG_PATH,
            0,
            reg_mod.KEY_SET_VALUE,
        ) as key:
            reg_mod.DeleteValue(key, AUTOSTART_VALUE_NAME)
    except FileNotFoundError:
        pass
    return {"supported": True, "enabled": False, "command": None}


def _is_loopback_http_url(url: str) -> bool:
    """Return True only for http:// URLs pointing at 127.0.0.1 or localhost."""
    parsed = urllib.parse.urlparse(str(url or "").strip())
    return parsed.scheme == "http" and (parsed.hostname or "").lower() in {"127.0.0.1", "localhost"}


def find_app_mode_browser() -> str | None:
    """Locate Edge or Chrome on Windows to launch a chromeless --app desktop window."""
    if sys.platform != "win32":
        return None

    pf_x86 = os.environ.get("PROGRAMFILES(X86)") or r"C:\Program Files (x86)"
    pf = os.environ.get("PROGRAMFILES") or r"C:\Program Files"
    local_app = os.environ.get("LOCALAPPDATA") or ""

    path_candidates = [
        shutil.which("msedge"),
        shutil.which("msedge.exe"),
        str(Path(pf_x86) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
        str(Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
        str(Path(local_app) / "Microsoft" / "Edge" / "Application" / "msedge.exe") if local_app else None,
        shutil.which("chrome"),
        shutil.which("chrome.exe"),
        str(Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe"),
        str(Path(pf_x86) / "Google" / "Chrome" / "Application" / "chrome.exe"),
        str(Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe") if local_app else None,
    ]
    for cand in path_candidates:
        if cand and Path(cand).is_file():
            return str(cand)
    return None


def reset_app_window_placement(profile_dir: Path | None) -> bool:
    """Clear remembered Chromium/Edge maximized/bounds placement so --window-size is respected."""
    if profile_dir is None:
        return False
    prefs_path = Path(profile_dir) / "Default" / "Preferences"
    if not prefs_path.is_file():
        return False
    try:
        prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return False
    if not isinstance(prefs, dict):
        return False

    changed = False
    browser_sec = prefs.get("browser")
    if isinstance(browser_sec, dict):
        for key in ("window_placement", "app_window_placement"):
            if key in browser_sec:
                browser_sec.pop(key, None)
                changed = True
    profile_sec = prefs.get("profile")
    if isinstance(profile_sec, dict) and "window_placement" in profile_sec:
        profile_sec.pop("window_placement", None)
        changed = True

    if not changed:
        return False
    try:
        prefs_path.write_text(json.dumps(prefs, ensure_ascii=False), encoding="utf-8")
        return True
    except OSError:
        return False


def build_app_window_command(
    browser_exe: str,
    url: str,
    *,
    width: int = 500,
    height: int = 720,
    profile_dir: Path | None = None,
) -> list[str]:
    """Build Chromium --app command flags for a compact chromeless desktop window."""
    cmd = [
        str(browser_exe),
        f"--app={url}",
        f"--window-size={int(width)},{int(height)}",
        "--disable-features=Translate",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if profile_dir is not None:
        cmd.append(f"--user-data-dir={profile_dir}")
    return cmd


def open_desktop_window(
    url: str,
    *,
    width: int = 500,
    height: int = 720,
    fallback_browser: bool = True,
) -> bool:
    """Open a loopback HTTP URL in a standalone chromeless desktop mini-window."""
    if not _is_loopback_http_url(url):
        return False
    if sys.platform == "win32":
        browser_exe = find_app_mode_browser()
        if browser_exe:
            profile_dir = (
                Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir())
                / "FabVerify"
                / "app_window_profile"
            )
            try:
                profile_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                profile_dir = None  # type: ignore[assignment]
            reset_app_window_placement(profile_dir)
            cmd = build_app_window_command(
                browser_exe,
                url,
                width=width,
                height=height,
                profile_dir=profile_dir,
            )
            try:
                subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                )
                return True
            except OSError:
                pass
    if fallback_browser:
        try:
            return bool(webbrowser.open(url))
        except Exception:
            return False
    return False


def should_enable_tray(*, invoked_empty_argv: bool, tray_flag: bool | None) -> bool:
    """Decide whether serve mode should run silently in the Windows system tray."""
    if sys.platform != "win32":
        return False
    if tray_flag is True:
        return True
    if tray_flag is False:
        return False
    if os.environ.get("JLC_BRIDGE_NO_TRAY") == "1":
        return False
    if os.environ.get("CI"):
        return False
    return bool(invoked_empty_argv and getattr(sys, "frozen", False))


def show_info_messagebox(title: str, message: str) -> None:
    """Show a native Windows information MessageBox (no-op on non-Windows)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        mb_ok = 0x00000000
        mb_icon_info = 0x00000040
        mb_setforeground = 0x00010000
        user32 = ctypes.windll.user32
        user32.MessageBoxW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
        user32.MessageBoxW.restype = ctypes.c_int
        user32.MessageBoxW(None, str(message), str(title), mb_ok | mb_icon_info | mb_setforeground)
    except Exception:
        pass


def copy_text_to_clipboard(text: str) -> bool:
    """Copy Unicode text to the Windows clipboard using pure ctypes."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        cf_unicodetext = 13
        gmem_moveable = 0x0002

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.EmptyClipboard.argtypes = []
        user32.EmptyClipboard.restype = wintypes.BOOL
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = wintypes.BOOL

        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalUnlock.restype = wintypes.BOOL
        kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalFree.restype = wintypes.HGLOBAL

        encoded = (str(text) + "\x00").encode("utf-16-le")
        if not user32.OpenClipboard(None):
            return False
        hmem = None
        transferred = False
        try:
            user32.EmptyClipboard()
            hmem = kernel32.GlobalAlloc(gmem_moveable, len(encoded))
            if not hmem:
                return False
            ptr = kernel32.GlobalLock(hmem)
            if not ptr:
                return False
            try:
                ctypes.memmove(ptr, encoded, len(encoded))
            finally:
                kernel32.GlobalUnlock(hmem)
            if user32.SetClipboardData(cf_unicodetext, hmem):
                transferred = True
                return True
            return False
        finally:
            if hmem and not transferred:
                kernel32.GlobalFree(hmem)
            user32.CloseClipboard()
    except Exception:
        return False


def _run_win32_tray_loop(
    server: Any,
    *,
    status_url: str,
    report_html_checker: Callable[[], str | None],
    ico_path: Path | None = None,
    open_on_start: bool = True,
) -> int:
    import ctypes
    from ctypes import wintypes

    lresult_t = ctypes.c_ssize_t
    wparam_t = ctypes.c_size_t
    lparam_t = ctypes.c_ssize_t
    hwnd_t = wintypes.HANDLE
    hicon_t = wintypes.HANDLE
    hmenu_t = wintypes.HANDLE
    hinstance_t = wintypes.HANDLE

    wm_null = 0x0000
    wm_destroy = 0x0002
    wm_app = 0x8000
    wm_trayicon = wm_app + 101
    wm_lbuttondblclk = 0x0203
    wm_rbuttonup = 0x0205
    wm_contextmenu = 0x007B

    nim_add = 0x00000000
    nim_delete = 0x00000002
    nif_message = 0x00000001
    nif_icon = 0x00000002
    nif_tip = 0x00000004
    nif_info = 0x00000010
    niif_info = 0x00000001

    image_icon = 1
    lr_loadfromfile = 0x0010
    lr_defaultsize = 0x0040
    idi_application = 32512

    mf_string = 0x0000
    mf_grayed = 0x0001
    mf_checked = 0x0008
    mf_separator = 0x0800
    tpm_rightbutton = 0x0002
    tpm_nonotify = 0x0080
    tpm_returncmd = 0x0100

    cmd_open_status = 1001
    cmd_open_report = 1002
    cmd_copy_url = 1003
    cmd_toggle_autostart = 1005
    cmd_exit = 1004

    wndproc_t = ctypes.WINFUNCTYPE(lresult_t, hwnd_t, wintypes.UINT, wparam_t, lparam_t)

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", wndproc_t),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", hinstance_t),
            ("hIcon", hicon_t),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HANDLE),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", hicon_t),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", hwnd_t),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", hicon_t),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("uTimeoutOrVersion", wintypes.UINT),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
        ]

    class POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", hwnd_t),
            ("message", wintypes.UINT),
            ("wParam", wparam_t),
            ("lParam", lparam_t),
            ("time", wintypes.DWORD),
            ("pt", POINT),
        ]

    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    kernel32 = ctypes.windll.kernel32

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = hinstance_t

    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        hwnd_t,
        hmenu_t,
        hinstance_t,
        ctypes.c_void_p,
    ]
    user32.CreateWindowExW.restype = hwnd_t
    user32.DefWindowProcW.argtypes = [hwnd_t, wintypes.UINT, wparam_t, lparam_t]
    user32.DefWindowProcW.restype = lresult_t
    user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), hwnd_t, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = wintypes.BOOL
    user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
    user32.DispatchMessageW.restype = lresult_t
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None
    user32.PostMessageW.argtypes = [hwnd_t, wintypes.UINT, wparam_t, lparam_t]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.DestroyWindow.argtypes = [hwnd_t]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [hwnd_t]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = hmenu_t
    user32.AppendMenuW.argtypes = [hmenu_t, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
    user32.AppendMenuW.restype = wintypes.BOOL
    user32.TrackPopupMenu.argtypes = [
        hmenu_t,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        hwnd_t,
        ctypes.c_void_p,
    ]
    user32.TrackPopupMenu.restype = ctypes.c_int
    user32.DestroyMenu.argtypes = [hmenu_t]
    user32.DestroyMenu.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.LoadImageW.argtypes = [hinstance_t, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.LoadImageW.restype = hicon_t
    user32.LoadIconW.argtypes = [hinstance_t, ctypes.c_void_p]
    user32.LoadIconW.restype = hicon_t
    user32.DestroyIcon.argtypes = [hicon_t]
    user32.DestroyIcon.restype = wintypes.BOOL

    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL
    shell32.ExtractIconW.argtypes = [hinstance_t, wintypes.LPCWSTR, wintypes.UINT]
    shell32.ExtractIconW.restype = hicon_t

    class _WindowsTrayController:
        def __init__(self) -> None:
            self.hwnd: Any = None
            self.hicon: Any = None
            self.owns_icon = False
            self.icon_added = False
            self.nid: NOTIFYICONDATAW | None = None
            self._wndproc = wndproc_t(self._handle_message)
            self._server_thread = threading.Thread(target=server.serve_forever, daemon=True)
            parsed = urllib.parse.urlparse(status_url)
            self.host_port = parsed.netloc or status_url

        def _load_icon(self) -> tuple[Any, bool]:
            if ico_path is not None and Path(ico_path).is_file():
                icon = user32.LoadImageW(None, str(ico_path), image_icon, 0, 0, lr_loadfromfile | lr_defaultsize)
                if icon:
                    return icon, True
            if getattr(sys, "frozen", False):
                icon = shell32.ExtractIconW(None, str(sys.executable), 0)
                if icon and int(icon) > 1:
                    return icon, True
            fallback = user32.LoadIconW(None, ctypes.c_void_p(idi_application))
            return fallback, False

        def _remove_icon(self) -> None:
            if self.icon_added and self.nid is not None:
                shell32.Shell_NotifyIconW(nim_delete, ctypes.byref(self.nid))
                self.icon_added = False

        def _show_context_menu(self, hwnd: Any) -> None:
            menu = user32.CreatePopupMenu()
            if not menu:
                return
            try:
                autostart_info = get_autostart_status()
                autostart_on = bool(autostart_info.get("enabled"))
                user32.AppendMenuW(menu, mf_string | mf_grayed, 0, f"FabVerify 运行中 ({self.host_port})")
                user32.AppendMenuW(menu, mf_separator, 0, None)
                user32.AppendMenuW(menu, mf_string, cmd_open_status, "打开桌面控制台")
                user32.AppendMenuW(menu, mf_string, cmd_open_report, "打开双面交互叠图 (report.html)")
                user32.AppendMenuW(menu, mf_string, cmd_copy_url, "复制本地地址")
                user32.AppendMenuW(
                    menu,
                    mf_string | (mf_checked if autostart_on else 0),
                    cmd_toggle_autostart,
                    "开机静默自启（常驻托盘）",
                )
                user32.AppendMenuW(menu, mf_separator, 0, None)
                user32.AppendMenuW(menu, mf_string, cmd_exit, "退出 FabVerify 伴侣服务")

                pt = POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                user32.SetForegroundWindow(hwnd)
                selected = user32.TrackPopupMenu(
                    menu,
                    tpm_rightbutton | tpm_nonotify | tpm_returncmd,
                    pt.x,
                    pt.y,
                    0,
                    hwnd,
                    None,
                )
                user32.PostMessageW(hwnd, wm_null, 0, 0)
            finally:
                user32.DestroyMenu(menu)

            if selected == cmd_open_status:
                open_desktop_window(status_url)
            elif selected == cmd_open_report:
                target = None
                try:
                    target = report_html_checker()
                except Exception:
                    target = None
                if target:
                    webbrowser.open(target)
                else:
                    open_desktop_window(status_url)
            elif selected == cmd_copy_url:
                copy_text_to_clipboard(status_url)
            elif selected == cmd_toggle_autostart:
                try:
                    cur = bool(get_autostart_status().get("enabled"))
                    set_autostart_enabled(not cur)
                except Exception as exc:
                    show_info_messagebox("FabVerify 开机自启设置失败", str(exc))
            elif selected == cmd_exit:
                self._remove_icon()
                user32.DestroyWindow(hwnd)

        def _handle_message(self, hwnd: Any, msg: int, wparam: int, lparam: int) -> int:
            if msg == wm_trayicon:
                ev = int(lparam) & 0xFFFF
                if ev == wm_lbuttondblclk:
                    open_desktop_window(status_url)
                    return 0
                if ev in (wm_rbuttonup, wm_contextmenu):
                    self._show_context_menu(hwnd)
                    return 0
                return 0
            if msg == wm_destroy:
                self._remove_icon()
                user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        def run(self) -> int:
            self._server_thread.start()
            hinst = kernel32.GetModuleHandleW(None)
            class_name = f"FabVerifyBridgeTray_{os.getpid()}"

            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = self._wndproc
            wc.hInstance = hinst
            wc.lpszClassName = class_name
            atom = user32.RegisterClassExW(ctypes.byref(wc))
            if not atom:
                raise OSError("RegisterClassExW failed for FabVerify tray window.")

            self.hwnd = user32.CreateWindowExW(
                0,
                class_name,
                "FabVerify 本地校验引擎",
                0,
                0,
                0,
                0,
                0,
                None,
                None,
                hinst,
                None,
            )
            if not self.hwnd:
                raise OSError("CreateWindowExW failed for FabVerify tray window.")

            self.hicon, self.owns_icon = self._load_icon()
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = self.hwnd
            nid.uID = 1
            nid.uFlags = nif_message | nif_icon | nif_tip | nif_info
            nid.uCallbackMessage = wm_trayicon
            nid.hIcon = self.hicon
            nid.szTip = f"FabVerify 本地校验引擎 ({status_url})"[:120]
            nid.szInfoTitle = "FabVerify 本地引擎已就绪"[:63]
            nid.szInfo = f"已就绪，监听 {status_url}；关闭控制台窗口后仍常驻右下角托盘。"[:255]
            nid.dwInfoFlags = niif_info
            self.nid = nid

            self.icon_added = bool(shell32.Shell_NotifyIconW(nim_add, ctypes.byref(nid)))
            if open_on_start and os.environ.get("JLC_BRIDGE_NO_WINDOW") != "1" and not os.environ.get("CI"):
                timer = threading.Timer(0.25, open_desktop_window, args=(status_url,))
                timer.daemon = True
                timer.start()
            try:
                msg = MSG()
                while True:
                    ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                    if ret <= 0:
                        break
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                return 0
            finally:
                self._remove_icon()
                if self.owns_icon and self.hicon:
                    user32.DestroyIcon(self.hicon)
                    self.hicon = None
                try:
                    server.shutdown()
                except Exception:
                    pass
                try:
                    server.server_close()
                except Exception:
                    pass
                self._server_thread.join(timeout=2.0)

    controller = _WindowsTrayController()
    return controller.run()


def run_server_with_tray(
    server: Any,
    *,
    status_url: str,
    report_html_checker: Callable[[], str | None],
    ico_path: Path | None = None,
    open_on_start: bool = True,
) -> int:
    """Serve HTTP in a background thread while hosting a Windows system tray icon."""
    if sys.platform != "win32":
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0
    return _run_win32_tray_loop(
        server,
        status_url=status_url,
        report_html_checker=report_html_checker,
        ico_path=ico_path,
        open_on_start=open_on_start,
    )
