from collections import OrderedDict
import hashlib
import logging
import os
import threading
from pathlib import Path
from typing import Dict, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit
import requests

from PyQt6.QtCore import QObject, Qt, pyqtSignal, QPointF, QTimer
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QLabel
from core.config import CONFIG_DIR
from core.tasks import BackgroundExecutor

logger = logging.getLogger(__name__)

CACHE_DIR = CONFIG_DIR / "covers"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

IMAGE_MAGIC_PREFIXES = (
    b"\xff\xd8\xff",       # JPEG
    b"\x89PNG\r\n\x1a\n",  # PNG
    b"RIFF",               # WebP (starts with RIFF....WEBP)
    b"GIF8",               # GIF
)

def _is_image_data(data: bytes) -> bool:
    if not data or len(data) < 8:
        return False
    if data.startswith(b"RIFF"):
        return len(data) >= 12 and data[8:12] == b"WEBP"
    return any(data.startswith(sig) for sig in IMAGE_MAGIC_PREFIXES if sig != b"RIFF")


def _cover_fetch_urls(url):
    """SoundCloud's image mirrors serve the same path, with normal TLS checks.

    i1 can be blocked/closed independently of the API and i2. Keep the original
    URL as the widget/cache identity and try the working image mirror first.
    """
    url = str(url).strip()
    normalized = "https:" + url if url.startswith("//") else url if url.startswith(("https://", "http://")) else "https://" + url
    parts = urlsplit(normalized)
    if parts.hostname in {"i1.sndcdn.com", "i2.sndcdn.com", "i.sndcdn.com"}:
        mirrors = [urlunsplit(parts._replace(scheme="https", netloc="i2.sndcdn.com")), normalized]
        if parts.hostname == "i2.sndcdn.com":
            mirrors.append(urlunsplit(parts._replace(netloc="i1.sndcdn.com")))
        return list(dict.fromkeys(mirrors))
    return [normalized]

def _url_to_cache_path(url: str) -> Path:
    h = hashlib.sha256(url.encode("utf-8")).hexdigest()
    return CACHE_DIR / f"{h}.cache"

def make_rounded_pixmap(raw_pixmap: QPixmap, size: int, radius: int, height: Optional[int] = None) -> QPixmap:
    """Scales raw pixmap to size x height (or size x size), centers it, and clips with rounded corners."""
    if raw_pixmap.isNull():
        return raw_pixmap
    h = height if height is not None else size
    target = QPixmap(size, h)
    target.fill(Qt.GlobalColor.transparent)
    painter = QPainter(target)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(0.0, 0.0, float(size), float(h), float(radius), float(radius))
    painter.setClipPath(path)

    scaled = raw_pixmap.scaled(
        size, h,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation
    )
    # Center image in bounding box
    dx = (size - scaled.width()) // 2
    dy = (h - scaled.height()) // 2
    painter.drawPixmap(dx, dy, scaled)
    painter.end()
    return target


class _CoverBridge(QObject):
    cover_ready = pyqtSignal(str, bytes)
    cover_failed = pyqtSignal(str)


class CoverLoader(QObject):
    _instance: Optional["CoverLoader"] = None
    cover_loaded = pyqtSignal(str, QPixmap)  # url, pixmap
    cover_failed = pyqtSignal(str)

    @classmethod
    def get_instance(cls, proxy: Optional[str] = None) -> "CoverLoader":
        if cls._instance is None or cls._instance._closed:
            cls._instance = CoverLoader(proxy=proxy or "")
        elif proxy is not None:
            cls._instance.set_proxy(proxy)
        return cls._instance

    def __init__(self, parent=None, proxy: str = ""):
        super().__init__(parent)
        self.proxy = (proxy or "").strip()
        self._memory_cache: "OrderedDict[Tuple[str, int, int], QPixmap]" = OrderedDict()
        self._placeholder_cache: Dict[Tuple[int, int], QPixmap] = {}
        self._pending_urls = set()
        self._disk_pending = set()
        self._lock = threading.Lock()
        self._closed = False
        self._executor = BackgroundExecutor(max_workers=4, thread_name_prefix="cover-loader")

        self._bridge = _CoverBridge()
        self._bridge.cover_ready.connect(self._on_cover_bytes_ready)
        self._bridge.cover_failed.connect(self._on_download_failed)

    def set_proxy(self, proxy: Optional[str]):
        self.proxy = (proxy or "").strip()

    def _get_proxies_dict(self) -> Optional[dict]:
        if self.proxy:
            return {"http": self.proxy, "https": self.proxy}
        return None

    def cache_pixmap(self, url: str, size: int, radius: int, pixmap: QPixmap):
        """Stores pre-rendered rounded pixmap into memory cache with LRU bound."""
        if not url or pixmap.isNull():
            return
        key = (url, size, radius)
        with self._lock:
            if key in self._memory_cache:
                self._memory_cache.move_to_end(key)
            self._memory_cache[key] = pixmap
            while len(self._memory_cache) > 160:
                self._memory_cache.popitem(last=False)

    def trim_memory_cache(self, keep: int = 12):
        """Evict oldest in-memory cover pixmaps down to keep entries."""
        keep = max(0, int(keep))
        with self._lock:
            while len(self._memory_cache) > keep:
                self._memory_cache.popitem(last=False)
            if keep == 0:
                self._placeholder_cache.clear()

    def get_cached_bytes(self, url: str) -> Optional[bytes]:
        """Return raw image bytes from disk cache, or fetch synchronously and cache them."""
        if not url or self._closed:
            return None
        cache_file = _url_to_cache_path(url)
        if cache_file.exists():
            try:
                data = cache_file.read_bytes()
                if _is_image_data(data):
                    return data
                cache_file.unlink(missing_ok=True)
            except OSError:
                pass
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36",
            "Accept": "image/webp,image/*,*/*;q=0.8",
        }
        for fetch_url in _cover_fetch_urls(url):
            if self._closed:
                return None
            try:
                req_headers = dict(headers)
                if "sndcdn.com" in (urlsplit(fetch_url).hostname or ""):
                    req_headers["Referer"] = "https://soundcloud.com/"
                resp = requests.get(
                    fetch_url, headers=req_headers,
                    proxies=self._get_proxies_dict(), timeout=(3, 6),
                )
                if resp.status_code != 200 or not _is_image_data(resp.content):
                    continue
                tmp = cache_file.with_name(f"{cache_file.stem}_{os.getpid()}_{threading.get_ident()}.part")
                try:
                    tmp.write_bytes(resp.content)
                    tmp.replace(cache_file)
                except OSError:
                    tmp.unlink(missing_ok=True)
                return resp.content
            except requests.RequestException:
                continue
        return None

    def get_placeholder(self, size: int = 42, radius: int = 6) -> QPixmap:
        """Returns pre-rendered antialiased dark rounded placeholder with note icon."""
        key = (size, radius)
        if key in self._placeholder_cache:
            return self._placeholder_cache[key]

        pix = QPixmap(size, size)
        pix.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Rounded rect background
        path = QPainterPath()
        path.addRoundedRect(0.5, 0.5, float(size - 1), float(size - 1), float(radius), float(radius))
        painter.fillPath(path, QColor("#181A20"))
        painter.setPen(QPen(QColor("#2B303C"), 1))
        painter.drawPath(path)

        # Vector musical note
        note_color = QColor("#64748B")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(note_color)

        scale = size / 42.0
        p = QPainterPath()
        p.addEllipse(QPointF(14 * scale, 27 * scale), 3.8 * scale, 3.0 * scale)
        p.addEllipse(QPointF(27 * scale, 24 * scale), 3.8 * scale, 3.0 * scale)
        painter.fillPath(p, note_color)

        pen = QPen(note_color, max(1.5, 1.8 * scale), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawLine(QPointF(17 * scale, 27 * scale), QPointF(17 * scale, 13 * scale))
        painter.drawLine(QPointF(30 * scale, 24 * scale), QPointF(30 * scale, 10 * scale))

        beam_pen = QPen(note_color, max(2.0, 2.5 * scale), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        painter.setPen(beam_pen)
        painter.drawLine(QPointF(17 * scale, 13 * scale), QPointF(30 * scale, 10 * scale))

        painter.end()
        self._placeholder_cache[key] = pix
        return pix

    def get_cover(self, url: str, size: int = 42, radius: int = 6,
                  async_disk: bool = False) -> Optional[QPixmap]:
        """
        Returns cached QPixmap if already loaded in memory or on disk.
        Otherwise triggers background download and returns None.
        """
        if not url or self._closed:
            return None

        # 1. In-memory check
        key = (url, size, radius)
        with self._lock:
            cached = self._memory_cache.get(key)
            if cached is not None:
                self._memory_cache.move_to_end(key)
                return cached

        # 2. Disk cache check
        cache_file = _url_to_cache_path(url)
        if cache_file.exists():
            if async_disk:
                # Reading + JPEG/PNG decoding + rescaling for every row on the
                # GUI thread is what made large lists build slowly. Do it in
                # the worker and deliver the pixmap through the existing signal.
                key = (url, size, radius)
                with self._lock:
                    if key in self._disk_pending:
                        return None
                    self._disk_pending.add(key)
                self._executor.submit(self._read_disk_cover, key, str(cache_file))
                return None
            try:
                raw_bytes = cache_file.read_bytes()
                pix = QPixmap()
                if pix.loadFromData(raw_bytes) and not pix.isNull():
                    rounded = make_rounded_pixmap(pix, size, radius)
                    self.cache_pixmap(url, size, radius, rounded)
                    return rounded
                else:
                    # Invalid or corrupt cached file, remove
                    try:
                        cache_file.unlink()
                    except Exception:
                        logger.debug("Ignored exception in %s", "get_cover", exc_info=True)
            except Exception:
                logger.debug("Ignored exception in %s", "get_cover", exc_info=True)

        # 3. Schedule async download
        with self._lock:
            if url not in self._pending_urls:
                self._pending_urls.add(url)
                self._executor.submit(self._download_worker, url)

        return None

    def _read_disk_cover(self, key, path: str):
        try:
            data = Path(path).read_bytes()
        except OSError:
            with self._lock:
                self._disk_pending.discard(key)
            if not self._closed:
                self._bridge.cover_failed.emit(key[0])
            return
        with self._lock:
            self._disk_pending.discard(key)
        if not self._closed:
            self._bridge.cover_ready.emit(key[0], data)

    def _download_worker(self, url: str):
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36",
                   "Accept": "image/webp,image/*,*/*;q=0.8"}
        for fetch_url in _cover_fetch_urls(url):
            if self._closed:
                return
            try:
                if "sndcdn.com" in (urlsplit(fetch_url).hostname or ""):
                    headers["Referer"] = "https://soundcloud.com/"
                resp = requests.get(fetch_url, headers=headers, proxies=self._get_proxies_dict(), timeout=(3, 6))
                if resp.status_code != 200 or not _is_image_data(resp.content):
                    continue
                cache_file = _url_to_cache_path(url)
                tmp = cache_file.with_name(f"{cache_file.stem}_{os.getpid()}_{threading.get_ident()}.part")
                try:
                    tmp.write_bytes(resp.content)
                    tmp.replace(cache_file)
                except OSError:
                    tmp.unlink(missing_ok=True)
                if not self._closed:
                    self._bridge.cover_ready.emit(url, resp.content)
                return
            except requests.RequestException:
                continue
        if not self._closed:
            self._bridge.cover_failed.emit(url)

    def _on_download_failed(self, url):
        with self._lock:
            self._pending_urls.discard(url)
        if not self._closed:
            self.cover_failed.emit(url)

    def _on_cover_bytes_ready(self, url: str, data: bytes):
        if self._closed:
            return
        with self._lock:
            self._pending_urls.discard(url)
        pix = QPixmap()
        if pix.loadFromData(data) and not pix.isNull():
            # Broadcast to all listeners
            self.cover_loaded.emit(url, pix)
        else:
            _url_to_cache_path(url).unlink(missing_ok=True)
            self.cover_failed.emit(url)

    def shutdown(self):
        self._closed = True
        self._executor.shutdown(wait=False, cancel_futures=True)


class TrackCoverWidget(QLabel):
    """Miniature cover thumbnail with async loading, disk/memory caching and rounded corners."""
    def __init__(self, size: int = 42, radius: int = 6, parent=None):
        super().__init__(parent)
        self.cover_size = size
        self.radius = radius
        self.setFixedSize(size, size)
        self.current_url = ""
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        loader = self.loader = CoverLoader.get_instance()
        self._retry_count = 0
        self._retry_timer = QTimer(self)
        self._retry_timer.setSingleShot(True)
        self._retry_timer.timeout.connect(self._load_current)
        self.setPixmap(loader.get_placeholder(size, radius))
        loader.cover_loaded.connect(self._on_cover_loaded)
        loader.cover_failed.connect(self._on_cover_failed)

    def load_url(self, url: str):
        self._retry_timer.stop()
        self._retry_count = 0
        self.current_url = url or ""
        self._load_current()

    def _load_current(self):
        loader = self.loader
        if loader._closed:
            return
        if not self.current_url:
            self.setPixmap(loader.get_placeholder(self.cover_size, self.radius))
            return

        pix = loader.get_cover(self.current_url, self.cover_size, self.radius, async_disk=True)
        if pix:
            self.setPixmap(pix)
        else:
            self.setPixmap(loader.get_placeholder(self.cover_size, self.radius))

    def _on_cover_loaded(self, url: str, raw_pixmap: QPixmap):
        if url == self.current_url and not raw_pixmap.isNull():
            self._retry_timer.stop()
            self._retry_count = 0
            rounded = make_rounded_pixmap(raw_pixmap, self.cover_size, self.radius)
            loader = self.loader
            loader.cache_pixmap(url, self.cover_size, self.radius, rounded)
            self.setPixmap(rounded)

    def _on_cover_failed(self, url):
        if url == self.current_url and self._retry_count < 2 and not self.loader._closed:
            self._retry_count += 1
            self._retry_timer.start(1500 * self._retry_count)
