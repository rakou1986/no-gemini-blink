"""Desktop Gemini taskbar button hider for Windows.

Removes the taskbar button for the desktop Google Gemini application using
COM ITaskbarList::DeleteTab and stops taskbar flashing via
FlashWindowEx(FLASHW_STOP).

Note: On Windows 10/11, ITaskbarList::DeleteTab removes the window from both
the taskbar and Alt+Tab. The window itself remains visible on screen and can
still be operated by clicking it directly or via its pinned taskbar icon.

Usage:
    pythonw hide_gemini_taskbar.pyw
    python hide_gemini_taskbar.pyw --debug
    python hide_gemini_taskbar.pyw --restore [--debug]
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime
import os
import signal
import sys
import time
import uuid

# =============================================================================
# Target Detection & Runtime Configuration Constants
# =============================================================================

# Case-insensitive executable file name of the desktop Gemini app.
TARGET_EXE_NAME = "gemini.exe"

# Case-insensitive substring required in the normalized full executable path.
# Matches paths such as:
#   C:\Users\<user>\AppData\Local\Google\Gemini\app-1.29.2\Gemini.exe
# while remaining resilient to future app-x.y.z version folder changes and
# preventing false positives on browsers/editors with "Gemini" in their title.
TARGET_PATH_SUBSTRING = "\\google\\gemini\\"

# Monitoring loop interval in seconds.
POLL_INTERVAL_SECONDS = 1.0

# Unique per-session named mutex to prevent duplicate resident instances.
MUTEX_NAME = r"Local\HideGeminiTaskbar_Singleton_Mutex"

# COM TaskbarList CLSID and ITaskbarList IID.
CLSID_TASKBAR_LIST = "{56FDF344-FD6D-11d0-958A-006097C9A090}"
IID_ITASKBAR_LIST = "{56FDF342-FD6D-11d0-958A-006097C9A090}"


# =============================================================================
# Win32 / COM Constants & Structures
# =============================================================================

ERROR_INSUFFICIENT_BUFFER = 122
ERROR_ALREADY_EXISTS = 183

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

GW_OWNER = 4
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000

FLASHW_STOP = 0

COINIT_APARTMENTTHREADED = 0x2
CLSCTX_INPROC_SERVER = 0x1

S_OK = 0x00000000
S_FALSE = 0x00000001
RPC_E_CHANGED_MODE = -0x7FFEFEEA  # 0x80010106 as signed 32-bit HRESULT
E_FAIL = -0x7FFFBFFB  # 0x80004005 as signed 32-bit HRESULT

# ITaskbarList vtable indices (inherits IUnknown: 0=QI, 1=AddRef, 2=Release).
_VTBL_RELEASE = 2
_VTBL_HR_INIT = 3
_VTBL_ADD_TAB = 4
_VTBL_DELETE_TAB = 5


class GUID(ctypes.Structure):
    """Win32 GUID structure."""

    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, guid_str: str) -> GUID:
        return cls.from_buffer_copy(uuid.UUID(guid_str).bytes_le)


class FLASHWINFO(ctypes.Structure):
    """Win32 FLASHWINFO structure for FlashWindowEx."""

    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("hwnd", wintypes.HWND),
        ("dwFlags", wintypes.DWORD),
        ("uCount", wintypes.UINT),
        ("dwTimeout", wintypes.DWORD),
    ]


@dataclass(frozen=True)
class WindowInfo:
    """Metadata for a detected target window."""

    hwnd: int
    pid: int
    title: str
    exe_path: str


# =============================================================================
# Win32 / COM DLL Bindings
# =============================================================================

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
ole32 = ctypes.WinDLL("ole32", use_last_error=True)

# kernel32
kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE

kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE

kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

# user32
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.EnumWindows.restype = wintypes.BOOL

user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsWindow.restype = wintypes.BOOL

user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL

user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetWindow.restype = wintypes.HWND

if hasattr(user32, "GetWindowLongPtrW"):
    _get_window_long_ptr = user32.GetWindowLongPtrW
    _get_window_long_ptr.argtypes = [wintypes.HWND, ctypes.c_int]
    _get_window_long_ptr.restype = ctypes.c_ssize_t
else:
    _get_window_long_ptr = user32.GetWindowLongW
    _get_window_long_ptr.argtypes = [wintypes.HWND, ctypes.c_int]
    _get_window_long_ptr.restype = wintypes.LONG

user32.GetWindowThreadProcessId.argtypes = [
    wintypes.HWND,
    ctypes.POINTER(wintypes.DWORD),
]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD

user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int

user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int

user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowW.restype = wintypes.HWND

user32.FlashWindowEx.argtypes = [ctypes.POINTER(FLASHWINFO)]
user32.FlashWindowEx.restype = wintypes.BOOL

# ole32
ole32.CoInitializeEx.argtypes = [wintypes.LPVOID, wintypes.DWORD]
ole32.CoInitializeEx.restype = ctypes.c_long

ole32.CoUninitialize.argtypes = []
ole32.CoUninitialize.restype = None

ole32.CoCreateInstance.argtypes = [
    ctypes.POINTER(GUID),
    wintypes.LPVOID,
    wintypes.DWORD,
    ctypes.POINTER(GUID),
    ctypes.POINTER(ctypes.c_void_p),
]
ole32.CoCreateInstance.restype = ctypes.c_long

# COM vtable method prototypes
_FUNC_RELEASE = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
_FUNC_HR_INIT = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)
_FUNC_HWND_OP = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.HWND)


# =============================================================================
# Logging Helper
# =============================================================================


def format_hr(hr: int) -> str:
    """Format a signed 32-bit HRESULT as an unsigned hex string."""
    status = "OK" if hr >= 0 else "FAIL"
    return f"0x{hr & 0xFFFFFFFF:08X} ({status})"


class DebugLogger:
    """Simple stdout logger safe even under pythonw.exe where stdout is None."""

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def log(self, message: str) -> None:
        if not self.enabled or sys.stdout is None:
            return
        timestamp = datetime.now().strftime("%H:%M:%S")
        try:
            print(f"[{timestamp}] {message}", flush=True)
        except OSError:
            pass


# =============================================================================
# Singleton Mutex & COM Lifecycle Helpers
# =============================================================================


class SingleInstanceMutex:
    """Win32 named mutex guard to prevent duplicate resident instances."""

    def __init__(self, name: str, logger: DebugLogger) -> None:
        self._name = name
        self._logger = logger
        self._handle: int | None = None

    def acquire(self) -> bool:
        """Create the mutex. Returns False if another instance already holds it."""
        handle = kernel32.CreateMutexW(None, False, self._name)
        last_err = ctypes.get_last_error()
        self._logger.log(
            f"CreateMutexW({self._name!r}) -> handle={handle!r}, last_error={last_err}"
        )
        if not handle:
            return False

        if last_err == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False

        self._handle = handle
        return True

    def close(self) -> None:
        if self._handle:
            res = kernel32.CloseHandle(self._handle)
            self._logger.log(f"CloseHandle(mutex) -> {bool(res)}")
            self._handle = None


class ComSession:
    """Context manager for apartment-threaded COM initialization."""

    def __init__(self, logger: DebugLogger) -> None:
        self._logger = logger
        self._should_uninitialize = False

    def __enter__(self) -> ComSession:
        hr = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
        self._logger.log(
            f"CoInitializeEx(COINIT_APARTMENTTHREADED) -> HRESULT={format_hr(hr)}"
        )
        if hr in (S_OK, S_FALSE):
            self._should_uninitialize = True
        elif hr != RPC_E_CHANGED_MODE:
            raise OSError(f"CoInitializeEx failed with HRESULT {format_hr(hr)}")
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._should_uninitialize:
            ole32.CoUninitialize()
            self._logger.log("CoUninitialize() completed")
            self._should_uninitialize = False


# =============================================================================
# ITaskbarList COM Wrapper with explorer.exe Restart Recovery
# =============================================================================


def get_shell_tray_hwnd() -> int:
    """Return the current Explorer taskbar window handle (0 if unavailable)."""
    hwnd = user32.FindWindowW("Shell_TrayWnd", None)
    return int(hwnd) if hwnd else 0


class TaskbarListController:
    """Manages an ITaskbarList COM object and recovers from explorer restarts."""

    def __init__(self, logger: DebugLogger) -> None:
        self._logger = logger
        self._clsid = GUID.from_str(CLSID_TASKBAR_LIST)
        self._iid = GUID.from_str(IID_ITASKBAR_LIST)
        self._ptr: ctypes.c_void_p | None = None
        self._tray_hwnd: int = 0

    def _vtable(self):
        assert self._ptr is not None and self._ptr.value
        return ctypes.cast(
            self._ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
        ).contents

    def release(self) -> None:
        """Release the underlying ITaskbarList COM interface pointer."""
        if self._ptr is not None and self._ptr.value:
            try:
                release_fn = _FUNC_RELEASE(self._vtable()[_VTBL_RELEASE])
                ref_count = release_fn(self._ptr)
                self._logger.log(f"ITaskbarList::Release() -> ref_count={ref_count}")
            except Exception as exc:
                self._logger.log(f"ITaskbarList::Release() error: {exc}")
        self._ptr = None
        self._tray_hwnd = 0

    def initialize(self) -> bool:
        """Create and HrInit a fresh ITaskbarList instance."""
        self.release()

        ptr = ctypes.c_void_p()
        hr_create = ole32.CoCreateInstance(
            ctypes.byref(self._clsid),
            None,
            CLSCTX_INPROC_SERVER,
            ctypes.byref(self._iid),
            ctypes.byref(ptr),
        )
        self._logger.log(
            f"CoCreateInstance(CLSID_TaskbarList, IID_ITaskbarList) -> "
            f"HRESULT={format_hr(hr_create)}"
        )
        if hr_create < 0 or not ptr.value:
            return False

        self._ptr = ptr
        hr_init_fn = _FUNC_HR_INIT(self._vtable()[_VTBL_HR_INIT])
        hr_init = hr_init_fn(self._ptr)
        self._logger.log(f"ITaskbarList::HrInit() -> HRESULT={format_hr(hr_init)}")
        if hr_init < 0:
            self.release()
            return False

        self._tray_hwnd = get_shell_tray_hwnd()
        return True

    def ensure_ready(self) -> bool:
        """Ensure ITaskbarList is initialized and synchronized with Shell_TrayWnd."""
        current_tray = get_shell_tray_hwnd()
        if self._ptr is None or not self._ptr.value:
            return self.initialize()

        # Detect explorer.exe restart even if previous calls did not return < 0.
        if current_tray and current_tray != self._tray_hwnd:
            self._logger.log(
                f"Shell_TrayWnd changed (0x{self._tray_hwnd:08X} -> "
                f"0x{current_tray:08X}); re-initializing ITaskbarList"
            )
            return self.initialize()

        return True

    def _invoke_hwnd_method(self, slot: int, method_name: str, hwnd: int) -> int:
        if not self.ensure_ready():
            self._logger.log(
                f"ITaskbarList::{method_name}(0x{hwnd:08X}) skipped "
                f"(ITaskbarList unavailable)"
            )
            return E_FAIL

        fn = _FUNC_HWND_OP(self._vtable()[slot])
        hr = fn(self._ptr, hwnd)
        self._logger.log(
            f"ITaskbarList::{method_name}(0x{hwnd:08X}) -> HRESULT={format_hr(hr)}"
        )

        # If explorer.exe restarted or the interface went stale, re-init and retry once.
        if hr < 0:
            self._logger.log(
                f"ITaskbarList::{method_name} failed; releasing and re-initializing"
            )
            if self.initialize():
                fn_retry = _FUNC_HWND_OP(self._vtable()[slot])
                hr = fn_retry(self._ptr, hwnd)
                self._logger.log(
                    f"ITaskbarList::{method_name}(0x{hwnd:08X}) [retry] -> "
                    f"HRESULT={format_hr(hr)}"
                )
            else:
                self._logger.log(
                    "ITaskbarList re-initialization failed; will retry on next cycle"
                )

        return hr

    def delete_tab(self, hwnd: int) -> int:
        """Remove a window's button from the Windows taskbar."""
        return self._invoke_hwnd_method(_VTBL_DELETE_TAB, "DeleteTab", hwnd)

    def add_tab(self, hwnd: int) -> int:
        """Restore a window's button to the Windows taskbar."""
        return self._invoke_hwnd_method(_VTBL_ADD_TAB, "AddTab", hwnd)


# =============================================================================
# Window Inspection & Process Matching
# =============================================================================


def get_process_image_path(pid: int) -> str | None:
    """Get full executable path for a PID using PROCESS_QUERY_LIMITED_INFORMATION."""
    h_process = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h_process:
        return None

    try:
        buf_len = 1024
        while buf_len <= 32768:
            buf = ctypes.create_unicode_buffer(buf_len)
            size = wintypes.DWORD(buf_len)
            if kernel32.QueryFullProcessImageNameW(
                h_process, 0, buf, ctypes.byref(size)
            ):
                return buf.value
            if ctypes.get_last_error() == ERROR_INSUFFICIENT_BUFFER:
                buf_len *= 2
                continue
            return None
        return None
    finally:
        kernel32.CloseHandle(h_process)


def get_window_title(hwnd: int) -> str:
    """Read the window title text for an HWND."""
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    copied = user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value if copied > 0 else ""


def is_taskbar_window(hwnd: int) -> bool:
    """Return True if the top-level window is visible and taskbar-eligible."""
    if not user32.IsWindowVisible(hwnd):
        return False

    ex_style = _get_window_long_ptr(hwnd, GWL_EXSTYLE)

    # Tool windows do not get taskbar buttons.
    if ex_style & WS_EX_TOOLWINDOW:
        return False

    # WS_EX_APPWINDOW explicitly forces a visible top-level window onto the taskbar.
    if ex_style & WS_EX_APPWINDOW:
        return True

    # Non-activating windows without WS_EX_APPWINDOW do not get taskbar buttons.
    if ex_style & WS_EX_NOACTIVATE:
        return False

    # Owned top-level windows without WS_EX_APPWINDOW do not get taskbar buttons.
    owner = user32.GetWindow(hwnd, GW_OWNER)
    if owner:
        return False

    return True


def is_target_process_path(exe_path: str) -> bool:
    """Match desktop Google Gemini executable path (case-insensitive)."""
    normalized = exe_path.replace("/", "\\").lower()
    exe_name = os.path.basename(normalized)
    return (
        exe_name == TARGET_EXE_NAME.lower()
        and TARGET_PATH_SUBSTRING.lower() in normalized
    )


def find_target_windows() -> list[WindowInfo]:
    """Enumerate visible taskbar-eligible top-level windows belonging to Gemini."""
    results: list[WindowInfo] = []
    pid_path_cache: dict[int, str | None] = {}

    def _enum_callback(hwnd: int, _lparam: int) -> bool:
        if not hwnd:
            return True

        hwnd_int = int(hwnd)
        if not is_taskbar_window(hwnd_int):
            return True

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd_int, ctypes.byref(pid))
        pid_val = int(pid.value)
        if pid_val == 0:
            return True

        if pid_val not in pid_path_cache:
            pid_path_cache[pid_val] = get_process_image_path(pid_val)

        exe_path = pid_path_cache[pid_val]
        if exe_path and is_target_process_path(exe_path):
            title = get_window_title(hwnd_int)
            results.append(
                WindowInfo(
                    hwnd=hwnd_int,
                    pid=pid_val,
                    title=title,
                    exe_path=exe_path,
                )
            )
        return True

    callback = WNDENUMPROC(_enum_callback)
    user32.EnumWindows(callback, 0)
    return results


def stop_window_flash(hwnd: int, logger: DebugLogger) -> bool:
    """Force-stop taskbar/caption flashing on a window via FlashWindowEx(FLASHW_STOP)."""
    info = FLASHWINFO(
        cbSize=ctypes.sizeof(FLASHWINFO),
        hwnd=hwnd,
        dwFlags=FLASHW_STOP,
        uCount=0,
        dwTimeout=0,
    )
    prev_state = bool(user32.FlashWindowEx(ctypes.byref(info)))
    logger.log(
        f"FlashWindowEx(0x{hwnd:08X}, FLASHW_STOP) -> prev_state={prev_state}"
    )
    return prev_state


# =============================================================================
# Restore & Resident Monitoring Flows
# =============================================================================


def run_restore(logger: DebugLogger) -> int:
    """Restore taskbar buttons for all detected desktop Gemini windows and exit."""
    with ComSession(logger):
        controller = TaskbarListController(logger)
        try:
            targets = find_target_windows()
            if not targets:
                logger.log("No target Gemini windows found to restore.")
                return 0

            for win in targets:
                logger.log(
                    f"Target detected (restore): HWND=0x{win.hwnd:08X}, "
                    f"PID={win.pid}, Title={win.title!r}, Path={win.exe_path!r}"
                )
                controller.add_tab(win.hwnd)
        finally:
            controller.release()
    return 0


def restore_hidden_windows(
    controller: TaskbarListController,
    hidden_hwnds: set[int],
    logger: DebugLogger,
) -> None:
    """Restore all windows that were hidden during the resident monitoring session."""
    if not hidden_hwnds:
        logger.log("No hidden windows to restore on exit.")
        return

    logger.log(f"Restoring {len(hidden_hwnds)} hidden window(s) before exit...")
    for hwnd in sorted(hidden_hwnds):
        if user32.IsWindow(hwnd):
            controller.add_tab(hwnd)
        else:
            logger.log(f"Skipping closed window HWND=0x{hwnd:08X}")


def run_monitor(logger: DebugLogger) -> int:
    """Run the 1-second resident loop hiding desktop Gemini's taskbar button."""
    mutex = SingleInstanceMutex(MUTEX_NAME, logger)
    if not mutex.acquire():
        logger.log("Another instance is already running; exiting immediately.")
        return 0

    stop_requested = False

    def _handle_terminate(signum: int, _frame) -> None:
        nonlocal stop_requested
        stop_requested = True
        raise KeyboardInterrupt()

    signal.signal(signal.SIGINT, _handle_terminate)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_terminate)

    hidden_hwnds: set[int] = set()

    try:
        with ComSession(logger):
            controller = TaskbarListController(logger)
            try:
                controller.initialize()
                logger.log(
                    f"Monitoring started (interval={POLL_INTERVAL_SECONDS}s, "
                    f"exe={TARGET_EXE_NAME!r}, path_contains={TARGET_PATH_SUBSTRING!r})"
                )

                while not stop_requested:
                    targets = find_target_windows()
                    for win in targets:
                        logger.log(
                            f"Target detected: HWND=0x{win.hwnd:08X}, "
                            f"PID={win.pid}, Title={win.title!r}, Path={win.exe_path!r}"
                        )
                        stop_window_flash(win.hwnd, logger)
                        hr = controller.delete_tab(win.hwnd)
                        if hr >= 0:
                            hidden_hwnds.add(win.hwnd)

                    # Prune destroyed window handles so the set stays clean.
                    if hidden_hwnds:
                        hidden_hwnds = {
                            hwnd for hwnd in hidden_hwnds if user32.IsWindow(hwnd)
                        }

                    time.sleep(POLL_INTERVAL_SECONDS)
            except KeyboardInterrupt:
                logger.log("Interrupt received (Ctrl+C); shutting down cleanly.")
            finally:
                # Ignore further Ctrl+C signals briefly so restoration completes.
                signal.signal(signal.SIGINT, signal.SIG_IGN)
                restore_hidden_windows(controller, hidden_hwnds, logger)
                controller.release()
    finally:
        mutex.close()

    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Hide the Windows taskbar button for desktop Google Gemini while "
            "keeping the window visible."
        )
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Print detected target windows and Win32/COM API results to stdout.",
    )
    parser.add_argument(
        "--restore",
        action="store_true",
        help="Restore desktop Gemini taskbar buttons via ITaskbarList::AddTab and exit.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    if sys.platform != "win32":
        sys.stderr.write("This script only supports Windows.\n")
        return 1

    args = parse_args(argv)
    logger = DebugLogger(enabled=args.debug)

    if args.restore:
        return run_restore(logger)
    return run_monitor(logger)


if __name__ == "__main__":
    raise SystemExit(main())
