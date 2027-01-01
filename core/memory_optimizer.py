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


def trim_process_memory(trim_working_set: bool = True) -> bool:
    """Release Python garbage, Qt pixmap cache, and optionally trim Windows working set."""
    gc.collect()
    _clear_pixmap_cache()
    if not trim_working_set or sys.platform != "win32":
        return True

    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.SetProcessWorkingSetSize.argtypes = [
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
        ]
        kernel32.SetProcessWorkingSetSize.restype = ctypes.c_int

        handle = kernel32.GetCurrentProcess()
        max_size = ctypes.c_size_t(-1).value
        if kernel32.SetProcessWorkingSetSize(handle, max_size, max_size):
            return True

        psapi = ctypes.windll.psapi
        psapi.EmptyWorkingSet.argtypes = [ctypes.c_void_p]
        psapi.EmptyWorkingSet.restype = ctypes.c_int
        return bool(psapi.EmptyWorkingSet(handle))
    except Exception as exc:
        logger.debug("Working set trim failed: %s", exc)
        return False


def _default_autostart_exe() -> str:
    return str(Path(sys.executable).resolve())


def set_windows_autostart(
    enabled: bool,
    minimized: bool = True,
    exe_path: str | None = None,
    key_name: str = "SeventeenthCAT",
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
            # Clean up legacy misspelled entry if present.
            if key_name == "SeventeenthCAT":
                try:
                    winreg.DeleteValue(key, "SeventeethCAT")
                except FileNotFoundError:
                    pass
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


def is_windows_autostart_enabled(key_name: str = "SeventeenthCAT") -> bool:
    """Return True if the HKCU Run autostart value exists and is non-empty."""
    if sys.platform != "win32":
        return False

    import winreg

    keys_to_check = (key_name, "SeventeethCAT") if key_name == "SeventeenthCAT" else (key_name,)
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            _RUN_SUBKEY,
            0,
            winreg.KEY_QUERY_VALUE,
        ) as key:
            for candidate in keys_to_check:
                try:
                    value, _reg_type = winreg.QueryValueEx(key, candidate)
                    if str(value or "").strip():
                        return True
                except FileNotFoundError:
                    continue
            return False
    except OSError:
        return False
