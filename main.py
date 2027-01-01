import sys
import os
import time
import hashlib
import logging
from pathlib import Path
from typing import Optional

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PyQt6.QtCore import Qt, QPropertyAnimation, QEasingCurve, QObject, QEvent, QTimer, QPoint, QRectF
from PyQt6.QtGui import QKeySequence, QShortcut, QPainter, QPainterPath, QColor, QPen, QPixmap, QFontDatabase, QCursor, QPalette
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QStackedWidget, QFrame,
    QSystemTrayIcon, QToolTip, QSizeGrip, QLineEdit, QTextEdit, QPlainTextEdit,
    QAbstractSpinBox, QComboBox, QAbstractSlider, QAbstractButton, QAbstractItemView,
    QLabel, QInputDialog
)
from PyQt6.QtNetwork import QLocalServer, QLocalSocket

from core.app_logging import setup_logging
from core.artist_backend import ArtistAlbum, ArtistBackend, parse_track_artists
from core.config import CONFIG_DIR, load_config, update_config
from core.deduplicator import UnifiedTrack
from core.memory_optimizer import set_windows_autostart, trim_process_memory
from core.remote_server import DEFAULT_REMOTE_PORT, RemoteControlServer
from core.updater import check_for_update
from core.version import APP_VERSION
from core.yandex_backend import YandexBackend
from core.fallback_backend import FallbackBackend
from core.audio_player import AudioPlayer
from core.health_checker import HealthChecker
from core.theme_manager import get_system_theme_colors, compute_theme_colors
from core.cover_loader import CoverLoader
from core.lyrics_backend import LyricsBackend
from core.stats_manager import StatsManager, FAVORITES_PLAYLIST_ID
from core.tasks import TaskRunner
from core.smtc import SMTCBridge

from gui.styles import apply_application_theme
from gui.titlebar import CustomTitleBar
from gui.sidebar import Sidebar
from gui.player_bar import PlayerBar
from gui.wave_view import (
    WaveView, HERO_HEADER_HEIGHT, HERO_BANNER_HEIGHT, draw_hero_backdrop, clear_attic_cache,
)
from gui.mascot import DoodleWidget, draw_background_stars
from gui.doodles import (
    draw_ambient_doodles, draw_pixel_textured_backdrop, clear_cache as clear_doodles_cache,
)
from gui.search_view import SearchView
from gui.favorites_view import FavoritesView
from gui.queue_panel import QueuePanel
from gui.stats_view import StatsView
from gui.artist_view import ArtistView
from gui.settings_view import SettingsView
from gui.tray import PlayerTray, get_app_icon
from gui.yandex_login_dialog import YandexLoginDialog
from gui.lyrics_dialog import LyricsDialog
from gui.remote_dialog import RemoteDialog
from gui.update_dialog import UpdateDialog

SINGLE_INSTANCE_SERVER = "SeventeethCAT_SingleInstance_App"
if os.environ.get("SEVENTEENTHCAT_DATA_DIR"):
    SINGLE_INSTANCE_SERVER += "_" + hashlib.sha256(str(CONFIG_DIR.resolve()).casefold().encode()).hexdigest()[:12]

logger = logging.getLogger(__name__)

class FastToolTipFilter(QObject):
    """Shows consistent tooltips after a deliberate hover, without a long system delay."""
    def __init__(self, delay_ms=650, parent=None):
        super().__init__(parent)
        self.delay_ms = delay_ms
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._show_tooltip)
        self.target_widget: Optional[QWidget] = None

    def eventFilter(self, obj, event):
        if not isinstance(obj, QWidget):
            return super().eventFilter(obj, event)

        if event.type() == QEvent.Type.Enter:
            if getattr(obj, "_custom_tooltip", False):
                self.timer.stop()
                self.target_widget = None
                QToolTip.hideText()
                return super().eventFilter(obj, event)
            try:
                tooltip = obj.toolTip()
                if tooltip:
                    self.target_widget = obj
                    self.timer.start(self.delay_ms)
            except Exception:
                logger.debug("Ignored exception in %s", "eventFilter", exc_info=True)
        elif event.type() in (QEvent.Type.Leave, QEvent.Type.MouseButtonPress, QEvent.Type.Wheel):
            self.timer.stop()
            self.target_widget = None
            if not (event.type() == QEvent.Type.Wheel and getattr(obj, "_show_wheel_tooltip", False)):
                QToolTip.hideText()
        elif event.type() == QEvent.Type.ToolTip:
            # Prevent Qt's default delayed tooltip from duplicate popping
            return True

        return super().eventFilter(obj, event)

    def _show_tooltip(self):
        try:
            if self.target_widget and self.target_widget.underMouse():
                tooltip = self.target_widget.toolTip()
                if tooltip:
                    QToolTip.showText(QCursor.pos() + QPoint(0, 16), tooltip, self.target_widget)
        except Exception:
            logger.debug("Ignored exception in %s", "_show_tooltip", exc_info=True)


class MainContainer(QFrame):
    """Window container with wallpaper-harmonized background and doodles."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("MainContainer")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setAutoFillBackground(False)
        self.setMouseTracking(True)
        self._hero_header_active = False
        self._hero_content_start = 0
        self._colors = None
        self._config = None
        self._theme_signature_value = None
        # The base background (fill, stars, ambient doodles, border) is static
        # between resizes/theme changes. It is pre-rendered because the
        # translucent cat/visualizer children force this paintEvent to run on
        # every animation frame.
        self._bg_cache = None
        # The 46 px immersive header strip is a separate cache: scrolling past
        # the top must not invalidate stars/doodles for the whole window.
        self._header_strip_cache = None
        self._bg_content_start = 0
        self._content_start_timer = QTimer(self)
        self._content_start_timer.setSingleShot(True)
        self._content_start_timer.setInterval(90)
        self._content_start_timer.timeout.connect(self._settle_content_start)

    @staticmethod
    def _theme_signature(colors):
        return tuple(sorted((key, str(value)) for key, value in colors.items()))

    def _window_path(self):
        width, height = max(1, self.width()), max(1, self.height())
        path = QPainterPath()
        path.addRoundedRect(0.5, 0.5, width - 1, height - 1, 12.0, 12.0)
        return path

    def _build_bg_cache(self, colors, cfg, signature, content_start):
        dpr = self.devicePixelRatioF()
        width, height = max(1, self.width()), max(1, self.height())
        cache = QPixmap(max(1, round(width * dpr)), max(1, round(height * dpr)))
        cache.setDevicePixelRatio(dpr)
        cache.fill(Qt.GlobalColor.transparent)
        painter = QPainter(cache)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(0, 0, width, height)
        path = self._window_path()

        bg_col = QColor(colors.get("bg_dark", "#121316"))
        bg_col.setAlpha(255)
        painter.fillRect(rect, bg_col)
        painter.fillPath(path, bg_col)
        painter.save()
        painter.setClipPath(path)
        content_start = min(width, max(0, content_start))
        content_rect = QRectF(
            content_start,
            HERO_HEADER_HEIGHT,
            width - content_start,
            max(0, height - HERO_HEADER_HEIGHT),
        )
        draw_pixel_textured_backdrop(painter, content_rect, colors, seed=77, scratches=True)
        draw_background_stars(painter, content_rect, colors, seed=7)
        if cfg.get("background_doodles", True):
            draw_ambient_doodles(
                painter,
                content_rect,
                colors,
                seed=13,
                step=145,
                alpha=62,
            )
        painter.restore()
        painter.setPen(QPen(QColor(colors.get("border", "#23272F")), 1))
        painter.drawPath(path)
        painter.end()
        self._bg_cache = (cache, signature)

    def _build_header_strip(self, colors, signature, content_start, doodles=True):
        """Pre-render the 46 px immersive header strip once per theme/size."""
        width = max(1, self.width())
        content_start = min(width, max(0, content_start))
        available = width - content_start
        if available <= 0:
            self._header_strip_cache = None
            return
        dpr = self.devicePixelRatioF()
        height = HERO_HEADER_HEIGHT
        cache = QPixmap(max(1, round(available * dpr)), max(1, round(height * dpr)))
        cache.setDevicePixelRatio(dpr)
        cache.fill(Qt.GlobalColor.transparent)
        painter = QPainter(cache)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        # Match the window's rounded top-right corner; the left edge sits
        # under the sidebar and needs no mask.
        clip = QPainterPath()
        radius = 12.0
        clip.moveTo(0, 0)
        if available > radius:
            clip.lineTo(available - radius, 0)
            clip.quadTo(available, 0, available, radius)
        else:
            clip.lineTo(available, 0)
        clip.lineTo(available, height)
        clip.lineTo(0, height)
        clip.closeSubpath()
        painter.setClipPath(clip)
        painter.translate(-content_start, 0)
        draw_hero_backdrop(
            painter,
            QRectF(content_start, 0, available, HERO_HEADER_HEIGHT + HERO_BANNER_HEIGHT),
            colors,
            doodles=bool(doodles),
        )
        painter.end()
        self._header_strip_cache = (cache, signature)

    def set_theme(self, colors, config):
        """Cache palette/config so paintEvent never reads config or the registry."""
        signature = self._theme_signature(colors)
        prev_doodles = bool((self._config or {}).get("background_doodles", True))
        next_doodles = bool((config or {}).get("background_doodles", True))
        if signature != self._theme_signature_value or prev_doodles != next_doodles:
            self._theme_signature_value = signature
            self._bg_cache = None
            self._header_strip_cache = None
        self._colors = colors
        self._config = config
        self.update()

    def set_hero_header(self, active, content_start):
        active = bool(active)
        content_start = max(0, int(content_start))
        active_changed = active != self._hero_header_active
        start_changed = content_start != self._hero_content_start
        if not (active_changed or start_changed):
            return
        self._hero_header_active = active
        self._hero_content_start = content_start
        if self._bg_cache is None:
            # Nothing to preserve; paintEvent will render with the new value.
            self._bg_content_start = content_start
        elif start_changed:
            # The sidebar animates through ~7 widths in 220 ms. Rebuilding the
            # full star/doodle cache on each step costs 15-25 ms per tick;
            # delay it until the width settles. The sidebar covers the stale
            # gutter meanwhile.
            self._content_start_timer.start()
        self.update()

    def _settle_content_start(self):
        if self._bg_content_start == self._hero_content_start:
            return
        self._bg_content_start = self._hero_content_start
        self._bg_cache = None
        self._header_strip_cache = None
        self.update()

    def _rebuild_bg(self):
        self._bg_content_start = self._hero_content_start
        self._bg_cache = None
        self._header_strip_cache = None
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "_bg_timer"):
            self._bg_timer = QTimer(self)
            self._bg_timer.setSingleShot(True)
            self._bg_timer.setInterval(80)
            self._bg_timer.timeout.connect(self._rebuild_bg)
        self._bg_timer.start()

    def paintEvent(self, event):
        colors = self._colors
        cfg = self._config
        if colors is None or cfg is None:
            colors = get_system_theme_colors()
            cfg = load_config()
            self._colors, self._config = colors, cfg
            self._theme_signature_value = self._theme_signature(colors)
        signature = (
            self._bg_content_start,
            self._theme_signature_value,
            bool(cfg.get("background_doodles", True)),
        )
        if self._bg_cache is None:
            self._build_bg_cache(colors, cfg, signature, self._bg_content_start)
        elif self._bg_cache[1] != signature and not (hasattr(self, "_bg_timer") and self._bg_timer.isActive()):
            self._build_bg_cache(colors, cfg, signature, self._bg_content_start)
        painter = QPainter(self)
        cache_pix = self._bg_cache[0]
        if cache_pix.width() == round(self.width() * cache_pix.devicePixelRatio()) and cache_pix.height() == round(self.height() * cache_pix.devicePixelRatio()):
            painter.drawPixmap(0, 0, cache_pix)
        else:
            painter.drawPixmap(QRectF(self.rect()), cache_pix, QRectF(0, 0, cache_pix.width(), cache_pix.height()))

        if self._hero_header_active and self._hero_content_start > 0:
            doodles_enabled = bool(cfg.get("background_doodles", True))
            strip_signature = (self._theme_signature_value, self._bg_content_start, doodles_enabled)
            strip = self._header_strip_cache
            expected_width = round((self.width() - self._bg_content_start) * self.devicePixelRatioF())
            if (strip is None or strip[1] != strip_signature
                    or strip[0].width() != expected_width
                    or strip[0].devicePixelRatio() != self.devicePixelRatioF()):
                self._build_header_strip(colors, strip_signature, self._bg_content_start, doodles=doodles_enabled)
                strip = self._header_strip_cache
            if strip is not None:
                painter.drawPixmap(self._bg_content_start, 0, strip[0])
                # The strip covers the baked border on the top edge.
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(QPen(QColor(colors.get("border", "#23272F")), 1))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(self._window_path())
        painter.end()


class WindowResizeHandle(QWidget):
    """Transparent fallback handle for frameless edges covered by child widgets."""

    def __init__(self, window, edges, cursor):
        super().__init__(window)
        self._target_window = window
        self._edges = edges
        self.setCursor(cursor)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def mousePressEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and not self._target_window.isMaximized()):
            handle = self._target_window.windowHandle()
            if handle and handle.startSystemResize(self._edges):
                event.accept()
                return
        super().mousePressEvent(event)


class PlaybackKeyFilter(QObject):
    """Space controls only the active player window, without intercepting typing."""
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self._space_pressed = False

    def eventFilter(self, obj, event):
        window = self.window
        event_type = event.type()
        if event_type == QEvent.Type.WindowDeactivate and obj is window:
            self._space_pressed = False
            return False
        if event_type not in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            return False
        if (window._closed or not window.isVisible() or window.isMinimized() or not window.isActiveWindow()
                or QApplication.activeModalWidget() is not None
                or QApplication.activePopupWidget() is not None):
            self._space_pressed = False
            return False
        if not isinstance(obj, QWidget) or obj.window() is not window:
            return False
        focus = QApplication.focusWidget()
        if focus is not None and focus.window() is not window:
            return False
        key = event.key()
        if event_type == QEvent.Type.KeyRelease:
            if key == Qt.Key.Key_Space and self._space_pressed:
                if not event.isAutoRepeat():
                    self._space_pressed = False
                event.accept()
                return True
            return False
        if event.modifiers() != Qt.KeyboardModifier.NoModifier:
            return False
        focus = focus or obj
        focus_chain = []
        widget = focus
        while widget is not None and widget is not window:
            focus_chain.append(widget)
            widget = widget.parentWidget()
        editors = (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)
        if any(isinstance(widget, editors) or (isinstance(widget, QComboBox) and widget.isEditable())
               for widget in focus_chain):
            return False
        if key == Qt.Key.Key_Space:
            if not event.isAutoRepeat():
                self._space_pressed = True
                window.audio_player.toggle_play_pause()
            event.accept()
            return True
        # Arrows still belong to sliders, lists, buttons and the queue. Space,
        # unlike arrows, must also work after clicking any of those controls.
        navigation = (QComboBox, QAbstractSlider, QAbstractButton, QAbstractItemView)
        if any(isinstance(widget, navigation) for widget in focus_chain):
            return False
        queue = window.queue_panel
        if queue.isVisible() and (focus is queue or queue.isAncestorOf(focus)):
            return False
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            offset = 5000 if key == Qt.Key.Key_Right else -5000
            window.audio_player.seek(max(0, window.audio_player.position() + offset))
            event.accept()
            return True
        return False


class MainWindow(QMainWindow):
    BORDER_WIDTH = 10

    def __init__(self, *, start_services=True, show_tray=True, yandex_backend=None, fallback_backend=None):
        super().__init__()
        self.cfg = load_config()
        self._closed = False
        self._auth_generation = 0
        self._auth_task = None
        self._quick_auth_dialog = None
        self._showing_entry = False
        self._was_maximized = False
        self._services_enabled = bool(start_services)
        self._minimize_pending = False
        self._committing_minimize = False
        self._restoring_window = False
        self._single_instance_server = None
        self._native_resize_cursors = {}
        self._interactive_resize = False
        self.runner = TaskRunner.get_instance()
        self.stats = StatsManager.get_instance()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowSystemMenuHint |
            Qt.WindowType.WindowMinimizeButtonHint |
            Qt.WindowType.WindowMaximizeButtonHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        self.setAutoFillBackground(True)
        window_palette = self.palette()
        window_palette.setColor(QPalette.ColorRole.Window, QColor("#0d0f0f"))
        self.setPalette(window_palette)
        self.resize(1080, 720)
        self.setMinimumSize(880, 560)
        self.setWindowTitle("SeventeenthCAT")
        self.setMouseTracking(True)

        self.app_icon = get_app_icon()
        self.setWindowIcon(self.app_icon)
        self.ym_backend = yandex_backend or YandexBackend(self.cfg.get("yandex_token", ""), initialize=False)
        self.fb_backend = fallback_backend or FallbackBackend(self.cfg.get("proxy", ""))
        self.cover_loader = CoverLoader.get_instance(self.cfg.get("proxy", ""))
        self.lyrics_backend = LyricsBackend.get_instance(self.cfg.get("proxy", ""))
        self.audio_player = AudioPlayer(self.ym_backend, self.fb_backend)
        self.audio_player.set_volume(self.cfg.get("volume", 80))
        self.audio_player.repeat = bool(self.cfg.get("repeat", False))
        self.audio_player.shuffle = bool(self.cfg.get("shuffle", False))
        self.main_container = MainContainer(self)
        self.setCentralWidget(self.main_container)
        container_layout = QVBoxLayout(self.main_container)
        container_layout.setContentsMargins(0, 0, 0, 0)
        container_layout.setSpacing(0)
        self.title_bar = CustomTitleBar(self)
        container_layout.addWidget(self.title_bar)
        self.middle_widget = QWidget()
        middle_layout = QHBoxLayout(self.middle_widget)
        middle_layout.setContentsMargins(0, 0, 0, 0)
        middle_layout.setSpacing(0)

        self.sidebar = Sidebar(self)
        middle_layout.addWidget(self.sidebar)

        self.stack = QStackedWidget()
        self.wave_view = WaveView(self.ym_backend, self, self.fb_backend, audio_player=self.audio_player)
        self._page_names = ("wave", "search", "favorites", "stats", "artist", "settings")
        self._stats_tab_names = ("tracks", "history", "artists")
        self._created_pages = {"wave": self.wave_view}
        self._pages = self._created_pages
        self._lyrics_dialog = None
        self._last_health_report = None
        self._last_update_status = ""
        self._update_task = None
        self._update_dialog = None
        self._remote_dialog = None
        self._last_remote_pos_push = 0.0
        self._autostart_applied = None
        self.stack.addWidget(self.wave_view)
        middle_layout.addWidget(self.stack, stretch=1)
        container_layout.addWidget(self.middle_widget, stretch=1)
        self.player_bar = PlayerBar(self.audio_player, self)
        container_layout.addWidget(self.player_bar)
        self.content_cat_watermark = DoodleWidget("content", self.middle_widget)
        self.content_cat_watermark.hide()
        self.queue_panel = QueuePanel(self.audio_player, self.middle_widget)
        self.queue_panel.closed.connect(lambda: self.player_bar.set_queue_active(False))
        self.queue_panel.queue_cleared.connect(self._cancel_wave)
        self.player_bar.queue_toggled.connect(self._toggle_queue)
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.setInterval(16)
        self._layout_timer.timeout.connect(self._position_overlays)
        self.middle_widget.installEventFilter(self)
        self.sidebar.installEventFilter(self)
        self.sidebar.collapsed_changed.connect(lambda collapsed: (self._sync_hero_header(), self._schedule_overlay_layout()))
        self._nav_history = [{"page": "wave", "query": None, "playlist_id": None, "tab": None}]
        self._nav_index = 0
        self.title_bar.set_backends(self.ym_backend, self.fb_backend, self.audio_player)
        self.title_bar.search_requested.connect(self._on_search_requested)
        self.title_bar.track_selected.connect(self._on_search_tracks)
        self.title_bar.artist_requested.connect(self.open_artist_page)
        self.title_bar.nav_back.connect(self._on_nav_back)
        self.title_bar.nav_forward.connect(self._on_nav_forward)
        self.title_bar.menu_action_triggered.connect(self._on_titlebar_menu_action)

        self.sidebar.page_changed.connect(self._on_page_changed)
        self.sidebar.create_playlist_requested.connect(self._create_playlist_prompt)
        self.sidebar.playlist_requested.connect(self._open_playlist_by_id)
        self.sidebar._width_animation.valueChanged.connect(lambda _: self._sync_hero_header())
        self.wave_view.wave_started.connect(self._on_wave_tracks)
        self.wave_view.search_played.connect(self._on_search_tracks)
        self.wave_view.page_requested.connect(self._on_page_changed)
        self.wave_view.playlist_requested.connect(self._open_playlist_by_id)
        self.wave_view.artist_requested.connect(self.open_artist_page)
        self.wave_view.auth_requested.connect(self._open_quick_auth)
        self.wave_view.scroll.verticalScrollBar().valueChanged.connect(lambda _: self._sync_hero_header())
        self.wave_view.message_requested.connect(self._show_message)
        self.player_bar.artist_requested.connect(self.open_artist_page)
        self.queue_panel.artist_requested.connect(self.open_artist_page)
        self.player_bar.lyrics_toggled.connect(self._toggle_lyrics)
        self.player_bar.like_toggled.connect(lambda track, liked: (self.wave_view.set_cat_liked(liked, animate=False), self._push_remote_state(force=True)))

        self._playback_keys = PlaybackKeyFilter(self)
        QApplication.instance().installEventFilter(self._playback_keys)
        self._shortcuts = [QShortcut(QKeySequence(sequence), self, callback) for sequence, callback in (
            ("Ctrl+L", self._toggle_lyrics), ("Ctrl+Q", self._toggle_queue), ("Ctrl+F", self._focus_search),
            ("Alt+Left", self._on_nav_back), ("Alt+Right", self._on_nav_forward))]
        self.health_checker = HealthChecker(self.cfg.get("proxy", ""), self.fb_backend, self)
        self.health_checker.health_updated.connect(self._on_health_updated)
        self.health_checker.network_status_changed.connect(self.audio_player.on_network_status_changed)
        self.health_checker.connectivity_restored.connect(self.audio_player.on_network_restored)
        self.title_bar.health_check_requested.connect(self.health_checker.request_check)
        self.tray = PlayerTray(self, self.audio_player, self) if show_tray else None
        if self.tray and QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()
        self.audio_player.playback_error.connect(self._show_message)
        self.audio_player.shuffle_toggled.connect(lambda enabled: (update_config(shuffle=enabled), self._push_remote_state(force=True)))
        self.audio_player.repeat_toggled.connect(lambda enabled: (update_config(repeat=enabled), self._push_remote_state(force=True)))
        self.audio_player.track_changed.connect(lambda _t: self._push_remote_state(force=True))
        self.audio_player.state_changed.connect(lambda _s: self._push_remote_state(force=True))
        self.audio_player.queue_updated.connect(lambda: self._push_remote_state(force=True))
        self.audio_player.volume_changed.connect(lambda _v: self._push_remote_state(force=True))
        self.audio_player.position_changed.connect(lambda _p: self._push_remote_state(force=False))
        self.audio_player.duration_changed.connect(lambda _d: self._push_remote_state(force=True))
        self.stats.favorite_changed.connect(lambda _t, _l: self._push_remote_state(force=True))
        self.smtc_bridge = None
        self._smtc_position_ms = 0
        self._smtc_duration_ms = 0
        self._smtc_last_position_update = 0.0
        if self.cfg.get("smtc_enabled", True):
            self._init_smtc()
        self.remote_server = RemoteControlServer(
            port=int(self.cfg.get("remote_port", DEFAULT_REMOTE_PORT) or DEFAULT_REMOTE_PORT),
            token=str(self.cfg.get("remote_token", "") or ""),
            pin=str(self.cfg.get("remote_pin", "") or ""),
            search_callback=self._remote_search_callback,
            playlists_callback=self._remote_playlists_callback,
            cover_bytes_callback=self._remote_cover_bytes_callback,
            artist_callback=self._remote_artist_callback,
            album_tracks_callback=self._remote_album_tracks_callback,
            parent=self,
        )
        if not self.cfg.get("remote_token") or not self.cfg.get("remote_pin"):
            update_config(
                remote_token=self.remote_server.get_token(),
                remote_pin=self.remote_server.get_pin(),
            )
        self.remote_server.command_received.connect(self._handle_remote_command)
        self.remote_server.clients_changed.connect(self._on_remote_clients_changed)
        self.toast = QLabel(self.main_container)
        self.toast.setObjectName("Toast")
        self.toast.setTextFormat(Qt.TextFormat.PlainText)
        self.toast.setWordWrap(True)
        self.toast.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.toast.hide()
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self.toast.hide)
        self._startup_timer = QTimer(self)
        self._startup_timer.setSingleShot(True)
        self._startup_timer.timeout.connect(self._initialize_backend)
        self._health_delay_timer = QTimer(self)
        self._health_delay_timer.setSingleShot(True)
        self._health_delay_timer.timeout.connect(self._start_delayed_health_check)
        self._fb_warmup_timer = QTimer(self)
        self._fb_warmup_timer.setSingleShot(True)
        self._fb_warmup_timer.timeout.connect(self._start_delayed_fb_warmup)
        self._update_delay_timer = QTimer(self)
        self._update_delay_timer.setSingleShot(True)
        self._update_delay_timer.timeout.connect(lambda: self._check_for_updates(silent=True))
        self._bg_trim_timer = QTimer(self)
        self._bg_trim_timer.setSingleShot(True)
        self._bg_trim_timer.setInterval(1500)
        self._bg_trim_timer.timeout.connect(self._enter_background_mode)
        self._theme_timer = QTimer(self)
        self._theme_timer.setInterval(15000)
        self._theme_timer.timeout.connect(self._check_wallpaper_theme)
        self._theme_colors = get_system_theme_colors()
        self._theme_task = None
        self._check_initial_auth()
        self._apply_behavior_settings()
        self._sync_hero_header()
        self._push_remote_state(force=True)
        if start_services:
            self._startup_timer.start(0)
            self._health_delay_timer.start(800)
            self._fb_warmup_timer.start(1200)
            if self.cfg.get("auto_check_updates", True):
                self._update_delay_timer.start(3500)
            if self.cfg.get("remote_enabled", False):
                self._set_remote_enabled(True, notify=False)
            self._update_theme_monitoring()
        self._enable_frameless_resize()
        self.size_grip = QSizeGrip(self)
        self.size_grip.setFixedSize(16, 16)
        self.size_grip.raise_()
        self._resize_handles = {
            "top": WindowResizeHandle(self, Qt.Edge.TopEdge, Qt.CursorShape.SizeVerCursor),
            "bottom": WindowResizeHandle(self, Qt.Edge.BottomEdge, Qt.CursorShape.SizeVerCursor),
            "left": WindowResizeHandle(self, Qt.Edge.LeftEdge, Qt.CursorShape.SizeHorCursor),
            "right": WindowResizeHandle(self, Qt.Edge.RightEdge, Qt.CursorShape.SizeHorCursor),
            "top_left": WindowResizeHandle(
                self, Qt.Edge.TopEdge | Qt.Edge.LeftEdge, Qt.CursorShape.SizeFDiagCursor),
            "top_right": WindowResizeHandle(
                self, Qt.Edge.TopEdge | Qt.Edge.RightEdge, Qt.CursorShape.SizeBDiagCursor),
            "bottom_left": WindowResizeHandle(
                self, Qt.Edge.BottomEdge | Qt.Edge.LeftEdge, Qt.CursorShape.SizeBDiagCursor),
            "bottom_right": WindowResizeHandle(
                self, Qt.Edge.BottomEdge | Qt.Edge.RightEdge, Qt.CursorShape.SizeFDiagCursor),
        }
        self._position_resize_handles()
        self._raise_resize_handles()
        self.stack.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.stack.setFocus(Qt.FocusReason.OtherFocusReason)

    # Lazy page & dialog accessors

    def _ensure_page(self, page_name: str):
        if page_name in self._created_pages:
            return self._created_pages[page_name]
        if page_name == "search":
            page = SearchView(self.ym_backend, self.fb_backend, self, audio_player=self.audio_player)
            page.track_selected.connect(self._on_search_tracks)
            page.artist_requested.connect(self.open_artist_page)
        elif page_name == "favorites":
            page = FavoritesView(self.ym_backend, self, audio_player=self.audio_player, fb_backend=self.fb_backend)
            page.track_selected.connect(self._on_favorites_tracks)
            page.artist_requested.connect(self.open_artist_page)
            page.auth_requested.connect(self._open_quick_auth)
        elif page_name == "stats":
            page = StatsView(self.ym_backend, self, audio_player=self.audio_player, fb_backend=self.fb_backend)
            page.track_selected.connect(self._on_stats_tracks)
            page.artist_requested.connect(self.open_artist_page)
            page.auth_requested.connect(self._open_quick_auth)
            page.favorites_requested.connect(lambda: self.navigate("favorites"))
            page.tabs.currentChanged.connect(self._remember_library_state)
            page.playlist_selection_changed.connect(self._remember_library_state)
        elif page_name == "artist":
            page = ArtistView(self.ym_backend, self.fb_backend, self, audio_player=self.audio_player)
            page.artist_requested.connect(self.open_artist_page)
        elif page_name == "settings":
            page = SettingsView(self.ym_backend, self.fb_backend, self, audio_player=self.audio_player)
            page.auth_changed.connect(self._on_auth_changed)
            page.sc_auth_changed.connect(self._on_sc_auth_changed)
            page.auth_requested.connect(self._open_quick_auth)
            page.theme_refreshed.connect(self._on_theme_refreshed)
            page.behavior_changed.connect(self._apply_behavior_settings)
            page.connection_changed.connect(self.health_checker.set_proxy)
            page.health_check_requested.connect(self.health_checker.request_check)
            page.remote_dialog_requested.connect(self._open_remote_dialog)
            page.remote_enabled_changed.connect(self._set_remote_enabled)
            page.check_updates_requested.connect(lambda: self._check_for_updates(silent=False))
            if self._last_health_report is not None:
                page.update_health_display(self._last_health_report)
            page.update_remote_status(
                self.remote_server.is_running,
                self.remote_server.get_access_url() if self.remote_server.is_running else "",
                self.remote_server.client_count(),
            )
            if self._last_update_status:
                page.update_version_status(self._last_update_status)
        else:
            raise KeyError(f"Unknown page: {page_name}")
        if hasattr(page, "message_requested"):
            page.message_requested.connect(self._show_message)
        self._created_pages[page_name] = page
        self.stack.addWidget(page)
        return page

    def _ensure_lyrics_dialog(self):
        if self._lyrics_dialog is None:
            dialog = LyricsDialog(self.audio_player, self)
            dialog.dialog_closed.connect(lambda: self.player_bar.set_lyrics_active(False))
            dialog.artist_requested.connect(self.open_artist_page)
            self._lyrics_dialog = dialog
        return self._lyrics_dialog

    @property
    def search_view(self):
        return self._ensure_page("search")

    @property
    def favorites_view(self):
        return self._ensure_page("favorites")

    @property
    def stats_view(self):
        return self._ensure_page("stats")

    @property
    def artist_view(self):
        return self._ensure_page("artist")

    @property
    def settings_view(self):
        return self._ensure_page("settings")

    @property
    def lyrics_dialog(self):
        return self._ensure_lyrics_dialog()

    def _enable_frameless_resize(self):
        """Enable WS_THICKFRAME on the HWND so window edges and corners can be grabbed to resize."""
        if sys.platform != "win32" or QApplication.platformName() != "windows":
            return
        try:
            import ctypes
            hwnd = int(self.winId())
            GWL_STYLE = -16
            WS_THICKFRAME = 0x00040000
            WS_MINIMIZEBOX = 0x00020000
            WS_MAXIMIZEBOX = 0x00010000
            style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_STYLE)
            ctypes.windll.user32.SetWindowLongW(hwnd, GWL_STYLE, style | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX)
            SWP_NOZORDER = 0x0004
            SWP_NOMOVE = 0x0002
            SWP_NOSIZE = 0x0001
            SWP_FRAMECHANGED = 0x0020
            ctypes.windll.user32.SetWindowPos(
                hwnd, 0, 0, 0, 0, 0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_FRAMECHANGED
            )
            try:
                preference = ctypes.c_int(2)  # DWMWCP_ROUND
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, 33, ctypes.byref(preference), ctypes.sizeof(preference))
            except (AttributeError, OSError):
                logger.debug("Ignored exception in %s", "_enable_frameless_resize", exc_info=True)
        except Exception as e:
            print("WS_THICKFRAME init error:", e)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'size_grip'):
            gw, gh = 16, 16
            self.size_grip.setGeometry(self.width() - gw - 2, self.height() - gh - 2, gw, gh)
            self.size_grip.setVisible(not self.isMaximized())
        self._position_resize_handles()
        self._schedule_overlay_layout()

    def _schedule_overlay_layout(self):
        if hasattr(self, "_layout_timer") and not self._layout_timer.isActive():
            self._layout_timer.start()

    def _position_resize_handles(self):
        if not hasattr(self, "_resize_handles"):
            return
        visible = not self.isMaximized() and not self.isFullScreen()
        for handle in self._resize_handles.values():
            handle.setVisible(visible)
        if not visible:
            return

        width, height = self.width(), self.height()
        border = self.BORDER_WIDTH
        corner = max(16, border + 6)
        geometries = {
            "top": (corner, 0, max(0, width - corner * 2), border),
            "bottom": (corner, max(0, height - border), max(0, width - corner * 2), border),
            "left": (0, corner, border, max(0, height - corner * 2)),
            "right": (max(0, width - border), corner, border, max(0, height - corner * 2)),
            "top_left": (0, 0, corner, corner),
            "top_right": (max(0, width - corner), 0, corner, corner),
            "bottom_left": (0, max(0, height - corner), corner, corner),
            "bottom_right": (max(0, width - corner), max(0, height - corner), corner, corner),
        }
        for name, handle in self._resize_handles.items():
            handle.setGeometry(*geometries[name])

    def _raise_resize_handles(self):
        if not hasattr(self, "_resize_handles"):
            return
        if hasattr(self, "size_grip"):
            self.size_grip.raise_()
        for handle in self._resize_handles.values():
            handle.raise_()

    def eventFilter(self, obj, event):
        if obj in (getattr(self, "middle_widget", None), getattr(self, "sidebar", None)) and event.type() == QEvent.Type.Resize:
            self._schedule_overlay_layout()
        return super().eventFilter(obj, event)

    # Window Resizing: Native Windows WM_NCHITTEST support + Qt fallback
    def nativeEvent(self, eventType, message):
        if sys.platform != "win32" or QApplication.platformName() != "windows":
            return False, 0
        try:
            import ctypes
            from ctypes import wintypes
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == 0x0231:  # WM_ENTERSIZEMOVE
                self._set_interactive_resize(True)
            elif msg.message == 0x0232:  # WM_EXITSIZEMOVE
                self._set_interactive_resize(False)
            if msg.message == 0x0020 and not self.isMaximized():  # WM_SETCURSOR
                # WM_NCHITTEST still resizes correctly even when mouse-move
                # events belong to a child Qt widget. Set the native cursor
                # from its hit-test code so every edge and corner is visible.
                hit_test = int(msg.lParam) & 0xFFFF
                cursor_id = {
                    10: 32644, 11: 32644,  # HTLEFT / HTRIGHT -> IDC_SIZEWE
                    12: 32645, 15: 32645,  # HTTOP / HTBOTTOM -> IDC_SIZENS
                    13: 32642, 17: 32642,  # diagonal NW-SE
                    14: 32643, 16: 32643,  # diagonal NE-SW
                }.get(hit_test)
                if cursor_id is not None:
                    user32 = ctypes.WinDLL("user32", use_last_error=True)
                    user32.LoadCursorW.argtypes = (wintypes.HINSTANCE, ctypes.c_void_p)
                    user32.LoadCursorW.restype = wintypes.HANDLE
                    user32.SetCursor.argtypes = (wintypes.HANDLE,)
                    user32.SetCursor.restype = wintypes.HANDLE
                    cursor = self._native_resize_cursors.get(cursor_id)
                    if not cursor:
                        cursor = user32.LoadCursorW(None, ctypes.c_void_p(cursor_id))
                        if cursor:
                            self._native_resize_cursors[cursor_id] = cursor
                    if cursor:
                        user32.SetCursor(cursor)
                        return True, 1
            if msg.message == 0x0112:  # WM_SYSCOMMAND: includes taskbar/Win+Down/Alt+Space.
                command = int(msg.wParam) & 0xFFF0
                if command == 0xF020 and self._request_system_minimize():  # SC_MINIMIZE
                    return True, 0
                if (command == 0xF120 and self.isMinimized() and not self._restoring_window
                        and not self._closed):  # SC_RESTORE
                    QTimer.singleShot(0, self.animated_restore)
                    return True, 0
            if msg.message == 0x0084: # WM_NCHITTEST
                x = ctypes.c_short(msg.lParam & 0xFFFF).value
                y = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value
                # lParam is in native screen pixels, not Qt's device-independent
                # coordinates. Keep the entire hit test in the HWND's native
                # coordinate space, including after moving between monitors.
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                user32.ScreenToClient.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
                user32.ScreenToClient.restype = wintypes.BOOL
                user32.GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
                user32.GetClientRect.restype = wintypes.BOOL
                point, rect = wintypes.POINT(x, y), wintypes.RECT()
                if not (user32.ScreenToClient(msg.hwnd, ctypes.byref(point)) and
                        user32.GetClientRect(msg.hwnd, ctypes.byref(rect))):
                    return False, 0
                lx, ly = point.x - rect.left, point.y - rect.top
                w, h = rect.right - rect.left, rect.bottom - rect.top
                if not (0 <= lx < w and 0 <= ly < h):
                    return False, 0
                dpi = 96
                if hasattr(user32, "GetDpiForWindow"):
                    user32.GetDpiForWindow.argtypes = (wintypes.HWND,)
                    user32.GetDpiForWindow.restype = wintypes.UINT
                    dpi = user32.GetDpiForWindow(msg.hwnd) or 96
                b = max(1, round(self.BORDER_WIDTH * dpi / 96))
                if not self.isMaximized():
                    if lx < b and ly < b: return True, 13 # HTTOPLEFT
                    if lx >= w - b and ly < b: return True, 14 # HTTOPRIGHT
                    if lx < b and ly >= h - b: return True, 16 # HTBOTTOMLEFT
                    if lx >= w - b and ly >= h - b: return True, 17 # HTBOTTOMRIGHT
                    if lx < b: return True, 10 # HTLEFT
                    if lx >= w - b: return True, 11 # HTRIGHT
                    if ly < b: return True, 12 # HTTOP
                    if ly >= h - b: return True, 15 # HTBOTTOM
                # Do not let the native thick-frame default handler classify
                # actual client widgets as resize regions.
                return True, 1 # HTCLIENT
        except Exception:
            logger.debug("Ignored exception in %s", "nativeEvent", exc_info=True)
        return False, 0

    def _set_interactive_resize(self, resizing):
        resizing = bool(resizing)
        if resizing == self._interactive_resize:
            return
        self._interactive_resize = resizing
        if hasattr(self, "wave_view"):
            if hasattr(self.wave_view, "set_external_render_suspended"):
                self.wave_view.set_external_render_suspended("resize", resizing)
            else:
                self.wave_view.cat_mascot.set_render_suspended(resizing)
                self.wave_view.hero_banner.visualizer.set_render_suspended(resizing)
                self.wave_view.hero_banner.set_render_suspended(resizing)
        if not resizing:
            # Resize cursors belong only to the native hit-test/edge widgets;
            # never leave one set on the whole QMainWindow.
            self.unsetCursor()
            self.main_container.update()
            self.wave_view.hero_banner.update()
            self._schedule_overlay_layout()

    def _get_resize_edge(self, pos: QPoint):
        w = self.width()
        h = self.height()
        x = pos.x()
        y = pos.y()
        if not (0 <= x < w and 0 <= y < h):
            return None
        b = self.BORDER_WIDTH

        on_left = x < b
        on_right = x >= w - b
        on_top = y < b
        on_bottom = y >= h - b

        if on_top and on_left:
            return Qt.Edge.TopEdge | Qt.Edge.LeftEdge
        if on_top and on_right:
            return Qt.Edge.TopEdge | Qt.Edge.RightEdge
        if on_bottom and on_left:
            return Qt.Edge.BottomEdge | Qt.Edge.LeftEdge
        if on_bottom and on_right:
            return Qt.Edge.BottomEdge | Qt.Edge.RightEdge
        if on_left:
            return Qt.Edge.LeftEdge
        if on_right:
            return Qt.Edge.RightEdge
        if on_top:
            return Qt.Edge.TopEdge
        if on_bottom:
            return Qt.Edge.BottomEdge
        return None

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self.isMaximized():
            edge = self._get_resize_edge(event.pos())
            if edge is not None:
                wh = self.windowHandle()
                if wh and hasattr(wh, 'startSystemResize'):
                    wh.startSystemResize(edge)
                    event.accept()
                    return
        super().mousePressEvent(event)

    # Window Minimize & Restore Animations
    def _request_system_minimize(self):
        """Intercept before Windows hides the HWND; animate without native re-entry."""
        if self._closed or self._committing_minimize or self.isMinimized():
            return False
        animation = getattr(self, "_min_anim", None)
        if not self._minimize_pending and not (animation and animation.state() == QPropertyAnimation.State.Running):
            self._minimize_pending = True
            # Taskbar minimization must keep a taskbar entry, even with a tray.
            QTimer.singleShot(0, lambda: self.animated_minimize(to_tray=False))
        return True

    def animated_minimize(self, *, to_tray=None):
        if self._closed or self.isMinimized():
            self._minimize_pending = False
            return
        self._stop_window_animations()
        self._was_maximized = self.isMaximized()
        use_tray = (load_config().get("minimize_to_tray", True) if to_tray is None else to_tray)
        use_tray = bool(use_tray and self.tray and self.tray.isVisible())
        self.title_bar.search_overlay.hide()
        anim = QPropertyAnimation(self, b"windowOpacity", self)
        anim.setDuration(150)
        anim.setStartValue(self.windowOpacity())
        anim.setEndValue(0.0)
        anim.setEasingCurve(QEasingCurve.Type.InOutQuad)

        def on_finished():
            if self._closed:
                return
            self._committing_minimize = True
            try:
                self.hide() if use_tray else self.showMinimized()
            finally:
                self._committing_minimize = False
            self.setWindowOpacity(1.0)

        anim.finished.connect(on_finished)
        anim.start()
        self._min_anim = anim

    def animated_restore(self):
        if self._closed:
            return
        self._bg_trim_timer.stop()
        self.audio_player.set_background_mode(False)
        self._update_theme_monitoring()
        self._stop_window_animations()
        maximized = self.isMaximized() or ((self.isMinimized() or not self.isVisible()) and self._was_maximized)
        self._restoring_window = True
        try:
            self.setWindowOpacity(0.0)
            if self.isMinimized():
                self.setWindowState((self.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive)
            self.showMaximized() if maximized else self.showNormal()
        finally:
            self._restoring_window = False
        self.raise_()
        self.activateWindow()
        try:
            import ctypes
            hwnd = int(self.winId())
            ctypes.windll.user32.SetForegroundWindow(hwnd)
        except Exception:
            logger.debug("Ignored exception in %s", "animated_restore", exc_info=True)
        self._animate_restored_window()

    def _animate_restored_window(self):
        if self._closed or self.isMinimized():
            return
        anim = QPropertyAnimation(self, b"windowOpacity", self)
        anim.setDuration(180)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.InOutQuad)
        anim.start()
        self._rest_anim = anim

    def hideEvent(self, event):
        if hasattr(self, "wave_view"):
            self.wave_view.set_window_active(False)
        if hasattr(self, "_bg_trim_timer") and not self._closed:
            self._bg_trim_timer.start()
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        if hasattr(self, "_bg_trim_timer"):
            self._bg_trim_timer.stop()
        if hasattr(self, "audio_player"):
            self.audio_player.set_background_mode(False)
        if hasattr(self, "wave_view"):
            self.wave_view.set_window_active(True)
        self._restore_active_page_visuals()
        if hasattr(self, "_theme_timer"):
            self._update_theme_monitoring()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "title_bar"):
            minimized = self.isMinimized()
            if hasattr(self, "wave_view"):
                self.wave_view.set_window_active(not minimized)
            if hasattr(self, "_bg_trim_timer") and not self._closed:
                if minimized:
                    self._bg_trim_timer.start()
                else:
                    self._bg_trim_timer.stop()
                    self.audio_player.set_background_mode(False)
                    self._restore_active_page_visuals()
                    self._update_theme_monitoring()
            self.title_bar.btn_maximize.set_maximized(self.isMaximized())
            self._position_resize_handles()
            self._raise_resize_handles()
            if hasattr(self, "size_grip"):
                self.size_grip.setVisible(not self.isMaximized() and not self.isFullScreen())
            # Some Windows shells restore via ShowWindow rather than SC_RESTORE.
            if (event.oldState() & Qt.WindowState.WindowMinimized and not self.isMinimized()
                    and not self._restoring_window and not self._closed):
                self.setWindowOpacity(0.0)
                QTimer.singleShot(0, self._animate_restored_window)

    def _restore_active_page_visuals(self):
        if hasattr(self, "stack"):
            current = self.stack.currentWidget()
            if current is not None and hasattr(current, "restore_visual_caches"):
                current.restore_visual_caches()

    def _enter_background_mode(self):
        if self._closed or (self.isVisible() and not self.isMinimized()):
            return
        if not load_config().get("aggressive_bg_memory", True):
            return
        if hasattr(self, "_theme_timer"):
            self._theme_timer.stop()
        if hasattr(self, "audio_player"):
            self.audio_player.set_background_mode(True)
        if hasattr(self, "wave_view"):
            self.wave_view.release_visual_caches()
        clear_attic_cache()
        clear_doodles_cache()
        if hasattr(self, "sidebar"):
            self.sidebar.clear_cache()
        if hasattr(self, "content_cat_watermark") and hasattr(self.content_cat_watermark, "release_visual_caches"):
            self.content_cat_watermark.release_visual_caches()
        for page_key in ("search", "artist"):
            page = self._created_pages.get(page_key)
            if page is not None and hasattr(page, "release_visual_caches"):
                page.release_visual_caches()
        if hasattr(self, "main_container"):
            self.main_container._bg_cache = None
            self.main_container._header_strip_cache = None
        if hasattr(self, "cover_loader"):
            self.cover_loader.trim_memory_cache(keep=0)
        trim_process_memory(trim_working_set=True)

    def _stop_window_animations(self):
        self._minimize_pending = False
        for name in ("_min_anim", "_rest_anim"):
            animation = getattr(self, name, None)
            if animation:
                animation.stop()
                animation.deleteLater()
                setattr(self, name, None)

    def _position_overlays(self):
        if self._closed:
            return
        self._sync_hero_header()
        self.title_bar.position_search_overlay()
        area = self.middle_widget
        content_width = max(0, area.width() - self.sidebar.width())
        show_content_cat = self.stack.currentWidget() is self.wave_view and content_width > 660
        if show_content_cat:
            was_visible = self.content_cat_watermark.isVisible()
            self.content_cat_watermark.set_display_width(max(240, min(440, round(content_width * 0.32))))
            self.content_cat_watermark.move(
                max(0, area.width() - self.content_cat_watermark.width()),
                max(0, area.height() - self.content_cat_watermark.height()),
            )
            self.content_cat_watermark.show()
            if not was_visible:
                self.content_cat_watermark.raise_()
        else:
            self.content_cat_watermark.hide()
        width = min(360, max(290, area.width() - self.sidebar.width() - 24))
        self.queue_panel.setGeometry(max(0, area.width() - width - 12), 10, width, max(0, area.height() - 20))
        if self.toast.isVisible():
            width = min(620, max(240, self.main_container.width() - self.sidebar.width() - 32))
            self.toast.setFixedWidth(width)
            height = self.toast.heightForWidth(width)
            self.toast.setFixedHeight(max(40, height if height > 0 else self.toast.sizeHint().height()))
            x = self.sidebar.width() + (self.main_container.width() - self.sidebar.width() - width) // 2
            y = self.player_bar.y() - self.toast.height() - 12
            self.toast.move(max(10, x), max(self.title_bar.height() + 10, y))

    def _sync_hero_header(self):
        if not hasattr(self, "sidebar") or not hasattr(self, "title_bar"):
            return
        content_start = self.sidebar.width()
        is_wave = hasattr(self, "stack") and self.stack.currentWidget() is getattr(self, "wave_view", None)
        scroll_y = 0
        if is_wave and hasattr(self, "wave_view") and hasattr(self.wave_view, "scroll"):
            scroll_y = self.wave_view.scroll.verticalScrollBar().value()
        active = is_wave and scroll_y <= 5
        self.title_bar.set_immersive_mode(active, content_start)
        self.main_container.set_hero_header(active, content_start)

    def _toggle_queue(self):
        if self._closed:
            return
        if self.queue_panel.isVisible():
            self.queue_panel.close_panel()
        else:
            self.title_bar.search_overlay.hide()
            self._position_overlays()
            self.queue_panel.show()
            self.queue_panel.raise_()
            self.queue_panel.setFocus(Qt.FocusReason.ShortcutFocusReason)
            self.player_bar.set_queue_active(True)

    def _show_message(self, text):
        if self._closed or not str(text).strip():
            return
        self.toast.setText(str(text)[:700])
        self.toast.show()
        self.toast.raise_()
        self._position_overlays()
        self._toast_timer.start(4500)

    def _focus_search(self):
        if not self._closed:
            self.title_bar.focus_search()

    def _toggle_lyrics(self):
        if self._closed:
            return
        if self.lyrics_dialog.isVisible():
            self.lyrics_dialog.hide()
            self.player_bar.set_lyrics_active(False)
        else:
            self.lyrics_dialog.show_lyrics()
            self.player_bar.set_lyrics_active(True)

    def _open_quick_auth(self):
        if self._closed:
            return
        if self._quick_auth_dialog:
            self._quick_auth_dialog.show()
            self._quick_auth_dialog.raise_()
            self._quick_auth_dialog.activateWindow()
            return
        if "settings" in self._created_pages:
            self._created_pages["settings"].cancel_auth_verification()
        dialog = YandexLoginDialog(self.ym_backend, self)
        self._quick_auth_dialog = dialog
        dialog.login_successful.connect(lambda token, username: self._on_auth_changed(True, username))

        def finished(result):
            if self._quick_auth_dialog is dialog:
                self._quick_auth_dialog = None
            dialog.deleteLater()

        dialog.finished.connect(finished)
        dialog.open()

    def _start_delayed_health_check(self):
        if not self._closed and self._services_enabled:
            self.health_checker.start()

    def _start_delayed_fb_warmup(self):
        if not self._closed and self._services_enabled and hasattr(self.fb_backend, "warmup_client_id"):
            self.runner.submit(self.fb_backend.warmup_client_id, lane="interactive")

    def _initialize_backend(self):
        if self._closed or self._auth_task is not None:
            return
        if self.ym_backend.is_authorized and self.ym_backend.client:
            self._on_auth_changed(True, self.ym_backend.account_login())
            return
        generation, token = self._auth_generation, self.ym_backend.token
        self._auth_task = self.runner.submit(
            lambda: self.ym_backend.prepare_client(token),
            lambda prepared, g=generation, t=token: self._on_initial_client(g, t, prepared),
            lambda error, g=generation: self._on_initial_auth_error(g),
        )

    def _on_initial_client(self, generation, token, prepared):
        if self._closed or generation != self._auth_generation or token != self.ym_backend.token:
            return
        self._auth_task = None
        self.ym_backend.apply_client(token, prepared)
        self._on_auth_changed(prepared[1], self.ym_backend.account_login())
        if token and not prepared[1]:
            self._show_message("Яндекс не подтвердил вход. Сохранённый токен не изменён; попробуй повторить вход в настройках.")

    def _on_initial_auth_error(self, generation):
        if generation == self._auth_generation and not self._closed:
            self._auth_task = None
            self._show_message("Не удалось проверить Яндекс Музыку. Плеер и локальная медиатека доступны.")

    def _check_initial_auth(self):
        is_auth = bool(self.ym_backend.is_authorized)
        username = self.ym_backend.account_login() if is_auth else ""
        self.title_bar.set_auth_status(is_auth, username)
        if "settings" in self._created_pages:
            self._created_pages["settings"].update_auth_status(is_auth, username)
        self.wave_view.update_auth_state()
        if "stats" in self._created_pages:
            self._created_pages["stats"].update_auth_state()

    def _on_auth_changed(self, is_auth: bool = True, username: str = ""):
        if self._closed:
            return
        self._auth_generation += 1
        if self._auth_task is not None:
            self.runner.cancel(self._auth_task)
        self._auth_task = None
        self._startup_timer.stop()
        if "settings" in self._created_pages:
            self._created_pages["settings"].cancel_auth_verification()
        self._cancel_wave()
        self._check_initial_auth()

    def _on_sc_auth_changed(self, is_auth: bool = True, username: str = ""):
        if self._closed:
            return
        if "favorites" in self._created_pages:
            fav = self._created_pages["favorites"]
            fav.update_auth_state()
            if is_auth:
                fav.load_favorites(force=True)
            else:
                fav._render_local()
        if "stats" in self._created_pages:
            self._created_pages["stats"].update_auth_state()

    def _on_theme_refreshed(self):
        if self._closed:
            return
        self._theme_colors = get_system_theme_colors()
        self._update_theme_monitoring()
        self.main_container.set_theme(self._theme_colors, load_config())
        self.main_container.update()
        self.player_bar.refresh_theme()
        self.title_bar.refresh_theme()
        self.sidebar.refresh_theme()
        self.wave_view.refresh_theme()
        self.content_cat_watermark.update()
        if "settings" in self._created_pages:
            self._created_pages["settings"].update_palette_display(self._theme_colors)
        if self.tray:
            self.tray.refresh_theme()
        self._push_remote_state(force=True)
        self.update()

    def _check_wallpaper_theme(self):
        cfg = load_config()
        if (self._closed or self._theme_task is not None
                or not cfg.get("follow_wallpaper", True)
                or cfg.get("accent_source") != "wallpaper"):
            return
        # A changed wallpaper means PIL extraction (~150 ms). Never do it on
        # the GUI thread; the palette lane delivers the result back.
        self._theme_task = self.runner.submit(
            compute_theme_colors,
            self._on_wallpaper_theme_checked,
            self._on_wallpaper_theme_error,
            lane="palette",
        )

    def _on_wallpaper_theme_checked(self, colors):
        self._theme_task = None
        if self._closed:
            return
        cfg = load_config()
        if cfg.get("accent_source") != "wallpaper" or not cfg.get("follow_wallpaper", True):
            return
        if colors != self._theme_colors:
            apply_application_theme(colors, target=self)
            self._on_theme_refreshed()

    def _on_wallpaper_theme_error(self, error):
        self._theme_task = None
        logger.warning("Проверка обоев не удалась: %s", error)

    def _update_theme_monitoring(self):
        cfg = load_config()
        if (self._services_enabled and not self._closed and cfg.get("follow_wallpaper", True)
                and cfg.get("accent_source") == "wallpaper"):
            if not self._theme_timer.isActive():
                self._theme_timer.start()
        else:
            self._theme_timer.stop()

    def _apply_behavior_settings(self):
        if self._closed:
            return
        cfg = load_config()
        self.audio_player.set_preload_enabled(cfg.get("preload_enabled", True))
        self.wave_view.set_autocontinue(cfg.get("wave_autocontinue", True))
        self.wave_view.cat_mascot.set_animation_enabled(cfg.get("cat_animation_enabled", True))
        smtc_enabled = cfg.get("smtc_enabled", True)
        if smtc_enabled and self.smtc_bridge is None:
            self._init_smtc()
        elif not smtc_enabled and self.smtc_bridge is not None:
            self._shutdown_smtc()
        tooltip = "Свернуть в трей" if cfg.get("minimize_to_tray", True) and self.tray and self.tray.isVisible() else "Свернуть окно"
        self.title_bar.btn_minimize.setToolTip(tooltip)
        self.title_bar.btn_minimize.setAccessibleName(tooltip)
        if self._services_enabled:
            want_autostart = bool(cfg.get("autostart_windows", False))
            if want_autostart != self._autostart_applied:
                ok = set_windows_autostart(want_autostart)
                if ok:
                    self._autostart_applied = want_autostart

    # ------------------------------------------------- mobile remote control

    @staticmethod
    def _serialize_remote_track(t):
        return {
            "id": str(getattr(t, "track_id", "") or ""),
            "title": str(getattr(t, "title", "") or ""),
            "artist": str(getattr(t, "artist", "") or ""),
            "artists": parse_track_artists(t),
            "duration_sec": int(getattr(t, "duration_sec", 0) or 0),
            "source": str(getattr(t, "source", "yandex") or "yandex"),
            "cover_url": str(getattr(t, "cover_url", "") or ""),
            "stream_url": str(getattr(t, "stream_url", "") or ""),
        }

    @staticmethod
    def _track_from_remote_dict(data: dict, extra: Optional[dict] = None) -> UnifiedTrack:
        tid = str(data.get("id") or data.get("track_id") or "").strip()
        return UnifiedTrack(
            track_id=tid,
            title=str(data.get("title") or "Без названия"),
            artist=str(data.get("artist") or ""),
            duration_sec=int(data.get("duration_sec") or 0),
            source=str(data.get("source") or "yandex"),
            cover_url=str(data.get("cover_url") or ""),
            stream_url=str(data.get("stream_url") or ""),
            extra=dict(extra or {}),
        )

    def _remote_search_callback(self, query: str):
        query = (query or "").strip()
        if not query:
            return {"yandex": [], "soundcloud": []}
        from concurrent.futures import ThreadPoolExecutor
        from core.search_ranker import prepare_search_results
        with ThreadPoolExecutor(max_workers=2) as pool:
            ym_fut = pool.submit(lambda: self.ym_backend.search_tracks(query, limit=25) if self.ym_backend else [])
            sc_fut = pool.submit(lambda: self.fb_backend.search_tracks(query, limit=25) if self.fb_backend else [])
            try:
                ym_tracks = ym_fut.result() or []
            except Exception:
                ym_tracks = []
            try:
                fb_tracks = sc_fut.result() or []
            except Exception:
                fb_tracks = []
        results = prepare_search_results(ym_tracks, fb_tracks, query)
        return {
            "yandex": [self._serialize_remote_track(t) for t in results.ym_tracks[:20]],
            "soundcloud": [self._serialize_remote_track(t) for t in results.sc_tracks[:20]],
        }

    def _remote_artist_callback(self, name: str, meta: Optional[dict] = None):
        meta = meta if isinstance(meta, dict) else {}
        backend = ArtistBackend(self.ym_backend, self.fb_backend)
        profile = backend.fetch_artist_profile(
            name,
            preferred_source=meta.get("source", "yandex"),
            ym_artist_id=meta.get("ym_artist_id"),
            sc_user_id=meta.get("sc_user_id"),
        )
        return {
            "name": str(getattr(profile, "name", name) or name),
            "avatar_url": str(getattr(profile, "avatar_url", "") or ""),
            "source": str(getattr(profile, "source", meta.get("source", "yandex")) or "yandex"),
            "genres": list(getattr(profile, "genres", []) or []),
            "albums": [
                {
                    "album_id": str(getattr(a, "album_id", "") or ""),
                    "title": str(getattr(a, "title", "") or ""),
                    "artist": str(getattr(a, "artist", "") or ""),
                    "year": getattr(a, "year", None),
                    "track_count": int(getattr(a, "track_count", 0) or 0),
                    "cover_url": str(getattr(a, "cover_url", "") or ""),
                    "source": str(getattr(a, "source", "yandex") or "yandex"),
                    "permalink_url": str(getattr(a, "permalink_url", "") or ""),
                }
                for a in (getattr(profile, "albums", []) or [])
            ],
            "ym_tracks": [self._serialize_remote_track(t) for t in (getattr(profile, "ym_tracks", []) or [])],
            "sc_tracks": [self._serialize_remote_track(t) for t in (getattr(profile, "sc_tracks", []) or [])],
        }

    def _remote_album_tracks_callback(self, album_id: str, source: str = "yandex"):
        album = ArtistAlbum(album_id=str(album_id), title="", artist="", source=str(source or "yandex"))
        tracks = ArtistBackend(self.ym_backend, self.fb_backend).fetch_album_tracks(album)
        return [self._serialize_remote_track(t) for t in (tracks or [])]

    def _remote_playlists_callback(self):
        return [
            {
                "id": p.get("id"),
                "title": str(p.get("title") or p.get("name") or "Плейлист"),
                "track_count": int(p.get("track_count", 0) or 0),
                "cover_url": str((p.get("track_cover_urls") or [""])[0] or ""),
            }
            for p in self.stats.get_library_playlists()
        ]

    def _remote_cover_bytes_callback(self, url: str):
        return self.cover_loader.get_cached_bytes(url)

    def _push_remote_state(self, *, force: bool = False):
        if self._closed or not hasattr(self, "remote_server"):
            return
        if not force:
            now = time.monotonic()
            if now - self._last_remote_pos_push < 0.5:
                return
            self._last_remote_pos_push = now
        player = self.audio_player
        track = player.current_track
        liked = False
        if track is not None:
            liked = bool(self.stats.is_favorite(str(track.track_id), getattr(track, "source", None)))
        pos_ms = int(player.position() or 0)
        dur_ms = int(player.duration() or 0)
        if dur_ms <= 0 and track is not None:
            dur_ms = int(getattr(track, "duration_sec", 0) or 0) * 1000
        colors = getattr(self, "_theme_colors", None) or get_system_theme_colors()
        full_queue = player.queue or []
        total_q = len(full_queue)
        cur_idx = int(player.current_index)
        win_start = max(0, min(cur_idx - 20, total_q - 80)) if total_q > 80 else 0
        win_end = min(total_q, win_start + 80)
        queue_payload = [
            {
                "id": str(getattr(t, "track_id", "") or ""),
                "title": str(getattr(t, "title", "") or ""),
                "artist": str(getattr(t, "artist", "") or ""),
                "artists": parse_track_artists(t),
                "source": str(getattr(t, "source", "yandex") or "yandex"),
                "cover_url": str(getattr(t, "cover_url", "") or ""),
                "ym_artist_id": str((getattr(t, "extra", None) or {}).get("ym_artist_id", "") or ""),
                "sc_user_id": str((getattr(t, "extra", None) or {}).get("sc_user_id", "") or ""),
            }
            for t in full_queue[win_start:win_end]
        ]
        state = {
            "accent_1": colors.get("accent_1", "#550000"),
            "accent_fg": colors.get("accent_fg", "#e04c4c"),
            "queue_offset": win_start,
            "queue_total": total_q,
            "title": str(getattr(track, "title", "") or "") if track else "",
            "artist": str(getattr(track, "artist", "") or "") if track else "",
            "artists": parse_track_artists(track) if track else [],
            "cover_url": str(getattr(track, "cover_url", "") or "") if track else "",
            "is_playing": bool(player.is_playing),
            "position": round(max(0, pos_ms) / 1000.0, 2),
            "duration": round(max(0, dur_ms) / 1000.0, 2),
            "volume": int(player.get_volume()),
            "is_liked": liked,
            "shuffle": bool(player.shuffle),
            "repeat": bool(player.repeat),
            "queue_index": int(player.current_index),
            "queue": queue_payload,
        }
        self.remote_server.update_state(state)

    def _on_remote_clients_changed(self, count: int):
        if not self._closed and "settings" in self._created_pages:
            self._created_pages["settings"].update_remote_status(
                self.remote_server.is_running,
                self.remote_server.get_access_url() if self.remote_server.is_running else "",
                int(count),
            )

    def _set_remote_enabled(self, enabled: bool, *, notify: bool = True):
        if self._closed:
            return
        enabled = bool(enabled)
        if enabled:
            if not self.remote_server.is_running:
                ok, err = self.remote_server.start()
                if not ok:
                    update_config(remote_enabled=False)
                    if "settings" in self._created_pages:
                        self._created_pages["settings"].update_remote_status(False, "", 0)
                    if notify:
                        self._show_message(f"Не удалось запустить пульт: {err}")
                    return
            update_config(
                remote_enabled=True,
                remote_token=self.remote_server.get_token(),
                remote_pin=self.remote_server.get_pin(),
            )
            self._push_remote_state(force=True)
            if notify:
                self._show_message(f"Веб-пульт запущен: {self.remote_server.get_access_url()}")
        else:
            self.remote_server.stop()
            update_config(remote_enabled=False)
            if notify:
                self._show_message("Веб-пульт остановлен.")
        if "settings" in self._created_pages:
            self._created_pages["settings"].update_remote_status(
                self.remote_server.is_running,
                self.remote_server.get_access_url() if self.remote_server.is_running else "",
                self.remote_server.client_count(),
            )
        if self._remote_dialog is not None:
            self._remote_dialog.sync_from_server()

    def _open_remote_dialog(self):
        if self._closed:
            return
        if self._remote_dialog is not None:
            self._remote_dialog.sync_from_server()
            self._remote_dialog.show()
            self._remote_dialog.raise_()
            self._remote_dialog.activateWindow()
            return
        dialog = RemoteDialog(self.remote_server, self)
        self._remote_dialog = dialog
        dialog.enabled_toggled.connect(self._set_remote_enabled)
        dialog.credentials_regenerated.connect(
            lambda token, pin: update_config(remote_token=token, remote_pin=pin)
        )

        def finished(_result):
            if self._remote_dialog is dialog:
                self._remote_dialog = None
            dialog.deleteLater()

        dialog.finished.connect(finished)
        dialog.show()

    def _handle_remote_command(self, action: str, payload: dict):
        if self._closed:
            return
        player = self.audio_player
        payload = payload if isinstance(payload, dict) else {}
        if action == "play_pause":
            player.toggle_play_pause()
        elif action == "next":
            player.next_track()
        elif action == "prev":
            player.prev_track()
        elif action == "seek":
            if "position_ms" in payload:
                target_ms = int(float(payload["position_ms"]))
            else:
                target_ms = int(float(payload.get("position", 0)) * 1000)
            player.seek(max(0, target_ms))
        elif action == "volume":
            vol = max(0, min(100, int(round(float(payload.get("volume", player.get_volume()))))))
            player.set_volume(vol)
            update_config(volume=vol)
        elif action == "toggle_like":
            track = player.current_track
            if track is not None:
                if self.stats.is_favorite(str(track.track_id), getattr(track, "source", None)):
                    self.stats.remove_favorite(str(track.track_id), source=getattr(track, "source", None))
                    self.wave_view.set_cat_liked(False, animate=False)
                else:
                    self.stats.add_favorite(track)
                    self.wave_view.set_cat_liked(True, animate=False)
        elif action == "toggle_shuffle":
            player.toggle_shuffle()
        elif action == "toggle_repeat":
            player.toggle_repeat()
        elif action == "play_queue_index":
            idx = int(payload.get("index", -1))
            if 0 <= idx < len(player.queue):
                player.play_track_at(idx)
        elif action == "remove_queue_index":
            idx = int(payload.get("index", -1))
            if 0 <= idx < len(player.queue):
                player.remove_from_queue(idx)
        elif action == "clear_upcoming":
            player.clear_upcoming()
            self._cancel_wave()
        elif action == "start_wave":
            self.wave_view.start_wave()
        elif action == "play_playlist":
            raw_pid = payload.get("id")
            if raw_pid is not None:
                pid = int(raw_pid)
                tracks = self.stats.get_favorites() if pid == FAVORITES_PLAYLIST_ID else self.stats.get_playlist_tracks(pid)
                if tracks:
                    self._cancel_wave()
                    self.player_bar.set_shuffle_visible(True)
                    player.set_queue(tracks, 0)
        elif action == "play_search_result":
            data = payload.get("track") if isinstance(payload.get("track"), dict) else payload
            tid = str(data.get("id") or data.get("track_id") or "").strip()
            if tid:
                track = self._track_from_remote_dict(data)
                self._cancel_wave()
                self.player_bar.set_shuffle_visible(True)
                player.set_queue([track], 0)
        elif action == "play_artist":
            artist_name = str(payload.get("name") or "").strip()
            source = str(payload.get("source") or "yandex").strip().lower()
            meta = {"source": source}
            if payload.get("ym_artist_id") is not None:
                meta["ym_artist_id"] = payload.get("ym_artist_id")
            if payload.get("sc_user_id") is not None:
                meta["sc_user_id"] = payload.get("sc_user_id")
            raw_tracks = payload.get("tracks") if isinstance(payload.get("tracks"), list) else []
            tracks = [
                self._track_from_remote_dict(d, extra={"artist_wave": {"name": artist_name, "meta": meta}})
                for d in raw_tracks
                if isinstance(d, dict) and str(d.get("id") or d.get("track_id") or "").strip()
            ]
            if tracks:
                self._cancel_wave()
                self.player_bar.set_shuffle_visible(True)
                if payload.get("shuffle"):
                    import random
                    random.shuffle(tracks)
                player.set_queue(tracks, 0)
        elif action == "play_artist_track":
            artist_name = str(payload.get("name") or "").strip()
            source = str(payload.get("source") or "yandex").strip().lower()
            meta = {"source": source}
            if payload.get("ym_artist_id") is not None:
                meta["ym_artist_id"] = payload.get("ym_artist_id")
            if payload.get("sc_user_id") is not None:
                meta["sc_user_id"] = payload.get("sc_user_id")
            raw_tracks = payload.get("tracks") if isinstance(payload.get("tracks"), list) else []
            extra = {"artist_wave": {"name": artist_name, "meta": meta}}
            tracks = [
                self._track_from_remote_dict(d, extra=extra)
                for d in raw_tracks
                if isinstance(d, dict) and str(d.get("id") or d.get("track_id") or "").strip()
            ]
            idx = int(payload.get("index", 0) or 0)
            if tracks:
                idx = max(0, min(idx, len(tracks) - 1))
                self._cancel_wave()
                self.player_bar.set_shuffle_visible(True)
                player.set_queue(tracks, idx)
            elif isinstance(payload.get("track"), dict):
                track = self._track_from_remote_dict(payload["track"], extra=extra)
                if track.track_id:
                    self._cancel_wave()
                    self.player_bar.set_shuffle_visible(True)
                    player.set_queue([track], 0)
        elif action == "play_album_track":
            raw_tracks = payload.get("tracks") if isinstance(payload.get("tracks"), list) else []
            tracks = [
                self._track_from_remote_dict(d)
                for d in raw_tracks
                if isinstance(d, dict) and str(d.get("id") or d.get("track_id") or "").strip()
            ]
            idx = int(payload.get("index", 0) or 0)
            if tracks:
                idx = max(0, min(idx, len(tracks) - 1))
                self._cancel_wave()
                self.player_bar.set_shuffle_visible(True)
                player.set_queue(tracks, idx)
            elif isinstance(payload.get("track"), dict):
                track = self._track_from_remote_dict(payload["track"])
                if track.track_id:
                    self._cancel_wave()
                    self.player_bar.set_shuffle_visible(True)
                    player.set_queue([track], 0)
        self._push_remote_state(force=True)

    # ------------------------------------------------- auto-updater

    def _check_for_updates(self, *, silent: bool = False):
        if self._closed or self._update_task is not None:
            return
        if not silent:
            self._last_update_status = "Проверяем обновления…"
            if "settings" in self._created_pages:
                self._created_pages["settings"].update_version_status(self._last_update_status)
        proxy = load_config().get("proxy", "")
        self._update_task = self.runner.submit(
            lambda: check_for_update(current_version=APP_VERSION, proxy=proxy),
            lambda info, s=silent: self._on_update_checked(info, silent=s),
            lambda error, s=silent: self._on_update_check_error(error, silent=s),
            lane="interactive",
        )

    def _on_update_checked(self, info, *, silent: bool = False):
        self._update_task = None
        if self._closed:
            return
        if getattr(info, "error", ""):
            if not silent:
                self._last_update_status = f"Не удалось проверить обновления: {info.error}"
                if "settings" in self._created_pages:
                    self._created_pages["settings"].update_version_status(self._last_update_status)
                self._show_message(self._last_update_status)
            return
        if getattr(info, "has_update", False):
            skipped = str(load_config().get("skipped_update_version", "") or "")
            if silent and info.latest_version == skipped:
                return
            self._last_update_status = f"Доступна новая версия: {info.latest_version}"
            if "settings" in self._created_pages:
                self._created_pages["settings"].update_version_status(self._last_update_status)
            if silent:
                self._show_message(f"Доступна новая версия SeventeenthCAT {info.latest_version}!")
            self._open_update_dialog(info)
        else:
            self._last_update_status = f"Установлена актуальная версия ({APP_VERSION})."
            if "settings" in self._created_pages:
                self._created_pages["settings"].update_version_status(self._last_update_status)
            if not silent:
                self._show_message(f"У тебя установлена последняя версия ({APP_VERSION}).")

    def _on_update_check_error(self, error, *, silent: bool = False):
        self._update_task = None
        if self._closed or silent:
            return
        self._last_update_status = f"Ошибка проверки обновлений: {error}"
        if "settings" in self._created_pages:
            self._created_pages["settings"].update_version_status(self._last_update_status)
        self._show_message(self._last_update_status)

    def _open_update_dialog(self, info):
        if self._closed:
            return
        if self._update_dialog is not None:
            self._update_dialog.show()
            self._update_dialog.raise_()
            self._update_dialog.activateWindow()
            return
        dialog = UpdateDialog(info, proxy=load_config().get("proxy", ""), parent=self)
        self._update_dialog = dialog
        dialog.skip_version_requested.connect(
            lambda ver: update_config(skipped_update_version=str(ver or ""))
        )
        dialog.install_ready_to_quit.connect(self.force_exit)

        def finished(_result):
            if self._update_dialog is dialog:
                self._update_dialog = None
            dialog.deleteLater()

        dialog.finished.connect(finished)
        dialog.show()

    # ------------------------------------------------- system media controls

    def _init_smtc(self):
        """Show the current track in the Windows media overlay (SMTC)."""
        if self._closed or self.smtc_bridge is not None or not SMTCBridge.is_supported():
            return
        bridge = SMTCBridge(self)
        bridge.start(int(self.winId()))
        if not bridge.active:
            return
        bridge.play_requested.connect(self._smtc_play)
        bridge.pause_requested.connect(self._smtc_pause)
        bridge.stop_requested.connect(lambda: self.audio_player.stop())
        bridge.next_requested.connect(self.audio_player.next_track)
        bridge.prev_requested.connect(self.audio_player.prev_track)
        bridge.seek_requested.connect(self.audio_player.seek)
        self.audio_player.track_changed.connect(self._smtc_track_changed)
        self.audio_player.state_changed.connect(self._smtc_state_changed)
        self.audio_player.position_changed.connect(self._smtc_position_changed)
        self.audio_player.duration_changed.connect(self._smtc_duration_changed)
        self.smtc_bridge = bridge
        if self.audio_player.current_track is not None:
            self._smtc_track_changed(self.audio_player.current_track)

    def _shutdown_smtc(self):
        bridge = self.smtc_bridge
        if bridge is None:
            return
        self.smtc_bridge = None
        for signal, handler in ((self.audio_player.track_changed, self._smtc_track_changed),
                                (self.audio_player.state_changed, self._smtc_state_changed),
                                (self.audio_player.position_changed, self._smtc_position_changed),
                                (self.audio_player.duration_changed, self._smtc_duration_changed)):
            try:
                signal.disconnect(handler)
            except TypeError:
                logger.debug("Ignored exception in %s", "_shutdown_smtc", exc_info=True)
        bridge.shutdown()

    def _smtc_track_changed(self, track):
        bridge = self.smtc_bridge
        if bridge is None or self._closed:
            return
        track_title = getattr(track, "title", "") or "Неизвестный трек"
        artist = getattr(track, "artist", "") or ""
        cover = getattr(track, "cover_url", "") or ""
        duration_ms = self._smtc_duration_ms or int(getattr(track, "duration_sec", 0) or 0) * 1000
        bridge.set_track(track_title, artist, cover, duration_ms)

    def _smtc_state_changed(self, playing):
        if self.smtc_bridge is not None:
            self.smtc_bridge.set_state(playing, self._smtc_position_ms, self._smtc_duration_ms)

    def _smtc_position_changed(self, position_ms):
        self._smtc_position_ms = max(0, int(position_ms or 0))
        bridge = self.smtc_bridge
        # Timeline updates are throttled: Windows extrapolates the seek bar
        # position between updates while playing.
        if bridge is None or not self.audio_player.is_playing:
            return
        now = time.monotonic()
        if now - self._smtc_last_position_update < 2.5:
            return
        self._smtc_last_position_update = now
        bridge.set_position(self._smtc_position_ms, self._smtc_duration_ms)

    def _smtc_duration_changed(self, duration_ms):
        self._smtc_duration_ms = max(0, int(duration_ms or 0))
        bridge = self.smtc_bridge
        current = self.audio_player.current_track
        if bridge is not None and current is not None:
            bridge.set_track(getattr(current, "title", "") or "Неизвестный трек",
                             getattr(current, "artist", "") or "",
                             getattr(current, "cover_url", "") or "",
                             self._smtc_duration_ms)

    def _smtc_play(self):
        player = self.audio_player
        if not player.is_playing:
            player.toggle_play_pause()

    def _smtc_pause(self):
        if self.audio_player.is_playing:
            self.audio_player.toggle_play_pause()

    def _on_health_updated(self, report: dict):
        if not self._closed:
            self._last_health_report = report
            self.title_bar.update_health(report)
            if "settings" in self._created_pages:
                self._created_pages["settings"].update_health_display(report)

    def _remember_library_state(self, *args):
        if self._closed or self._showing_entry or not self._nav_history:
            return
        entry = self._nav_history[self._nav_index]
        if entry["page"] == "stats" and "stats" in self._created_pages:
            sv = self._created_pages["stats"]
            entry["playlist_id"] = (sv.current_playlist_id
                                    if sv.is_playlist_mode else None)
            entry["tab"] = sv.current_view_name()
            self._sync_sidebar_selection()

    def _sync_sidebar_selection(self):
        entry = self._nav_history[self._nav_index]
        if "stats" in self._created_pages:
            sv = self._created_pages["stats"]
            playlist_id = (sv.current_playlist_id
                           if entry["page"] == "stats" and sv.is_playlist_mode else None)
            tab_name = sv.current_view_name()
        else:
            playlist_id = entry.get("playlist_id") if entry["page"] == "stats" else None
            tab_name = entry.get("tab") or "history"
        self.sidebar.set_current_page(entry["page"], playlist_id, tab_name)

    def _remember_current_entry(self):
        self._remember_library_state()
        if self._nav_history[self._nav_index]["page"] == "search" and "search" in self._created_pages:
            self._nav_history[self._nav_index]["query"] = self._created_pages["search"].query or None

    def navigate(self, page_name, *, query=None, playlist_id=None, tab=None):
        if self._closed:
            return
        if page_name == "tracks":
            page_name, tab = "stats", "tracks"
        elif page_name in self._stats_tab_names:
            page_name, tab = "stats", page_name
        page_name = {"home": "wave", "library": "stats"}.get(page_name, page_name)
        if page_name not in self._page_names:
            return
        self._remember_current_entry()
        current = self._nav_history[self._nav_index]
        entry = {"page": page_name, "query": None, "playlist_id": None, "tab": None}
        if page_name == "search":
            existing_query = self._created_pages["search"].query if "search" in self._created_pages else ""
            entry["query"] = query.strip() if query is not None else (existing_query or load_config().get("last_search") or None)
        elif page_name == "stats":
            entry["playlist_id"] = playlist_id
            default_tab = (
                self._stats_tab_names[self._created_pages["stats"].tabs.currentIndex()]
                if "stats" in self._created_pages else "history"
            )
            entry["tab"] = ("playlists" if playlist_id is not None else
                            tab if tab in self._stats_tab_names else default_tab)
        if entry != current:
            self._nav_history = self._nav_history[:self._nav_index + 1]
            self._nav_history.append(entry)
            # Keep history bounded in long listening sessions.
            self._nav_history = self._nav_history[-100:]
            self._nav_index = len(self._nav_history) - 1
        self._show_navigation_entry(entry, repeat_search=query is not None)

    def _show_navigation_entry(self, entry, *, repeat_search=False):
        self._showing_entry = True
        try:
            page_name = entry["page"]
            self.title_bar.search_overlay.hide()
            self.sidebar.set_current_page(page_name)
            page = self._ensure_page(page_name)
            self.stack.setCurrentWidget(page)
            self._sync_hero_header()
            if page_name == "wave":
                self.wave_view.update_auth_state()
            elif page_name == "favorites":
                page.load_favorites()
            elif page_name == "search":
                query = entry["query"] or ""
                self.title_bar.search_input.setText(query)
                self.title_bar.search_overlay.hide()
                if query and (repeat_search or query != page.query):
                    page.start_search(query, remember=repeat_search)
                elif not query:
                    page.show_recent_tracks()
            elif page_name == "stats":
                if entry["playlist_id"] is not None:
                    page.select_playlist(entry["playlist_id"])
                else:
                    page.show_tab(entry["tab"] or "history")
            elif page_name == "artist":
                page.open_artist(entry.get("artist", ""), entry.get("meta") or {})
            elif page_name == "settings":
                page.update_auth_status(self.ym_backend.is_authorized, self.ym_backend.account_login())
        finally:
            self._showing_entry = False
        self._sync_sidebar_selection()
        self._remember_library_state()
        self.title_bar.set_navigation_state(self._nav_index > 0, self._nav_index < len(self._nav_history) - 1)
        self._schedule_overlay_layout()

    def _on_nav_back(self):
        if not self._closed and self._nav_index > 0:
            self._remember_current_entry()
            self._nav_index -= 1
            self._show_navigation_entry(self._nav_history[self._nav_index])

    def _on_nav_forward(self):
        if not self._closed and self._nav_index < len(self._nav_history) - 1:
            self._remember_current_entry()
            self._nav_index += 1
            self._show_navigation_entry(self._nav_history[self._nav_index])

    def _on_search_requested(self, query):
        if query.strip():
            update_config(last_search=query.strip())
            self.navigate("search", query=query)

    def _on_titlebar_menu_action(self, action: str):
        if action == "login":
            self._open_quick_auth()
        elif action == "remote":
            self._open_remote_dialog()
        elif action == "check_updates":
            self._check_for_updates(silent=False)
        elif action in self._page_names:
            self.navigate(action)
        elif action == "exit":
            self.force_exit()

    def _create_playlist_prompt(self):
        if self._closed:
            return
        name, ok = QInputDialog.getText(self, "Создать плейлист", "Введите название нового плейлиста:")
        if ok and name.strip():
            playlist_id = StatsManager.get_instance().create_playlist(name.strip()[:160])
            self.navigate("stats", playlist_id=playlist_id)
            self._show_message(f"Плейлист «{name.strip()[:160]}» создан. Добавляй треки через меню ⋯.")

    def _open_playlist_by_id(self, playlist_id: int):
        if playlist_id == FAVORITES_PLAYLIST_ID:
            self.navigate("favorites")
        else:
            self.navigate("stats", playlist_id=playlist_id)

    def _on_page_changed(self, page_name: str):
        self.navigate(page_name)

    def _on_wave_tracks(self, tracks, start_index):
        if self._closed or not tracks:
            return
        self.player_bar.set_shuffle_visible(False)
        self.audio_player.set_shuffle(False)
        self.audio_player.set_queue(tracks, start_index)

    def _cancel_wave(self):
        self.wave_view.cancel_wave()
        self.player_bar.set_shuffle_visible(True)

    def _on_search_tracks(self, tracks, start_index):
        if self._closed or not tracks:
            return
        self.title_bar.search_overlay.hide()
        self.title_bar.search_input.clearFocus()
        self.stack.setFocus(Qt.FocusReason.OtherFocusReason)
        self._cancel_wave()
        self.player_bar.set_shuffle_visible(True)
        self.audio_player.set_queue(tracks, start_index)

    def _on_favorites_tracks(self, tracks, start_index):
        self._on_search_tracks(tracks, start_index)

    def _on_stats_tracks(self, tracks, start_index):
        self._on_search_tracks(tracks, start_index)

    def open_artist_page(self, artist_name: str, meta: Optional[dict] = None):
        if self._closed:
            return
        name = (artist_name or "").strip()
        if not name:
            return
        self._remember_current_entry()
        current = self._nav_history[self._nav_index]
        entry = {"page": "artist", "artist": name, "meta": dict(meta or {})}
        if entry != current:
            self._nav_history = self._nav_history[:self._nav_index + 1]
            self._nav_history.append(entry)
            self._nav_history = self._nav_history[-100:]
            self._nav_index = len(self._nav_history) - 1
        self._show_navigation_entry(entry)

    def closeEvent(self, event):
        # Close button / Alt+F4 fully exits the application
        self.force_exit()
        event.accept()

    def force_exit(self):
        self.shutdown()
        self.hide()
        QApplication.instance().quit()

    def shutdown(self):
        """Idempotent close: stop delivery/timers before releasing background work."""
        if self._closed:
            return
        self._closed = True
        self._auth_generation += 1
        if self._auth_task is not None:
            self.runner.cancel(self._auth_task)
        self._auth_task = None
        if self._theme_task is not None:
            self.runner.cancel(self._theme_task)
            self._theme_task = None
        if self._update_task is not None:
            self.runner.cancel(self._update_task)
            self._update_task = None
        for timer in (self._startup_timer, self._health_delay_timer, self._fb_warmup_timer,
                      self._update_delay_timer, self._bg_trim_timer,
                      self._theme_timer, self._layout_timer, self._toast_timer):
            timer.stop()
        self._stop_window_animations()
        QApplication.instance().removeEventFilter(self._playback_keys)
        for shortcut in self._shortcuts:
            shortcut.setEnabled(False)
        if self._single_instance_server:
            self._single_instance_server.close()
        update_config(volume=self.audio_player.get_volume())
        self._shutdown_smtc()
        if hasattr(self, "remote_server"):
            self.remote_server.stop()
        if self._quick_auth_dialog:
            self._quick_auth_dialog.shutdown()
        if self._remote_dialog is not None:
            self._remote_dialog.close()
        if self._update_dialog is not None:
            self._update_dialog.close()
        components = [self.health_checker, *self._created_pages.values()]
        if self._lyrics_dialog is not None:
            components.append(self._lyrics_dialog)
        components.extend((
            self.queue_panel, self.sidebar, self.title_bar, self.audio_player,
            self.ym_backend, self.fb_backend, self.cover_loader, self.runner,
        ))
        for component in components:
            component.shutdown()
        if self.tray:
            self.tray.shutdown()
        self.toast.hide()


def check_already_running() -> bool:
    """Fast check if another instance of SeventeethCAT is already running. If so, activates it and returns True."""
    socket = QLocalSocket()
    socket.connectToServer(SINGLE_INSTANCE_SERVER)
    if socket.waitForConnected(300):
        socket.write(b"SHOW\n")
        socket.waitForBytesWritten(300)
        socket.disconnectFromServer()
        print("SeventeethCAT is already running. Activating existing instance and exiting.")
        return True
    return False

def start_single_instance_server(window: MainWindow) -> Optional[QLocalServer]:
    """Starts listening on local server for second-instance activation signals."""
    server = QLocalServer(window)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    if not server.listen(SINGLE_INSTANCE_SERVER):
        return None

    def on_connection():
        while server.hasPendingConnections():
            sock = server.nextPendingConnection()
            sock.setParent(server)
            buffer = bytearray()
            deadline = QTimer(sock)
            deadline.setSingleShot(True)
            deadline.timeout.connect(sock.abort)
            sock.disconnected.connect(sock.deleteLater)

            def read_command(socket=sock, received=buffer, timer=deadline):
                received.extend(bytes(socket.readAll()))
                if len(received) > 1024:
                    socket.abort()
                elif b"\n" in received:
                    timer.stop()
                    if bytes(received).split(b"\n", 1)[0] == b"SHOW" and not window._closed:
                        window.animated_restore()
                    socket.disconnectFromServer()

            sock.readyRead.connect(read_command)
            deadline.start(1500)
            read_command()

    server.newConnection.connect(on_connection)
    return server


def main():
    log_path = setup_logging()
    logger.info("Запуск SeventeenthCAT; лог: %s", log_path)
    app = QApplication(sys.argv)
    app.setApplicationName("SeventeenthCAT")

    # Fast Single Instance check: exit immediately without loading fonts, backends or UI
    if check_already_running():
        sys.exit(0)

    # Use one deliberate hover delay across the app; wheel feedback is immediate.
    fast_tooltips = FastToolTipFilter(delay_ms=650, parent=app)
    app.installEventFilter(fast_tooltips)

    # Register unmodified Ndot 55. Missing Cyrillic uses Qt's system fallback.
    font_path = Path(__file__).resolve().parent / "assets" / "Ndot-55.otf"
    if font_path.exists():
        fid = QFontDatabase.addApplicationFont(str(font_path))
        if fid != -1:
            families = QFontDatabase.applicationFontFamilies(fid)
            print(f"Loaded font families: {families}")

    app.setQuitOnLastWindowClosed(False)  # Minimizing into the tray keeps audio alive.
    apply_application_theme()

    # Set application icon
    app_icon = get_app_icon()
    app.setWindowIcon(app_icon)

    window = MainWindow()

    # Single instance server
    server = start_single_instance_server(window)
    if server is None and check_already_running():
        window.shutdown()
        return
    window._single_instance_server = server
    app.aboutToQuit.connect(window.shutdown)

    start_minimized_arg = "--minimized" in sys.argv
    start_minimized = (
        (start_minimized_arg or bool(load_config().get("start_minimized", False)))
        and QSystemTrayIcon.isSystemTrayAvailable()
    )
    if start_minimized:
        window._enter_background_mode()
    else:
        window.show()
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
