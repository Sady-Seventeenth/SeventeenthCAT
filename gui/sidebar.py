from PyQt6.QtCore import Qt, QSize, QRectF, QTimer, QPropertyAnimation, QEasingCurve, pyqtProperty, pyqtSignal
from PyQt6.QtGui import QPainter, QPixmap
from PyQt6.QtWidgets import QFrame, QWidget, QLabel, QPushButton, QVBoxLayout, QHBoxLayout, QSizePolicy

from core.config import load_config, update_config
from core.stats_manager import StatsManager, FAVORITES_PLAYLIST_ID
from core.theme_manager import get_system_theme_colors
from .components import icon_button, ElidingLabel, SmoothScrollArea
from .doodles import draw_ambient_doodles, draw_pixel_textured_backdrop
from .mascot import DoodleWidget, draw_background_stars
from .playlist_cover import PlaylistCoverWidget
from .icons import (
    render_menu_icon, render_home_icon, render_library_icon,
    render_plus_icon, render_favorite_box_icon, render_playlist_icon,
)


class Sidebar(QFrame):
    page_changed = pyqtSignal(str)
    create_playlist_requested = pyqtSignal()
    playlist_requested = pyqtSignal(int)
    collapsed_changed = pyqtSignal(bool)
    EXPANDED_WIDTH = 184
    COLLAPSED_WIDTH = 54

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(self.EXPANDED_WIDTH)
        self.is_collapsed = False
        self.current_page = "wave"
        self.current_playlist_id = None
        self.current_library_tab = "history"
        self.stats = StatsManager.get_instance()
        self._colors = get_system_theme_colors()
        self._doodles_enabled = bool(load_config().get("background_doodles", True))
        self._stars_cache = None
        self._stars_key = None
        self._playlist_buttons = {}
        self._playlists_timer = QTimer(self)
        self._playlists_timer.setSingleShot(True)
        self._playlists_timer.timeout.connect(self.refresh_playlists)
        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(6, 8, 6, 0)
        self.main_layout.setSpacing(4)
        top_row = QHBoxLayout()
        top_row.setContentsMargins(2, 0, 2, 3)
        self.btn_collapse = icon_button(render_menu_icon(), "Свернуть боковую панель", 34)
        self.btn_collapse.clicked.connect(self.toggle_collapse)
        top_row.addWidget(self.btn_collapse)
        self.section_label = QLabel("Музыка")
        self.section_label.setObjectName("MutedLabel")
        self.section_label.setWordWrap(False)
        self.section_label.setMinimumWidth(0)
        self.section_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        top_row.addWidget(self.section_label, 1)
        self.main_layout.addLayout(top_row)
        self._buttons = {}
        self._renderers = {}
        self.btn_wave = self._nav("wave", "Главная", render_home_icon, "Главная · моя волна")
        self.btn_stats = self._nav("stats", "Медиатека", render_library_icon,
                                   "Медиатека: история, топ треков, артисты и плейлисты")
        divider = QFrame()
        divider.setObjectName("Divider")
        divider.setFixedHeight(1)
        self.main_layout.addWidget(divider)
        self.btn_favorites = self._nav("favorites", "Любимые треки", render_favorite_box_icon, "Открыть встроенный плейлист «Любимые треки»")
        self.btn_create_playlist = self._nav(None, "Создать плейлист", render_plus_icon, "Создать настоящий локальный плейлист")
        self.btn_create_playlist.setFixedHeight(36)
        self.btn_create_playlist.clicked.connect(self.create_playlist_requested.emit)
        self.playlists_scroll = SmoothScrollArea()
        self.playlists_scroll.setWidgetResizable(True)
        self.playlists_scroll.setMinimumHeight(0)
        self.playlists_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.playlists_content = QWidget()
        self.playlists_layout = QVBoxLayout(self.playlists_content)
        self.playlists_layout.setContentsMargins(0, 0, 0, 0)
        self.playlists_layout.setSpacing(4)
        self.playlists_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.playlists_scroll.setWidget(self.playlists_content)
        self.main_layout.addWidget(self.playlists_scroll, 1)
        self.cat_watermark_lbl = DoodleWidget("sidebar")
        self.main_layout.addWidget(
            self.cat_watermark_lbl,
            alignment=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom,
        )
        self._width_animation = QPropertyAnimation(self, b"sidebarWidth", self)
        self._width_animation.setDuration(220)
        self._width_animation.setEasingCurve(QEasingCurve.Type.OutQuad)
        self._width_animation.finished.connect(self._on_width_animation_finished)
        self.set_collapsed(bool(load_config().get("sidebar_collapsed", False)), animate=False, persist=False)
        self.set_current_page("wave")
        self.stats.playlists_changed.connect(lambda: self._playlists_timer.start(0))
        self.refresh_playlists()

    def _nav(self, page, text, renderer, tooltip):
        button = QPushButton(text)
        button.setObjectName("NavButton")
        button.setIcon(renderer(size=18))
        button.setIconSize(QSize(18, 18))
        button.setFixedHeight(36)
        button.setToolTip(tooltip)
        button.setAccessibleName(tooltip)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setProperty("fullText", text)
        if page:
            button.setCheckable(True)
            button.clicked.connect(lambda checked=False, target=page: self._set_page(target))
            self._buttons[page] = button
            self._renderers[page] = renderer
        self.main_layout.addWidget(button)
        return button

    @pyqtProperty(int)
    def sidebarWidth(self):
        return self.width()

    @sidebarWidth.setter
    def sidebarWidth(self, width):
        self.setFixedWidth(width)

    def toggle_collapse(self):
        self.set_collapsed(not self.is_collapsed)

    def _apply_collapsed_visuals(self, collapse):
        self.section_label.setVisible(not collapse)
        self.cat_watermark_lbl.setVisible(not collapse)

    def _on_width_animation_finished(self):
        window = self.window()
        if hasattr(window, "wave_view"):
            if hasattr(window.wave_view, "set_external_render_suspended"):
                window.wave_view.set_external_render_suspended("sidebar", False)
            elif hasattr(window.wave_view, "cat_mascot"):
                window.wave_view.cat_mascot.set_render_suspended(False)
                window.wave_view.visualizer.set_render_suspended(False)
        self._apply_collapsed_visuals(self.is_collapsed)
        if getattr(self, "_persist_on_animation", True):
            update_config(sidebar_collapsed=self.is_collapsed)
        self.collapsed_changed.emit(self.is_collapsed)

    def set_collapsed(self, collapse, animate=True, persist=True):
        self.is_collapsed = bool(collapse)
        self._persist_on_animation = bool(persist)
        target = self.COLLAPSED_WIDTH if collapse else self.EXPANDED_WIDTH
        self._width_animation.stop()
        self.btn_collapse.setToolTip("Развернуть боковое меню" if collapse else "Свернуть боковое меню")
        self.btn_collapse.setAccessibleName(self.btn_collapse.toolTip())
        if animate:
            window = self.window()
            if hasattr(window, "wave_view"):
                if hasattr(window.wave_view, "set_external_render_suspended"):
                    window.wave_view.set_external_render_suspended("sidebar", True)
                elif hasattr(window.wave_view, "cat_mascot"):
                    window.wave_view.cat_mascot.set_render_suspended(True)
                    window.wave_view.visualizer.set_render_suspended(True)
            if not collapse:
                self._apply_collapsed_visuals(False)
            self._width_animation.setStartValue(self.width())
            self._width_animation.setEndValue(target)
            self._width_animation.start()
        else:
            self.setFixedWidth(target)
            self._apply_collapsed_visuals(collapse)
            if persist:
                update_config(sidebar_collapsed=bool(collapse))
            self.collapsed_changed.emit(bool(collapse))

    def set_current_page(self, page, playlist_id=None, tab="history"):
        self.current_page = page
        self.current_playlist_id = playlist_id
        self.current_library_tab = tab
        colors = self._colors
        collection = playlist_id if page == "stats" and tab == "playlists" else None
        for name, button in self._buttons.items():
            active = (collection == FAVORITES_PLAYLIST_ID if name == "favorites" and page == "stats" else name == page)
            if name == "stats" and collection is not None:
                active = False
            button.setChecked(active)
            button.setIcon(self._renderers[name](color=colors["accent_1"] if active else colors["muted"], size=18))
        for pid, (button, icon, label) in self._playlist_buttons.items():
            active = pid == collection
            button.setChecked(active)
            if isinstance(icon, QLabel):
                icon.setPixmap(render_playlist_icon(color=colors["accent_1"] if active else colors["muted"], size=18).pixmap(18, 18))

    def _set_page(self, page):
        self.set_current_page(page)
        self.page_changed.emit(page)

    def refresh_playlists(self):
        position = self.playlists_scroll.verticalScrollBar().value()
        while self.playlists_layout.count():
            item = self.playlists_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._playlist_buttons.clear()
        for playlist in self.stats.get_playlists():
            button = QPushButton()
            button.setObjectName("NavButton")
            button.setFixedHeight(36)
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setAccessibleName(f"Открыть плейлист: {playlist['title']}")
            button.setToolTip(f"{playlist['title']} · {playlist['track_count']} треков")
            button.setProperty("playlist", True)
            row = QHBoxLayout(button)
            row.setContentsMargins(12, 0, 8, 0)
            row.setSpacing(6)
            cover_path = playlist.get("cover_path") or ""
            cover_urls = playlist.get("cover_urls") or []
            cover_pool = playlist.get("cover_pool") or []
            if cover_path or cover_urls:
                icon = PlaylistCoverWidget(
                    mode="default",
                    custom_path=cover_path,
                    cover_urls=cover_urls,
                    cover_pool=cover_pool,
                    radius=4,
                    fixed_size=20,
                    editable=False,
                )
            else:
                icon = QLabel()
                icon.setFixedSize(18, 18)
                icon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            row.addWidget(icon)
            label = ElidingLabel(playlist["title"])
            label.setObjectName("NavButtonLabel")
            row.addWidget(label, 1)
            button.clicked.connect(lambda checked=False, pid=playlist["id"]: self.playlist_requested.emit(pid))
            self.playlists_layout.addWidget(button)
            self._playlist_buttons[playlist["id"]] = (button, icon, label)
        self.set_current_page(self.current_page, self.current_playlist_id, self.current_library_tab)
        self.playlists_scroll.verticalScrollBar().setValue(position)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.width() <= 0 or self.height() <= 0:
            return
        dpr = self.devicePixelRatioF()
        signature = (self.width(), self.height(), dpr, self._doodles_enabled,
                     tuple(sorted((k, str(v)) for k, v in self._colors.items())))
        if self._stars_cache is None or self._stars_key != signature:
            cache = QPixmap(max(1, round(self.width() * dpr)), max(1, round(self.height() * dpr)))
            cache.setDevicePixelRatio(dpr)
            cache.fill(Qt.GlobalColor.transparent)
            painter = QPainter(cache)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
            draw_pixel_textured_backdrop(
                painter,
                QRectF(self.rect()),
                self._colors,
                seed=77,
                scratches=True,
            )
            draw_background_stars(painter, self.rect(), self._colors, seed=11)
            if self._doodles_enabled:
                doodle_top = 0.0
                if hasattr(self, "btn_create_playlist"):
                    btn_bottom = self.btn_create_playlist.geometry().bottom()
                    if btn_bottom > 0:
                        doodle_top = float(btn_bottom + 14)
                doodle_h = max(0.0, float(self.height()) - doodle_top)
                if doodle_h > 24.0:
                    draw_ambient_doodles(
                        painter,
                        QRectF(0.0, doodle_top, float(self.width()), doodle_h),
                        self._colors,
                        seed=19,
                        step=72,
                        alpha=64,
                        min_size=14,
                        max_size=24,
                    )
            painter.end()
            self._stars_cache = cache
            self._stars_key = signature
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._stars_cache)
        painter.end()

    def clear_cache(self):
        self._stars_cache = None
        self._stars_key = None
        for _button, icon, _label in self._playlist_buttons.values():
            if hasattr(icon, "clear_cache"):
                icon.clear_cache()

    def refresh_theme(self):
        self._colors = get_system_theme_colors()
        self._doodles_enabled = bool(load_config().get("background_doodles", True))
        self._stars_cache = None
        for _button, icon, _label in self._playlist_buttons.values():
            if hasattr(icon, "refresh_theme"):
                icon.refresh_theme()
        self.set_current_page(self.current_page, self.current_playlist_id, self.current_library_tab)
        self.cat_watermark_lbl.update()
        self.update()

    def shutdown(self):
        self._width_animation.stop()
        self._playlists_timer.stop()
