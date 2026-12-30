"""Wallpaper-derived, cached colours shared by native widgets and QSS.

Hue *population* matters more than the brightest individual pixel. In particular,
dark green wallpapers with small purple highlights must still produce a green UI.
"""

import colorsys
import math
import os
import re
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Dict, Optional, Tuple

from .config import load_config

DEFAULT_ACCENT = "#550000"
# Palette extraction may run in a background worker while paint events read the
# cache; every cache mutation goes through this lock.
_theme_lock = threading.RLock()
# One slow palette extraction at a time; never held by the GUI thread's fast path.
_compute_lock = threading.Lock()
_theme_cache = None
_theme_checked_at = 0.0
_theme_signature = None
_theme_setting = None


def normalize_accent_color(value):
    """Only accept an opaque RGB hex colour, never arbitrary QSS input."""
    value = str(value or "").strip()
    return value.lower() if re.fullmatch(r"#[0-9a-fA-F]{6}", value) else ""


def get_dwm_accent_color() -> str:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\DWM") as key:
            try:
                accent, _ = winreg.QueryValueEx(key, "AccentColor")
                return f"#{accent & 255:02x}{(accent >> 8) & 255:02x}{(accent >> 16) & 255:02x}"
            except OSError:
                color, _ = winreg.QueryValueEx(key, "ColorizationColor")
                return f"#{(color >> 16) & 255:02x}{(color >> 8) & 255:02x}{color & 255:02x}"
    except (ImportError, OSError):
        return DEFAULT_ACCENT


def get_wallpaper_path() -> str:
    """Works for normal wallpapers and Wallpaper Engine's static override."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop") as key:
            wallpaper, _ = winreg.QueryValueEx(key, "WallPaper")
            wallpaper = os.path.expandvars(wallpaper)
            if os.path.isfile(wallpaper):
                return wallpaper
    except (ImportError, OSError, TypeError):
        pass
    # Windows often keeps the active image here, even if the registry is empty.
    themes = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Themes"
    for candidate in (themes / "TranscodedWallpaper", themes / "CachedFiles"):
        if candidate.is_file():
            return str(candidate)
        if candidate.is_dir():
            files = [p for p in candidate.iterdir() if p.is_file()]
            if files:
                return str(max(files, key=lambda p: p.stat().st_mtime_ns))
    return ""


def _hex_rgb(rgb) -> str:
    return "#" + "".join(f"{round(max(0, min(1, channel)) * 255):02x}" for channel in rgb)


def extract_palette_from_image(img_path: str) -> Tuple[str, str]:
    from PIL import Image, ImageOps

    try:
        with Image.open(img_path) as original:
            image = ImageOps.exif_transpose(original).convert("RGB")
            image.thumbnail((192, 192))
            pixels = image.get_flattened_data() if hasattr(image, "get_flattened_data") else image.getdata()
            buckets = [[] for _ in range(36)]
            votes = [0.0] * 36
            for r, g, b in pixels:
                h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
                # Include dark foliage / dark tinted backgrounds; discard near-black noise.
                if s < 0.12 or v < 0.045:
                    continue
                weight = (0.35 + 0.65 * s) * (0.35 + 0.65 * math.sqrt(v))
                bucket = int(h * 36) % 36
                votes[bucket] += weight
                buckets[bucket].append((h, s, v, weight))
            if not any(votes):
                return "#adb5b0", "#c1c9c4"

            # Combine neighbouring hues, including the wrap-around at red.
            best = max(range(36), key=lambda i: votes[(i - 1) % 36] + votes[i] + votes[(i + 1) % 36])
            members = [p for i in ((best - 1) % 36, best, (best + 1) % 36) for p in buckets[i]]
            total = sum(p[3] for p in members)
            hx = sum(math.cos(p[0] * math.tau) * p[3] for p in members)
            hy = sum(math.sin(p[0] * math.tau) * p[3] for p in members)
            hue = (math.atan2(hy, hx) / math.tau) % 1
            saturation = min(0.68, max(0.32, sum(p[1] * p[3] for p in members) / total))
            brightness = min(0.90, max(0.78, sum(p[2] * p[3] for p in members) / total))
            return (
                _hex_rgb(colorsys.hsv_to_rgb(hue, saturation, brightness)),
                _hex_rgb(colorsys.hsv_to_rgb((hue + 0.025) % 1, saturation * 0.82, min(0.95, brightness + 0.08))),
            )
    except (OSError, ValueError) as exc:
        print(f"Wallpaper palette unavailable: {exc}")
        accent = get_dwm_accent_color()
        return accent, accent


@lru_cache(maxsize=8)
def _cached_palette(path: str, modified_ns: int, size: int):
    return extract_palette_from_image(path)


def invalidate_theme_cache():
    global _theme_cache, _theme_checked_at, _theme_signature, _theme_setting
    with _theme_lock:
        _theme_cache = None
        _theme_checked_at = 0.0
        _theme_signature = None
        _theme_setting = None
        _cached_palette.cache_clear()


def _mix(base, accent, amount):
    return "#" + "".join(f"{round(b * (1 - amount) + a * amount):02x}" for b, a in zip(base, accent))


def _relative_luminance(rgb_norm) -> float:
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb_norm]
    return sum(c * w for c, w in zip(linear, (0.2126, 0.7152, 0.0722)))


def _contrast_ratio(lum1: float, lum2: float) -> float:
    lighter, darker = (lum1, lum2) if lum1 >= lum2 else (lum2, lum1)
    return (lighter + 0.05) / (darker + 0.05)


def _legible_accent_fg(accent_hex: str, bg_rgb=(13, 15, 15), min_contrast: float = 4.8) -> str:
    """Return a readable foreground accent for dark #0d0f0f surfaces."""
    rgb = tuple(int(accent_hex[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
    bg_lum = _relative_luminance([c / 255.0 for c in bg_rgb])
    if _contrast_ratio(_relative_luminance(rgb), bg_lum) >= min_contrast:
        return accent_hex
    hue, sat, val = colorsys.rgb_to_hsv(*rgb)
    sat = min(sat, 0.68)
    start_v = max(val, 0.56)
    for step in range(44):
        t = step / 43.0
        cand_v = min(1.0, start_v + (1.0 - start_v) * t)
        cand_s = sat * (1.0 - 0.16 * max(0.0, (cand_v - 0.85) / 0.15))
        cand_rgb = colorsys.hsv_to_rgb(hue, cand_s, cand_v)
        if _contrast_ratio(_relative_luminance(cand_rgb), bg_lum) >= min_contrast:
            return _hex_rgb(cand_rgb)
    return "#f1f2ef"


def _resolve_theme_setting(config) -> Tuple[Tuple[str, str], str, str]:
    source_setting = config.get("accent_source", "stock")
    if source_setting not in {"stock", "wallpaper", "manual"}:
        source_setting = "stock"
    manual = normalize_accent_color(config.get("accent_color")) if source_setting == "manual" else ""
    if source_setting == "manual" and not manual:
        source_setting = "stock"
    setting = ("manual", manual) if manual else (("stock", DEFAULT_ACCENT)
                                                 if source_setting == "stock" else ("wallpaper", ""))
    return setting, source_setting, manual


def _fresh_cached_colors() -> Optional[Dict[str, str]]:
    """Current cache without touching the wallpaper file or taking the compute lock."""
    config = load_config()
    setting, source_setting, _manual = _resolve_theme_setting(config)
    now = time.monotonic()
    if (_theme_cache is not None and setting == _theme_setting
            and (source_setting != "wallpaper" or not config.get("follow_wallpaper", True)
                 or now - _theme_checked_at < 3)):
        return dict(_theme_cache)
    return None


def get_system_theme_colors(force: bool = False) -> Dict[str, str]:
    if not force:
        with _theme_lock:
            cached = _fresh_cached_colors()
        if cached is not None:
            return cached
    if not _compute_lock.acquire(blocking=False):
        # A background palette scan is running. Paint events must not wait for
        # PIL; serve the previous palette until the worker commits the new one.
        with _theme_lock:
            if _theme_cache is not None:
                return dict(_theme_cache)
        _compute_lock.acquire()
    try:
        if not force:
            with _theme_lock:
                cached = _fresh_cached_colors()
            if cached is not None:
                return cached
        return _compute_theme_colors(force)
    finally:
        _compute_lock.release()


def compute_theme_colors(force: bool = False) -> Dict[str, str]:
    """Background-friendly computation; the slow palette work holds no GUI lock."""
    with _compute_lock:
        with _theme_lock:
            # Keep paint events on the fast path while the image is parsed.
            global _theme_checked_at
            _theme_checked_at = time.monotonic()
        return _compute_theme_colors(force)


def _compute_theme_colors(force: bool = False) -> Dict[str, str]:
    global _theme_cache, _theme_checked_at, _theme_signature, _theme_setting
    config = load_config()
    setting, source_setting, manual = _resolve_theme_setting(config)
    now = time.monotonic()
    wallpaper = get_wallpaper_path() if source_setting == "wallpaper" else ""
    try:
        stat = Path(wallpaper).stat() if wallpaper else None
    except OSError:
        stat = None
    signature = (("manual", manual) if manual else
                 ("stock", DEFAULT_ACCENT) if source_setting == "stock" else
                 (wallpaper, stat.st_mtime_ns, stat.st_size) if stat else ("dwm", get_dwm_accent_color()))
    with _theme_lock:
        _theme_checked_at = now
        if not force and _theme_cache is not None and signature == _theme_signature:
            return dict(_theme_cache)
    if force:
        # An explicit recalculation must re-read the image even when the file
        # signature did not change.
        _cached_palette.cache_clear()
    if manual:
        accent1 = manual
        accent2 = _mix((255, 255, 255), tuple(int(manual[i:i + 2], 16) for i in (1, 3, 5)), 0.78)
        source = "manual"
    elif source_setting == "stock":
        accent1 = DEFAULT_ACCENT
        accent2 = _mix((255, 255, 255), tuple(int(DEFAULT_ACCENT[i:i + 2], 16) for i in (1, 3, 5)), 0.78)
        source = "stock"
    elif stat:
        accent1, accent2 = _cached_palette(*signature)
        source = "wallpaper"
    else:
        accent1 = accent2 = signature[1]
        source = "windows"
    rgb = tuple(int(accent1[i:i + 2], 16) for i in (1, 3, 5))
    hue, sat, val = colorsys.rgb_to_hsv(*(c / 255 for c in rgb))
    hover = _hex_rgb(colorsys.hsv_to_rgb(hue, sat * 0.85, min(1, val + 0.10)))
    luminance = _relative_luminance([c / 255.0 for c in rgb])
    accent_fg = _legible_accent_fg(accent1)
    colors = {
        "accent_1": accent1,
        "accent_2": accent2,
        "accent_fg": accent_fg,
        "accent_1_hover": hover,
        "accent_rgb": ", ".join(map(str, rgb)),
        "accent_text": "#101510" if luminance > 0.20 else "#ffffff",
        "scrollbar_handle": accent1,
        "scrollbar_handle_hover": hover,
        "scrollbar_groove": "#161a18",
        "bg_dark": _mix((13, 15, 15), rgb, 0.035),
        "bg_panel": _mix((19, 22, 22), rgb, 0.045),
        "bg_card": _mix((24, 27, 27), rgb, 0.045),
        "border": _mix((42, 47, 46), rgb, 0.065),
        "text": "#f1f2ef",
        "muted": "#9aaba4",
        "palette_source": source,
        "wallpaper_path": wallpaper,
    }
    with _theme_lock:
        _theme_cache = colors
        _theme_signature = signature
        _theme_setting = setting
        _theme_checked_at = now
    return dict(colors)
