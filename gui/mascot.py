"""Layered Pixel-Art Cat in Red Box mascot engine with legacy vector API compatibility."""

import json
import math
import random
import sys
import time
from functools import lru_cache
from pathlib import Path

from PyQt6.QtCore import Qt, QPointF, QRectF, QTimer
from PyQt6.QtGui import (
    QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap,
    QPolygonF, QTransform,
)
from PyQt6.QtWidgets import QLabel, QSizePolicy, QWidget

from core.config import load_config
from core.theme_manager import get_system_theme_colors
from .components import frame_interval_ms
from .styles import resolved_font_family

EYE_ORANGE_PALETTE = ("#492d18", "#794a25", "#bb7a36", "#e5a457", "#f3ca87")

LEFT_EAR_PIVOT = QPointF(196.0, 166.0)
RIGHT_EAR_PIVOT = QPointF(412.0, 158.0)
HEAD_DANCE_PIVOT = QPointF(311.0, 290.0)

_SLEEP_DELAY_SEC = 20.0
_TRANS_DOWN_SEC = 0.30
_TRANS_PAUSE_SEC = 0.08
_TRANS_UP_SEC = 0.34
_TRANS_TOTAL_SEC = _TRANS_DOWN_SEC + _TRANS_PAUSE_SEC + _TRANS_UP_SEC  # 0.72s
_MAX_DUCK_Y = 236.0
_LIKE_FISH_HOLD_SEC = 3.50
_LIKE_FISH_DURATION_SEC = _TRANS_TOTAL_SEC + _LIKE_FISH_HOLD_SEC + _TRANS_TOTAL_SEC  # 4.94s
_EASTER_DURATIONS = {
    "easter_glitch": 3.6,
    "easter_dj": _TRANS_TOTAL_SEC + 7.00 + _TRANS_TOTAL_SEC,     # 8.44s
    "easter_white": _TRANS_TOTAL_SEC + 2.40 + _TRANS_TOTAL_SEC,  # 3.84s
}


def _ease_in_quad(u: float) -> float:
    u = max(0.0, min(1.0, float(u)))
    return u * u


def _ease_out_back(u: float, overshoot: float = 1.45) -> float:
    u = max(0.0, min(1.0, float(u)))
    t = u - 1.0
    return 1.0 + (overshoot + 1.0) * (t ** 3) + overshoot * (t ** 2)


def _extract_over_rim_pixmap(sprite_pm: QPixmap, box_front_pm: QPixmap, rim_y: int) -> QPixmap:
    """Return pixels at y >= rim_y where sprite_pm differs from canonical box_front_pm
    (captures hanging paws, fish tail, and deck lip without capturing cardboard)."""
    if sprite_pm.isNull() or box_front_pm.isNull():
        return QPixmap()
    s_img = sprite_pm.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
    b_img = box_front_pm.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = s_img.width(), s_img.height()
    if (b_img.width(), b_img.height()) != (w, h):
        return QPixmap()
    out = QImage(w, h, QImage.Format.Format_RGBA8888)
    out.fill(QColor(0, 0, 0, 0))
    y_start = max(0, int(rim_y))
    for y in range(y_start, h):
        for x in range(w):
            sc = s_img.pixelColor(x, y)
            if sc.alpha() > 0 and sc != b_img.pixelColor(x, y):
                out.setPixelColor(x, y, sc)
    return QPixmap.fromImage(out)
_EASTER_ALIASES = {
    "glitch": "easter_glitch",
    "easter_glitch": "easter_glitch",
    "dj": "easter_dj",
    "easter_dj": "easter_dj",
    "white": "easter_white",
    "white_cat": "easter_white",
    "easter_white": "easter_white",
}
_EASTER_KINDS = ("easter_glitch", "easter_dj", "easter_white")
_ROCK_DRIVE_THRESHOLD = 0.55

_HIGH_DRIVE_GENRES = (
    "rock", "metal", "punk", "hardcore", "grunge", "post-punk", "alternative",
    "phonk", "drum", "dnb", "dubstep", "rave", "techno", "hardstyle", "hyperpop",
    "breakcore", "trap", "rap", "hip-hop", "hiphop", "edm", "electronic",
    "industrial", "ska", "thrash", "death", "core",
    "рок", "метал", "панк", "фонк", "электрон", "рэп",
)
_UPBEAT_GENRES = (
    "pop", "dance", "disco", "house", "synth", "funk", "indie",
    "поп", "танц", "инди",
)
_CALM_GENRES = (
    "ambient", "classical", "classic", "lofi", "lo-fi", "chill", "acoustic",
    "piano", "sleep", "meditation", "jazz", "ballad", "downtempo", "soundtrack",
    "new age", "эмбиент", "классик", "чилл", "акустик", "джаз", "спокойн",
)


def _resolve_assets_root() -> Path:
    """Resolve assets/ for both source tree and PyInstaller frozen builds."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidate = Path(meipass) / "assets"
            if candidate.exists():
                return candidate
        exe_dir = Path(sys.executable).resolve().parent
        for sub in ("_internal/assets", "assets"):
            candidate = exe_dir / sub
            if candidate.exists():
                return candidate
    return Path(__file__).resolve().parent.parent / "assets"


def genre_drive_multiplier(track) -> float:
    """Return a soft dance multiplier derived from track genre metadata."""
    if track is None:
        return 1.0
    extra = getattr(track, "extra", None) or {}
    tokens = []
    raw_genre = extra.get("genre")
    if isinstance(raw_genre, str) and raw_genre.strip():
        tokens.append(raw_genre)
    ym_track = extra.get("yandex_track")
    if ym_track is not None:
        ym_g = getattr(ym_track, "genre", None)
        if isinstance(ym_g, str) and ym_g.strip():
            tokens.append(ym_g)
        for album in getattr(ym_track, "albums", None) or ():
            ag = getattr(album, "genre", None)
            if isinstance(ag, str) and ag.strip():
                tokens.append(ag)
    sc_raw = extra.get("sc_raw")
    if isinstance(sc_raw, dict):
        for key in ("genre", "tag_list"):
            val = sc_raw.get(key)
            if isinstance(val, str) and val.strip():
                tokens.append(val)
    text = " ".join(tokens).casefold()
    if not text:
        return 1.0
    if any(word in text for word in _HIGH_DRIVE_GENRES):
        return 1.28
    if any(word in text for word in _CALM_GENRES):
        return 0.68
    if any(word in text for word in _UPBEAT_GENRES):
        return 1.12
    return 1.0


def polygon_path(polygons):
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.OddEvenFill)
    for points in polygons:
        path.addPolygon(QPolygonF([QPointF(float(x), float(y)) for x, y in points]))
        path.closeSubpath()
    return path


@lru_cache(maxsize=1)
def drawing_paths():
    """Keep original vector cat metadata/paths intact for compatibility & regression tests."""
    source = _resolve_assets_root() / "cat_drawing_paths.json"
    data = json.loads(source.read_text(encoding="utf-8"))
    for name in ("head", "tail", "whiskers"):
        data[name] = [(QColor(layer["color"]), polygon_path(layer["paths"])) for layer in data[name]]
    data["head_outline"] = polygon_path(data["head_outline"])
    for eye in data["eyes"]:
        eye["clip"] = polygon_path([eye["clip"]])
        layers = eye["layers"]
        iris_count = len(layers) - 8
        eye["layers"] = [
            (QColor(layer["color"] if index < 8 else
                    EYE_ORANGE_PALETTE[round((index - 8) * 4 / max(1, iris_count - 1))]),
             polygon_path(layer["paths"]))
            for index, layer in enumerate(layers)
        ]
    return data


@lru_cache(maxsize=1)
def _load_pixel_cat_pack():
    """Load the layered pixel-art cat sprites and manifest once per process."""
    base_dir = _resolve_assets_root() / "pixel_cat"
    manifest_path = base_dir / "manifest.json"
    manifest = {
        "version": 4,
        "canvas_size": [480, 372],
        "box_rect": [55, 268, 371, 104],
        "rim_y": 268,
        "head_pivot": [256, 266],
        "left_ear_pivot": [186, 180],
        "right_ear_pivot": [328, 180],
        "tail_pivot": [86, 266],
        "paw_left_pos": [122, 270],
        "paw_right_pos": [386, 270],
        "dj_turntable_center": [199, 247],
        "dj_led_points": [],
        "layers": {},
        "expressions": {},
        "sequences": {"like_fish": []},
        "easter_eggs": {},
        "fx": {},
    }
    if manifest_path.exists():
        loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest.update(loaded)

    def _pm(filename):
        if not filename:
            return QPixmap()
        path = base_dir / filename
        if not path.exists():
            return QPixmap()
        return QPixmap(str(path))

    layers = {k: _pm(v) for k, v in (manifest.get("layers") or {}).items()}
    expressions = {k: _pm(v) for k, v in (manifest.get("expressions") or {}).items()}
    seqs = manifest.get("sequences") or {}
    like_fish = [_pm(v) for v in (seqs.get("like_fish") or [])]
    easter_eggs = {k: _pm(v) for k, v in (manifest.get("easter_eggs") or {}).items()}
    dj_layers = {k: _pm(v) for k, v in (manifest.get("dj_layers") or {}).items()}
    fx = {k: _pm(v) for k, v in (manifest.get("fx") or {}).items()}
    box_front_pm = layers.get("box_front", QPixmap())
    rim_y = int(manifest.get("rim_y", 292))
    over_rim = {
        "white": _extract_over_rim_pixmap(easter_eggs.get("white", QPixmap()), box_front_pm, rim_y),
        "dj": _extract_over_rim_pixmap(easter_eggs.get("dj", QPixmap()), box_front_pm, rim_y),
        "like_fish_0": _extract_over_rim_pixmap(like_fish[0], box_front_pm, rim_y) if len(like_fish) >= 1 else QPixmap(),
        "like_fish_3": _extract_over_rim_pixmap(like_fish[3], box_front_pm, rim_y) if len(like_fish) >= 4 else QPixmap(),
    }

    return {
        "manifest": manifest,
        "layers": layers,
        "expressions": expressions,
        "like_fish": like_fish,
        "easter_eggs": easter_eggs,
        "dj_layers": dj_layers,
        "over_rim": over_rim,
        "fx": fx,
    }


def _draw_pixel_plus(painter, x, y, radius, color):
    ix, iy = int(round(x)), int(round(y))
    r = max(1, int(round(radius)))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawRect(ix, iy - r, 2 if r >= 4 else 1, r * 2 + 1)
    painter.drawRect(ix - r, iy, r * 2 + 1, 2 if r >= 4 else 1)


def _draw_pixel_diamond(painter, x, y, radius, color):
    ix, iy = int(round(x)), int(round(y))
    r = max(1, int(round(radius)))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawRect(ix - 1, iy - r, 2, r * 2)
    painter.drawRect(ix - r, iy - 1, r * 2, 2)
    if r >= 3:
        painter.drawRect(ix - 2, iy - 2, 4, 4)


def draw_star(painter, x, y, radius, color, rotation=-18, width=1.2):
    """Crisp pixel-art 4-point star/sparkle with tapered arms and diamond core."""
    ix, iy = int(round(x)), int(round(y))
    r = max(2, int(round(radius)))
    c = QColor(color)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    painter.setPen(Qt.PenStyle.NoPen)
    if r <= 4:
        painter.fillRect(ix, iy - r, 1, r * 2 + 1, c)
        painter.fillRect(ix - r, iy, r * 2 + 1, 1, c)
        if r >= 3:
            painter.fillRect(ix - 1, iy - 1, 3, 3, c)
        painter.restore()
        return

    step = 2 if r >= 12 else 1
    core_ratio = 0.36
    # Draw crisp pixel-stepped vertical and horizontal tapered arms.
    for d in range(0, r + 1, step):
        t = max(0.0, 1.0 - d / float(r))
        hw = max(step // 2 if step > 1 else 0, int(round((r * core_ratio * (t ** 2.15)) / step)) * step)
        arm = max(step, hw * 2) if d < r else step
        if hw == 0:
            arm = step
        half = arm // 2
        # Vertical arm (top & bottom)
        painter.fillRect(ix - half, iy - d, arm, step, c)
        if d > 0:
            painter.fillRect(ix - half, iy + d - step + (1 if step == 1 else 0), arm, step, c)
        # Horizontal arm (left & right)
        painter.fillRect(ix - d, iy - half, step, arm, c)
        if d > 0:
            painter.fillRect(ix + d - step + (1 if step == 1 else 0), iy - half, step, arm, c)
    painter.restore()


def draw_background_stars(painter, bounds, colors, seed=0):
    """Paint a sparse deterministic field of crisp pixel stardust and sparkles."""
    bounds = QRectF(bounds)
    if bounds.width() <= 0 or bounds.height() <= 0:
        return

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    painter.setClipRect(bounds, Qt.ClipOperation.IntersectClip)
    accent = QColor(colors.get("accent_2", "#8e7b70"))
    paper = QColor("#c8c5b8")
    cell_width, cell_height = 152, 128
    columns = max(1, math.ceil(bounds.width() / cell_width))
    rows = max(1, math.ceil(bounds.height() / cell_height))
    painter.setPen(Qt.PenStyle.NoPen)
    for row in range(rows):
        for column in range(columns):
            key = row * 97 + column * 53 + int(seed) * 131
            x_room = max(1, cell_width - 28)
            y_room = max(1, cell_height - 24)
            x = int(bounds.left()) + column * cell_width + 12 + (key * 37) % x_room
            y = int(bounds.top()) + row * cell_height + 10 + (key * 29) % y_room
            x = min(int(bounds.right()) - 6, x)
            y = min(int(bounds.bottom()) - 6, y)
            if key % 3 == 0:
                color = QColor(accent if key % 6 == 0 else paper)
                color.setAlpha(30 + key % 26)
                _draw_pixel_plus(painter, x, y, 2 + ((key // 3) % 3), color)
            elif key % 2 == 0:
                dot = QColor(paper)
                dot.setAlpha(24 + key % 24)
                sz = 2 if (key % 5 == 0) else 1
                painter.fillRect(x, y, sz, sz, dot)
    painter.restore()


def draw_paw(painter, x, y, scale, color):
    ix, iy = int(round(x)), int(round(y))
    s = max(1, round(scale * 2))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawRect(ix - s, iy, s * 2, s)
    painter.drawRect(ix - s - 1, iy - s, 1, s)
    painter.drawRect(ix, iy - s - 1, 1, s)
    painter.drawRect(ix + s, iy - s, 1, s)


def draw_heart_outline(painter, x, y, size, color, rotation=-12, width=1.1):
    ix, iy = int(round(x)), int(round(y))
    p = max(1, round(size / 3.5))
    c = QColor(color)
    pattern = (
        (1, 0), (3, 0),
        (0, 1), (2, 1), (4, 1),
        (0, 2), (4, 2),
        (1, 3), (3, 3),
        (2, 4),
    )
    painter.setPen(Qt.PenStyle.NoPen)
    ox, oy = ix - 2 * p, iy - 2 * p
    for dx, dy in pattern:
        painter.fillRect(ox + dx * p, oy + dy * p, p, p, c)


def draw_music_note(painter, x, y, size, color, rotation=0, width=1.1):
    ix, iy = int(round(x)), int(round(y))
    p = max(1, round(size / 3.5))
    c = QColor(color)
    painter.setPen(Qt.PenStyle.NoPen)
    ox, oy = ix - 2 * p, iy - 2 * p
    pattern = (
        (2, 0), (3, 0), (4, 0),
        (2, 1), (4, 1),
        (2, 2), (4, 2),
        (0, 3), (1, 3), (2, 3), (3, 3), (4, 3),
        (0, 4), (1, 4), (3, 4), (4, 4),
    )
    for dx, dy in pattern:
        painter.fillRect(ox + dx * p, oy + dy * p, p, p, c)


def draw_sparkle(painter, x, y, size, color, width=0.95):
    _draw_pixel_diamond(painter, x, y, max(2, round(size * 0.7)), color)


def draw_decorative_motifs(painter, bounds, colors, seed=0, strength=1.0):
    """Sparse crisp pixel stardust, sparkles, hearts and notes for the backdrop."""
    bounds = QRectF(bounds)
    if bounds.width() < 60 or bounds.height() < 60:
        return
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    painter.setClipRect(bounds, Qt.ClipOperation.IntersectClip)
    accent = QColor(colors.get("accent_2", "#c3c0b1"))
    paper = QColor("#c3c0b1")
    cell_width, cell_height = 238, 202
    columns = max(1, math.ceil(bounds.width() / cell_width))
    rows = max(1, math.ceil(bounds.height() / cell_height))
    for row in range(rows):
        for column in range(columns):
            key = row * 131 + column * 71 + int(seed) * 37
            if key % 2:
                continue
            x = int(bounds.left()) + column * cell_width + 26 + (key * 43) % max(1, cell_width - 62)
            y = int(bounds.top()) + row * cell_height + 24 + (key * 31) % max(1, cell_height - 54)
            x = min(int(bounds.right()) - 10, x)
            y = min(int(bounds.bottom()) - 10, y)
            color = QColor(accent if key % 4 == 0 else paper)
            alpha = int((22 + key % 22) * max(0.2, min(1.0, strength)))
            color.setAlpha(alpha)
            roll = key % 4
            size = 4.0 + ((key // 3) % 4) * 1.0
            if roll == 0:
                draw_heart_outline(painter, x, y, size, color)
            elif roll == 1:
                draw_music_note(painter, x, y, size, color)
            elif roll == 2:
                _draw_pixel_plus(painter, x, y, max(2, round(size * 0.65)), color)
            else:
                _draw_pixel_diamond(painter, x, y, max(2, round(size * 0.6)), color)
    painter.restore()


def paint_layers(painter, layers):
    painter.setPen(Qt.PenStyle.NoPen)
    for color, path in layers:
        painter.fillPath(path, color)


class CatMascotWidget(QWidget):
    """Layered pixel-art cat in a red SeventeethCAT box with full state machine."""

    def __init__(self, parent=None, caption=True, top_padding=0, head_rotation=0.0):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(0, 0)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        # Legacy vector metadata kept intact lazily for callers & regression tests.
        self.top_padding = max(0, int(top_padding))
        self.head_rotation = float(head_rotation)

        # Pixel-art pack (shared 480x372 canvas, locked box rect).
        self._pack = _load_pixel_cat_pack()
        manifest = self._pack["manifest"]
        cw, ch = manifest.get("canvas_size", [480, 372])
        self._canvas_w = int(cw)
        self._canvas_h = int(ch)
        bx, by, bw, bh = manifest.get("box_rect", [55, 268, 371, 104])
        self._box_rect = QRectF(float(bx), float(by), float(bw), float(bh))
        self._rim_y = float(manifest.get("rim_y", 268))
        hp = manifest.get("head_pivot", [256, 266])
        self._head_pivot = QPointF(float(hp[0]), float(hp[1]))
        lep = manifest.get("left_ear_pivot", [186, 180])
        self._left_ear_pivot = QPointF(float(lep[0]), float(lep[1]))
        rep = manifest.get("right_ear_pivot", [328, 180])
        self._right_ear_pivot = QPointF(float(rep[0]), float(rep[1]))
        tp = manifest.get("tail_pivot", [86, 266])
        self._tail_pivot = QPointF(float(tp[0]), float(tp[1]))
        plp = manifest.get("paw_left_pos", [122, 270])
        self._paw_left_pos = QPointF(float(plp[0]), float(plp[1]))
        prp = manifest.get("paw_right_pos", [386, 270])
        self._paw_right_pos = QPointF(float(prp[0]), float(prp[1]))
        dj_c = manifest.get("dj_turntable_center", [190, 258])
        self._dj_turntable_center = QPointF(float(dj_c[0]), float(dj_c[1]))
        dj_lc = manifest.get("dj_vinyl_label_center", [194, 257])
        self._dj_vinyl_label_center = QPointF(float(dj_lc[0]), float(dj_lc[1]))
        dj_hp = manifest.get("dj_head_pivot", [254, 244])
        self._dj_head_pivot = QPointF(float(dj_hp[0]), float(dj_hp[1]))
        dj_tp = manifest.get("dj_tail_pivot", [94, 250])
        self._dj_tail_pivot = QPointF(float(dj_tp[0]), float(dj_tp[1]))
        dj_plp = manifest.get("dj_paw_left_pivot", [164, 236])
        self._dj_paw_left_pivot = QPointF(float(dj_plp[0]), float(dj_plp[1]))
        dj_prp = manifest.get("dj_paw_right_pivot", [350, 246])
        self._dj_paw_right_pivot = QPointF(float(dj_prp[0]), float(dj_prp[1]))
        self._dj_led_points = [
            QPointF(float(pt[0]), float(pt[1]))
            for pt in (manifest.get("dj_led_points") or [])
            if isinstance(pt, (list, tuple)) and len(pt) == 2
        ]

        self.is_playing = False
        self.is_liked = False
        self.animation_enabled = bool(load_config().get("cat_animation_enabled", True))
        self._render_suspended = False
        self.setAccessibleName("Пиксельный кот в красной коробке с оранжевыми глазами")

        # Animation kinematics (public API preserved 100%).
        self._tail_activity = 0.0
        self._tail_strength = 0.0
        self.tail_angle = 0.0
        self.left_ear_angle = 0.0
        self.right_ear_angle = 0.0
        self._ear_phase = 0.0
        self._ear_twitch_side = 0
        self._ear_twitch_t = -1.0
        self._ear_twitch_peak = 10.0
        self._ear_like_t = -1.0
        self._genre_boost = 1.0
        self._energy_fast = 0.0
        self._energy_smooth = 0.0
        self._high_smooth = 0.0
        self._bass_ema = 0.0
        self._beat_pulse = 0.0
        self._beat_times = []
        self._last_beat_at = 0.0
        self._beat_rate = 0.0
        self._drive = 0.0
        self._drive_target = 0.0
        self.dance_drive = 0.0
        self.head_tilt_angle = 0.0
        self.head_bounce_y = 0.0
        self.head_scale_x = 1.0
        self.head_scale_y = 1.0
        self.head_shake_x = 0.0
        self.head_shake_y = 0.0
        self._head_phase = 0.0
        self._shake_phase = 0.0
        self._head_nod_sign = 1.0
        self.heart_progress = 0.0
        self.blink_progress = 0.0
        self._is_blinking = False
        self._blink_t = 0.0
        self._phase = 0.0
        self._bass = self._bass_target = 0.0
        self._last_frame = time.monotonic()
        self._pos_sec = 0.0

        # Extended state machine.
        self._forced_state = None
        self._idle_elapsed = 0.0
        self._like_seq_t = -1.0
        self._easter_egg = None
        self._easter_t = 0.0
        self._easter_duration = 0.0
        self._clicks_until_easter = random.randint(4, 9)
        self._click_count = 0
        self._click_bob_t = -1.0
        self._box_shake_x = 0.0
        self._box_shake_y = 0.0
        self._paw_left_offset = QPointF(0.0, 0.0)
        self._paw_right_offset = QPointF(0.0, 0.0)
        self._sleep_slump_y = 0.0
        self._breath_phase = 0.0
        self._fx_spawn_t = 0.0
        self._heart_spawn_t = 0.0
        self._particles = []  # dicts: kind, x, y, vx, vy, age, life, scale, tint

        # Layered DJ easter-egg kinematics & spectrum-driven deck LEDs.
        self._dj_led_levels = [0.0] * 6
        self._dj_groove_phase = 0.0
        self._dj_scratch_phase = 0.0
        self._dj_vinyl_angle = 0.0
        self._dj_head_dx = 0.0
        self._dj_head_dy = 0.0
        self._dj_head_tilt = 0.0
        self._dj_head_sy = 1.0
        self._dj_tail_angle = 0.0
        self._dj_paw_l_dx = 0.0
        self._dj_paw_l_dy = 0.0
        self._dj_paw_l_tilt = 0.0
        self._dj_paw_r_dx = 0.0
        self._dj_paw_r_dy = 0.0
        self._dj_paw_r_tilt = 0.0

        self.caption_label = QLabel("МОЯ ВОЛНА", self) if caption else None
        if self.caption_label:
            self.caption_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.caption_label.setStyleSheet("background: transparent; color: #d9d8c7; font-weight: 700;")
            self.caption_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.caption_label.setAccessibleName("Моя волна — табличка кота")

        self.anim_timer = QTimer(self)
        self.anim_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.anim_timer.setInterval(frame_interval_ms())
        self.anim_timer.timeout.connect(self._on_anim_frame)

        self.blink_timer = QTimer(self)
        self.blink_timer.setSingleShot(True)
        self.blink_timer.timeout.connect(self._trigger_blink)

        self.ear_twitch_timer = QTimer(self)
        self.ear_twitch_timer.setSingleShot(True)
        self.ear_twitch_timer.timeout.connect(self._trigger_ear_twitch)

        self._easter_timer = QTimer(self)
        self._easter_timer.setSingleShot(True)
        self._easter_timer.timeout.connect(self._on_auto_easter_egg)

        self._frame_cache = None
        self._frame_dirty = True

    @property
    def art(self):
        return drawing_paths()

    def _ensure_pack(self):
        if self._pack is None:
            self._pack = _load_pixel_cat_pack()
        return self._pack

    def release_visual_caches(self):
        """Drop cached offscreen mascot frame and sprite pack to reduce idle RAM."""
        self._frame_cache = None
        self._frame_dirty = True
        self._pack = None
        _load_pixel_cat_pack.cache_clear()
        drawing_paths.cache_clear()

    @property
    def current_state(self) -> str:
        """Return the active mascot state."""
        if not self.animation_enabled:
            return "idle"
        if self._forced_state is not None:
            return self._forced_state
        if self._easter_egg is not None:
            return self._easter_egg
        if self._like_seq_t >= 0.0:
            return "like_fish"
        if self.is_playing:
            return "rock" if self.dance_drive >= _ROCK_DRIVE_THRESHOLD else "chill"
        if self._idle_elapsed >= _SLEEP_DELAY_SEC:
            return "sleep"
        return "idle"

    def force_state(self, state_name):
        """Force a specific state (used by headless tests & contact sheets)."""
        if state_name is None:
            self._forced_state = None
            self._easter_egg = None
            self._like_seq_t = -1.0
            self._mark_dirty()
            return
        state = str(state_name).strip().lower()
        if state in _EASTER_ALIASES:
            state = _EASTER_ALIASES[state]
        self._forced_state = state
        if state == "sleep":
            self._idle_elapsed = _SLEEP_DELAY_SEC + 1.0
            self._easter_egg = None
            self._like_seq_t = -1.0
            self._sleep_slump_y = 14.0
        elif state == "like_fish":
            self._easter_egg = None
            self._like_seq_t = _TRANS_TOTAL_SEC
        elif state in _EASTER_KINDS:
            self._like_seq_t = -1.0
            self._easter_egg = state
            self._easter_t = 0.0 if state == "easter_glitch" else (_TRANS_TOTAL_SEC + 0.1)
            self._easter_duration = _EASTER_DURATIONS[state]
        else:
            self._easter_egg = None
            self._like_seq_t = -1.0
            if state == "idle":
                self._idle_elapsed = 0.0
                self._sleep_slump_y = 0.0
            elif state == "rock":
                self.dance_drive = max(self.dance_drive, 0.78)
                self._drive = self.dance_drive
            elif state == "chill":
                self.dance_drive = min(self.dance_drive, 0.25)
                self._drive = self.dance_drive
        self._mark_dirty()

    def trigger_easter_egg(self, kind=None):
        """Trigger one of the 3 easter eggs (`glitch`, `dj`, `white`)."""
        if not self.animation_enabled:
            return False
        if kind is None:
            chosen = random.choice(_EASTER_KINDS)
        else:
            key = str(kind).strip().lower()
            chosen = _EASTER_ALIASES.get(key)
            if chosen is None:
                raise ValueError(f"Unknown easter egg kind: {kind}")
        self._forced_state = None
        self._idle_elapsed = 0.0
        self._sleep_slump_y = 0.0
        self._easter_egg = chosen
        self._easter_t = 0.0
        self._easter_duration = _EASTER_DURATIONS[chosen]
        self._particles.clear()
        self._mark_dirty()
        return True

    def _schedule_next_easter_egg(self):
        if self.animation_enabled and not self._render_suspended and self.isVisible():
            self._easter_timer.start(random.randint(45000, 95000))

    def _on_auto_easter_egg(self):
        if not self.animation_enabled or self._render_suspended:
            return
        if self._easter_egg is None and self._like_seq_t < 0.0 and self._forced_state is None:
            roll = random.random()
            if self.is_playing and self.dance_drive >= 0.45 and roll < 0.55:
                self.trigger_easter_egg("easter_dj")
            elif roll < 0.78:
                self.trigger_easter_egg("easter_glitch")
            elif not self.is_playing or self.dance_drive < 0.45:
                self.trigger_easter_egg("easter_white")
        self._schedule_next_easter_egg()

    def mousePressEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and self.animation_enabled
                and self._easter_egg is None
                and self._like_seq_t < 0.0):
            self._idle_elapsed = 0.0
            self._sleep_slump_y = 0.0
            self._click_count += 1
            if self._click_count >= self._clicks_until_easter:
                self._click_count = 0
                self._clicks_until_easter = random.randint(4, 9)
                self.trigger_easter_egg(None)
            else:
                # Lively micro-reaction: ear twitch + blink + tiny head bob.
                self._trigger_ear_twitch()
                if not self._is_blinking:
                    self._trigger_blink()
                self._click_bob_t = 0.0
                self._mark_dirty()
            event.accept()
            return
        super().mousePressEvent(event)

    def _mark_dirty(self):
        self._frame_dirty = True
        self.update()

    def set_track(self, track):
        self._genre_boost = genre_drive_multiplier(track)
        self._beat_times.clear()
        self._drive_target *= 0.5
        self._energy_smooth *= 0.5

    def set_playing(self, playing):
        self.is_playing = bool(playing)
        if self.is_playing:
            self._idle_elapsed = 0.0
            self._sleep_slump_y = 0.0
        else:
            self._bass_target = 0.0
            self._energy_fast = 0.0
            self._high_smooth = 0.0
            self._drive_target = 0.0
            self._beat_times.clear()
        self._mark_dirty()

    def trigger_like_reaction(self):
        """Play the like_fish box duck -> fish sequence -> return animation."""
        if not self.animation_enabled:
            return False
        if 0.0 <= self._like_seq_t < 0.15:
            return True
        self._ear_like_t = 0.0
        self._idle_elapsed = 0.0
        self._sleep_slump_y = 0.0
        self._easter_egg = None
        self._forced_state = None
        self._like_seq_t = 0.0
        if self.isVisible() and not self._render_suspended and not self.anim_timer.isActive():
            self._last_frame = time.monotonic()
            self.anim_timer.start()
        self._mark_dirty()
        return True

    def set_liked(self, liked, animate=True):
        was_liked = self.is_liked
        self.is_liked = bool(liked)
        if animate and self.is_liked and not was_liked and self.animation_enabled:
            self.trigger_like_reaction()
            return
        if self.animation_enabled:
            if self.isVisible() and not self._render_suspended and not self.anim_timer.isActive():
                self._last_frame = time.monotonic()
                self.anim_timer.start()
        else:
            self.heart_progress = 1.0 if self.is_liked else 0.0
            self._like_seq_t = -1.0
        self._mark_dirty()

    def set_animation_enabled(self, enabled):
        self.animation_enabled = bool(enabled)
        if self.animation_enabled and self.isVisible() and not self._render_suspended:
            self._last_frame = time.monotonic()
            self.anim_timer.start()
            self._schedule_next_blink()
            self._schedule_next_ear_twitch()
            self._schedule_next_easter_egg()
        elif not self.animation_enabled:
            self.anim_timer.stop()
            self.blink_timer.stop()
            self.ear_twitch_timer.stop()
            self._easter_timer.stop()
            self._tail_strength = 0.0
            self._tail_activity = 0.0
            self.tail_angle = self.blink_progress = 0.0
            self.left_ear_angle = self.right_ear_angle = 0.0
            self._ear_twitch_t = -1.0
            self._ear_like_t = -1.0
            self._drive = self._drive_target = self.dance_drive = self._beat_pulse = 0.0
            self.head_tilt_angle = self.head_bounce_y = 0.0
            self.head_shake_x = self.head_shake_y = 0.0
            self.head_scale_x = self.head_scale_y = 1.0
            self._box_shake_x = self._box_shake_y = 0.0
            self._paw_left_offset = QPointF(0.0, 0.0)
            self._paw_right_offset = QPointF(0.0, 0.0)
            self._sleep_slump_y = 0.0
            self._idle_elapsed = 0.0
            self._like_seq_t = -1.0
            self._easter_egg = None
            self._forced_state = None
            self._particles.clear()
            self._beat_times.clear()
            self._is_blinking = False
            self.heart_progress = 1.0 if self.is_liked else 0.0
            self._mark_dirty()

    def set_render_suspended(self, suspended):
        suspended = bool(suspended)
        if suspended == self._render_suspended:
            return
        self._render_suspended = suspended
        if suspended:
            self.anim_timer.stop()
            self.blink_timer.stop()
            self.ear_twitch_timer.stop()
            self._easter_timer.stop()
        elif self.isVisible():
            if self.animation_enabled:
                self._last_frame = time.monotonic()
                self.anim_timer.start()
                self._schedule_next_blink()
                self._schedule_next_ear_twitch()
                self._schedule_next_easter_egg()
            self._mark_dirty()

    def set_position(self, position_ms):
        self._pos_sec = position_ms / 1000

    def set_spectrum(self, bars, bass):
        if not self.is_playing:
            self._bass_target = 0.0
            self._drive_target = 0.0
            return
        bass_val = max(0.0, min(1.0, float(bass)))
        self._bass_target = bass_val
        samples = [max(0.0, min(1.0, float(v))) for v in (bars or [])]
        if samples:
            n_leds = len(self._dj_led_levels)
            for idx in range(n_leds):
                b0 = (idx * len(samples)) // n_leds
                b1 = max(b0 + 1, ((idx + 1) * len(samples)) // n_leds)
                band_peak = max(samples[b0:b1]) if b0 < len(samples) else bass_val
                target = min(1.0, band_peak * 1.15)
                if target >= self._dj_led_levels[idx]:
                    self._dj_led_levels[idx] += (target - self._dj_led_levels[idx]) * 0.55
                else:
                    self._dj_led_levels[idx] += (target - self._dj_led_levels[idx]) * 0.22
        else:
            for idx in range(len(self._dj_led_levels)):
                self._dj_led_levels[idx] += (bass_val - self._dj_led_levels[idx]) * 0.35
        if samples:
            low_band = sum(samples[:min(8, len(samples))]) / min(8, len(samples))
            mid_slice = samples[8:26]
            mid = sum(mid_slice) / len(mid_slice) if mid_slice else low_band
            high_slice = samples[26:]
            high = sum(high_slice) / len(high_slice) if high_slice else mid * 0.5
        else:
            low_band = bass_val
            mid = bass_val * 0.6
            high = bass_val * 0.3
        low = max(bass_val, low_band)
        instant_energy = min(1.0, 0.45 * low + 0.35 * mid + 0.20 * high)

        self._bass_ema += (bass_val - self._bass_ema) * 0.28
        self._energy_fast += (instant_energy - self._energy_fast) * 0.35
        self._energy_smooth += (instant_energy - self._energy_smooth) * 0.14
        self._high_smooth += (high - self._high_smooth) * 0.24

        bass_flux = max(0.0, bass_val - self._bass_ema)
        spec_flux = max(0.0, instant_energy - self._energy_fast)
        flux = max(bass_flux, spec_flux * 1.15)
        now = time.monotonic()
        cutoff = now - 3.5
        self._beat_times = [t for t in self._beat_times if t >= cutoff]
        if ((flux > 0.075 or (bass_val > 0.65 and now - self._last_beat_at >= 0.34))
                and now - self._last_beat_at >= 0.17):
            self._beat_times.append(now)
            self._last_beat_at = now
            self._beat_pulse = min(1.0, max(self._beat_pulse * 0.4, min(1.0, flux * 3.8 + bass_val * 0.45)))
            if flux > 0.12 or bass_val > 0.6:
                self._head_nod_sign *= -1.0

        self._beat_rate = len(self._beat_times) / 3.5
        raw = (
            0.44 * self._energy_smooth
            + 0.30 * min(1.0, self._beat_rate / 2.5)
            + 0.26 * min(1.0, self._high_smooth * 1.65 + bass_val * 0.25)
        ) * self._genre_boost
        clamped = max(0.0, min(1.0, raw))
        self._drive_target = max(0.0, min(1.0, clamped * clamped * (3.0 - 2.0 * clamped) * 1.18))

    def _schedule_next_blink(self):
        if self.animation_enabled and not self._render_suspended:
            self.blink_timer.start(random.randint(4000, 6000))

    def _trigger_blink(self):
        if not self.animation_enabled or self._render_suspended:
            return
        self._is_blinking = True
        self._blink_t = 0.0

    def _schedule_next_ear_twitch(self):
        if self.animation_enabled and not self._render_suspended:
            self.ear_twitch_timer.start(random.randint(3500, 7500))

    def _trigger_ear_twitch(self, side=None):
        if not self.animation_enabled or self._render_suspended:
            return
        self._ear_twitch_side = random.randint(0, 1) if side is None else int(side) % 2
        self._ear_twitch_t = 0.0
        self._ear_twitch_peak = random.uniform(9.0, 11.0)

    def _spawn_particle(self, kind, x, y, vx, vy, life, scale=1.0, tint=None):
        if len(self._particles) >= 24:
            self._particles.pop(0)
        self._particles.append({
            "kind": kind,
            "x": float(x),
            "y": float(y),
            "vx": float(vx),
            "vy": float(vy),
            "age": 0.0,
            "life": float(life),
            "scale": float(scale),
            "tint": tint,
        })

    def _update_particles(self, elapsed, state):
        alive = []
        for p in self._particles:
            p["age"] += elapsed
            if p["age"] < p["life"]:
                p["x"] += p["vx"] * elapsed
                p["y"] += p["vy"] * elapsed
                if p["kind"] == "note":
                    p["x"] += math.sin(p["age"] * 4.2 + p["scale"] * 3.0) * 10.0 * elapsed
                elif p["kind"] == "zzz":
                    p["x"] += math.sin(p["age"] * 2.2) * 6.0 * elapsed
                alive.append(p)
        self._particles = alive

        self._fx_spawn_t += elapsed
        if state == "sleep" and self._fx_spawn_t >= 0.85:
            self._fx_spawn_t = 0.0
            self._spawn_particle("zzz", 320 + random.uniform(-8, 12), 165, 10.0, -28.0, 2.2, scale=random.uniform(0.9, 1.3))
        elif state == "chill" and self._fx_spawn_t >= 0.72:
            self._fx_spawn_t = 0.0
            side = random.choice((-1, 1))
            self._spawn_particle(
                "note",
                250 + side * random.uniform(75, 125),
                120 + random.uniform(-10, 22),
                side * 8.0,
                -30.0,
                1.8,
                scale=random.uniform(0.85, 1.25),
            )
        elif state == "rock" and self._fx_spawn_t >= 0.18:
            self._fx_spawn_t = 0.0
            side = random.choice((-1, 1))
            tint = random.choice(("#dc243a", "#ff6a2b", "#f3a83b"))
            self._spawn_particle(
                "spark",
                256 + side * random.uniform(82, 138),
                185 + random.uniform(-65, 35),
                side * random.uniform(22.0, 56.0),
                random.uniform(-48.0, -14.0),
                random.uniform(0.45, 0.75),
                scale=random.uniform(0.9, 1.4),
                tint=tint,
            )
        elif (state == "like_fish"
              and (_TRANS_TOTAL_SEC + 1.9) <= self._like_seq_t < (_LIKE_FISH_DURATION_SEC - _TRANS_TOTAL_SEC)
              and self._fx_spawn_t >= 0.34):
            self._fx_spawn_t = 0.0
            self._spawn_particle(
                "heart",
                256 + random.uniform(-75, 75),
                95 + random.uniform(-10, 16),
                random.uniform(-8.0, 8.0),
                -36.0,
                1.4,
                scale=random.uniform(0.9, 1.25),
            )
        elif (state == "easter_dj"
              and _TRANS_TOTAL_SEC <= self._easter_t < (self._easter_duration - _TRANS_TOTAL_SEC)):
            dj_drive = self._drive if self.is_playing else 0.22
            note_interval = 0.24 if dj_drive >= _ROCK_DRIVE_THRESHOLD else (0.38 if self.is_playing else 0.55)
            if self._fx_spawn_t >= note_interval:
                self._fx_spawn_t = 0.0
                side = random.choice((-1, 1))
                self._spawn_particle(
                    "note",
                    256 + side * random.uniform(100, 128),
                    118 + random.uniform(-12, 16),
                    side * random.uniform(12.0, 22.0),
                    random.uniform(-40.0, -28.0),
                    1.5,
                    scale=random.uniform(0.95, 1.2),
                )
                if self.is_playing and dj_drive >= _ROCK_DRIVE_THRESHOLD and random.random() < 0.65:
                    tint = random.choice(("#dc243a", "#ff6a2b", "#f3a83b"))
                    self._spawn_particle(
                        "spark",
                        256 + side * random.uniform(96, 140),
                        196 + random.uniform(-48, 22),
                        side * random.uniform(22.0, 48.0),
                        random.uniform(-46.0, -16.0),
                        random.uniform(0.4, 0.7),
                        scale=random.uniform(0.9, 1.3),
                        tint=tint,
                    )

        if self.is_liked and state in ("idle", "chill", "rock"):
            self._heart_spawn_t += elapsed
            if self._heart_spawn_t >= 1.45:
                self._heart_spawn_t = 0.0
                self._spawn_particle(
                    "heart",
                    256 + random.uniform(-90, 90),
                    105 + random.uniform(-12, 14),
                    random.uniform(-6.0, 6.0),
                    -26.0,
                    1.5,
                    scale=0.85,
                )
        else:
            self._heart_spawn_t = 0.0

    def _on_anim_frame(self):
        if not self.animation_enabled or self._render_suspended:
            return
        now = time.monotonic()
        elapsed = max(0.002, min(0.06, now - self._last_frame))
        self._last_frame = now

        bass_factor = 1.0 - (1.0 - 0.32) ** (elapsed / 0.016)
        self._bass += (self._bass_target - self._bass) * bass_factor
        easing = 1.0 - math.exp(-elapsed / 0.65)
        self._tail_activity += (float(self.is_playing) - self._tail_activity) * easing
        self._tail_strength += (1.0 - self._tail_strength) * easing

        drive_target = self._drive_target if self.is_playing else 0.0
        drive_tau = (0.35 if drive_target >= self._drive else 0.85) if self.is_playing else 0.55
        self._drive += (drive_target - self._drive) * (1.0 - math.exp(-elapsed / drive_tau))
        self.dance_drive = self._drive
        self._beat_pulse *= math.exp(-elapsed / 0.14)

        if not self.is_playing:
            decay = math.exp(-elapsed / 0.22)
            self._dj_led_levels = [lvl * decay for lvl in self._dj_led_levels]

        # Sequence timers.
        if self._like_seq_t >= 0.0:
            self._like_seq_t += elapsed
            if self._like_seq_t >= _LIKE_FISH_DURATION_SEC and self._forced_state != "like_fish":
                self._like_seq_t = -1.0

        if self._easter_egg is not None:
            self._easter_t += elapsed
            if self._easter_t >= self._easter_duration and self._forced_state is None:
                self._easter_egg = None
                self._easter_t = 0.0

        if not self.is_playing and self._like_seq_t < 0.0 and self._easter_egg is None:
            self._idle_elapsed += elapsed
        elif self.is_playing:
            self._idle_elapsed = 0.0

        state = self.current_state

        # Tail sway (independent angle around tail_pivot).
        tail_speed = 0.62 + (2.0 + 3.4 * self._drive) * self._tail_activity + (0.45 + 1.4 * self._drive) * self._bass
        if state == "sleep":
            tail_speed = 0.35
        self._phase = (self._phase + elapsed * tail_speed) % math.tau
        tail_amp_deg = (
            4.5
            + (6.5 + 8.5 * self._drive) * self._tail_activity
            + (2.5 + 4.0 * self._drive) * self._bass
            + 3.0 * self._beat_pulse * self._drive
        ) * self._tail_strength
        if state == "sleep":
            tail_amp_deg = 2.0
        self.tail_angle = math.sin(self._phase) * tail_amp_deg

        # Asymmetric ear sway + random twitch + like double wiggle.
        ear_speed = 0.95 + (1.9 + 2.8 * self._drive) * self._tail_activity + (0.65 + 1.1 * self._drive) * self._bass
        self._ear_phase = (self._ear_phase + elapsed * ear_speed) % math.tau
        ear_amp = (1.5 + (3.2 + 4.8 * self._drive) * self._tail_activity + (1.6 + 2.2 * self._drive) * self._bass) * self._tail_strength
        bass_kick = (1.4 + 2.8 * self._drive) * (0.6 * self._bass + 0.4 * self._beat_pulse) * self._tail_activity
        left_angle = -(ear_amp * (0.78 * math.sin(self._ear_phase) + 0.22 * math.sin(2.0 * self._ear_phase + 0.4)) + bass_kick)
        right_angle = +(ear_amp * (0.78 * math.sin(self._ear_phase - 0.65) + 0.22 * math.sin(2.0 * self._ear_phase - 0.3)) + bass_kick)

        if self._ear_twitch_t >= 0.0:
            self._ear_twitch_t += elapsed
            u = min(1.0, self._ear_twitch_t / 0.28)
            twitch_val = self._ear_twitch_peak * math.sin(u * math.pi) * (0.72 + 0.28 * math.sin(u * 3.0 * math.pi))
            if self._ear_twitch_side == 0:
                left_angle -= twitch_val
            else:
                right_angle += twitch_val
            if self._ear_twitch_t >= 0.28:
                self._ear_twitch_t = -1.0
                self._schedule_next_ear_twitch()

        if self._ear_like_t >= 0.0:
            self._ear_like_t += elapsed
            u = min(1.0, self._ear_like_t / 0.42)
            wiggle = 7.5 * math.sin(u * 2.0 * math.pi) * (1.0 - 0.35 * u)
            left_angle -= wiggle
            right_angle += wiggle
            if self._ear_like_t >= 0.42:
                self._ear_like_t = -1.0

        self.left_ear_angle = max(-18.0, min(12.0, left_angle))
        self.right_ear_angle = max(-12.0, min(18.0, right_angle))

        # Headbang / chill bob / idle breathing / sleep slump.
        self._breath_phase = (self._breath_phase + elapsed * (1.05 if state == "sleep" else 1.85)) % math.tau
        head_speed = 1.1 + (2.6 + 5.2 * self._drive) * self._tail_activity + 1.8 * self._bass * self._drive
        self._head_phase = (self._head_phase + elapsed * head_speed) % math.tau
        tilt_amp = (1.4 + 10.6 * (self._drive ** 1.15)) * self._tail_activity * self._tail_strength
        beat_tilt = self._head_nod_sign * (3.2 * self._beat_pulse * self._drive * self._tail_activity)
        head_tilt = tilt_amp * (0.80 * math.sin(self._head_phase) + 0.20 * math.sin(2.0 * self._head_phase + 0.5)) + beat_tilt

        nod_down = (2.0 + 11.5 * self._drive) * (
            0.55 * self._beat_pulse + 0.45 * max(0.0, math.sin(self._head_phase * 2.0))
        ) * self._tail_activity
        anchor_tuck = abs(head_tilt) * 0.55
        head_bounce_y = (nod_down + anchor_tuck) * self._tail_strength
        squash = (0.015 + 0.065 * self._drive) * self._beat_pulse * self._tail_activity
        stretch = (0.01 + 0.045 * self._drive) * max(0.0, -math.sin(self._head_phase * 2.0)) * self._tail_activity
        head_scale_y = max(0.91, min(1.07, 1.0 - squash + stretch))
        head_scale_x = max(0.95, min(1.06, 1.0 + squash * 0.65 - stretch * 0.45))

        shake_gate = max(0.0, (self._drive - 0.35) / 0.65)
        shake_power = shake_gate * (0.45 * self._bass + 0.40 * self._beat_pulse + 0.35 * self._high_smooth) * self._tail_activity * self._tail_strength
        self._shake_phase = (self._shake_phase + elapsed * (42.0 + 26.0 * self._drive)) % (math.tau * 7.0)
        shake_x = 7.5 * shake_power * (0.65 * math.sin(self._shake_phase) + 0.35 * math.cos(self._shake_phase * 1.73))
        shake_y = 4.5 * shake_power * (0.60 * math.cos(self._shake_phase * 1.37) + 0.40 * math.sin(self._shake_phase * 2.11))
        shake_rot = 2.2 * shake_power * math.sin(self._shake_phase * 1.19)

        self.head_tilt_angle = max(-15.5, min(15.5, head_tilt + shake_rot))
        self.head_bounce_y = max(-2.0, min(20.0, head_bounce_y + max(-1.5, shake_y)))
        self.head_shake_x = shake_x
        self.head_shake_y = max(-1.5, shake_y)
        self.head_scale_x = head_scale_x
        self.head_scale_y = head_scale_y

        # Sleep slump eases smoothly down inside the box (zero gap!).
        slump_target = 15.0 if state == "sleep" else 0.0
        self._sleep_slump_y += (slump_target - self._sleep_slump_y) * (1.0 - math.exp(-elapsed / 0.45))

        # Box shake & paw drumming.
        if state == "rock":
            self._box_shake_x = shake_x * 0.35
            self._box_shake_y = max(-1.0, shake_y * 0.25)
            drum = math.sin(self._head_phase * 2.0)
            self._paw_left_offset = QPointF(0.0, -4.5 * max(0.0, drum))
            self._paw_right_offset = QPointF(0.0, -4.5 * max(0.0, -drum))
        elif state == "chill":
            self._box_shake_x = 0.0
            self._box_shake_y = 0.0
            tap = math.sin(self._head_phase)
            self._paw_left_offset = QPointF(0.0, -1.5 * max(0.0, tap))
            self._paw_right_offset = QPointF(0.0, -1.5 * max(0.0, -tap))
        elif state == "sleep":
            self._box_shake_x = 0.0
            self._box_shake_y = 0.0
            self._paw_left_offset = QPointF(0.0, 2.5)
            self._paw_right_offset = QPointF(0.0, 2.5)
        else:
            self._box_shake_x = 0.0
            self._box_shake_y = 0.0
            self._paw_left_offset = QPointF(0.0, 0.0)
            self._paw_right_offset = QPointF(0.0, 0.0)

        target = 1.0 if self.is_liked else 0.0
        heart_factor = 1.0 - (1.0 - 0.18) ** (elapsed / 0.016)
        self.heart_progress += (target - self.heart_progress) * heart_factor
        if abs(self.heart_progress - target) < 0.005:
            self.heart_progress = target

        if self._is_blinking:
            self._blink_t += elapsed
            self.blink_progress = math.sin(min(1.0, self._blink_t / 0.19) * math.pi)
            if self._blink_t >= 0.19:
                self.blink_progress = 0.0
                self._is_blinking = False
                self._schedule_next_blink()

        if self._click_bob_t >= 0.0:
            self._click_bob_t += elapsed
            if self._click_bob_t >= 0.24:
                self._click_bob_t = -1.0

        self._update_dj_kinematics(elapsed, state)
        self._update_particles(elapsed, state)
        self._mark_dirty()

    def _update_dj_kinematics(self, elapsed: float, state: str):
        if state != "easter_dj":
            return
        dur = max(_TRANS_TOTAL_SEC * 2.0 + 0.1, self._easter_duration)
        active_t = self._easter_t - _TRANS_TOTAL_SEC
        active_dur = max(0.1, dur - _TRANS_TOTAL_SEC * 2.0)
        if active_t < 0.0 or active_t > active_dur:
            self._dj_head_dx = self._dj_head_dy = self._dj_head_tilt = 0.0
            self._dj_head_sy = 1.0
            self._dj_tail_angle = 0.0
            self._dj_paw_l_dx = self._dj_paw_l_dy = self._dj_paw_l_tilt = 0.0
            self._dj_paw_r_dx = self._dj_paw_r_dy = self._dj_paw_r_tilt = 0.0
            return

        # Smooth 0.25s envelope so pose enters/exits cleanly from the box transition.
        fade_in = min(1.0, active_t / 0.25)
        fade_out = min(1.0, (active_dur - active_t) / 0.25)
        env = fade_in * fade_out

        if self.is_playing:
            energy = max(0.32, self._drive)
            bass = self._bass
            beat = self._beat_pulse
        else:
            energy = 0.26
            bass = 0.12
            beat = 0.0

        groove_speed = 2.6 + 5.2 * energy
        scratch_speed = 3.2 + 7.6 * energy
        self._dj_groove_phase = (self._dj_groove_phase + elapsed * groove_speed) % (math.tau * 8.0)
        self._dj_scratch_phase = (self._dj_scratch_phase + elapsed * scratch_speed) % (math.tau * 8.0)

        gp = self._dj_groove_phase
        sp = self._dj_scratch_phase

        # Head in headphones: rhythmic nod + lateral sway + subtle squash on kick.
        nod_wave = 0.55 * max(0.0, math.sin(gp * 2.0)) + 0.45 * beat
        self._dj_head_dy = ((2.0 + 9.0 * energy) * nod_wave - (1.0 + 2.8 * energy) * max(0.0, -math.sin(gp * 2.0))) * env
        self._dj_head_dx = ((2.0 + 3.4 * energy) * math.sin(gp)) * env
        self._dj_head_tilt = ((2.8 + 6.4 * energy) * math.sin(gp) + self._head_nod_sign * 2.2 * beat * energy) * env
        self._dj_head_sy = 1.0 - (0.015 + 0.045 * energy) * (0.65 * beat + 0.35 * bass) * env

        # Fluffy tail swaying behind the console.
        tail_amp = (5.0 + 11.5 * energy + 3.5 * beat) * env
        self._dj_tail_angle = math.sin(gp * 1.15 - 0.5) * tail_amp

        # Left paw scratching the vinyl back & forth with double-flick accent on beats.
        scratch_wave = 0.72 * math.sin(sp) + 0.28 * math.sin(sp * 2.0 + 0.35)
        self._dj_paw_l_dx = ((3.8 + 7.5 * energy) * scratch_wave) * env
        self._dj_paw_l_dy = (-(1.2 + 1.8 * energy) * abs(math.cos(sp)) + 1.2 * beat) * env
        self._dj_paw_l_tilt = ((2.0 + 4.5 * energy) * scratch_wave) * env

        # Vinyl spins steadily forward, subtly tugging backward during active scratches.
        spin_rate = 2.8 + 4.2 * energy
        scratch_delta = math.cos(sp) * (0.8 + 2.8 * energy) * env
        self._dj_vinyl_angle = (self._dj_vinyl_angle + elapsed * (spin_rate + scratch_delta)) % math.tau

        # Right paw tapping mixer faders in counter-phase.
        tap_wave = math.sin(gp * 2.0 + math.pi * 0.65)
        self._dj_paw_r_dx = ((1.8 + 3.6 * energy) * math.sin(gp + 0.8)) * env
        self._dj_paw_r_dy = (-(1.6 + 2.8 * energy) * max(0.0, tap_wave) + 1.6 * beat * energy) * env
        self._dj_paw_r_tilt = ((1.5 + 3.0 * energy) * math.cos(gp * 2.0)) * env

    def showEvent(self, event):
        super().showEvent(event)
        self._last_frame = time.monotonic()
        if self.animation_enabled and not self._render_suspended:
            self.anim_timer.start()
            self._schedule_next_blink()
            self._schedule_next_ear_twitch()
            self._schedule_next_easter_egg()

    def hideEvent(self, event):
        self.anim_timer.stop()
        self.blink_timer.stop()
        self.ear_twitch_timer.stop()
        self._easter_timer.stop()
        super().hideEvent(event)

    def art_transform(self):
        """Map the 480x344 pixel canvas flush to the bottom-center of the widget."""
        available_height = max(0, self.height() - self.top_padding)
        scale = min(self.width() / max(1, self._canvas_w), available_height / max(1, self._canvas_h))
        transform = QTransform()
        transform.translate(
            (self.width() - self._canvas_w * scale) / 2.0,
            self.height() - self._canvas_h * scale,
        )
        transform.scale(scale, scale)
        return transform

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.caption_label:
            rect = self.art_transform().mapRect(QRectF(self._box_rect.left() + 40, self._box_rect.top() + 30, 290, 44))
            self.caption_label.setGeometry(rect.toAlignedRect())
        if not self._render_suspended:
            self._mark_dirty()

    def refresh_theme(self):
        if self.caption_label:
            rect = self.art_transform().mapRect(QRectF(self._box_rect.left() + 40, self._box_rect.top() + 30, 290, 44))
            self.caption_label.setGeometry(rect.toAlignedRect())
            cfg = load_config()
            font = QFont(resolved_font_family(cfg.get("font_family", "Segoe UI")))
            font.setFamilies([resolved_font_family(cfg.get("font_family", "Segoe UI")), "Segoe UI"])
            font.setPixelSize(max(12, round(rect.height() * 0.56)))
            font.setBold(True)
            self.caption_label.setFont(font)
        self._mark_dirty()

    def _draw_full_sprite(self, painter, pm: QPixmap, dx=0.0, dy=0.0, tilt=0.0, sx=1.0, sy=1.0, pivot=None):
        if pm.isNull():
            return
        painter.save()
        if pivot is None:
            pivot = self._head_pivot
        if dx or dy or tilt or abs(sx - 1.0) > 0.001 or abs(sy - 1.0) > 0.001:
            painter.translate(pivot.x() + dx, pivot.y() + dy)
            if tilt:
                painter.rotate(tilt)
            if abs(sx - 1.0) > 0.001 or abs(sy - 1.0) > 0.001:
                painter.scale(sx, sy)
            painter.translate(-pivot.x(), -pivot.y())
        painter.drawPixmap(0, 0, pm)
        painter.restore()

    def _paint_easter_glitch(self, painter, pm: QPixmap):
        """Stationary paws + box (y >= rim_y - 16); glitch slices strictly above."""
        if pm.isNull():
            return
        t = self._easter_t
        dur = max(0.5, self._easter_duration)
        cut_y = max(0, int(round(self._rim_y - 16)))
        # Draw lower paws + full burgundy box 100% stationary at (0, 0).
        painter.drawPixmap(
            QRectF(0, cut_y, self._canvas_w, self._canvas_h - cut_y),
            pm,
            QRectF(0, cut_y, self._canvas_w, self._canvas_h - cut_y),
        )
        burst = (t < 0.16) or (t > dur - 0.16) or (math.sin(t * 9.0) > -0.35)
        if not burst:
            painter.drawPixmap(
                QRectF(0, 0, self._canvas_w, cut_y),
                pm,
                QRectF(0, 0, self._canvas_w, cut_y),
            )
            return
        slice_h = 22
        y = 0
        idx = 0
        while y < cut_y:
            h = min(slice_h, cut_y - y)
            phase = math.sin(t * 26.0 + idx * 2.13)
            shift = int(round(phase * 12)) if abs(phase) > 0.62 else 0
            painter.drawPixmap(QRectF(shift, y, self._canvas_w, h), pm, QRectF(0, y, self._canvas_w, h))
            y += h
            idx += 1

    def _paint_easter_dj_overlays(self, painter):
        """Live pixel turntable glints and spectrum-reactive console LEDs."""
        t = self._easter_t
        angle = self._dj_vinyl_angle if self._dj_vinyl_angle else (t * 4.5)
        cx = self._dj_turntable_center.x()
        cy = self._dj_turntable_center.y()

        # Outer & inner vinyl groove glints (drawn beneath the scratching paw).
        glint_specs = (
            (58.0, 12.0, angle, QColor("#e8e4dc")),
            (36.0, 8.0, angle + math.pi * 0.88, QColor(205, 202, 194, 175)),
        )
        for rx, ry, ang, col in glint_specs:
            sx = int(round(cx + math.cos(ang) * rx))
            sy = int(round(cy + math.sin(ang) * ry))
            painter.fillRect(sx, sy, 3, 2, col)

        # Tiny bright marker rotating on the red vinyl label so scratching is visibly clear.
        lcx = self._dj_vinyl_label_center.x()
        lcy = self._dj_vinyl_label_center.y()
        lx = int(round(lcx + math.cos(angle) * 20.0))
        ly = int(round(lcy + math.sin(angle) * 3.5))
        painter.fillRect(lx, ly, 2, 2, QColor(255, 224, 214, 220))

        # 6 console LEDs driven by real spectrum bands when playing (gentle wave on pause).
        for idx, pt in enumerate(self._dj_led_points):
            if self.is_playing:
                level = self._dj_led_levels[idx] if idx < len(self._dj_led_levels) else self._bass
                level = min(1.0, level + 0.25 * self._beat_pulse)
                if level <= 0.08:
                    continue
                if level > 0.72:
                    color = QColor("#ff3a4f")
                elif level > 0.42:
                    color = QColor("#f2a23c")
                else:
                    color = QColor("#c82236")
                color.setAlpha(int(120 + 135 * level))
                size = 3 if level > 0.78 else 2
                painter.fillRect(int(round(pt.x())), int(round(pt.y())), size, size, color)
            else:
                wave = math.sin(t * (3.6 + idx * 0.7) + idx * 1.1)
                if wave > -0.25:
                    color = QColor("#d92a3e") if idx % 2 == 0 else QColor("#e89b38")
                    color.setAlpha(int(95 + 115 * max(0.0, wave)))
                    painter.fillRect(int(round(pt.x())), int(round(pt.y())), 2, 2, color)

    def _paint_easter_dj_rig(self, painter, dj_layers: dict):
        """Render the 5-layer animated DJ cat with a 100% stationary deck and box."""
        tail_pm = dj_layers["tail"]
        head_pm = dj_layers["head"]
        deck_pm = dj_layers["deck_box"]
        paw_l_pm = dj_layers["paw_left"]
        paw_r_pm = dj_layers["paw_right"]

        # 1. Tail behind the console (clipped cleanly at y <= 268).
        painter.save()
        painter.setClipRect(QRectF(-40, -40, self._canvas_w + 80, 308))
        self._draw_full_sprite(painter, tail_pm, tilt=self._dj_tail_angle, pivot=self._dj_tail_pivot)
        painter.restore()

        # 2. Head + headphones + shoulders behind the console (clipped cleanly at y <= 274).
        sy = max(0.92, min(1.04, self._dj_head_sy))
        sx = 1.0 / math.sqrt(sy) if sy > 0.0 else 1.0
        painter.save()
        painter.setClipRect(QRectF(-40, -40, self._canvas_w + 80, 314))
        self._draw_full_sprite(
            painter,
            head_pm,
            dx=self._dj_head_dx,
            dy=self._dj_head_dy,
            tilt=self._dj_head_tilt,
            sx=sx,
            sy=sy,
            pivot=self._dj_head_pivot,
        )
        painter.restore()

        # 3. Stationary deck + burgundy box (0 px offset always!).
        painter.drawPixmap(0, 0, deck_pm)

        # 4. Live vinyl glints & spectrum LEDs under the paws.
        self._paint_easter_dj_overlays(painter)

        # 5. Scratching left paw on top of the vinyl platter.
        self._draw_full_sprite(
            painter,
            paw_l_pm,
            dx=self._dj_paw_l_dx,
            dy=self._dj_paw_l_dy,
            tilt=self._dj_paw_l_tilt,
            pivot=self._dj_paw_left_pivot,
        )

        # 6. Tapping right paw on top of the mixer faders.
        self._draw_full_sprite(
            painter,
            paw_r_pm,
            dx=self._dj_paw_r_dx,
            dy=self._dj_paw_r_dy,
            tilt=self._dj_paw_r_tilt,
            pivot=self._dj_paw_right_pivot,
        )

    def _paint_particles(self, painter):
        fx = self._ensure_pack()["fx"]
        for p in self._particles:
            life_u = p["age"] / max(0.01, p["life"])
            alpha = 1.0 - max(0.0, (life_u - 0.65) / 0.35)
            painter.save()
            painter.setOpacity(max(0.0, min(1.0, alpha)))
            pm = fx.get(p["kind"], QPixmap())
            if p["kind"] == "spark" and p.get("tint"):
                sz = max(3, int(round(6 * p["scale"])))
                painter.fillRect(int(round(p["x"] - sz / 2)), int(round(p["y"] - sz / 2)), sz, sz, QColor(p["tint"]))
            elif not pm.isNull():
                w = pm.width() * p["scale"]
                h = pm.height() * p["scale"]
                painter.drawPixmap(QRectF(p["x"] - w / 2.0, p["y"] - h / 2.0, w, h), pm, QRectF(pm.rect()))
            painter.restore()

    def _paint_empty_box(self, painter, layers):
        box_back = layers.get("box_back", QPixmap())
        if not box_back.isNull():
            painter.drawPixmap(0, 0, box_back)
        box_front = layers.get("box_front", QPixmap())
        if not box_front.isNull():
            painter.drawPixmap(0, 0, box_front)

    def _paint_special_duck(self, painter, layers, full_pm: QPixmap, over_rim_pm: QPixmap,
                            duck_y: float, stretch_sy: float = 1.0, rim_alpha: float = 0.0, rim_dy: float = 0.0):
        """Render a special intact sprite ducking/popping strictly BEHIND stationary box_front."""
        box_back = layers.get("box_back", QPixmap())
        if not box_back.isNull():
            painter.drawPixmap(0, 0, box_back)
        if not full_pm.isNull():
            src_h = float(max(1, int(round(self._rim_y))))
            painter.save()
            painter.setClipRect(QRectF(-20, -40, self._canvas_w + 40, src_h + 41))
            if abs(stretch_sy - 1.0) > 0.001 or duck_y:
                pivot_x = self._canvas_w / 2.0
                pivot_y = src_h
                sx = 1.0 - (stretch_sy - 1.0) * 0.5
                painter.translate(pivot_x, pivot_y + duck_y)
                painter.scale(sx, stretch_sy)
                painter.translate(-pivot_x, -pivot_y)
            painter.drawPixmap(
                QRectF(0, 0, self._canvas_w, src_h),
                full_pm,
                QRectF(0, 0, self._canvas_w, src_h),
            )
            painter.restore()
        box_front = layers.get("box_front", QPixmap())
        if not box_front.isNull():
            painter.drawPixmap(0, 0, box_front)
        if rim_alpha > 0.01 and not over_rim_pm.isNull():
            painter.save()
            painter.setOpacity(max(0.0, min(1.0, rim_alpha)))
            painter.drawPixmap(0, int(round(rim_dy)), over_rim_pm)
            painter.restore()

    def _paint_box_transition(self, painter, layers, expressions, base_state,
                              special_pm: QPixmap, over_rim_pm: QPixmap, trans_t: float, direction: str):
        """Animate duck down (0..0.30s) -> empty box pause (0.30..0.38s) -> pop up (0.38..0.72s)."""
        if trans_t < _TRANS_DOWN_SEC:
            u = max(0.0, min(1.0, trans_t / _TRANS_DOWN_SEC))
            duck_y = _ease_in_quad(u) * _MAX_DUCK_Y
            paws_behind = u > 0.25
            paw_alpha = max(0.0, 1.0 - u / 0.25) if not paws_behind else 1.0
            paw_dy = -4.0 * (u / 0.25) if not paws_behind else 0.0
            if direction == "enter":
                self._paint_base_rig(
                    painter, layers, expressions, base_state,
                    animated=False, duck_y=duck_y,
                    paw_alpha=paw_alpha, paw_dy=paw_dy, paws_behind=paws_behind,
                )
            else:
                self._paint_special_duck(
                    painter, layers, special_pm, over_rim_pm,
                    duck_y=duck_y, rim_alpha=(0.0 if paws_behind else paw_alpha), rim_dy=paw_dy,
                )
            return

        if trans_t < _TRANS_DOWN_SEC + _TRANS_PAUSE_SEC:
            self._paint_empty_box(painter, layers)
            return

        u = max(0.0, min(1.0, (trans_t - _TRANS_DOWN_SEC - _TRANS_PAUSE_SEC) / _TRANS_UP_SEC))
        eased = _ease_out_back(u, 1.45)
        raw_duck = (1.0 - eased) * _MAX_DUCK_Y
        duck_y = max(0.0, raw_duck)
        stretch_sy = 1.0 + min(0.06, max(0.0, -raw_duck) / 140.0)
        if u >= 0.72:
            p = min(1.0, (u - 0.72) / 0.22)
            rim_alpha = p
            rim_dy = -4.0 * (1.0 - p)
            paws_behind = False
        else:
            rim_alpha = 0.0
            rim_dy = 0.0
            paws_behind = True

        if direction == "enter":
            self._paint_special_duck(
                painter, layers, special_pm, over_rim_pm,
                duck_y=duck_y, stretch_sy=stretch_sy,
                rim_alpha=(0.0 if paws_behind else rim_alpha), rim_dy=rim_dy,
            )
        else:
            self._paint_base_rig(
                painter, layers, expressions, base_state,
                animated=False, duck_y=duck_y, stretch_sy=stretch_sy,
                paw_alpha=rim_alpha, paw_dy=rim_dy, paws_behind=paws_behind,
            )

    def _paint_cat(self, painter):
        # Strictly crisp Nearest-Neighbor pixel rendering.
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)

        painter.save()
        painter.setTransform(self.art_transform())

        pack = self._ensure_pack()
        layers = pack["layers"]
        expressions = pack["expressions"]
        like_fish = pack["like_fish"]
        eggs = pack["easter_eggs"]
        over_rim = pack.get("over_rim") or {}
        state = self.current_state
        base_state = (
            ("rock" if self.dance_drive >= _ROCK_DRIVE_THRESHOLD else "chill")
            if self.is_playing else "idle"
        )

        # --- Special states: intact un-chopped sprites, 100% stationary box ---
        if state == "like_fish" and len(like_fish) == 4:
            t = max(0.0, self._like_seq_t)
            if t < _TRANS_TOTAL_SEC:
                self._paint_box_transition(
                    painter, layers, expressions, base_state,
                    like_fish[0], over_rim.get("like_fish_0", QPixmap()), t, "enter",
                )
            elif t >= _LIKE_FISH_DURATION_SEC - _TRANS_TOTAL_SEC:
                self._paint_box_transition(
                    painter, layers, expressions, base_state,
                    like_fish[3], over_rim.get("like_fish_3", QPixmap()),
                    t - (_LIKE_FISH_DURATION_SEC - _TRANS_TOTAL_SEC), "exit",
                )
            else:
                hold_t = t - _TRANS_TOTAL_SEC
                if hold_t < 0.5:
                    stage_idx = 0
                elif hold_t < 1.3:
                    stage_idx = 1
                elif hold_t < 1.9:
                    stage_idx = 2
                else:
                    stage_idx = 3
                if not like_fish[stage_idx].isNull():
                    painter.drawPixmap(0, 0, like_fish[stage_idx])
            self._paint_particles(painter)
            painter.restore()
            return

        if state == "easter_glitch" and not eggs.get("glitch", QPixmap()).isNull():
            self._paint_easter_glitch(painter, eggs["glitch"])
            self._paint_particles(painter)
            painter.restore()
            return

        if state == "easter_dj" and not eggs.get("dj", QPixmap()).isNull():
            t = self._easter_t
            dur = max(_TRANS_TOTAL_SEC * 2.0 + 0.1, self._easter_duration)
            if t < _TRANS_TOTAL_SEC:
                self._paint_box_transition(
                    painter, layers, expressions, base_state,
                    eggs["dj"], over_rim.get("dj", QPixmap()), t, "enter",
                )
            elif t >= dur - _TRANS_TOTAL_SEC:
                self._paint_box_transition(
                    painter, layers, expressions, base_state,
                    eggs["dj"], over_rim.get("dj", QPixmap()), t - (dur - _TRANS_TOTAL_SEC), "exit",
                )
            else:
                dj_layers = pack.get("dj_layers") or {}
                required = ("tail", "head", "deck_box", "paw_left", "paw_right")
                if all(k in dj_layers and not dj_layers[k].isNull() for k in required):
                    self._paint_easter_dj_rig(painter, dj_layers)
                else:
                    painter.drawPixmap(0, 0, eggs["dj"])
                    self._paint_easter_dj_overlays(painter)
            self._paint_particles(painter)
            painter.restore()
            return

        if state == "easter_white" and not eggs.get("white", QPixmap()).isNull():
            t = self._easter_t
            dur = max(_TRANS_TOTAL_SEC * 2.0 + 0.1, self._easter_duration)
            if t < _TRANS_TOTAL_SEC:
                self._paint_box_transition(
                    painter, layers, expressions, base_state,
                    eggs["white"], over_rim.get("white", QPixmap()), t, "enter",
                )
            elif t >= dur - _TRANS_TOTAL_SEC:
                self._paint_box_transition(
                    painter, layers, expressions, base_state,
                    eggs["white"], over_rim.get("white", QPixmap()), t - (dur - _TRANS_TOTAL_SEC), "exit",
                )
            else:
                painter.drawPixmap(0, 0, eggs["white"])
            self._paint_particles(painter)
            painter.restore()
            return

        # --- Layered zero-gap base rig: ---
        self._paint_base_rig(painter, layers, expressions, state, animated=self.animation_enabled)
        if self.animation_enabled:
            self._paint_particles(painter)
        painter.restore()

    def _paint_base_rig(self, painter, layers, expressions, state, animated=True,
                        duck_y=0.0, stretch_sy=1.0, paw_alpha=1.0, paw_dy=0.0, paws_behind=False):
        # 1. box_back -> 2. clipped tail -> 3. clipped head_base + ears + expression -> 4. box_front -> 5. paws
        is_ducking = (duck_y > 0.0) or paws_behind or (abs(stretch_sy - 1.0) > 0.001)
        bx_shake = 0.0 if is_ducking else (self._box_shake_x if animated else 0.0)
        by_shake = 0.0 if is_ducking else (self._box_shake_y if animated else 0.0)

        # 1. box_back
        box_back = layers.get("box_back", QPixmap())
        if not box_back.isNull():
            painter.drawPixmap(int(round(bx_shake)), int(round(by_shake)), box_back)

        # 2. swaying tail (strictly clipped above box bottom and out of left-side below-rim area)
        tail_pm = layers.get("tail", QPixmap())
        if not tail_pm.isNull():
            tail_clip = QPainterPath()
            if is_ducking:
                tail_clip.addRect(QRectF(-120, -120, self._canvas_w + 240, self._rim_y + 121))
            else:
                tail_clip.addRect(QRectF(-120, -120, self._canvas_w + 240, self._rim_y + 122))
                tail_clip.addRect(QRectF(
                    self._box_rect.left() + 6 + bx_shake,
                    self._rim_y,
                    self._box_rect.width() - 12,
                    self._box_rect.height() - 4,
                ))
            painter.save()
            painter.setClipPath(tail_clip)
            if is_ducking:
                pivot_x = self._canvas_w / 2.0
                pivot_y = float(self._rim_y)
                sx = 1.0 - (stretch_sy - 1.0) * 0.5
                painter.translate(pivot_x, pivot_y + duck_y)
                painter.scale(sx, stretch_sy)
                painter.translate(-pivot_x, -pivot_y)
            painter.translate(self._tail_pivot.x() + bx_shake, self._tail_pivot.y() + by_shake)
            if animated and self.tail_angle:
                painter.rotate(self.tail_angle)
            painter.translate(-self._tail_pivot.x(), -self._tail_pivot.y())
            painter.drawPixmap(0, 0, tail_pm)
            painter.restore()

        # 3. clipped head_base + extended neck + independent ears + expression overlay
        head_base = layers.get("head_base", QPixmap())
        ear_left = layers.get("ear_left", QPixmap())
        ear_right = layers.get("ear_right", QPixmap())

        # Clip area below rim tightly to inside the burgundy box so heavy
        # rock headbanging/tilting never bleeds out the sides or bottom.
        clip_path = QPainterPath()
        if is_ducking:
            clip_path.addRect(QRectF(-120, -120, self._canvas_w + 240, self._rim_y + 121))
        else:
            clip_path.addRect(QRectF(-120, -120, self._canvas_w + 240, self._rim_y + 122))
            clip_path.addRect(QRectF(
                self._box_rect.left() + 6 + bx_shake,
                self._rim_y,
                self._box_rect.width() - 12,
                self._box_rect.height() - 4,
            ))
        painter.save()
        painter.setClipPath(clip_path)

        if is_ducking:
            pivot_x = self._canvas_w / 2.0
            pivot_y = float(self._rim_y)
            sx = 1.0 - (stretch_sy - 1.0) * 0.5
            painter.translate(pivot_x, pivot_y + duck_y)
            painter.scale(sx, stretch_sy)
            painter.translate(-pivot_x, -pivot_y)

        if animated:
            breath_y = math.sin(self._breath_phase) * (2.2 if state == "sleep" else 1.2)
            breath_sy = 1.0 + math.sin(self._breath_phase) * (0.018 if state == "sleep" else 0.008)
            dy_head = self.head_bounce_y + self._sleep_slump_y + breath_y
            if self._click_bob_t >= 0.0:
                dy_head += math.sin(min(1.0, self._click_bob_t / 0.24) * math.pi) * 6.0
            if state == "rock":
                dy_head += 6.0
            head_tilt = self.head_tilt_angle
            head_dx = self.head_shake_x
            hsx = self.head_scale_x
            hsy = self.head_scale_y * breath_sy
        else:
            dy_head = 0.0
            head_tilt = 0.0
            head_dx = 0.0
            hsx = 1.0
            hsy = 1.0

        painter.translate(self._head_pivot.x() + head_dx + bx_shake, self._head_pivot.y() + dy_head + by_shake)
        if head_tilt:
            painter.rotate(head_tilt)
        if abs(hsx - 1.0) > 0.001 or abs(hsy - 1.0) > 0.001:
            painter.scale(hsx, hsy)
        painter.translate(-self._head_pivot.x(), -self._head_pivot.y())

        if not head_base.isNull():
            painter.drawPixmap(0, 0, head_base)

        ear_pin_l = (-4.5 if state == "rock" else (2.5 if state == "sleep" else 0.0)) if animated else 0.0
        ear_pin_r = (4.5 if state == "rock" else (-2.5 if state == "sleep" else 0.0)) if animated else 0.0
        if not ear_left.isNull():
            painter.save()
            painter.translate(self._left_ear_pivot)
            ang = (self.left_ear_angle + ear_pin_l) if animated else 0.0
            if ang:
                painter.rotate(ang)
            painter.translate(-self._left_ear_pivot)
            painter.drawPixmap(0, 0, ear_left)
            painter.restore()
        if not ear_right.isNull():
            painter.save()
            painter.translate(self._right_ear_pivot)
            ang = (self.right_ear_angle + ear_pin_r) if animated else 0.0
            if ang:
                painter.rotate(ang)
            painter.translate(-self._right_ear_pivot)
            painter.drawPixmap(0, 0, ear_right)
            painter.restore()

        expr_key = None
        if animated:
            if state == "sleep":
                expr_key = "sleep"
            elif state == "rock":
                expr_key = "rock"
            elif self.blink_progress > 0.35:
                expr_key = "blink"
            elif state == "chill":
                expr_key = "chill"
        if expr_key:
            expr_pm = expressions.get(expr_key, QPixmap())
            if not expr_pm.isNull():
                painter.drawPixmap(0, 0, expr_pm)

        painter.restore()  # end head clip + transform

        paw_left = layers.get("paw_left", QPixmap())
        paw_right = layers.get("paw_right", QPixmap())
        pl_x = self._paw_left_offset.x() if animated else 0.0
        pl_y = (self._paw_left_offset.y() if animated else 0.0) + paw_dy
        pr_x = self._paw_right_offset.x() if animated else 0.0
        pr_y = (self._paw_right_offset.y() if animated else 0.0) + paw_dy

        # When ducking deep inside the box, draw paws BEHIND box_front.
        if paws_behind:
            painter.save()
            painter.setClipRect(QRectF(-20, -40, self._canvas_w + 40, self._rim_y + 41))
            if not paw_left.isNull():
                painter.drawPixmap(int(round(bx_shake + pl_x)), int(round(by_shake + duck_y)), paw_left)
            if not paw_right.isNull():
                painter.drawPixmap(int(round(bx_shake + pr_x)), int(round(by_shake + duck_y)), paw_right)
            painter.restore()

        # 4. box_front (always drawn IN FRONT of extended neck)
        box_front = layers.get("box_front", QPixmap())
        if not box_front.isNull():
            painter.drawPixmap(int(round(bx_shake)), int(round(by_shake)), box_front)

        # 5. paw_left & paw_right on top of box_front rim
        if not paws_behind and paw_alpha > 0.01:
            painter.save()
            if paw_alpha < 0.999:
                painter.setOpacity(max(0.0, min(1.0, paw_alpha)))
            if not paw_left.isNull():
                painter.drawPixmap(int(round(bx_shake + pl_x)), int(round(by_shake + pl_y)), paw_left)
            if not paw_right.isNull():
                painter.drawPixmap(int(round(bx_shake + pr_x)), int(round(by_shake + pr_y)), paw_right)
            painter.restore()

    def _build_frame_cache(self):
        dpr = self.devicePixelRatioF()
        width = max(1, round(self.width() * dpr))
        height = max(1, round(self.height() * dpr))
        cache = self._frame_cache
        if cache is None or cache.width() != width or cache.height() != height:
            cache = QPixmap(width, height)
            cache.setDevicePixelRatio(dpr)
            self._frame_cache = cache
        cache.fill(Qt.GlobalColor.transparent)
        painter = QPainter(cache)
        self._paint_cat(painter)
        painter.end()
        self._frame_dirty = False

    def paintEvent(self, event):
        if (self._frame_dirty or self._frame_cache is None) and not self._render_suspended:
            self._build_frame_cache()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        if self._frame_cache is not None:
            if self._frame_cache.width() == round(self.width() * self._frame_cache.devicePixelRatio()):
                painter.drawPixmap(0, 0, self._frame_cache)
            else:
                painter.drawPixmap(
                    QRectF(self.rect()),
                    self._frame_cache,
                    QRectF(0, 0, self._frame_cache.width(), self._frame_cache.height()),
                )
        painter.end()


class DoodleWidget(QWidget):
    """One of the two distinct corner cats from the original UI mock-up."""

    ASSETS = {
        "sidebar": ("sidebar_cat_watermark_trans.png", 0.45),
        "content": ("content_cat_watermark_trans.png", 0.15),
    }

    def __init__(self, variant="content", parent=None):
        super().__init__(parent)
        if variant not in self.ASSETS:
            raise ValueError(f"Unknown corner-cat variant: {variant}")
        self.variant = variant
        filename, self._opacity = self.ASSETS[variant]
        self._source_path = _resolve_assets_root() / filename
        self._pixmap = QPixmap(str(self._source_path))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAccessibleName(
            "Кот в левом нижнем углу из исходного макета"
            if variant == "sidebar" else
            "Большой кот в правом нижнем углу из исходного макета"
        )
        if self._pixmap.isNull():
            self._aspect_ratio = 105 / 110 if variant == "sidebar" else 125 / 289
            natural_width = 110 if variant == "sidebar" else 289
        else:
            self._aspect_ratio = self._pixmap.height() / max(1, self._pixmap.width())
            natural_width = self._pixmap.width()
        self.set_display_width(natural_width)

    def _ensure_pixmap(self):
        if self._pixmap is None:
            self._pixmap = QPixmap(str(self._source_path))
        return self._pixmap

    def release_visual_caches(self):
        """Drop decoded corner-cat pixmap when window is hidden/minimized."""
        self._pixmap = None

    def set_display_width(self, width):
        width = max(1, int(width))
        height = max(1, round(width * self._aspect_ratio))
        if self.size().width() != width or self.size().height() != height:
            self.setFixedSize(width, height)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        pm = self._ensure_pixmap()
        if not pm.isNull():
            painter.setOpacity(self._opacity)
            painter.drawPixmap(QRectF(self.rect()), pm, QRectF(pm.rect()))
        painter.end()


class CollectionArtwork(QWidget):
    def __init__(self, mode, parent=None):
        super().__init__(parent)
        self.mode = mode
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFixedHeight(78)
        self._cache = None
        self._cache_key = None

    def refresh_theme(self):
        self._cache = None
        self._cache_key = None
        self.update()

    def release_visual_caches(self):
        """Drop cached artwork pixmap to reduce idle RAM."""
        self._cache = None
        self._cache_key = None

    def _render_artwork(self, painter, w, h, colors):
        bounds = QRectF(0, 0, w, h).adjusted(0.5, 0.5, -0.5, -0.5)
        clip = QPainterPath()
        clip.addRoundedRect(bounds, 8, 8)
        painter.setClipPath(clip)
        gradient = QLinearGradient(0, 0, w, h)
        gradient.setColorAt(0, QColor("#33382f"))
        gradient.setColorAt(1, QColor("#171b17"))
        painter.fillPath(clip, gradient)
        painter.setPen(QPen(QColor(174, 176, 157, 19), 1))
        for index in range(18):
            x = (index * 31 + 11) % max(1, w)
            y = (index * 17 + 5) % 78
            painter.drawLine(QPointF(x, y), QPointF(x + 29, y - 21))
        accent = QColor(colors["accent_2"])
        accent.setAlpha(155)
        if self.mode == "favorites":
            painter.save()
            painter.translate(w / 2 - 52, 6)
            painter.scale(0.28, 0.28)
            painter.translate(-135, -35)
            painter.fillPath(drawing_paths()["head_outline"], QColor("#0c100d"))
            painter.restore()
            draw_star(painter, w - 24, 58, 10, accent)
        elif self.mode in ("calm", "sad"):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#aeb7a3"))
            painter.drawEllipse(QRectF(30, 13, 32, 32))
            painter.setBrush(QColor("#293027"))
            painter.drawEllipse(QRectF(40, 9, 32, 32))
            painter.setPen(QPen(QColor("#101610"), 3))
            for x in (14, 66, 115, 133):
                painter.drawLine(QPointF(x, 78), QPointF(x + 7, 27))
            draw_star(painter, w - 25, 18, 7, accent)
        elif self.mode == "energetic":
            lightning = QPainterPath(QPointF(83, 7))
            for point in ((46, 45), (68, 43), (53, 73), (106, 29), (80, 32)):
                lightning.lineTo(*point)
            lightning.closeSubpath()
            painter.fillPath(lightning, QColor("#a7776d"))
            draw_star(painter, 23, 26, 12, accent)
        else:
            draw_star(painter, 67, 37, 25, accent, -15, 2)
            draw_star(painter, 119, 20, 10, "#9c7b75", 12)
            draw_star(painter, 27, 61, 8, "#9c7b75", 2)
        painter.setClipping(False)
        painter.setPen(QPen(QColor(colors["border"]), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(clip)

    def paintEvent(self, event):
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return
        dpr = self.devicePixelRatioF()
        colors = get_system_theme_colors()
        cache_key = (w, h, dpr, self.mode, colors.get("accent_2"), colors.get("border"))
        if self._cache is None or self._cache_key != cache_key:
            pixmap = QPixmap(int(w * dpr), int(h * dpr))
            pixmap.setDevicePixelRatio(dpr)
            pixmap.fill(Qt.GlobalColor.transparent)
            p = QPainter(pixmap)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            self._render_artwork(p, w, h, colors)
            p.end()
            self._cache = pixmap
            self._cache_key = cache_key
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._cache)
        painter.end()
