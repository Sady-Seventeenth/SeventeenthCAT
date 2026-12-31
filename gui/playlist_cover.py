"""Adaptive playlist cover widget: custom image, 1-8 track mosaic, or CollectionArtwork."""

from pathlib import Path
from typing import List, Optional, Tuple

from PyQt6.QtCore import Qt, QRectF, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QWidget

from core.cover_loader import CoverLoader
from core.theme_manager import get_system_theme_colors
from .mascot import CollectionArtwork


_SEAM_COLOR = QColor("#101214")
_TILE_BG_COLOR = QColor("#181A20")


def _compute_mosaic_rects(count: int, width: float, height: float, gap: float = 1.0) -> List[QRectF]:
    """Return tile rectangles for 1..8 covers separated by a crisp dark seam."""
    w = max(1.0, float(width))
    h = max(1.0, float(height))
    g = max(0.0, float(gap))
    if count <= 1:
        return [QRectF(0.0, 0.0, w, h)]
    if count == 2:
        tw = (w - g) / 2.0
        return [QRectF(0.0, 0.0, tw, h), QRectF(tw + g, 0.0, tw, h)]
    if count == 3:
        if w >= h * 1.45:
            tw = (w - 2.0 * g) / 3.0
            return [
                QRectF(0.0, 0.0, tw, h),
                QRectF(tw + g, 0.0, tw, h),
                QRectF(2.0 * (tw + g), 0.0, tw, h),
            ]
        th = (h - g) / 2.0
        tw = (w - g) / 2.0
        return [
            QRectF(0.0, 0.0, tw, th),
            QRectF(tw + g, 0.0, tw, th),
            QRectF(0.0, th + g, w, th),
        ]
    if count == 4:
        if w >= h * 1.6:
            tw = (w - 3.0 * g) / 4.0
            return [QRectF(i * (tw + g), 0.0, tw, h) for i in range(4)]
        tw = (w - g) / 2.0
        th = (h - g) / 2.0
        return [
            QRectF(0.0, 0.0, tw, th),
            QRectF(tw + g, 0.0, tw, th),
            QRectF(0.0, th + g, tw, th),
            QRectF(tw + g, th + g, tw, th),
        ]
    if count == 5:
        th = (h - g) / 2.0
        top_w = (w - 2.0 * g) / 3.0
        bot_w = (w - g) / 2.0
        return [
            QRectF(0.0, 0.0, top_w, th),
            QRectF(top_w + g, 0.0, top_w, th),
            QRectF(2.0 * (top_w + g), 0.0, top_w, th),
            QRectF(0.0, th + g, bot_w, th),
            QRectF(bot_w + g, th + g, bot_w, th),
        ]
    if count == 6:
        tw = (w - 2.0 * g) / 3.0
        th = (h - g) / 2.0
        return [
            QRectF(col * (tw + g), row * (th + g), tw, th)
            for row in range(2)
            for col in range(3)
        ]
    if count == 7:
        th = (h - g) / 2.0
        top_w = (w - 3.0 * g) / 4.0
        bot_w = (w - 2.0 * g) / 3.0
        rects = [QRectF(i * (top_w + g), 0.0, top_w, th) for i in range(4)]
        rects.extend(QRectF(i * (bot_w + g), th + g, bot_w, th) for i in range(3))
        return rects
    # 8+: strictly first 8 URLs -> 4x2 grid
    tw = (w - 3.0 * g) / 4.0
    th = (h - g) / 2.0
    return [
        QRectF(col * (tw + g), row * (th + g), tw, th)
        for row in range(2)
        for col in range(4)
    ]


class PlaylistCoverWidget(QWidget):
    """Renders a playlist cover from a custom image, track mosaic, or CollectionArtwork."""

    clicked = pyqtSignal()

    def __init__(
        self,
        *,
        mode: str = "default",
        custom_path: str = "",
        cover_urls: Optional[List[str]] = None,
        cover_pool: Optional[List[str]] = None,
        radius: int = 8,
        fixed_size=None,
        fixed_height: Optional[int] = None,
        editable: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self._mode = mode or "default"
        self._custom_path = str(custom_path or "")
        self._cover_urls = [str(u) for u in (cover_urls or []) if u][:8]
        self._cover_pool = [str(u) for u in (cover_pool or []) if u]
        self._failed_urls = set()
        self._radius = int(radius)
        self._editable = bool(editable)
        self._hovered = False

        self._custom_pixmap: Optional[QPixmap] = None
        self._custom_cache_key: Optional[Tuple[str, Optional[int]]] = None
        self._tile_pixmaps: dict[Tuple[str, int], QPixmap] = {}
        self._tile_cache_px = 0
        self._colors = get_system_theme_colors()
        self._fallback_artwork = CollectionArtwork(self._mode)
        self._fallback_artwork.hide()

        self._loader = CoverLoader.get_instance()
        self._loader.cover_loaded.connect(self._on_cover_loaded)
        self._loader.cover_failed.connect(self._on_cover_failed)

        if fixed_size is not None:
            if isinstance(fixed_size, (tuple, list)) and len(fixed_size) == 2:
                self.setFixedSize(int(fixed_size[0]), int(fixed_size[1]))
            else:
                size = int(fixed_size)
                self.setFixedSize(size, size)
        elif fixed_height is not None:
            self.setFixedHeight(int(fixed_height))

        if self._editable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
            self.setMouseTracking(True)
        else:
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self._tile_cache_px = self._tile_pixel_size()
        self._refresh_custom_pixmap()
        self._request_missing_covers()

    def set_cover_data(
        self,
        *,
        custom_path: str = "",
        cover_urls: Optional[List[str]] = None,
        cover_pool: Optional[List[str]] = None,
        mode: Optional[str] = None,
    ):
        new_mode = mode if mode is not None else self._mode
        new_custom = str(custom_path or "")
        new_urls = [str(u) for u in (cover_urls or []) if u][:8]
        new_pool = [str(u) for u in (cover_pool or []) if u] if cover_pool is not None else self._cover_pool
        if (
            new_mode == self._mode
            and new_custom == self._custom_path
            and new_urls == self._cover_urls
            and new_pool == self._cover_pool
        ):
            return
        if new_mode != self._mode:
            self._mode = new_mode
            self._fallback_artwork.mode = new_mode
            self._fallback_artwork.refresh_theme()
        if new_custom != self._custom_path:
            self._custom_path = new_custom
            self._custom_pixmap = None
            self._custom_cache_key = None
            self._refresh_custom_pixmap()
        if new_urls != self._cover_urls or new_pool != self._cover_pool:
            self._cover_urls = new_urls
            self._cover_pool = new_pool
            self._failed_urls.clear()
            new_url_set = set(new_urls)
            self._tile_pixmaps = {k: p for k, p in self._tile_pixmaps.items() if k[0] in new_url_set}
        self._request_missing_covers()
        self.update()

    def refresh_theme(self):
        self._colors = get_system_theme_colors()
        self._fallback_artwork.refresh_theme()
        self.update()

    def clear_cache(self):
        self._custom_pixmap = None
        self._custom_cache_key = None
        self._tile_pixmaps.clear()
        self._fallback_artwork.refresh_theme()
        self._refresh_custom_pixmap()
        self._request_missing_covers()
        self.update()

    def _has_valid_custom_path(self) -> bool:
        return self._custom_pixmap is not None and not self._custom_pixmap.isNull()

    def _refresh_custom_pixmap(self) -> Optional[QPixmap]:
        if not self._custom_path:
            self._custom_pixmap = None
            self._custom_cache_key = None
            return None
        try:
            path = Path(self._custom_path)
            st = path.stat()
            if not path.is_file():
                self._custom_pixmap = None
                self._custom_cache_key = (self._custom_path, None)
                return None
            mtime_ns = st.st_mtime_ns
        except OSError:
            self._custom_pixmap = None
            self._custom_cache_key = (self._custom_path, None)
            return None
        key = (self._custom_path, mtime_ns)
        if self._custom_cache_key == key:
            return self._custom_pixmap
        pix = QPixmap(self._custom_path)
        self._custom_cache_key = key
        self._custom_pixmap = None if pix.isNull() else pix
        return self._custom_pixmap

    def _load_custom_pixmap(self) -> Optional[QPixmap]:
        """Return cached custom cover pixmap without doing filesystem I/O in paintEvent."""
        return self._custom_pixmap

    def _tile_pixel_size(self) -> int:
        w = max(24, self.width() or 128)
        h = max(24, self.height() or 128)
        return max(32, min(256, max(w, h)))

    def _get_tile_pixmap(self, url: str, tile_px: int) -> Optional[QPixmap]:
        pix = self._tile_pixmaps.get((url, tile_px))
        if pix is not None and not pix.isNull():
            return pix
        for (k_url, _k_px), candidate in self._tile_pixmaps.items():
            if k_url == url and not candidate.isNull():
                return candidate
        return None

    def _request_missing_covers(self):
        if self._has_valid_custom_path() or not self._cover_urls:
            return
        if self._loader._closed:
            return
        tile_px = self._tile_pixel_size()
        self._tile_cache_px = tile_px
        for url in self._cover_urls:
            key = (url, tile_px)
            if key in self._tile_pixmaps and not self._tile_pixmaps[key].isNull():
                continue
            pix = self._loader.get_cover(url, size=tile_px, radius=0, async_disk=True)
            if pix is not None and not pix.isNull():
                self._tile_pixmaps[key] = pix

    def _on_cover_loaded(self, url: str, pixmap: QPixmap):
        if url in self._cover_urls and not pixmap.isNull():
            self._tile_pixmaps[(url, self._tile_pixel_size())] = pixmap
            self.update()

    def _on_cover_failed(self, url: str):
        if url not in self._cover_urls:
            return
        self._failed_urls.add(url)
        replacement = next(
            (u for u in self._cover_pool if u not in self._cover_urls and u not in self._failed_urls),
            None,
        )
        if not replacement:
            return
        idx = self._cover_urls.index(url)
        self._cover_urls[idx] = replacement
        self._tile_pixmaps = {k: p for k, p in self._tile_pixmaps.items() if k[0] != url}
        if not self._loader._closed:
            tile_px = self._tile_pixel_size()
            pix = self._loader.get_cover(replacement, size=tile_px, radius=0, async_disk=True)
            if pix is not None and not pix.isNull():
                self._tile_pixmaps[(replacement, tile_px)] = pix
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        tile_px = self._tile_pixel_size()
        if tile_px != self._tile_cache_px:
            self._tile_cache_px = tile_px
            self._request_missing_covers()

    @staticmethod
    def _draw_cover_pixmap(painter: QPainter, target: QRectF, pixmap: QPixmap):
        if pixmap.isNull() or target.width() <= 0 or target.height() <= 0:
            return
        painter.save()
        painter.setClipRect(target)
        scaled = pixmap.scaled(
            max(1, round(target.width())),
            max(1, round(target.height())),
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        dx = target.x() + (target.width() - scaled.width()) / 2.0
        dy = target.y() + (target.height() - scaled.height()) / 2.0
        painter.drawPixmap(int(round(dx)), int(round(dy)), scaled)
        painter.restore()

    def enterEvent(self, event):
        if self._editable:
            self._hovered = True
            self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self._editable:
            self._hovered = False
            self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._editable and event.button() == Qt.MouseButton.LeftButton:
            if self.rect().contains(event.position().toPoint()):
                self.clicked.emit()
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        bounds = QRectF(0.0, 0.0, float(w), float(h))
        clip = QPainterPath()
        radius = min(float(self._radius), min(w, h) / 2.0)
        clip.addRoundedRect(bounds, radius, radius)

        custom_pix = self._load_custom_pixmap()
        if custom_pix is not None:
            painter.save()
            painter.setClipPath(clip)
            self._draw_cover_pixmap(painter, bounds, custom_pix)
            painter.restore()
        elif self._cover_urls:
            painter.save()
            painter.setClipPath(clip)
            painter.fillRect(bounds, _SEAM_COLOR)
            gap = 1.0 if min(w, h) >= 18 else 0.5
            tile_px = self._tile_pixel_size()
            rects = _compute_mosaic_rects(len(self._cover_urls), float(w), float(h), gap=gap)
            for url, rect in zip(self._cover_urls, rects):
                pix = self._get_tile_pixmap(url, tile_px)
                if pix is not None and not pix.isNull():
                    self._draw_cover_pixmap(painter, rect, pix)
                else:
                    painter.fillRect(rect, _TILE_BG_COLOR)
            painter.restore()
        else:
            painter.save()
            painter.setClipPath(clip)
            if h != 78:
                base_w = max(78.0, float(w) * 78.0 / float(h))
                painter.scale(float(w) / base_w, float(h) / 78.0)
                self._fallback_artwork._render_artwork(painter, round(base_w), 78, self._colors)
            else:
                self._fallback_artwork._render_artwork(painter, w, h, self._colors)
            painter.restore()

        if self._editable and self._hovered:
            painter.save()
            painter.setClipPath(clip)
            painter.fillRect(bounds, QColor(0, 0, 0, 110))
            if min(w, h) >= 64:
                painter.setPen(QColor("#FFFFFF"))
                font = painter.font()
                font.setPointSize(max(8, min(10, int(h / 12))))
                font.setBold(True)
                painter.setFont(font)
                painter.drawText(bounds, Qt.AlignmentFlag.AlignCenter, "Сменить")
            painter.restore()
            painter.setPen(QPen(QColor(self._colors["accent_1"]), 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(clip)

        painter.end()
