"""Process memory trimming, RSS reporting, and Windows autostart helpers."""

from __future__ import annotations

import ctypes
import gc
import logging
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

_RUN_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _clear_pixmap_cache() -> None:
    try:
        from PyQt6.QtGui import QPixmapCache
        from PyQt6.QtWidgets import QApplication

        if QApplication.instance() is not None:
            QPixmapCache.clear()
    except Exception:
        # Safe no-op if PyQt6 is unavailable or running without a QApplication.
        pass


def trim_process_memory() -> bool:
    """Release Python garbage, Qt pixmap cache, and Windows working set pages."""
    gc.collect()
    _clear_pixmap_cache()

    if sys.platform != "win32":
        return True

    ok = False
    try:
        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi

        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.SetProcessWorkingSetSize.argtypes = [
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
        ]
        kernel32.SetProcessWorkingSetSize.restype = ctypes.c_int

        psapi.EmptyWorkingSet.argtypes = [ctypes.c_void_p]
        psapi.EmptyWorkingSet.restype = ctypes.c_int

        handle = kernel32.GetCurrentProcess()
        # (SIZE_T)(-1) tells Windows to trim the working set as much as possible.
        max_size = ctypes.c_size_t(-1).value
        ws_ok = bool(kernel32.SetProcessWorkingSetSize(handle, max_size, max_size))
        empty_ok = bool(psapi.EmptyWorkingSet(handle))
        ok = ws_ok or empty_ok
    except Exception as exc:
        logger.debug("Working set trim failed: %s", exc)
        return False

    return ok


def _default_autostart_exe() -> str:
    if getattr(sys, "frozen", False):
        return str(Path(sys.executable).resolve())
    return str(Path(sys.executable).resolve())


def set_windows_autostart(
    enabled: bool,
    minimized: bool = True,
    exe_path: str | None = None,
    key_name: str = "SeventeethCAT",
) -> bool:
    """Enable or disable HKCU Run registry autostart entry on Windows."""
    if sys.platform != "win32":
        return False

    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            _RUN_SUBKEY,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            if enabled:
                target = str(Path(exe_path).resolve()) if exe_path else _default_autostart_exe()
                cmd = f'"{target}" --minimized' if minimized else f'"{target}"'
                winreg.SetValueEx(key, key_name, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, key_name)
                except FileNotFoundError:
                    pass
        return True
    except OSError as exc:
        logger.warning("Failed to update Windows autostart (%s): %s", key_name, exc)
        return False


def is_windows_autostart_enabled(key_name: str = "SeventeethCAT") -> bool:
    """Return True if the HKCU Run autostart value exists and is non-empty."""
    if sys.platform != "win32":
        return False

    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            _RUN_SUBKEY,
            0,
            winreg.KEY_QUERY_VALUE,
        ) as key:
            value, _reg_type = winreg.QueryValueEx(key, key_name)
            return bool(str(value or "").strip())
    except FileNotFoundError:
        return False
    except OSError:
        return False


def _windows_rss_mb() -> float:
    class _ProcessMemoryCounters(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_ulong),
            ("PageFaultCount", ctypes.c_ulong),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    kernel32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    psapi.GetProcessMemoryInfo.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_ProcessMemoryCounters),
        ctypes.c_ulong,
    ]
    psapi.GetProcessMemoryInfo.restype = ctypes.c_int

    counters = _ProcessMemoryCounters()
    counters.cb = ctypes.sizeof(_ProcessMemoryCounters)
    handle = kernel32.GetCurrentProcess()
    if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
        return counters.WorkingSetSize / (1024.0 * 1024.0)
    return 0.0


def get_process_memory_mb() -> float:
    """Return current process resident memory usage in MiB."""
    try:
        import psutil

        return float(psutil.Process().memory_info().rss) / (1024.0 * 1024.0)
    except Exception:
        pass

    if sys.platform == "win32":
        try:
            return _windows_rss_mb()
        except Exception:
            pass

    return 0.0
