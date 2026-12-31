"""Process memory trimming, RSS reporting, and Windows autostart helpers."""

from __future__ import annotations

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
    """Release Python garbage and Qt pixmap cache without forcing hard page faults."""
    gc.collect()
    _clear_pixmap_cache()
    return True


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
