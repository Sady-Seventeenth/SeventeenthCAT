"""Theme-tinted decorative doodles loaded from ``assets/doodles/png``.

The PNGs are white on transparent.  Every pixmap is tinted once with
``CompositionMode_SourceIn`` and cached by ``(name, size, angle, colour)`` so
painters only blit ready pixmaps.  Call :func:`warm_theme_cache` from a theme
change or resize handler to keep the cache off the paint path.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QPen, QPixmap, QTransform
from PyQt6.QtWidgets import QWidget

logger = logging.getLogger(__name__)

DOODLE_NAMES = (
    "star_outline",
    "star_filled",
    "sparkle_4pt",
    "heart_outline",
    "heart_filled",
    "paw_print",
    "music_note",
    "cat_face",
    "cat_sitting",
    "crescent_moon",
    "headphones",
)

_CACHE: Dict[Tuple[str, int, int, str, bool], QPixmap] = {}
_SOURCES: Dict[str, QPixmap] = {}
_BACKDROP_CACHE: Dict[Tuple[int, int, str, str, str, int, bool], QPixmap] = {}
_MAX_CACHE = 512
_MAX_BACKDROP_CACHE = 16


def _asset_roots() -> List[Path]:
    roots: List[Path] = []
    if getattr(sys, "frozen", False):
        bundle = getattr(sys, "_MEIPASS", None)
        if bundle:
            roots.append(Path(bundle) / "assets" / "doodles" / "png")
        roots.append(Path(sys.executable).resolve().parent / "assets" / "doodles" / "png")
        roots.append(Path(sys.executable).resolve().parent / "_internal" / "assets" / "doodles" / "png")
    roots.append(Path(__file__).resolve().parent.parent / "assets" / "doodles" / "png")
    return roots


def _load_source(name: str) -> Optional[QPixmap]:
    cached = _SOURCES.get(name)
    if cached is not None:
        return cached
    for directory in _asset_roots():
        path = directory / f"{name}.png"
        if not path.is_file():
            continue
        pixmap = QPixmap(str(path))
        if pixmap.isNull():
            logger.debug("Doodle asset could not be decoded: %s", path)
            continue
        _SOURCES[name] = pixmap
        return pixmap
    logger.debug("Doodle asset missing: %s", name)
    return None


def _color_key(color: QColor) -> str:
    return f"{color.red()},{color.green()},{color.blue()},{color.alpha()}"


# Hand-drawn marks need a light tint on the dark paper.  The raw accent can be
# almost black (for example #550000), so mix it with the pencil-paper colour:
# the hue still follows the theme, but the stroke stays visible on a dark hero.
DECORATION_LIFT = 0.64


def decoration_color(colors: Dict[str, str], lift: float = DECORATION_LIFT) -> QColor:
    """Return the visible pencil tint derived from the active accent."""
    accent = QColor(colors.get("accent_1", "#a98a6a") or "#a98a6a")
    if not accent.isValid():
        accent = QColor("#a98a6a")
    paper = QColor("#ded7c6")
    weight = max(0.0, min(1.0, float(lift)))
    keep = 1.0 - weight
    return QColor(
        round(accent.red() * keep + paper.red() * weight),
        round(accent.green() * keep + paper.green() * weight),
        round(accent.blue() * keep + paper.blue() * weight),
    )


def clear_cache() -> None:
    """Drop tinted pixmaps after a theme change or a device-pixel change."""
    _CACHE.clear()
    _BACKDROP_CACHE.clear()


def doodle_pixmap(
    name: str,
    size: int,
    color: QColor | str,
    angle: float = 0.0,
    alpha: int = 255,
    flip_x: bool = False,
) -> Optional[QPixmap]:
    """Return a tinted, crisp nearest-neighbor pixmap for *name* (cached)."""
    tint = QColor(color)
    if not tint.isValid():
        tint = QColor("#c3c0b1")
    tint.setAlpha(max(0, min(255, int(alpha))))
    size = max(4, int(size))
    angle_key = round(float(angle), 1)
    flipped = bool(flip_x)
    key = (name, size, int(angle_key * 10), _color_key(tint), flipped)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached

    source = _load_source(name)
    if source is None:
        return None

    scaled = source.scaled(
        size,
        size,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.FastTransformation,
    )
    tinted = QPixmap(scaled.size())
    tinted.fill(Qt.GlobalColor.transparent)
    painter = QPainter(tinted)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
    painter.drawPixmap(0, 0, scaled)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(tinted.rect(), tint)
    painter.end()

    if flipped or angle_key:
        transform = QTransform()
        if flipped:
            transform.scale(-1.0, 1.0)
        if angle_key:
            transform.rotate(angle_key)
        tinted = tinted.transformed(transform, Qt.TransformationMode.FastTransformation)

    if len(_CACHE) >= _MAX_CACHE:
        _CACHE.clear()
    _CACHE[key] = tinted
    return tinted


def draw_doodle(
    painter: QPainter,
    name: str,
    center_x: float,
    center_y: float,
    size: int,
    color: QColor | str,
    angle: float = 0.0,
    alpha: int = 255,
    opacity: float = 1.0,
    flip_x: bool = False,
) -> bool:
    """Blit a cached doodle centred on ``(center_x, center_y)``."""
    pixmap = doodle_pixmap(name, size, color, angle, alpha, flip_x=flip_x)
    if pixmap is None or pixmap.isNull():
        return False
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
    if opacity < 1.0:
        painter.setOpacity(max(0.0, opacity))
    painter.drawPixmap(
        QPointF(round(center_x - pixmap.width() / 2.0), round(center_y - pixmap.height() / 2.0)),
        pixmap,
    )
    painter.restore()
    return True


# Hero decorations: relative positions chosen to stay clear of the title block,
# the cat face and the visualizer strip.
HERO_SPECS: Sequence[Tuple[str, float, float, int, float, int]] = (
    ("star_outline", 0.040, 0.105, 30, -12.0, 185),
    ("sparkle_4pt", 0.108, 0.072, 18, 0.0, 195),
    ("crescent_moon", 0.068, 0.255, 24, -18.0, 175),
    ("heart_outline", 0.168, 0.130, 24, 12.0, 150),
    ("heart_filled", 0.235, 0.085, 18, -10.0, 165),
    ("sparkle_4pt", 0.148, 0.205, 15, 0.0, 175),
    ("cat_face", 0.845, 0.115, 24, 10.0, 160),
    ("star_filled", 0.930, 0.090, 15, 18.0, 200),
    ("heart_outline", 0.960, 0.215, 26, -10.0, 155),
    ("headphones", 0.900, 0.275, 24, -12.0, 155),
    ("music_note", 0.943, 0.370, 28, 8.0, 145),
    ("paw_print", 0.916, 0.530, 26, 16.0, 140),
    ("cat_sitting", 0.955, 0.625, 26, -6.0, 155),
    ("star_outline", 0.884, 0.690, 22, -20.0, 155),
    ("heart_filled", 0.820, 0.650, 17, 14.0, 150),
)


def hero_doodle_specs(width: float, height: float):
    """Yield ``(name, x, y, size, angle, alpha)`` in absolute pixels."""
    for name, x_rel, y_rel, size, angle, alpha in HERO_SPECS:
        yield name, width * x_rel, height * y_rel, size, angle, alpha


def draw_hero_doodles(painter: QPainter, bounds: QRectF, colors: Dict[str, str]) -> None:
    """Draw the hero decoration set with the active accent colour."""
    accent = decoration_color(colors)
    painter.save()
    painter.setClipRect(bounds)
    for name, x, y, size, angle, alpha in hero_doodle_specs(bounds.width(), bounds.height()):
        # On narrow windows the cat reaches the right edge, so keep that
        # margin clean instead of drawing through the mascot.
        if x > bounds.width() * 0.80 and bounds.width() < 700:
            continue
        draw_doodle(painter, name, bounds.left() + x, bounds.top() + y, size, accent, angle, alpha)
    painter.restore()


def warm_theme_cache(colors: Dict[str, str], width: float = 0.0, height: float = 0.0) -> None:
    """Pre-build hero pixmaps outside paintEvent."""
    accent = decoration_color(colors)
    for name, _x, _y, size, angle, alpha in hero_doodle_specs(width or 1.0, height or 1.0):
        doodle_pixmap(name, size, accent, angle, alpha)


AMBIENT_NAMES = (
    "star_outline",
    "star_filled",
    "heart_outline",
    "heart_filled",
    "sparkle_4pt",
    "paw_print",
    "music_note",
    "cat_face",
    "cat_sitting",
    "crescent_moon",
    "headphones",
)


def draw_pixel_textured_backdrop(
    painter: QPainter,
    bounds: QRectF,
    colors: Dict[str, str],
    seed: int = 77,
    scratches: bool = True,
) -> None:
    """Draw a cached dark texture with sparse pixel stardust and subtle scratches."""
    width = int(round(bounds.width()))
    height = int(round(bounds.height()))
    if width <= 0 or height <= 0:
        return

    bg_dark_hex = str(colors.get("bg_dark", "#101214") or "#101214")
    bg_panel_hex = str(colors.get("bg_panel", "#15181b") or "#15181b")
    accent_hex = str(colors.get("accent_1", "#a98a6a") or "#a98a6a")
    key = (width, height, bg_dark_hex, bg_panel_hex, accent_hex, int(seed), bool(scratches))

    pixmap = _BACKDROP_CACHE.get(key)
    if pixmap is None:
        accent = decoration_color(colors, lift=0.52)

        img = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)

        # 1. Delicate pixel stardust & micro-sparkles (clean dark base, no grid/checkerboard).
        area = max(1, width * height)
        speck_count = min(220, max(16, area // 3200))
        state = (int(seed) * 2654435761) & 0xFFFFFFFF

        def _next_rand() -> int:
            nonlocal state
            state = (state * 1664525 + 1013904223) & 0xFFFFFFFF
            return state

        for idx in range(speck_count):
            rx = _next_rand() % width
            ry = _next_rand() % height
            kind = _next_rand() % 18
            if kind == 0:
                # Tiny 3x3 pixel cross sparkle
                c = QColor(accent.red(), accent.green(), accent.blue(), 42 + (idx % 18))
                p.fillRect(rx, ry, 1, 1, c)
                p.fillRect(rx - 1, ry, 1, 1, QColor(225, 222, 212, 28))
                p.fillRect(rx + 1, ry, 1, 1, QColor(225, 222, 212, 28))
                p.fillRect(rx, ry - 1, 1, 1, QColor(225, 222, 212, 28))
                p.fillRect(rx, ry + 1, 1, 1, QColor(225, 222, 212, 28))
            elif kind < 4:
                c = QColor(224, 220, 210, 22 + (idx % 18))
                p.fillRect(rx, ry, 2, 2, c)
            else:
                c = QColor(216, 214, 206, 14 + (idx % 20))
                p.fillRect(rx, ry, 1, 1, c)

        # 2. Very faint diagonal graphite scratches (kept subtle).
        if scratches:
            scratch_count = min(48, max(5, area // 16000))
            for idx in range(scratch_count):
                sx = _next_rand() % width
                sy = _next_rand() % height
                length = 12 + (_next_rand() % 32)
                slope = -0.35 - ((_next_rand() % 45) / 100.0)
                alpha = 8 + (_next_rand() % 10)
                col = QColor(222, 218, 206, alpha)
                p.setPen(QPen(col, 1.0))
                ex = sx + length
                ey = sy + int(round(length * slope))
                p.drawLine(sx, sy, ex, ey)

        p.end()
        pixmap = QPixmap.fromImage(img)
        if len(_BACKDROP_CACHE) >= _MAX_BACKDROP_CACHE:
            _BACKDROP_CACHE.clear()
        _BACKDROP_CACHE[key] = pixmap

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
    painter.drawPixmap(QPointF(round(bounds.left()), round(bounds.top())), pixmap)
    painter.restore()


def draw_ambient_doodles(
    painter: QPainter,
    bounds: QRectF,
    colors: Dict[str, str],
    seed: int = 23,
    step: int = 145,
    alpha: int = 44,
    min_size: int = 15,
    max_size: int = 30,
) -> None:
    """Deterministic multi-directional pixel doodle pattern with micro-pairings."""
    if bounds.width() <= 0 or bounds.height() <= 0:
        return
    accent = decoration_color(colors)
    painter.save()
    painter.setClipRect(bounds)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
    row = 0
    jitter_range = max(4, int(step * 0.28))
    span = max(1, int(max_size) - int(min_size) + 1)
    micro_names = ("sparkle_4pt", "star_filled", "star_outline")
    y = bounds.top() + step * 0.40
    while y < bounds.bottom():
        col = 0
        x = bounds.left() + step * 0.35
        while x < bounds.right():
            h = (row * 73856093) ^ (col * 19349663) ^ (seed * 83492791)
            if h % 2 == 0:
                name = AMBIENT_NAMES[(h >> 3) % len(AMBIENT_NAMES)]
                size = int(min_size) + ((h >> 5) % span)
                # Multi-directional: crisp horizontal flip + moderate tilt (-22..+22 deg).
                angle = ((h >> 7) % 45) - 22
                flip_x = bool((h >> 19) & 1)
                dx = ((h >> 11) % (2 * jitter_range + 1)) - jitter_range
                dy = ((h >> 15) % (2 * jitter_range + 1)) - jitter_range
                cx = x + dx
                cy = y + dy
                draw_doodle(
                    painter, name, cx, cy, size, accent, angle, alpha, flip_x=flip_x
                )
                # Organic micro-pairing: occasional tiny companion sparkle/star nearby.
                if (h >> 21) % 3 == 0 and step >= 64:
                    m_name = micro_names[(h >> 23) % len(micro_names)]
                    m_size = max(8, min(14, size // 2 + 2))
                    m_off_x = (14 + ((h >> 25) % 10)) * (1 if (h & 2) else -1)
                    m_off_y = (10 + ((h >> 27) % 9)) * (-1 if (h & 4) else 1)
                    m_alpha = max(14, int(alpha * 0.72))
                    draw_doodle(
                        painter,
                        m_name,
                        cx + m_off_x,
                        cy + m_off_y,
                        m_size,
                        accent,
                        -angle * 0.5,
                        m_alpha,
                        flip_x=not flip_x,
                    )
            x += step
            col += 1
        y += step
        row += 1
    painter.restore()


class DoodleBadge(QWidget):
    """Small decorative glyph used next to section headings."""

    def __init__(
        self,
        name: str = "heart_outline",
        size: int = 16,
        alpha: int = 190,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._name = name
        self._size = size
        self._alpha = alpha
        self._colors: Dict[str, str] = {}
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(size + 4, size + 4)
        self.setAccessibleName("Декоративный элемент")
        self.refresh_theme()

    def refresh_theme(self) -> None:
        from core.theme_manager import get_system_theme_colors

        self._colors = get_system_theme_colors()
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        accent = decoration_color(self._colors)
        draw_doodle(
            painter,
            self._name,
            self.width() / 2.0,
            self.height() / 2.0,
            self._size,
            accent,
            0.0,
            self._alpha,
        )
        painter.end()


def refresh_doodle_widgets(root: QWidget) -> None:
    """Refresh every DoodleBadge below *root* after a theme change."""
    for badge in root.findChildren(DoodleBadge):
        badge.refresh_theme()
