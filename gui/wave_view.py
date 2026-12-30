"""Native home page: original animated cat, real spectrum and personal music."""

import json
import math
import random
import sys
import time
from pathlib import Path

from PyQt6.QtCore import Qt, QPointF, QRectF, QTimer, QSignalBlocker, pyqtSignal, QPropertyAnimation, QEasingCurve
from PyQt6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QLinearGradient, QPixmap, QRadialGradient
from PyQt6.QtWidgets import (
    QWidget, QFrame, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QListWidget, QSizePolicy,
)

from core.stats_manager import StatsManager, FAVORITES_PLAYLIST_ID
from core.config import load_config
from core.tasks import TaskRunner
from core.theme_manager import get_system_theme_colors
from core.wave import (
    MOODS, DIVERSITIES, LANGUAGES, DEFAULT_PRESET, BUILTIN_PRESETS,
    active_preset, normalize_preset, save_active_preset, fetch_wave_batch, get_presets,
)
from .components import ClickableArtistLabel, ElidingLabel, EmptyState, ResponsiveListWidget, SmoothScrollArea, icon_button, section_header, WheelSafeComboBox, frame_interval_ms
from .mascot import (
    CatMascotWidget, CollectionArtwork, draw_background_stars, draw_star, draw_paw,
    draw_heart_outline, draw_music_note, draw_sparkle)
from .doodles import (
    DoodleBadge, decoration_color, draw_ambient_doodles, draw_doodle, draw_hero_doodles,
    refresh_doodle_widgets, warm_theme_cache)
from .playlist_cover import PlaylistCoverWidget
from .search_view import populate_tracks, track_signature
from .wave_presets_dialog import WavePresetsDialog
from .icons import (
    render_play_icon, render_pause_icon, render_sliders_icon,
    render_chevron_left_icon, render_chevron_right_icon,
)

HERO_HEADER_HEIGHT = 46
HERO_BANNER_HEIGHT = 320


_BAYER_4X4 = (
    (0, 8, 2, 10),
    (12, 4, 14, 6),
    (3, 11, 1, 9),
    (15, 7, 13, 5),
)

_ATTIC_ASSETS: dict = {}
_ATTIC_COMPOSED_CACHE: dict = {}
_GLASS_MASK_CACHE: dict = {}
_MAX_ATTIC_CACHE = 12


def clear_attic_cache():
    """Drop composed attic backdrop and scaled glass mask caches."""
    _ATTIC_COMPOSED_CACHE.clear()
    _GLASS_MASK_CACHE.clear()


def _pixel_bg_roots():
    roots = []
    if getattr(sys, "frozen", False):
        bundle = getattr(sys, "_MEIPASS", None)
        if bundle:
            roots.append(Path(bundle) / "assets" / "pixel_bg")
        exe_dir = Path(sys.executable).resolve().parent
        roots.append(exe_dir / "assets" / "pixel_bg")
        roots.append(exe_dir / "_internal" / "assets" / "pixel_bg")
    roots.append(Path(__file__).resolve().parent.parent / "assets" / "pixel_bg")
    return roots


def _load_attic_assets():
    """Load and cache attic_base.png, attic_emissive.png, and attic_meta.json."""
    if _ATTIC_ASSETS.get("loaded"):
        return _ATTIC_ASSETS
    _ATTIC_ASSETS["loaded"] = True
    _ATTIC_ASSETS["base"] = None
    _ATTIC_ASSETS["emissive"] = None
    _ATTIC_ASSETS["glass_mask"] = None
    _ATTIC_ASSETS["meta"] = {
        "bulb": [0.6882, 0.3824],
        "moon": [0.5521, 0.1846],
        "amp_led": [0.8891, 0.9253],
        "fairy_lights": [],
        "window_bounds": [0.37, 0.04, 0.61, 0.54],
    }
    for root in _pixel_bg_roots():
        base_path = root / "attic_base.png"
        emissive_path = root / "attic_emissive.png"
        mask_path = root / "attic_window_glass_mask.png"
        meta_path = root / "attic_meta.json"
        if base_path.is_file():
            base_pix = QPixmap(str(base_path))
            if not base_pix.isNull():
                _ATTIC_ASSETS["base"] = base_pix
            if emissive_path.is_file():
                em_pix = QPixmap(str(emissive_path))
                if not em_pix.isNull():
                    _ATTIC_ASSETS["emissive"] = em_pix
            if mask_path.is_file():
                mask_pix = QPixmap(str(mask_path))
                if not mask_pix.isNull():
                    _ATTIC_ASSETS["glass_mask"] = mask_pix
            if meta_path.is_file():
                try:
                    data = json.loads(meta_path.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        _ATTIC_ASSETS["meta"] = data
                        mask_name = data.get("window_glass_mask")
                        if mask_name and _ATTIC_ASSETS["glass_mask"] is None:
                            alt_mask = root / str(mask_name)
                            if alt_mask.is_file():
                                mp = QPixmap(str(alt_mask))
                                if not mp.isNull():
                                    _ATTIC_ASSETS["glass_mask"] = mp
                except Exception:
                    pass
            break
    return _ATTIC_ASSETS


def _scaled_glass_mask(width: int, total_h: int) -> QPixmap | None:
    """Return cached skylight 4-pane glass mask scaled with exact attic cover transform."""
    key = (int(width), int(total_h))
    if key in _GLASS_MASK_CACHE:
        return _GLASS_MASK_CACHE[key]
    assets = _load_attic_assets()
    base_pix = assets.get("base")
    mask_pix = assets.get("glass_mask")
    if base_pix is None or base_pix.isNull() or mask_pix is None or mask_pix.isNull():
        return None
    src_w, src_h = base_pix.width(), base_pix.height()
    scale = max(width / max(1.0, float(src_w)), total_h / max(1.0, float(src_h)))
    draw_w = max(width, int(round(src_w * scale)))
    draw_h = max(total_h, int(round(src_h * scale)))
    off_x = (width - draw_w) // 2
    scaled_mask = mask_pix.scaled(
        draw_w, draw_h, Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.FastTransformation,
    )
    out = QPixmap(width, total_h)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
    p.drawPixmap(off_x, 0, scaled_mask)
    p.end()
    if len(_GLASS_MASK_CACHE) >= _MAX_ATTIC_CACHE:
        _GLASS_MASK_CACHE.clear()
    _GLASS_MASK_CACHE[key] = out
    return out


def _deep_accent_pair(accent_hex: str) -> tuple[QColor, QColor]:
    """Keep accents rich and deep — avoid darkening #550000 to near-black or washing into pastel."""
    c = QColor(accent_hex or "#9e1326")
    if not c.isValid():
        c = QColor("#9e1326")
    h, s, v, _ = c.getHsvF()
    if h < 0:
        core = QColor("#9e1326")
        glow = QColor("#660b18")
        return core, glow
    # Enforce V >= 0.48 floor on glowing attic lights & equalizer peaks so stock #550000
    # reads as rich dark burgundy-crimson (#8a0c18-#a81326) instead of near-black.
    core_v = max(0.56, min(0.76, v * 1.15 if v < 0.48 else v * 0.96))
    glow_v = max(0.48 if v < 0.48 else 0.36, min(0.54, core_v * 0.72))
    core = QColor.fromHsvF(h, max(0.76, min(1.0, s * 1.08)), core_v)
    glow = QColor.fromHsvF(h, max(0.78, min(1.0, s * 1.12)), glow_v)
    return core, glow


def _compose_attic_pixmap(width: int, height: int, colors: dict) -> QPixmap:
    """Build a crisp cached adaptive pixel-art attic backdrop for the given size & theme."""
    accent_hex = str(colors.get("accent_1", "#a81326") or "#a81326")
    secondary_hex = str(colors.get("accent_2", "#c3c0b1") or "#c3c0b1")
    bg_dark_hex = str(colors.get("bg_dark", "#101214") or "#101214")
    key = (width, height, accent_hex, secondary_hex, bg_dark_hex)
    cached = _ATTIC_COMPOSED_CACHE.get(key)
    if cached is not None:
        return cached

    assets = _load_attic_assets()
    base_pix = assets.get("base")
    em_pix = assets.get("emissive")
    meta = assets.get("meta") or {}

    bg_dark = QColor(bg_dark_hex)
    if not bg_dark.isValid():
        bg_dark = QColor("#101214")

    accent = QColor(accent_hex)
    if not accent.isValid():
        accent = QColor("#a81326")
    secondary = QColor(secondary_hex)
    if not secondary.isValid():
        secondary = QColor("#c3c0b1")

    accent_core, accent_glow = _deep_accent_pair(accent_hex)

    canvas = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(bg_dark)
    p = QPainter(canvas)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)

    if base_pix is not None and not base_pix.isNull():
        # Cover-scale with crisp Nearest-Neighbor so every pixel stays razor sharp.
        src_w, src_h = base_pix.width(), base_pix.height()
        scale = max(width / max(1.0, float(src_w)), height / max(1.0, float(src_h)))
        draw_w = max(width, int(round(src_w * scale)))
        draw_h = max(height, int(round(src_h * scale)))
        # Keep top edge visible (window moon & fairy lights), slight horizontal center.
        off_x = (width - draw_w) // 2
        off_y = 0

        scaled_base = base_pix.scaled(draw_w, draw_h, Qt.AspectRatioMode.IgnoreAspectRatio,
                                      Qt.TransformationMode.FastTransformation)
        p.drawPixmap(off_x, off_y, scaled_base)

        # Darker left third behind SeventeethCAT text so white typography reads cleanly.
        left_w = max(1, int(width * 0.44))
        left_grad = QLinearGradient(0, 0, left_w, 0)
        left_grad.setColorAt(0.0, QColor(8, 9, 11, 168))
        left_grad.setColorAt(0.62, QColor(8, 9, 11, 96))
        left_grad.setColorAt(1.0, QColor(8, 9, 11, 0))
        p.fillRect(0, 0, left_w, height, left_grad)

        # Soft dark top vignette so titlebar controls sit cleanly over the rafters.
        top_h = min(height, HERO_HEADER_HEIGHT + 14)
        top_grad = QLinearGradient(0, 0, 0, top_h)
        top_grad.setColorAt(0.0, QColor(8, 9, 11, 92))
        top_grad.setColorAt(1.0, QColor(8, 9, 11, 0))
        p.fillRect(0, 0, width, top_h, top_grad)

        # Subtle mid-grey glow behind the cat silhouette (~x=0.56) so black head never vanishes.
        cat_cx = width * 0.56
        cat_cy = height * 0.54
        cat_back = QRadialGradient(cat_cx, cat_cy, max(80.0, width * 0.22))
        cat_back.setColorAt(0.0, QColor(140, 144, 150, 26))
        cat_back.setColorAt(1.0, QColor(140, 144, 150, 0))
        p.fillRect(0, 0, width, height, cat_back)

        # Adaptive emissive layer (hanging bulb, fairy lights, amp LED; moon excluded).
        if em_pix is not None and not em_pix.isNull():
            scaled_em = em_pix.scaled(draw_w, draw_h, Qt.AspectRatioMode.IgnoreAspectRatio,
                                      Qt.TransformationMode.FastTransformation)
            tinted_em = QPixmap(scaled_em.size())
            tinted_em.fill(Qt.GlobalColor.transparent)
            ep = QPainter(tinted_em)
            ep.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
            ep.drawPixmap(0, 0, scaled_em)
            ep.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            ep.fillRect(tinted_em.rect(), accent_core)
            ep.end()
            p.setOpacity(0.82)
            p.drawPixmap(off_x, off_y, tinted_em)
            p.setOpacity(1.0)

        # Soft ambient radial blooms at bulb, amp LED, and cool window tint.
        bulb = meta.get("bulb") or [0.6882, 0.3824]
        bx = off_x + bulb[0] * draw_w
        by = off_y + bulb[1] * draw_h
        bulb_r = max(90.0, height * 0.52)
        bulb_grad = QRadialGradient(bx, by, bulb_r)
        bulb_grad.setColorAt(0.0, QColor(accent_core.red(), accent_core.green(), accent_core.blue(), 86))
        bulb_grad.setColorAt(0.38, QColor(accent_glow.red(), accent_glow.green(), accent_glow.blue(), 42))
        bulb_grad.setColorAt(1.0, QColor(accent_glow.red(), accent_glow.green(), accent_glow.blue(), 0))
        p.fillRect(0, 0, width, height, bulb_grad)

        amp_led = meta.get("amp_led")
        if amp_led and len(amp_led) == 2:
            lx = off_x + amp_led[0] * draw_w
            ly = off_y + amp_led[1] * draw_h
            led_grad = QRadialGradient(lx, ly, max(24.0, height * 0.14))
            led_grad.setColorAt(0.0, QColor(accent_core.red(), accent_core.green(), accent_core.blue(), 110))
            led_grad.setColorAt(1.0, QColor(accent_core.red(), accent_core.green(), accent_core.blue(), 0))
            p.fillRect(0, 0, width, height, led_grad)

        win_b = meta.get("window_bounds") or [0.37, 0.04, 0.61, 0.54]
        wx = off_x + ((win_b[0] + win_b[2]) * 0.5) * draw_w
        wy = off_y + ((win_b[1] + win_b[3]) * 0.5) * draw_h
        win_grad = QRadialGradient(wx, wy, max(90.0, height * 0.42))
        win_grad.setColorAt(0.0, QColor(secondary.red(), secondary.green(), secondary.blue(), 16))
        win_grad.setColorAt(1.0, QColor(secondary.red(), secondary.green(), secondary.blue(), 0))
        p.fillRect(0, 0, width, height, win_grad)
    else:
        # Fallback if assets missing
        grad = QLinearGradient(0, 0, width, height)
        grad.setColorAt(0.0, QColor("#121316"))
        grad.setColorAt(1.0, bg_dark)
        p.fillRect(0, 0, width, height, grad)

    # Bayer 4x4 ordered-dither transition strip ONLY along the very bottom seam (~24px).
    bayer_h = min(24, max(12, int(height * 0.08)))
    b_start = max(0, height - bayer_h)
    cell = 2
    for py in range(b_start, height, cell):
        t = ((py - b_start) / max(1.0, float(bayer_h))) ** 1.35
        thresh = t * 16.0
        row = _BAYER_4X4[((py - b_start) // cell) & 3]
        for px in range(0, width, cell * 4):
            for ix in range(4):
                if row[ix] < thresh:
                    qx = px + ix * cell
                    if qx < width:
                        p.fillRect(qx, py, cell, min(cell, height - py), bg_dark)

    p.end()
    pix = QPixmap.fromImage(canvas)
    if len(_ATTIC_COMPOSED_CACHE) >= _MAX_ATTIC_CACHE:
        _ATTIC_COMPOSED_CACHE.clear()
    _ATTIC_COMPOSED_CACHE[key] = pix
    return pix


def draw_hero_backdrop(painter, bounds, colors, doodles=True):
    """Draw the adaptive dark neutral pixel-art attic room used behind toolbar and wave hero."""
    bounds = QRectF(bounds)
    x, y, width, height = bounds.x(), bounds.y(), bounds.width(), bounds.height()
    if width <= 0 or height <= 0:
        return

    w_i = max(1, int(round(width)))
    h_i = max(1, int(round(height)))

    painter.save()
    painter.setClipRect(bounds, Qt.ClipOperation.IntersectClip)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)

    attic = _compose_attic_pixmap(w_i, h_i, colors or {})
    painter.drawPixmap(QPointF(x, y), attic)

    if doodles:
        # Subtle low-alpha pixel margin sparkles/tiny far-left/corner accents only,
        # keeping the attic bookshelf, window, fairy lights, and cat completely clean.
        accent = decoration_color(colors or {}, lift=0.58)
        far_left = (
            ("sparkle_4pt", 0.032, 0.16, 14, -8.0, 46),
            ("star_outline", 0.072, 0.25, 16, 10.0, 38),
            ("crescent_moon", 0.040, 0.78, 16, -12.0, 36),
            ("sparkle_4pt", 0.125, 0.19, 10, 0.0, 40),
            ("heart_outline", 0.028, 0.50, 14, -14.0, 34),
            ("sparkle_4pt", 0.962, 0.16, 12, 0.0, 44),
            ("star_filled", 0.942, 0.28, 10, 12.0, 36),
            ("sparkle_4pt", 0.968, 0.66, 12, 0.0, 38),
        )
        for name, rx, ry, size, angle, alpha in far_left:
            draw_doodle(
                painter,
                name,
                x + width * rx,
                y + height * ry,
                size,
                accent,
                angle,
                alpha,
            )
    painter.restore()


def preset_description(preset):
    parts = []
    for key, options in (("mood", MOODS), ("diversity", DIVERSITIES), ("language", LANGUAGES)):
        value = preset[key]
        if key == "language" and value == "any":
            continue
        parts.append(next(label for label, candidate in options if candidate == value))
    return " · ".join(parts)


def preset_parameters(preset):
    return {key: normalize_preset(preset)[key] for key in DEFAULT_PRESET}


class EqualizerVisualizerWidget(QWidget):
    """Hand-drawn pencil / chalk equalizer driven only by decoded audio FFT.

    The timer interpolates/decays real samples. Playback alone never invents a
    waveform, and a missing audio buffer settles back to the quiet baseline.
    """
    BASE_HEIGHT = 2.5

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(86)
        self.setMinimumWidth(0)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.num_bars = 44
        self.bar_values = [self.BASE_HEIGHT] * self.num_bars
        self.bar_velocities = [0.0] * self.num_bars
        self.bar_accent_levels = [0.0] * self.num_bars
        self.target_values = list(self.bar_values)
        self.is_playing = False
        self._render_suspended = False
        self._samples = [0.0] * 44
        self._last_data = 0.0
        self._last_tick = time.monotonic()
        self._has_live_frame = False
        self._colors = get_system_theme_colors()
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setInterval(frame_interval_ms(min_ms=8))  # matches the display, capped at 120 FPS
        self.timer.timeout.connect(self._update_bars)
        self._frame_cache = None
        self._frame_dirty = True

    def refresh_theme(self):
        self._colors = get_system_theme_colors()
        self._frame_dirty = True
        self.update()

    def set_playing(self, playing):
        self.is_playing = bool(playing)
        if not playing:
            self._has_live_frame = False
            self._samples = [0.0] * 44
            self.target_values = [self.BASE_HEIGHT] * self.num_bars
        if self.isVisible() and not self._render_suspended:
            self.timer.start()

    def set_position(self, position_ms):
        pass  # Position is not sound; it must not produce artificial frequency data.

    def set_spectrum(self, samples, bass=0.0):
        self._samples = [max(0.0, min(1.0, float(value))) for value in (samples or [0.0] * 44)]
        self._has_live_frame = any(value > 0.001 for value in self._samples)
        self._last_data = time.monotonic()
        self._set_targets()
        if self.isVisible() and not self._render_suspended:
            self.timer.start()

    def set_render_suspended(self, suspended):
        suspended = bool(suspended)
        if suspended == self._render_suspended:
            return
        self._render_suspended = suspended
        if suspended:
            self.timer.stop()
        elif self.isVisible() and (self.is_playing or any(
                value > self.BASE_HEIGHT + 0.08 for value in self.bar_values)):
            self.timer.start()
            self.update()

    def _set_targets(self):
        samples = self._samples or [0.0]
        height = max(0.0, self.height() - 10 - self.BASE_HEIGHT)
        raw = []
        for index in range(self.num_bars):
            position = index * (len(samples) - 1) / max(1, self.num_bars - 1)
            first = int(position)
            ratio = position - first
            value = samples[first] * (1 - ratio) + samples[min(first + 1, len(samples) - 1)] * ratio
            raw.append(value)
        # Gentle 3-tap spatial smoothing so neighboring bars move cohesively.
        targets = []
        n = len(raw)
        for i in range(n):
            prev_v = raw[i - 1] if i > 0 else raw[i]
            next_v = raw[i + 1] if i < n - 1 else raw[i]
            smooth_v = 0.18 * prev_v + 0.64 * raw[i] + 0.18 * next_v
            targets.append(self.BASE_HEIGHT + smooth_v * height)
        self.target_values = targets

    def _recompute_bars_count(self):
        count = max(20, int(max(160, self.width() - 28) / 8))
        if count != self.num_bars:
            self.num_bars = count
            self.bar_values = [self.BASE_HEIGHT] * count
            self.bar_velocities = [0.0] * count
            self.bar_accent_levels = [0.0] * count
        self._set_targets()

    @staticmethod
    def _smoothstep(edge0: float, edge1: float, x: float) -> float:
        if edge1 <= edge0:
            return 1.0 if x >= edge1 else 0.0
        t = max(0.0, min(1.0, (x - edge0) / (edge1 - edge0)))
        return t * t * (3.0 - 2.0 * t)

    def _update_bars(self):
        now = time.monotonic()
        delta = max(0.008, min(0.05, now - self._last_tick))
        self._last_tick = now
        if now - self._last_data > 0.45:
            self._has_live_frame = False
        if not self._has_live_frame:
            self.target_values = [self.BASE_HEIGHT] * self.num_bars
        resting = True
        up_factor = min(0.62, max(0.45, 1.0 - math.exp(-delta / 0.020)))
        gravity = 960.0

        count = min(len(self.bar_values), len(self.target_values), len(self.bar_velocities))
        if len(self.bar_accent_levels) < count:
            self.bar_accent_levels.extend([0.0] * (count - len(self.bar_accent_levels)))

        for index in range(count):
            target = self.target_values[index]
            current = self.bar_values[index]
            vel = self.bar_velocities[index]

            if target > current:
                current += (target - current) * up_factor
                vel = 0.0
                if abs(current - target) < 0.1:
                    current = target
            else:
                vel += gravity * delta
                current -= vel * delta
                if current <= target:
                    current = target
                    vel = 0.0

            if current < self.BASE_HEIGHT:
                current = self.BASE_HEIGHT
                vel = 0.0

            self.bar_values[index] = current
            self.bar_velocities[index] = vel

            if current > self.BASE_HEIGHT + 0.08 or target > self.BASE_HEIGHT:
                resting = False

        # Smooth velvet accent color bloom per bar (no strobing).
        max_bar_h = max(10.0, float(self.height()) - 10.0)
        norm_vals = [max(0.0, (self.bar_values[i] - self.BASE_HEIGHT) / max_bar_h) for i in range(count)]
        peak = max(norm_vals) if norm_vals else 0.0
        threshold = max(0.14, peak * 0.44)
        rise_alpha = min(1.0, 1.0 - math.exp(-delta / 0.085))
        fall_alpha = min(1.0, 1.0 - math.exp(-delta / 0.240))
        for i in range(count):
            if peak < 0.08 or not self._has_live_frame:
                target_mix = 0.0
            else:
                target_mix = self._smoothstep(threshold, peak, norm_vals[i])
            cur_mix = self.bar_accent_levels[i]
            alpha = rise_alpha if target_mix > cur_mix else fall_alpha
            cur_mix += (target_mix - cur_mix) * alpha
            if cur_mix < 0.005 and target_mix == 0.0:
                cur_mix = 0.0
            self.bar_accent_levels[i] = cur_mix
            if cur_mix > 0.01:
                resting = False

        self._frame_dirty = True
        self.update()
        if resting:
            self.timer.stop()

    def showEvent(self, event):
        super().showEvent(event)
        self._recompute_bars_count()
        self._frame_dirty = True
        if self.is_playing and not self._render_suspended:
            self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._recompute_bars_count()
        self._frame_dirty = True

    def _build_frame_cache(self):
        dpr = self.devicePixelRatioF()
        w_f = float(self.width())
        h_f = float(self.height())
        width = max(1, round(w_f * dpr))
        height = max(1, round(h_f * dpr))
        cache = self._frame_cache
        if cache is None or cache.width() != width or cache.height() != height:
            cache = QPixmap(width, height)
            cache.setDevicePixelRatio(dpr)
            self._frame_cache = cache
        cache.fill(Qt.GlobalColor.transparent)

        n = len(self.bar_values)
        if n <= 0 or w_f <= 0 or h_f <= 0:
            self._frame_dirty = False
            return

        painter = QPainter(cache)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        accent_hex = str((self._colors or {}).get("accent_1", "#9e1326") or "#9e1326")
        accent_core, accent_glow = _deep_accent_pair(accent_hex)

        base_y = h_f - 2.0
        max_bar_h = max(10.0, h_f - 10.0)
        margin_x = 14.0
        usable_w = max(10.0, w_f - margin_x * 2.0)
        step = usable_w / max(1, n - 1)
        bar_w = max(2.6, min(4.6, step * 0.54))

        def _mix_at(idx: int) -> float:
            if idx < len(self.bar_accent_levels):
                return max(0.0, min(1.0, float(self.bar_accent_levels[idx])))
            return 0.0

        # 1. Subtle deep saturated accent glow behind loudest peaks (smoothly bloomed).
        for i in range(n):
            mix = _mix_at(i)
            if mix <= 0.02:
                continue
            cx = margin_x + i * step
            bar_h = max(3.0, self.bar_values[i])
            glow_w = bar_w * 4.6
            glow_h = bar_h * 1.15 + 6.0
            grad = QLinearGradient(cx, base_y - glow_h, cx, base_y + 2.0)
            grad.setColorAt(0.0, QColor(accent_glow.red(), accent_glow.green(), accent_glow.blue(), 0))
            grad.setColorAt(0.50, QColor(accent_glow.red(), accent_glow.green(), accent_glow.blue(), int(74 * mix)))
            grad.setColorAt(1.0, QColor(accent_core.red(), accent_core.green(), accent_core.blue(), int(88 * mix)))
            painter.fillRect(QRectF(cx - glow_w / 2.0, base_y - glow_h, glow_w, glow_h + 2.0), grad)

        # 2. Sketchy broken horizontal baseline (graphite/chalk + deep accent bleed).
        rng_base = random.Random(107)
        x_pos = margin_x - 6.0
        while x_pos < w_f - margin_x + 6.0:
            seg = rng_base.uniform(10.0, 28.0)
            mid_x = x_pos + seg * 0.5
            idx = max(0, min(n - 1, int(round((mid_x - margin_x) / max(1.0, step)))))
            mix = _mix_at(idx)
            dy = rng_base.uniform(-0.7, 0.7)
            if mix > 0.05:
                col = QColor(
                    int(170 * (1 - mix) + accent_core.red() * mix),
                    int(168 * (1 - mix) + accent_core.green() * mix),
                    int(162 * (1 - mix) + accent_core.blue() * mix),
                    int(145 + 95 * mix),
                )
            else:
                col = QColor(175, 172, 166, rng_base.randint(85, 145))
            painter.setPen(QPen(col, rng_base.uniform(1.0, 1.5), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(
                QPointF(x_pos, base_y + dy),
                QPointF(x_pos + seg - rng_base.uniform(0.5, 3.0), base_y - dy * 0.6),
            )
            x_pos += seg + rng_base.uniform(0.0, 2.5)

        # 3. Hand-sketched vertical pencil/chalk bars with subtle dark charcoal backing.
        for i, raw_h in enumerate(self.bar_values):
            rng = random.Random(700 + i * 31)
            cx = margin_x + i * step
            bar_h = max(self.BASE_HEIGHT, raw_h)
            mix = _mix_at(i)

            # Dark charcoal shadow/backing so bars pop sharply over the burgundy box.
            painter.setPen(QPen(QColor(8, 6, 8, int(145 + 30 * mix)), bar_w + 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
            painter.drawLine(QPointF(cx, base_y), QPointF(cx, base_y - max(2.2, bar_h - 0.5)))

            base_r = int(224 * (1 - mix) + accent_core.red() * mix)
            base_g = int(220 * (1 - mix) + accent_core.green() * mix)
            base_b = int(212 * (1 - mix) + accent_core.blue() * mix)

            edge_r = int(146 * (1 - mix) + accent_glow.red() * mix)
            edge_g = int(144 * (1 - mix) + accent_glow.green() * mix)
            edge_b = int(140 * (1 - mix) + accent_glow.blue() * mix)

            for stroke_idx in range(3):
                ox = (stroke_idx - 1) * (bar_w * 0.28) + rng.uniform(-0.35, 0.35)
                sx = cx + ox
                h_jitter = rng.uniform(-2.4, 1.6) if bar_h > 10 else rng.uniform(-0.6, 0.4)
                top_y = base_y - max(2.0, bar_h + h_jitter)
                stroke_w = max(0.9, bar_w * (0.48 if stroke_idx == 1 else 0.30))

                if stroke_idx == 1:
                    col_top = QColor(base_r, base_g, base_b, int(242 if mix > 0.05 else 204))
                    col_bot = QColor(base_r, base_g, base_b, int(248 if mix > 0.05 else 178))
                else:
                    col_top = QColor(edge_r, edge_g, edge_b, int(195 if mix > 0.05 else 136))
                    col_bot = QColor(edge_r, edge_g, edge_b, int(215 if mix > 0.05 else 114))

                cur_y = base_y
                while cur_y > top_y + 1.0:
                    seg_len = rng.uniform(5.0, 14.0) if bar_h > 14 else (cur_y - top_y)
                    next_y = max(top_y, cur_y - seg_len)
                    frac = (base_y - cur_y) / max(1.0, bar_h)
                    seg_col = QColor(
                        int(col_bot.red() * (1 - frac) + col_top.red() * frac),
                        int(col_bot.green() * (1 - frac) + col_top.green() * frac),
                        int(col_bot.blue() * (1 - frac) + col_top.blue() * frac),
                        max(70, int((col_bot.alpha() * (1 - frac) + col_top.alpha() * frac) * rng.uniform(0.78, 1.08))),
                    )
                    w_jitter = rng.uniform(-0.22, 0.25)
                    x_top_drift = rng.uniform(-0.35, 0.35)
                    painter.setPen(QPen(seg_col, max(0.75, stroke_w + w_jitter), Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
                    painter.drawLine(QPointF(sx, cur_y), QPointF(sx + x_top_drift, next_y))
                    cur_y = next_y - rng.uniform(0.25, 1.45)

            if bar_h > 12:
                for _ in range(2):
                    dot_x = cx + rng.uniform(-bar_w * 0.65, bar_w * 0.65)
                    dot_y = base_y - bar_h + rng.uniform(-2.8, 3.5)
                    dot_col = QColor(base_r, base_g, base_b, rng.randint(95, 185))
                    painter.setPen(QPen(dot_col, rng.uniform(0.9, 1.4), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                    painter.drawPoint(QPointF(dot_x, dot_y))

        painter.end()
        self._frame_dirty = False

    def paintEvent(self, event):
        if self._frame_dirty or self._frame_cache is None:
            self._build_frame_cache()
        painter = QPainter(self)
        cache = self._frame_cache
        if cache is not None:
            if cache.width() == round(self.width() * cache.devicePixelRatio()):
                painter.drawPixmap(0, 0, cache)
            else:
                painter.drawPixmap(
                    QRectF(self.rect()), cache,
                    QRectF(0, 0, cache.width(), cache.height()),
                )
        painter.end()


class HeroForegroundWidget(QWidget):
    """Thin bottom hairline accent strip so the red cat box bottom is never clipped."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAccessibleName("Фоновая бумажная накладка героя волны")
        self._colors = get_system_theme_colors()
        self._sheet_cache = None
        self._sheet_timer = QTimer(self)
        self._sheet_timer.setSingleShot(True)
        self._sheet_timer.setInterval(80)
        self._sheet_timer.timeout.connect(self._rebuild_sheet)

    def _rebuild_sheet(self):
        self._sheet_cache = None
        self.update()

    def refresh_theme(self):
        self._colors = get_system_theme_colors()
        self._sheet_cache = None
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sheet_timer.start()

    def paintEvent(self, event):
        if self._sheet_cache is None:
            dpr = self.devicePixelRatioF()
            cache = QPixmap(max(1, round(self.width() * dpr)), max(1, round(self.height() * dpr)))
            cache.setDevicePixelRatio(dpr)
            cache.fill(Qt.GlobalColor.transparent)
            painter = QPainter(cache)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            self._paint_sheet(painter)
            painter.end()
            self._sheet_cache = cache
        painter = QPainter(self)
        if self._sheet_cache.width() == round(self.width() * self._sheet_cache.devicePixelRatio()):
            painter.drawPixmap(0, 0, self._sheet_cache)
        else:
            painter.drawPixmap(QRectF(self.rect()), self._sheet_cache, QRectF(0, 0, self._sheet_cache.width(), self._sheet_cache.height()))
        painter.end()

    def _paint_sheet(self, painter):
        width, height = float(self.width()), float(self.height())
        if width <= 0 or height <= 0:
            return
        # Keep the bottom of the burgundy cat box completely unobstructed.
        accent = decoration_color(self._colors)
        accent.setAlpha(46)
        painter.setPen(QPen(accent, 1.0))
        painter.drawLine(QPointF(0, height - 1), QPointF(width, height - 1))


class TitleDivider(QWidget):
    """Crisp pixel-art accent rule with dotted edge fade and centered cat-ears heart emblem."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedHeight(18)
        self.setMinimumWidth(80)
        self._colors = get_system_theme_colors()
        self.setAccessibleName("Декоративный разделитель заголовка")

    def refresh_theme(self):
        self._colors = get_system_theme_colors()
        self.update()

    def paintEvent(self, event):
        w = int(self.width())
        h = int(self.height())
        if w <= 0 or h <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)

        accent_core, accent_glow = _deep_accent_pair(
            str((self._colors or {}).get("accent_1", "#a81326") or "#a81326")
        )
        cx = w // 2
        cy = 9  # top edge of the 2px horizontal line
        gap = 13

        # Horizontal 2px accent line with dotted pixel fade toward edges (matching Ndot 55).
        left_end = max(0, cx - gap)
        for x in range(0, left_end, 2):
            dist_from_edge = x
            fade_span = max(24, min(56, left_end // 2))
            if dist_from_edge < fade_span:
                ratio = dist_from_edge / float(max(1, fade_span))
                if ((x // 2) % 2) == 1 and ratio < 0.72:
                    continue
                if ((x // 2) % 4) == 0 and ratio < 0.35:
                    continue
                alpha_core = int(70 + 170 * ratio)
                alpha_glow = int(20 + 60 * ratio)
            else:
                alpha_core = 240
                alpha_glow = 80
            halo = QColor(accent_glow.red(), accent_glow.green(), accent_glow.blue(), alpha_glow)
            core = QColor(accent_core.red(), accent_core.green(), accent_core.blue(), alpha_core)
            painter.fillRect(x, cy - 1, 2, 4, halo)
            painter.fillRect(x, cy, 2, 2, core)

        right_start = min(w, cx + gap)
        right_len = max(0, w - right_start)
        for x in range(right_start, w, 2):
            dist_from_edge = max(0, (w - 2) - x)
            fade_span = max(24, min(56, right_len // 2))
            if dist_from_edge < fade_span:
                ratio = dist_from_edge / float(max(1, fade_span))
                if (((x - right_start) // 2) % 2) == 1 and ratio < 0.72:
                    continue
                if (((x - right_start) // 2) % 4) == 0 and ratio < 0.35:
                    continue
                alpha_core = int(70 + 170 * ratio)
                alpha_glow = int(20 + 60 * ratio)
            else:
                alpha_core = 240
                alpha_glow = 80
            halo = QColor(accent_glow.red(), accent_glow.green(), accent_glow.blue(), alpha_glow)
            core = QColor(accent_core.red(), accent_core.green(), accent_core.blue(), alpha_core)
            painter.fillRect(x, cy - 1, 2, 4, halo)
            painter.fillRect(x, cy, 2, 2, core)

        # Centered pixel cat-ears silhouette with tiny accent heart inside (2px pixel grid).
        # Grid is 9 cols x 7 rows -> 18px x 14px centered at (cx, 9).
        ox = cx - 9
        oy = 2
        glow_c = QColor(accent_glow.red(), accent_glow.green(), accent_glow.blue(), 175)
        core_c = QColor(accent_core.red(), accent_core.green(), accent_core.blue(), 255)
        # Pixel outline rows for cat ears + head silhouette
        silhouette = (
            (1, 0), (7, 0),
            (0, 1), (2, 1), (6, 1), (8, 1),
            (0, 2), (3, 2), (4, 2), (5, 2), (8, 2),
            (0, 3), (8, 3),
            (0, 4), (8, 4),
            (1, 5), (7, 5),
            (2, 6), (3, 6), (4, 6), (5, 6), (6, 6),
        )
        # Subtle outer glow around ears
        painter.fillRect(ox - 1, oy + 1, 20, 14, QColor(accent_glow.red(), accent_glow.green(), accent_glow.blue(), 34))
        for gx, gy in silhouette:
            painter.fillRect(ox + gx * 2, oy + gy * 2, 2, 2, glow_c if gy in (0, 1, 5, 6) else core_c)

        # Crisp accent pixel ears tips
        painter.fillRect(ox + 2, oy, 2, 2, core_c)
        painter.fillRect(ox + 14, oy, 2, 2, core_c)

        # Tiny pixel heart inside the cat silhouette (centered on grid).
        heart = (
            (3, 3), (5, 3),
            (3, 4), (4, 4), (5, 4),
            (4, 5),
        )
        for hx, hy in heart:
            painter.fillRect(ox + hx * 2, oy + hy * 2, 2, 2, core_c)

        painter.end()


class HeroBannerWidget(QFrame):
    play_wave_clicked = pyqtSignal()
    options_clicked = pyqtSignal()
    preset_selected = pyqtSignal(dict)
    return_full_wave_clicked = pyqtSignal()
    artist_banner_clicked = pyqtSignal(str, dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("HeroBannerWidget")
        self.setFixedHeight(HERO_BANNER_HEIGHT)
        self.setMinimumWidth(0)
        self._colors = get_system_theme_colors()
        self._doodles_enabled = bool(load_config().get("background_doodles", True))
        self._theme_signature_value = self._theme_signature(self._colors, self._doodles_enabled)
        self.text_widget = QWidget(self)
        self.text_widget.setFixedWidth(344)
        column = QVBoxLayout(self.text_widget)
        column.setContentsMargins(0, 14, 0, 8)
        column.setSpacing(6)
        column.addStretch()
        self.title_label = ElidingLabel("SeventeethCAT")
        self.title_label.setObjectName("HeroTitle")
        self.title_label.setMinimumHeight(39)
        column.addWidget(self.title_label)
        self.title_divider = TitleDivider()
        column.addWidget(self.title_divider)
        description = QLabel("Слушай. Открывай. Возвращайся ♡")
        description.setObjectName("MutedLabel")
        description.setWordWrap(True)
        description.setTextFormat(Qt.TextFormat.PlainText)
        column.addWidget(description)
        self.preset_label = ElidingLabel("")
        self.preset_label.setObjectName("AccentLabel")
        self.preset_label.setMinimumHeight(18)
        column.addWidget(self.preset_label)
        self.artist_mode_label = ClickableArtistLabel("")
        self.artist_mode_label.setObjectName("AccentLabel")
        self.artist_mode_label.setMinimumHeight(18)
        self.artist_mode_label.artist_clicked.connect(self.artist_banner_clicked.emit)
        self.artist_mode_label.hide()
        column.addWidget(self.artist_mode_label)
        buttons = QHBoxLayout()
        buttons.setSpacing(5)
        self.btn_listen = QPushButton("Слушать")
        self.btn_listen.setObjectName("PillPlayButton")
        self.btn_listen.setFixedHeight(36)
        self.btn_listen.setIcon(render_play_icon(color="#131713", size=18))
        self.btn_listen.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_listen.setAccessibleName("Слушать мою волну")
        self.btn_listen.clicked.connect(self.play_wave_clicked.emit)
        buttons.addWidget(self.btn_listen)
        self.btn_return_full_wave = QPushButton("Полная волна")
        self.btn_return_full_wave.setObjectName("SecondaryButton")
        self.btn_return_full_wave.setFixedHeight(36)
        self.btn_return_full_wave.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_return_full_wave.setToolTip("Вернуть полную «Мою волну»")
        self.btn_return_full_wave.setAccessibleName("Вернуть полную Мою волну")
        self.btn_return_full_wave.clicked.connect(self.return_full_wave_clicked.emit)
        self.btn_return_full_wave.hide()
        buttons.addWidget(self.btn_return_full_wave)
        self.combo_presets = WheelSafeComboBox()
        self.combo_presets.setObjectName("HeroPresetCombo")
        self.combo_presets.setMinimumWidth(0)
        self.combo_presets.setFixedHeight(36)
        self.combo_presets.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.combo_presets.setAccessibleName("Выбрать пресет моей волны")
        self.combo_presets.activated.connect(self._select_preset)
        buttons.addWidget(self.combo_presets, 1)
        self.btn_presets = icon_button(render_sliders_icon(size=18), "Редактировать пресеты моей волны", 36)
        self.btn_presets.setAccessibleName("Редактировать пресеты моей волны")
        self.btn_presets.clicked.connect(self.options_clicked.emit)
        buttons.addWidget(self.btn_presets)
        column.addLayout(buttons)
        column.addStretch()
        self.cat_mascot = CatMascotWidget(self, caption=False, top_padding=0, head_rotation=1.35)
        self.cat_mascot.setAccessibleName("Оригинальный кот с оранжевыми глазами: моя волна")
        self._backdrop_cache = None
        self._backdrop_timer = QTimer(self)
        self._backdrop_timer.setSingleShot(True)
        self._backdrop_timer.setInterval(80)
        self._backdrop_timer.timeout.connect(self._rebuild_backdrop)
        # Calm ambient room layer (bulb/fairy flicker & star twinkles).
        # Completely independent of audio beat/drive.
        self._ambient_phase = 0.0
        self._ambient_enabled = bool(load_config().get("cat_animation_enabled", True))
        self._ambient_suspended = False
        self._ambient_stars = [
            (rng.random(), rng.random(), rng.random() * math.tau)
            for rng in [random.Random(101 + i * 47) for i in range(8)]
        ]
        self._ambient_timer = QTimer(self)
        self._ambient_timer.setInterval(110)
        self._ambient_timer.timeout.connect(self._on_ambient_tick)
        self.front_sheet = HeroForegroundWidget(self)
        self.visualizer = EqualizerVisualizerWidget(self)
        self.btn_options = self.btn_presets
        warm_theme_cache(self._colors, HERO_BANNER_HEIGHT, HERO_BANNER_HEIGHT + HERO_HEADER_HEIGHT)
        self._layout_layers()
        self._raise_layers()

    def _select_preset(self, index):
        preset = self.combo_presets.itemData(index)
        if isinstance(preset, dict):
            self.preset_selected.emit(dict(preset))

    def set_artist_wave_mode(self, artist_name=None, meta=None):
        active = bool(artist_name)
        self.preset_label.setVisible(not active)
        self.combo_presets.setVisible(not active)
        self.btn_presets.setVisible(not active)
        self.artist_mode_label.setVisible(active)
        self.btn_return_full_wave.setVisible(active)
        if active:
            artist_meta = {"name": artist_name, **(meta or {})}
            self.artist_mode_label.set_artists(
                [artist_meta],
                display_text=f"Волна артиста · {artist_name}",
            )
            self.artist_mode_label.setToolTip(f"Сейчас играют только треки {artist_name}. Нажми, чтобы открыть страницу исполнителя.")
        else:
            self.artist_mode_label.setText("")
            self.artist_mode_label.setToolTip("")

    def _rebuild_backdrop(self):
        self._backdrop_cache = None
        if self.front_sheet is not None:
            self.front_sheet._sheet_cache = None
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout_layers()
        self._backdrop_timer.start()

    def _layout_layers(self):
        if not hasattr(self, "visualizer"):
            return
        width, height = max(1, self.width()), max(1, self.height())
        text_width = max(260, min(360, round(width * 0.30)))
        text_height = min(230, max(180, height - 84))
        self.text_widget.setFixedWidth(text_width)
        self.text_widget.setGeometry(30, max(34, height - text_height - 20), text_width, text_height)

        # Anchor the pixel cat flush to the bottom edge, preserving dynamic canvas aspect ratio.
        cat_aspect = float(getattr(self.cat_mascot, "_canvas_w", 480) or 480) / max(
            1.0, float(getattr(self.cat_mascot, "_canvas_h", 372) or 372)
        )
        cat_height = min(height, max(250, round(height * 0.96)))
        cat_width = max(1, round(cat_height * cat_aspect))
        cat_x = round(width * 0.56 - cat_width / 2.0)
        cat_x = min(max(round(width * 0.24), cat_x), max(0, width - cat_width - 8))
        cat_y = height - cat_height
        self.cat_mascot.setGeometry(cat_x, cat_y, cat_width, cat_height)

        self.front_sheet.setGeometry(0, 0, width, height)
        visualizer_height = self.visualizer.height()
        self.visualizer.setGeometry(0, height - visualizer_height, width, visualizer_height)

    def _raise_layers(self):
        self.cat_mascot.raise_()
        self.front_sheet.raise_()
        self.visualizer.raise_()
        self.text_widget.raise_()

    def _sync_ambient_timer(self):
        should_run = (
            self._ambient_enabled
            and not self._ambient_suspended
            and self.isVisible()
        )
        if should_run:
            if not self._ambient_timer.isActive():
                self._ambient_timer.start()
        else:
            if self._ambient_timer.isActive():
                self._ambient_timer.stop()

    def _on_ambient_tick(self):
        self._ambient_phase = (self._ambient_phase + 0.11) % (math.tau * 100.0)
        self.update()

    def set_render_suspended(self, suspended):
        suspended = bool(suspended)
        if suspended == self._ambient_suspended:
            return
        self._ambient_suspended = suspended
        self._sync_ambient_timer()

    def showEvent(self, event):
        super().showEvent(event)
        self._layout_layers()
        self._raise_layers()
        self._sync_ambient_timer()

    def hideEvent(self, event):
        self._ambient_timer.stop()
        super().hideEvent(event)

    @staticmethod
    def _theme_signature(colors, doodles_enabled=True):
        return (tuple(sorted((key, str(value)) for key, value in colors.items())), bool(doodles_enabled))

    def _build_backdrop_cache(self, colors, signature):
        dpr = self.devicePixelRatioF()
        width = max(1, self.width())
        height = max(1, self.height() + HERO_HEADER_HEIGHT)
        cache = QPixmap(max(1, round(width * dpr)), max(1, round(height * dpr)))
        cache.setDevicePixelRatio(dpr)
        cache.fill(QColor("#101210"))
        painter = QPainter(cache)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        draw_hero_backdrop(
            painter,
            QRectF(0, 0, width, height),
            colors,
            doodles=self._doodles_enabled,
        )
        painter.end()
        self._backdrop_cache = (cache, signature)
        if self.front_sheet is not None:
            self.front_sheet._sheet_cache = None

    def refresh_theme(self):
        cfg = load_config()
        self._colors = get_system_theme_colors()
        self._doodles_enabled = bool(cfg.get("background_doodles", True))
        self._ambient_enabled = bool(cfg.get("cat_animation_enabled", True))
        self._theme_signature_value = self._theme_signature(self._colors, self._doodles_enabled)
        self._backdrop_cache = None
        warm_theme_cache(self._colors, self.width(), self.height() + HERO_HEADER_HEIGHT)
        if getattr(self, "title_divider", None) is not None:
            self.title_divider.refresh_theme()
        if getattr(self, "front_sheet", None) is not None:
            self.front_sheet.refresh_theme()
        if getattr(self, "visualizer", None) is not None:
            self.visualizer.refresh_theme()
        self._sync_ambient_timer()
        self.update()

    def _paint_ambient_layer(self, painter, width, total_h):
        assets = _load_attic_assets()
        base_pix = assets.get("base")
        if base_pix is None or base_pix.isNull():
            return
        meta = assets.get("meta") or {}
        src_w, src_h = base_pix.width(), base_pix.height()
        scale = max(width / max(1.0, float(src_w)), total_h / max(1.0, float(src_h)))
        draw_w = max(width, int(round(src_w * scale)))
        draw_h = max(total_h, int(round(src_h * scale)))
        off_x = (width - draw_w) // 2

        accent_core, _accent_glow = _deep_accent_pair(str(self._colors.get("accent_1", "#a81326") or "#a81326"))
        secondary = QColor(self._colors.get("accent_2", "#c3c0b1") or "#c3c0b1")
        phase = self._ambient_phase

        # 1. Gentle bulb flicker (slow, calm, never reacts to audio beat).
        bulb = meta.get("bulb") or [0.6882, 0.3824]
        bx = off_x + bulb[0] * draw_w
        by = bulb[1] * draw_h - HERO_HEADER_HEIGHT
        flicker = 0.5 + 0.5 * math.sin(phase * 1.15) * math.cos(phase * 0.43)
        bulb_alpha = int(10 + 18 * flicker)
        if bulb_alpha > 0 and -60 < by < self.height() + 60:
            r = max(60.0, total_h * 0.36)
            grad = QRadialGradient(bx, by, r)
            grad.setColorAt(0.0, QColor(accent_core.red(), accent_core.green(), accent_core.blue(), bulb_alpha))
            grad.setColorAt(1.0, QColor(accent_core.red(), accent_core.green(), accent_core.blue(), 0))
            painter.fillRect(QRectF(bx - r, by - r, r * 2.0, r * 2.0), grad)

        # 2. Gentle fairy-light twinkles.
        fairy = meta.get("fairy_lights") or []
        for idx, pt in enumerate(fairy):
            if not isinstance(pt, (list, tuple)) or len(pt) != 2:
                continue
            fx = off_x + pt[0] * draw_w
            fy = pt[1] * draw_h - HERO_HEADER_HEIGHT
            if 0 <= fx < width and 0 <= fy < self.height():
                tw = 0.5 + 0.5 * math.sin(phase * 1.6 + idx * 1.37)
                fa = int(20 + 55 * (tw ** 2))
                painter.fillRect(int(fx) - 1, int(fy) - 1, 2, 2,
                                 QColor(accent_core.red(), accent_core.green(), accent_core.blue(), fa))

        # 3. Star twinkles masked strictly through 4-pane glass mask.
        poly_raw = meta.get("window_polygon")
        if isinstance(poly_raw, list) and len(poly_raw) == 4:
            pts = [
                QPointF(off_x + float(p[0]) * draw_w, float(p[1]) * draw_h - HERO_HEADER_HEIGHT)
                for p in poly_raw
            ]
        else:
            win_b = meta.get("window_bounds") or [0.37, 0.04, 0.61, 0.54]
            wl = off_x + float(win_b[0]) * draw_w
            wr = off_x + float(win_b[2]) * draw_w
            wt = float(win_b[1]) * draw_h - HERO_HEADER_HEIGHT
            wb = float(win_b[3]) * draw_h - HERO_HEADER_HEIGHT
            pts = [QPointF(wl, wt), QPointF(wr, wt), QPointF(wr, wb), QPointF(wl, wb)]

        tl, tr, br, bl = pts[0], pts[1], pts[2], pts[3]
        win_clip_path = QPainterPath(tl)
        win_clip_path.lineTo(tr)
        win_clip_path.lineTo(br)
        win_clip_path.lineTo(bl)
        win_clip_path.closeSubpath()

        bounds_rect = win_clip_path.boundingRect().toAlignedRect()
        x0 = max(0, bounds_rect.left())
        y0 = max(0, bounds_rect.top())
        x1 = min(int(width), bounds_rect.right() + 1)
        y1 = min(int(self.height()), bounds_rect.bottom() + 1)
        rw = x1 - x0
        rh = y1 - y0
        if rw > 0 and rh > 0:
            def _bilerp(u: float, v: float) -> QPointF:
                top_x = tl.x() * (1.0 - u) + tr.x() * u
                top_y = tl.y() * (1.0 - u) + tr.y() * u
                bot_x = bl.x() * (1.0 - u) + br.x() * u
                bot_y = bl.y() * (1.0 - u) + br.y() * u
                return QPointF(top_x * (1.0 - v) + bot_x * v, top_y * (1.0 - v) + bot_y * v)

            stars_layer = QImage(rw, rh, QImage.Format.Format_ARGB32_Premultiplied)
            stars_layer.fill(Qt.GlobalColor.transparent)
            rp = QPainter(stars_layer)
            rp.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            rp.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
            for sx_n, sy_n, s_phase in self._ambient_stars:
                tw = 0.5 + 0.5 * math.sin(phase * 1.4 + s_phase)
                if tw > 0.35:
                    sa = int(35 + 125 * ((tw - 0.35) / 0.65))
                    sp = _bilerp(sx_n, sy_n)
                    rp.fillRect(int(sp.x()) - x0, int(sp.y()) - y0, 2, 2, QColor(228, 232, 240, sa))

            glass_mask = _scaled_glass_mask(int(width), int(total_h))
            if glass_mask is not None and not glass_mask.isNull():
                rp.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
                rp.drawPixmap(0, 0, glass_mask, x0, y0 + HERO_HEADER_HEIGHT, rw, rh)
            rp.end()

            painter.save()
            if glass_mask is None or glass_mask.isNull():
                painter.setClipPath(win_clip_path, Qt.ClipOperation.IntersectClip)
            painter.drawImage(x0, y0, stars_layer)
            painter.restore()

    def paintEvent(self, event):
        painter = QPainter(self)
        colors = self._colors
        signature = self._theme_signature_value
        if self._backdrop_cache is None:
            self._build_backdrop_cache(colors, signature)
        elif self._backdrop_cache[1] != signature and not (hasattr(self, "_backdrop_timer") and self._backdrop_timer.isActive()):
            self._build_backdrop_cache(colors, signature)
        cache_pix = self._backdrop_cache[0]
        w, h = self.width(), self.height() + HERO_HEADER_HEIGHT
        if cache_pix.width() == round(w * cache_pix.devicePixelRatio()) and cache_pix.height() == round(h * cache_pix.devicePixelRatio()):
            painter.drawPixmap(0, -HERO_HEADER_HEIGHT, cache_pix)
        else:
            painter.drawPixmap(QRectF(0, -HERO_HEADER_HEIGHT, w, h), cache_pix, QRectF(0, 0, cache_pix.width(), cache_pix.height()))
        if self._ambient_enabled:
            self._paint_ambient_layer(painter, w, h)
        painter.end()


class PlaylistCardWidget(QPushButton):
    def __init__(self, title, subtitle, mode="default", cover_path="", cover_urls=None, cover_pool=None, parent=None):
        super().__init__(parent)
        self.setObjectName("CollectionCard")
        self.setFixedSize(156, 136)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(f"{title}: {subtitle}")
        self._mode = mode
        self._colors = get_system_theme_colors()
        column = QVBoxLayout(self)
        column.setContentsMargins(4, 4, 4, 4)
        column.setSpacing(4)
        try:
            self.artwork = PlaylistCoverWidget(
                mode=mode,
                custom_path=cover_path or "",
                cover_urls=cover_urls,
                cover_pool=cover_pool,
                radius=8,
                fixed_height=78,
            )
        except TypeError:
            self.artwork = PlaylistCoverWidget(
                mode=mode,
                custom_path=cover_path or "",
                cover_urls=cover_urls,
                radius=8,
                fixed_height=78,
            )
        column.addWidget(self.artwork)
        self.title_lbl = ElidingLabel(title)
        self.title_lbl.setObjectName("TrackTitle")
        self.title_lbl.setMinimumHeight(18)
        column.addWidget(self.title_lbl)
        self.sub_lbl = ElidingLabel(subtitle)
        self.sub_lbl.setObjectName("MutedLabel")
        self.sub_lbl.setMinimumHeight(17)
        column.addWidget(self.sub_lbl)

    def refresh_theme(self):
        self._colors = get_system_theme_colors()
        self.artwork.refresh_theme()
        self.update()


class WaveView(QWidget):
    wave_started = pyqtSignal(list, int)
    search_played = pyqtSignal(list, int)
    page_requested = pyqtSignal(str)
    playlist_requested = pyqtSignal(int)
    artist_requested = pyqtSignal(str, dict)
    auth_requested = pyqtSignal()
    message_requested = pyqtSignal(str)

    def __init__(self, ym_backend, parent=None, fb_backend=None, audio_player=None):
        super().__init__(parent)
        self.ym_backend = ym_backend
        self.fb_backend = fb_backend
        self.audio_player = audio_player
        self.stats = StatsManager.get_instance()
        self.runner = TaskRunner.get_instance()
        self._generation = 0
        self._task = None
        self._session = None
        self._wave_active = False
        self.autocontinue = bool(load_config().get("wave_autocontinue", True))
        self._refilling = False
        self._fetching = False
        self._resume_when_ready = False
        self._queue_exhausted = False
        self._playing_preset = None
        self._presets_dialog = None
        self._closed = False
        self._refill_timer = QTimer(self)
        self._refill_timer.setSingleShot(True)
        self._refill_timer.timeout.connect(self._maybe_refill)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self._refresh_personal_music)
        self._personal_dirty = True
        self._recent_signature = None
        self._collections_signature = None
        self._window_active = True
        self._page_visible = True
        # Freeze expensive mascot/spectrum work while the wheel is moving; the
        # timers resume once the scroll has been idle for ~140 ms.
        self._scroll_idle_timer = QTimer(self)
        self._scroll_idle_timer.setSingleShot(True)
        self._scroll_idle_timer.setInterval(140)
        self._scroll_idle_timer.timeout.connect(self._resume_animations_after_scroll)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.scroll = SmoothScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setMinimumWidth(0)
        self.main_layout = QVBoxLayout(content)
        self.main_layout.setContentsMargins(0, 0, 0, 16)
        self.main_layout.setSpacing(10)
        self.hero_banner = HeroBannerWidget()
        self.hero_banner.play_wave_clicked.connect(self._listen)
        self.hero_banner.options_clicked.connect(self._show_wave_mood_menu)
        self.hero_banner.preset_selected.connect(self._on_preset_selected)
        self.hero_banner.return_full_wave_clicked.connect(lambda: self.start_wave())
        self.hero_banner.artist_banner_clicked.connect(self.artist_requested.emit)
        self.main_layout.addWidget(self.hero_banner)
        self.cat_mascot = self.hero_banner.cat_mascot
        self.visualizer = self.hero_banner.visualizer
        self.scroll.verticalScrollBar().valueChanged.connect(self._on_scroll_changed)

        cards_header = section_header("Твоя музыка", doodle="heart_outline")
        cards_header.setContentsMargins(18, 0, 18, 0)
        self.btn_carousel_prev = icon_button(render_chevron_left_icon(), "Предыдущие подборки", 28)
        self.btn_carousel_next = icon_button(render_chevron_right_icon(), "Следующие подборки", 28)
        self.btn_carousel_prev.clicked.connect(lambda: self._scroll_cards(-1))
        self.btn_carousel_next.clicked.connect(lambda: self._scroll_cards(1))
        cards_header.addWidget(self.btn_carousel_prev)
        cards_header.addWidget(self.btn_carousel_next)
        self.main_layout.addLayout(cards_header)
        self.cards_scroll = SmoothScrollArea()
        self.cards_scroll.setFixedHeight(140)
        self.cards_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.cards_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.cards_scroll.setWidgetResizable(False)
        self.cards_content = QWidget()
        self.cards_row = QHBoxLayout(self.cards_content)
        self.cards_row.setContentsMargins(18, 0, 18, 0)
        self.cards_row.setSpacing(10)
        self.cards_scroll.setWidget(self.cards_content)
        self.main_layout.addWidget(self.cards_scroll)
        self.cards_scroll.horizontalScrollBar().rangeChanged.connect(self._update_carousel)
        self.cards_scroll.horizontalScrollBar().valueChanged.connect(self._update_carousel)
        self._carousel_animation = QPropertyAnimation(self.cards_scroll.horizontalScrollBar(), b"value", self)
        self._carousel_animation.setDuration(220)
        self._carousel_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.card_widgets = []

        recent_header = section_header("Недавно прослушанные", "Вся история ›", lambda: self.page_requested.emit("history"), doodle="music_note")
        recent_header.setContentsMargins(18, 0, 18, 0)
        self.main_layout.addLayout(recent_header)
        recent_frame = QFrame()
        recent_row = QHBoxLayout(recent_frame)
        recent_row.setContentsMargins(18, 0, 0, 0)
        recent_row.setSpacing(12)
        recent_content = QWidget()
        recent_content_layout = QVBoxLayout(recent_content)
        recent_content_layout.setContentsMargins(0, 0, 0, 0)
        recent_content_layout.setSpacing(0)
        self.recent_list = ResponsiveListWidget()
        self.recent_list.setObjectName("TrackList")
        self.recent_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.recent_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.recent_list.setMinimumWidth(0)
        self.recent_list.itemActivated.connect(lambda item: self.search_played.emit(self.recent_tracks, self.recent_list.row(item)))
        recent_content_layout.addWidget(self.recent_list)
        self.recent_empty = EmptyState("Пока тихо", "Включи музыку — здесь появятся твои настоящие недавние треки.")
        recent_content_layout.addWidget(self.recent_empty)
        recent_row.addWidget(recent_content, 1)
        self.main_layout.addWidget(recent_frame)
        self.main_layout.addStretch()
        self.scroll.setWidget(content)
        root.addWidget(self.scroll)
        self.recent_tracks = []
        self.track_list = self.recent_list
        self.track_rows = []

        if self.audio_player:
            self.audio_player.state_changed.connect(self.visualizer.set_playing)
            self.audio_player.spectrum_changed.connect(self.visualizer.set_spectrum)
            self.audio_player.state_changed.connect(self.cat_mascot.set_playing)
            self.audio_player.spectrum_changed.connect(self.cat_mascot.set_spectrum)
            self.audio_player.track_changed.connect(self._on_cat_track_changed)
            self.audio_player.track_changed.connect(self._update_listen_button)
            self.audio_player.queue_updated.connect(self._update_listen_button)
            self.audio_player.state_changed.connect(self._update_listen_button)
            self.audio_player.loading_changed.connect(self._update_listen_button)
            self.audio_player.queue_updated.connect(self._maybe_refill)
            self.audio_player.queue_finished.connect(self._on_queue_finished)
        self.stats.favorite_changed.connect(self._on_favorite_changed)
        self.stats.history_changed.connect(self._schedule_refresh)
        self.stats.playlists_changed.connect(self._schedule_refresh)
        self._refresh_personal_music()
        self.update_auth_state()
        if self.audio_player and getattr(self.audio_player, "current_track", None) is not None:
            self._on_cat_track_changed(self.audio_player.current_track)

    def _schedule_refresh(self, *args):
        self._personal_dirty = True
        if not self._closed and self.isVisible():
            self._refresh_timer.start(0)

    def showEvent(self, event):
        super().showEvent(event)
        self._page_visible = True
        self._scroll_idle_timer.stop()
        self._apply_animation_visibility(self.scroll.verticalScrollBar().value())
        if self._personal_dirty:
            self._refresh_personal_music()

    def _refresh_personal_music(self):
        if self._closed:
            return
        if not self.isVisible():
            self._personal_dirty = True
            return
        self._personal_dirty = False
        self._refresh_collections()
        tracks = self.stats.get_recent_tracks(limit=15)
        signature = tuple(track_signature(track) for track in tracks)
        self.recent_tracks = tracks
        if signature != self._recent_signature:
            populate_tracks(self.recent_list, self.recent_tracks, self.search_played.emit,
                            self.ym_backend, self.audio_player, compact=True, message_callback=self.message_requested.emit)
            self.recent_list.setFixedHeight(max(52, len(self.recent_tracks) * 52))
            self.recent_list.setVisible(bool(self.recent_tracks))
            self.recent_empty.setVisible(not self.recent_tracks)
            self.track_rows = [self.recent_list.itemWidget(self.recent_list.item(i)) for i in range(self.recent_list.count())]
            self._recent_signature = signature

    def _refresh_collections(self):
        playlists = self.stats.get_library_playlists()
        signature = tuple(
            (p["id"], p["title"], p["track_count"], p.get("cover_path", ""), tuple(p.get("cover_urls") or ()))
            for p in playlists
        )
        if signature == self._collections_signature:
            return
        self._collections_signature = signature
        while self.cards_row.count():
            item = self.cards_row.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.card_widgets = []
        for playlist in playlists:
            card = PlaylistCardWidget(
                playlist["title"],
                f"Плейлист · {playlist['track_count']} треков",
                "favorites" if playlist["id"] == FAVORITES_PLAYLIST_ID else "default",
                cover_path=playlist.get("cover_path", ""),
                cover_urls=playlist.get("cover_urls") or [],
                cover_pool=playlist.get("cover_pool"),
            )
            card.clicked.connect(lambda checked=False, pid=playlist["id"]: self.playlist_requested.emit(pid))
            self.card_widgets.append(card)
            self.cards_row.addWidget(card)
        self.cards_content.setFixedSize(max(36, len(self.card_widgets) * 166 - 10 + 36), 136)
        self._update_carousel()

    def _scroll_cards(self, direction):
        scrollbar = self.cards_scroll.horizontalScrollBar()
        target = max(0, min(scrollbar.maximum(), scrollbar.value() + direction * max(166, self.cards_scroll.viewport().width() - 80)))
        self._carousel_animation.stop()
        self._carousel_animation.setStartValue(scrollbar.value())
        self._carousel_animation.setEndValue(target)
        self._carousel_animation.start()

    def _update_carousel(self, *args):
        scrollbar = self.cards_scroll.horizontalScrollBar()
        self.btn_carousel_prev.setEnabled(scrollbar.value() > 0)
        self.btn_carousel_next.setEnabled(scrollbar.value() < scrollbar.maximum())

    def _listen(self):
        if self._active_artist_wave() and self.audio_player:
            self.audio_player.toggle_play_pause()
            return
        if self._wave_active and self._playing_preset == preset_parameters(active_preset()) and self.audio_player:
            if self.autocontinue and self._queue_exhausted:
                if self.audio_player.current_index + 1 < len(self.audio_player.queue):
                    self._queue_exhausted = self._resume_when_ready = False
                    self.audio_player.next_track()
                else:
                    self._resume_when_ready = not self._resume_when_ready
                    if self._resume_when_ready:
                        self._maybe_refill(force=True)
                self._update_listen_button()
            else:
                self.audio_player.toggle_play_pause()
        else:
            self.start_wave()

    def _show_wave_mood_menu(self):
        self._presets_dialog = WavePresetsDialog(self.window(), ym_backend=self.ym_backend)
        self._presets_dialog.preset_applied.connect(self._on_preset_applied)
        self._presets_dialog.exec()
        self._presets_dialog.deleteLater()
        self._presets_dialog = None
        self._refresh_presets()

    def _refresh_presets(self):
        current = active_preset()
        presets = get_presets()
        parameters = preset_parameters(current)
        matches = [i for i, preset in enumerate(presets) if preset_parameters(preset) == parameters]
        selected = next((i for i in matches if presets[i].get("name") == current.get("name")),
                        matches[0] if matches else -1)
        if selected < 0:
            presets.append({**current, "name": current.get("name") or "Свой вариант"})
            selected = len(presets) - 1
        combo = self.hero_banner.combo_presets
        blocker = QSignalBlocker(combo)
        combo.clear()
        for preset in presets:
            combo.addItem(preset["name"], preset)
        combo.setCurrentIndex(selected)
        combo.setToolTip(f"Пресет: {combo.currentText()}\nПри играющей волне выбор запускает новую подборку.")
        del blocker

    def _on_preset_selected(self, preset):
        previous = active_preset()
        if preset_parameters(previous) == preset_parameters(preset) and previous.get("name") == preset.get("name"):
            return
        continue_playing = ((self._fetching and not self._wave_active) or
                            (self._wave_active and self.audio_player and
                             (self.audio_player._want_play or self._resume_when_ready)))
        save_active_preset(preset)
        self._refresh_presets()
        self.hero_banner.preset_label.setText(preset_description(preset))
        self._update_listen_button()
        if continue_playing:
            self.start_wave(preset=preset)

    def _on_preset_applied(self, preset, listen):
        self._refresh_presets()
        self.hero_banner.preset_label.setText(preset_description(preset))
        self._update_listen_button()
        if listen:
            self.start_wave(preset=preset)
        else:
            self.message_requested.emit("Пресет применён. Нажми «Слушать», чтобы начать новую волну.")

    def start_wave(self, mode="wave", preset=None):
        if not self.ym_backend or not self.ym_backend.is_authorized:
            self.message_requested.emit("Для персональной волны нужен вход в Яндекс Музыку.")
            self.auth_requested.emit()
            return
        preset = normalize_preset(preset or active_preset())
        if mode in {"happy", "energetic", "calm", "sad"}:
            preset["mood"] = {"happy": "fun", "energetic": "active", "calm": "calm", "sad": "sad"}[mode]
        save_active_preset(preset)
        self._refresh_presets()
        self.cancel_wave()
        generation = self._generation
        self._fetching = True
        self._playing_preset = preset_parameters(preset)
        self.hero_banner.preset_label.setText(preset_description(preset))
        self._update_listen_button()
        self._task = self.runner.submit(
            lambda: fetch_wave_batch(self.ym_backend, preset, fallback_backend=self.fb_backend),
            lambda result, g=generation: self._on_wave_ready(g, result),
            lambda error, g=generation: self._wave_error(g, error),
            lane="wave",
        )

    def _on_wave_ready(self, generation, result):
        if generation != self._generation or self._closed:
            return
        self._task = None
        tracks, self._session = result
        if not tracks:
            self._wave_error(generation, ValueError("Яндекс вернул пустую волну. Попробуй другой пресет."))
            return
        report = (self._session or {}).get("source_report") or {}
        deficit = int(report.get("ym_deficit") or 0)
        if deficit > 0:
            self.message_requested.emit(
                f"Яндекс вернул мало треков ({report.get('actual_ym', 0)} из "
                f"{report.get('target_ym', 0)}). Недостающие добавлены из SoundCloud."
            )
        for track in tracks:
            track.extra["wave_generation"] = generation
        self._wave_active = True
        # Queue signals are synchronous; a short first batch must not refill
        # recursively while the new queue/current track are being installed.
        try:
            self.wave_started.emit(tracks, 0)
        finally:
            # A raising slot must not leave the main CTA disabled forever.
            self._fetching = False
        if self.autocontinue:
            self._refill_timer.start(500)
        self._update_listen_button()

    def set_autocontinue(self, enabled):
        self.autocontinue = bool(enabled)
        if not self.autocontinue:
            self._refill_timer.stop()
            self._resume_when_ready = False
            if self._refilling:
                if self._task is not None:
                    self.runner.cancel(self._task)
                self._task = None
                self._fetching = self._refilling = False
        elif self._wave_active:
            self._refill_timer.start(0)

    def _maybe_refill(self, *args, force=False):
        player = self.audio_player
        if (self._closed or not self.autocontinue or not self._wave_active or self._fetching or not self._session or not player
                or not player.current_track or player.current_track.extra.get("wave_generation") != self._generation):
            return
        if not force and len(player.queue) - player.current_index - 1 > 4:
            return
        self._refill_timer.stop()
        self._fetching = True
        self._refilling = True
        generation = self._generation
        exclude = [track.track_id for track in player.queue]
        session = dict(self._session)
        for list_key in ("used_seeds", "seen_signatures", "last_artists"):
            if isinstance(session.get(list_key), list):
                session[list_key] = list(session[list_key])
        preset = dict(self._playing_preset)
        self._task = self.runner.submit(
            lambda: fetch_wave_batch(self.ym_backend, preset, session, exclude,
                                     fallback_backend=self.fb_backend),
            lambda result, g=generation: self._on_refill_ready(g, result),
            lambda error, g=generation: self._wave_error(g, error),
            lane="wave",
        )

    def _on_refill_ready(self, generation, result):
        if generation != self._generation or self._closed or not self.autocontinue:
            return
        self._task = None
        tracks, self._session = result
        for track in tracks:
            track.extra["wave_generation"] = generation
        start_index = len(self.audio_player.queue)
        # enqueue()/play_track_at() emit queue_updated synchronously. Keep the
        # in-flight guard set until both finish, otherwise a short radio batch
        # can start another request from inside this callback.
        added = self.audio_player.enqueue(tracks)
        if self._resume_when_ready and added:
            self._resume_when_ready = False
            self._queue_exhausted = False
            self.audio_player.play_track_at(start_index)
        self._fetching = False
        self._refilling = False
        if not added:
            self._refill_timer.start(10000)
        elif len(self.audio_player.queue) - self.audio_player.current_index - 1 <= 4:
            self._refill_timer.start(500)
        self._update_listen_button()

    def _on_queue_finished(self):
        if self._wave_active and self.autocontinue:
            self._queue_exhausted = True
            self._resume_when_ready = True
            self._maybe_refill(force=True)
            self._update_listen_button()

    def _wave_error(self, generation, error):
        if generation != self._generation or self._closed:
            return
        self._task = None
        self._fetching = False
        self._refilling = False
        self._resume_when_ready = False
        message = str(error) if isinstance(error, ValueError) else "Не удалось получить волну. Проверь подключение и аккаунт в настройках."
        self.message_requested.emit(message)
        if self._wave_active and self.autocontinue:
            self._refill_timer.start(10000)
        self._update_listen_button()

    def cancel_wave(self):
        self._generation += 1
        if self._task is not None:
            self.runner.cancel(self._task)
        self._task = None
        self._session = None
        self._wave_active = False
        self._fetching = False
        self._refilling = False
        self._resume_when_ready = False
        self._queue_exhausted = False
        self._refill_timer.stop()
        if hasattr(self, "hero_banner"):
            self._update_listen_button()

    def _active_artist_wave(self):
        if not self.audio_player:
            return None
        current = getattr(self.audio_player, "current_track", None)
        if not current:
            return None
        info = (getattr(current, "extra", None) or {}).get("artist_wave")
        if isinstance(info, dict) and info.get("name"):
            return info
        return None

    def _update_listen_button(self, *args):
        button = self.hero_banner.btn_listen
        artist_wave = self._active_artist_wave()
        self.hero_banner.set_artist_wave_mode(
            artist_wave["name"] if artist_wave else None,
            artist_wave.get("meta") if artist_wave else None,
        )
        if self._fetching and not self._wave_active:
            button.setText("Загрузка…")
            button.setEnabled(False)
            return
        button.setEnabled(True)
        if artist_wave and self.audio_player:
            playing = bool(self.audio_player.is_playing or (self.audio_player.is_loading and self.audio_player._want_play))
            button.setText("Пауза" if playing else "Слушать")
            button.setIcon(render_pause_icon(color="#131713", size=18) if playing else render_play_icon(color="#131713", size=18))
            button.setToolTip(f"Пауза волны артиста ({artist_wave['name']})" if playing else f"Продолжить волну артиста ({artist_wave['name']})")
            return
        current_preset = self._playing_preset == preset_parameters(active_preset())
        playing = self._wave_active and current_preset and self.audio_player and (
            self._resume_when_ready or self.audio_player.is_playing or (self.audio_player.is_loading and self.audio_player._want_play))
        button.setText("Пауза" if playing else "Слушать")
        button.setIcon(render_pause_icon(color="#131713", size=18) if playing else render_play_icon(color="#131713", size=18))
        button.setToolTip("Пауза моей волны" if playing else "Запустить мою волну с выбранным пресетом")

    def _on_cat_track_changed(self, track):
        self.cat_mascot.set_track(track)
        self.set_cat_liked(bool(track and self.stats.is_favorite(track.track_id, track.source)), animate=False)

    def _on_favorite_changed(self, track, liked):
        cur = self.audio_player.current_track if self.audio_player else None
        self.set_cat_liked(bool(cur and self.stats.is_favorite(cur.track_id, cur.source)), animate=False)
        if liked and track is not None:
            self.cat_mascot.trigger_like_reaction()
        self._schedule_refresh()

    def _on_scroll_changed(self, value):
        if not (self._window_active and self._page_visible):
            self._scroll_idle_timer.stop()
            self.cat_mascot.set_render_suspended(True)
            self.visualizer.set_render_suspended(True)
            self.hero_banner.set_render_suspended(True)
            return
        self.cat_mascot.set_render_suspended(True)
        self.visualizer.set_render_suspended(True)
        self.hero_banner.set_render_suspended(True)
        self._scroll_idle_timer.start()

    def _apply_animation_visibility(self, value):
        cat_bottom = self.hero_banner.cat_mascot.geometry().bottom()
        cat_suspended = value > (cat_bottom if cat_bottom > 0 else 220)
        self.cat_mascot.set_render_suspended(cat_suspended)

        vis_bottom = self.hero_banner.visualizer.geometry().bottom()
        vis_suspended = value > (vis_bottom if vis_bottom > 0 else 300)
        self.visualizer.set_render_suspended(vis_suspended)
        self.hero_banner.set_render_suspended(vis_suspended)

    def _resume_animations_after_scroll(self):
        if not (self._window_active and self._page_visible):
            return
        self._apply_animation_visibility(self.scroll.verticalScrollBar().value())

    def set_window_active(self, active):
        active = bool(active)
        if active == self._window_active:
            return
        self._window_active = active
        value = self.scroll.verticalScrollBar().value()
        if active and self._page_visible:
            self._apply_animation_visibility(value)
        else:
            self._scroll_idle_timer.stop()
            self.cat_mascot.set_render_suspended(True)
            self.visualizer.set_render_suspended(True)
            self.hero_banner.set_render_suspended(True)

    def hideEvent(self, event):
        self._page_visible = False
        self._scroll_idle_timer.stop()
        self.cat_mascot.set_render_suspended(True)
        self.visualizer.set_render_suspended(True)
        self.hero_banner.set_render_suspended(True)
        super().hideEvent(event)

    def set_cat_liked(self, liked, animate=True):
        self.cat_mascot.set_liked(liked, animate=animate)

    def update_auth_state(self):
        self._refresh_presets()
        self.hero_banner.preset_label.setText(preset_description(active_preset()))
        self._update_listen_button()

    def refresh_theme(self):
        self.hero_banner.refresh_theme()
        self.cat_mascot.refresh_theme()
        for card in self.card_widgets:
            card.refresh_theme()
        refresh_doodle_widgets(self)
        self.visualizer.update()

    def release_visual_caches(self):
        """Release offscreen visual pixmap caches when window is hidden/minimized."""
        clear_attic_cache()
        if hasattr(self, "hero_banner"):
            self.hero_banner._backdrop_cache = None
            if getattr(self.hero_banner, "front_sheet", None) is not None:
                self.hero_banner.front_sheet._sheet_cache = None
        if hasattr(self, "visualizer") and self.visualizer is not None:
            self.visualizer._frame_cache = None
            self.visualizer._frame_dirty = True
        if hasattr(self, "cat_mascot") and hasattr(self.cat_mascot, "release_visual_caches"):
            self.cat_mascot.release_visual_caches()
        for card in self.card_widgets:
            artwork = getattr(card, "artwork", None)
            if artwork is not None:
                if hasattr(artwork, "clear_cache"):
                    artwork.clear_cache()
                elif hasattr(artwork, "release_visual_caches"):
                    artwork.release_visual_caches()

    def shutdown(self):
        self._closed = True
        self.cancel_wave()
        self._refresh_timer.stop()
        self._scroll_idle_timer.stop()
        self._carousel_animation.stop()
        self.cat_mascot.anim_timer.stop()
        self.cat_mascot.blink_timer.stop()
        self.cat_mascot.ear_twitch_timer.stop()
        if hasattr(self.cat_mascot, "_easter_timer"):
            self.cat_mascot._easter_timer.stop()
        self.visualizer.timer.stop()
        self.hero_banner._ambient_timer.stop()
        if self._presets_dialog:
            self._presets_dialog.reject()
