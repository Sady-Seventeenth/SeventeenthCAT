"""Hybrid artist profile and inline album view."""

import random
from typing import List, Optional

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
    QStackedWidget, QTabWidget, QVBoxLayout, QWidget,
)

from core.artist_backend import ArtistAlbum, ArtistBackend, ArtistProfile
from core.cover_loader import TrackCoverWidget
from core.deduplicator import UnifiedTrack
from core.tasks import TaskRunner
from .components import (
    ElidingLabel, EmptyState, ResponsiveListWidget, SmoothScrollArea, section_header,
)
from .icons import render_play_icon, render_shuffle_icon
from .search_view import populate_tracks


def _track_key(track) -> tuple:
    return (
        str(getattr(track, "source", "") or ""),
        str(getattr(track, "track_id", "") or ""),
    )


def _format_source_label(source: str) -> str:
    return {"yandex": "Яндекс Музыка", "soundcloud": "SoundCloud"}.get(source, source)


class AlbumCard(QFrame):
    """Compact release card with hover quick-play button."""

    clicked = pyqtSignal(object)
    quick_play_requested = pyqtSignal(object)

    def __init__(self, album: ArtistAlbum, parent=None):
        super().__init__(parent)
        self.album = album
        self.setObjectName("AlbumCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedSize(164, 218)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(album.title)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(7)

        cover_wrap = QWidget(self)
        cover_wrap.setFixedSize(144, 144)
        self.cover = TrackCoverWidget(size=144, radius=10, parent=cover_wrap)
        self.cover.move(0, 0)
        self.cover.load_url(album.cover_url)

        self.btn_quick_play = QPushButton(cover_wrap)
        self.btn_quick_play.setObjectName("AlbumQuickPlayBtn")
        self.btn_quick_play.setFixedSize(34, 34)
        self.btn_quick_play.setIcon(render_play_icon(color="#FFFFFF", size=16))
        self.btn_quick_play.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_quick_play.setToolTip("Слушать альбом")
        self.btn_quick_play.move(144 - 34 - 8, 144 - 34 - 8)
        self.btn_quick_play.hide()
        self.btn_quick_play.clicked.connect(lambda: self.quick_play_requested.emit(self.album))
        layout.addWidget(cover_wrap)

        self.title_lbl = ElidingLabel(album.title)
        self.title_lbl.setObjectName("TrackTitle")
        layout.addWidget(self.title_lbl)

        parts = []
        if album.year:
            parts.append(str(album.year))
        if album.track_count:
            parts.append(f"{album.track_count} треков")
        if not parts:
            parts.append(_format_source_label(album.source))
        self.meta_lbl = ElidingLabel(" · ".join(parts))
        self.meta_lbl.setObjectName("MutedLabel")
        layout.addWidget(self.meta_lbl)

    def enterEvent(self, event):
        self.btn_quick_play.show()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.btn_quick_play.hide()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.album)
            event.accept()
            return
        super().mousePressEvent(event)


class ArtistView(QWidget):
    """Artist overview page with albums strip, popular tracks, and inline album view."""

    artist_requested = pyqtSignal(str, dict)
    message_requested = pyqtSignal(str)

    def __init__(self, ym_backend, fb_backend, parent=None, audio_player=None):
        super().__init__(parent)
        self.ym_backend = ym_backend
        self.fb_backend = fb_backend
        self.audio_player = audio_player
        self.backend = ArtistBackend(ym_backend=ym_backend, fb_backend=fb_backend)
        self.runner = TaskRunner.get_instance()

        self._generation = 0
        self._album_generation = 0
        self._catalog_generation = 0
        self._task = None
        self._album_task = None
        self._catalog_task = None
        self._closed = False

        self._profile: Optional[ArtistProfile] = None
        self._current_album: Optional[ArtistAlbum] = None
        self._album_tracks: List[UnifiedTrack] = []
        self._ym_tracks: List[UnifiedTrack] = []
        self._sc_tracks: List[UnifiedTrack] = []
        self._artist_queue_keys: set = set()
        self._catalog_batches_left = 0
        self._visuals_released = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.stack = QStackedWidget(self)
        root.addWidget(self.stack)

        self._build_overview_page()
        self._build_album_page()

    def _build_overview_page(self):
        self.overview_page = QWidget()
        page_layout = QVBoxLayout(self.overview_page)
        page_layout.setContentsMargins(0, 0, 0, 0)

        self.scroll_area = SmoothScrollArea(self.overview_page)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        page_layout.addWidget(self.scroll_area)

        content = QWidget()
        self.overview_layout = QVBoxLayout(content)
        self.overview_layout.setContentsMargins(20, 16, 20, 24)
        self.overview_layout.setSpacing(16)
        self.scroll_area.setWidget(content)

        # Hero card
        self.hero_card = QFrame()
        self.hero_card.setObjectName("ArtistHeroCard")
        self.hero_card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        hero_row = QHBoxLayout(self.hero_card)
        hero_row.setContentsMargins(20, 18, 20, 18)
        hero_row.setSpacing(18)

        self.avatar_widget = TrackCoverWidget(size=120, radius=60)
        hero_row.addWidget(self.avatar_widget, 0, Qt.AlignmentFlag.AlignVCenter)

        hero_col = QVBoxLayout()
        hero_col.setSpacing(6)
        hero_col.setContentsMargins(0, 0, 0, 0)

        self.artist_title = ElidingLabel("Исполнитель")
        self.artist_title.setObjectName("HeroTitle")
        hero_col.addWidget(self.artist_title)

        self.artist_subtitle = QLabel("")
        self.artist_subtitle.setObjectName("MutedLabel")
        self.artist_subtitle.setWordWrap(True)
        hero_col.addWidget(self.artist_subtitle)

        actions_row = QHBoxLayout()
        actions_row.setSpacing(10)
        actions_row.setContentsMargins(0, 6, 0, 0)

        self.btn_play_artist = QPushButton("Слушать исполнителя")
        self.btn_play_artist.setObjectName("ArtistPrimaryBtn")
        self.btn_play_artist.setIcon(render_play_icon(color="#FFFFFF", size=16))
        self.btn_play_artist.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_play_artist.setEnabled(False)
        self.btn_play_artist.clicked.connect(lambda: self.play_artist_only(shuffle=False))
        actions_row.addWidget(self.btn_play_artist)

        self.btn_shuffle_artist = QPushButton("Перемешать")
        self.btn_shuffle_artist.setObjectName("ArtistSecondaryBtn")
        self.btn_shuffle_artist.setIcon(render_shuffle_icon(active=False, color="#f1f2ef", size=16))
        self.btn_shuffle_artist.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_shuffle_artist.setEnabled(False)
        self.btn_shuffle_artist.clicked.connect(lambda: self.play_artist_only(shuffle=True))
        actions_row.addWidget(self.btn_shuffle_artist)
        actions_row.addStretch(1)

        hero_col.addLayout(actions_row)
        hero_row.addLayout(hero_col, 1)
        self.overview_layout.addWidget(self.hero_card)

        self.status_label = QLabel("")
        self.status_label.setObjectName("MutedLabel")
        self.status_label.setWordWrap(True)
        self.status_label.hide()
        self.overview_layout.addWidget(self.status_label)

        self.empty_state = EmptyState(
            "Треки исполнителя не найдены",
            "Попробуйте открыть другого исполнителя или проверьте подключение к сервисам.",
        )
        self.empty_state.hide()
        self.overview_layout.addWidget(self.empty_state)

        # Albums strip
        self.albums_section = QWidget()
        albums_sec_layout = QVBoxLayout(self.albums_section)
        albums_sec_layout.setContentsMargins(0, 0, 0, 0)
        albums_sec_layout.setSpacing(10)
        albums_sec_layout.addLayout(section_header("Альбомы и релизы"))

        self.albums_scroll = SmoothScrollArea()
        self.albums_scroll.setWidgetResizable(True)
        self.albums_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.albums_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.albums_scroll.setFixedHeight(236)
        self.albums_scroll.setFrameShape(QFrame.Shape.NoFrame)

        self.albums_container = QWidget()
        self.albums_layout = QHBoxLayout(self.albums_container)
        self.albums_layout.setContentsMargins(0, 4, 0, 8)
        self.albums_layout.setSpacing(12)
        self.albums_layout.addStretch(1)
        self.albums_scroll.setWidget(self.albums_container)
        albums_sec_layout.addWidget(self.albums_scroll)
        self.albums_section.hide()
        self.overview_layout.addWidget(self.albums_section)

        # Popular tracks (split by service)
        self.tracks_section = QWidget()
        tracks_sec_layout = QVBoxLayout(self.tracks_section)
        tracks_sec_layout.setContentsMargins(0, 0, 0, 0)
        tracks_sec_layout.setSpacing(10)
        tracks_sec_layout.addLayout(section_header("Популярные треки"))

        self.tracks_tabs = QTabWidget()
        self.tracks_tabs.setDocumentMode(True)

        self.ym_tracks_list = ResponsiveListWidget()
        self.ym_tracks_list.setObjectName("TrackList")
        self.ym_tracks_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.ym_tracks_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.ym_tracks_list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self.sc_tracks_list = ResponsiveListWidget()
        self.sc_tracks_list.setObjectName("TrackList")
        self.sc_tracks_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sc_tracks_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sc_tracks_list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self.tracks_tabs.addTab(self.ym_tracks_list, "Яндекс Музыка · 0")
        self.tracks_tabs.addTab(self.sc_tracks_list, "SoundCloud · 0")
        self.tracks_tabs.currentChanged.connect(self._on_tracks_tab_changed)
        tracks_sec_layout.addWidget(self.tracks_tabs)

        # Backwards-compat alias
        self.tracks_list = self.ym_tracks_list
        self.tracks_section.hide()
        self.overview_layout.addWidget(self.tracks_section)

        self.overview_layout.addStretch(1)
        self.stack.addWidget(self.overview_page)

    def _build_album_page(self):
        self.album_page = QWidget()
        layout = QVBoxLayout(self.album_page)
        layout.setContentsMargins(20, 16, 20, 20)
        layout.setSpacing(14)

        top_bar = QHBoxLayout()
        top_bar.setContentsMargins(0, 0, 0, 0)
        self.btn_back_to_artist = QPushButton("← К исполнителю")
        self.btn_back_to_artist.setObjectName("ArtistSecondaryBtn")
        self.btn_back_to_artist.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_back_to_artist.clicked.connect(self._back_to_artist)
        top_bar.addWidget(self.btn_back_to_artist)
        top_bar.addStretch(1)
        layout.addLayout(top_bar)

        self.album_hero_card = QFrame()
        self.album_hero_card.setObjectName("ArtistHeroCard")
        self.album_hero_card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        album_row = QHBoxLayout(self.album_hero_card)
        album_row.setContentsMargins(18, 16, 18, 16)
        album_row.setSpacing(16)

        self.album_cover = TrackCoverWidget(size=108, radius=10)
        album_row.addWidget(self.album_cover, 0, Qt.AlignmentFlag.AlignVCenter)

        album_col = QVBoxLayout()
        album_col.setSpacing(6)
        self.album_title = ElidingLabel("Альбом")
        self.album_title.setObjectName("PageTitle")
        album_col.addWidget(self.album_title)

        self.album_meta_lbl = QLabel("")
        self.album_meta_lbl.setObjectName("MutedLabel")
        self.album_meta_lbl.setWordWrap(True)
        album_col.addWidget(self.album_meta_lbl)

        album_actions = QHBoxLayout()
        album_actions.setContentsMargins(0, 4, 0, 0)
        self.btn_play_album = QPushButton("Слушать альбом")
        self.btn_play_album.setObjectName("ArtistPrimaryBtn")
        self.btn_play_album.setIcon(render_play_icon(color="#FFFFFF", size=16))
        self.btn_play_album.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_play_album.setEnabled(False)
        self.btn_play_album.clicked.connect(self._play_current_album)
        album_actions.addWidget(self.btn_play_album)
        album_actions.addStretch(1)
        album_col.addLayout(album_actions)

        album_row.addLayout(album_col, 1)
        layout.addWidget(self.album_hero_card)

        self.album_status_label = QLabel("")
        self.album_status_label.setObjectName("MutedLabel")
        self.album_status_label.hide()
        layout.addWidget(self.album_status_label)

        self.album_tracks_list = ResponsiveListWidget()
        self.album_tracks_list.setObjectName("TrackList")
        self.album_tracks_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.album_tracks_list, 1)

        self.stack.addWidget(self.album_page)

    def open_artist(self, artist_name: str, meta: Optional[dict] = None):
        artist_name = str(artist_name or "").strip()
        if not artist_name or self._closed:
            return
        self._cancel_task("_task")
        self._cancel_task("_album_task")

        self._generation += 1
        generation = self._generation
        self.stack.setCurrentIndex(0)
        self._profile = None
        self._current_album = None
        self._album_tracks = []

        meta = dict(meta or {})
        preferred_source = str(meta.get("source") or "yandex")
        ym_artist_id = meta.get("ym_artist_id")
        sc_user_id = meta.get("sc_user_id")

        self.artist_title.setText(artist_name)
        self.artist_subtitle.setText("Загружаем профиль исполнителя…")
        self.avatar_widget.load_url("")
        self.btn_play_artist.setEnabled(False)
        self.btn_shuffle_artist.setEnabled(False)
        self.empty_state.hide()
        self.albums_section.hide()
        self.tracks_section.hide()
        self._clear_albums()
        self._ym_tracks = []
        self._sc_tracks = []
        self.ym_tracks_list.clear()
        self.sc_tracks_list.clear()
        self.tracks_tabs.setTabText(0, "Яндекс Музыка · 0")
        self.tracks_tabs.setTabText(1, "SoundCloud · 0")
        self.status_label.setText("Ищем альбомы и популярные треки…")
        self.status_label.show()

        self._task = self.runner.submit(
            lambda: self.backend.fetch_artist_profile(
                artist_name,
                preferred_source=preferred_source,
                ym_artist_id=ym_artist_id,
                sc_user_id=sc_user_id,
            ),
            lambda profile, g=generation: self._on_profile_loaded(g, profile),
            lambda error, g=generation: self._on_profile_error(g, error),
        )

    def _on_profile_loaded(self, generation: int, profile: Optional[ArtistProfile]):
        if self._closed or generation != self._generation:
            return
        self._task = None
        self._visuals_released = False
        self._profile = profile
        if profile is None:
            self.status_label.hide()
            self.empty_state.show()
            return

        self.artist_title.setText(profile.name)
        self.avatar_widget.load_url(profile.avatar_url)

        subtitle_parts = [_format_source_label(profile.source)]
        if profile.genres:
            subtitle_parts.append(", ".join(profile.genres[:4]))
        self.artist_subtitle.setText(" · ".join(part for part in subtitle_parts if part))

        albums = list(profile.albums or [])
        ym_tracks = list(getattr(profile, "ym_tracks", None) or [])
        sc_tracks = list(getattr(profile, "sc_tracks", None) or [])
        popular = list(profile.popular_tracks or [])
        if not ym_tracks and not sc_tracks and popular:
            ym_tracks = [t for t in popular if str(getattr(t, "source", "")).lower() == "yandex"]
            sc_tracks = [t for t in popular if str(getattr(t, "source", "")).lower() == "soundcloud"]
        self._ym_tracks = ym_tracks
        self._sc_tracks = sc_tracks

        has_any_tracks = bool(ym_tracks or sc_tracks or popular)
        self.btn_play_artist.setEnabled(has_any_tracks)
        self.btn_shuffle_artist.setEnabled(has_any_tracks)

        self._render_albums(albums)
        self._render_popular_tracks(ym_tracks, sc_tracks)

        if not albums and not has_any_tracks:
            self.status_label.hide()
            self.empty_state.show()
        else:
            self.empty_state.hide()
            self.status_label.hide()

    def _on_profile_error(self, generation: int, error: Exception):
        if self._closed or generation != self._generation:
            return
        self._task = None
        self.artist_subtitle.setText("Не удалось загрузить профиль")
        self.status_label.setText(f"Ошибка загрузки: {type(error).__name__}")
        self.status_label.show()
        self.empty_state.show()

    def _clear_albums(self):
        while self.albums_layout.count() > 1:
            item = self.albums_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()

    def _render_albums(self, albums: List[ArtistAlbum]):
        self._clear_albums()
        if not albums:
            self.albums_section.hide()
            return
        for album in albums:
            card = AlbumCard(album, self.albums_container)
            card.clicked.connect(lambda alb: self._open_album(alb, autoplay=False))
            card.quick_play_requested.connect(lambda alb: self._open_album(alb, autoplay=True))
            self.albums_layout.insertWidget(self.albums_layout.count() - 1, card)
        self.albums_section.show()

    def _sync_tracks_tabs_height(self):
        active_list = self.ym_tracks_list if self.tracks_tabs.currentIndex() == 0 else self.sc_tracks_list
        tab_h = self.tracks_tabs.tabBar().sizeHint().height() if self.tracks_tabs.tabBar() else 36
        self.tracks_tabs.setFixedHeight(max(120, active_list.height() + tab_h + 14))

    def _on_tracks_tab_changed(self, index: int):
        target = self.ym_tracks_list if index == 0 else self.sc_tracks_list
        self._update_play_buttons_labels()
        self._sync_tracks_tabs_height()
        QTimer.singleShot(0, target.sync_item_widget_widths)

    def _update_play_buttons_labels(self):
        idx = self.tracks_tabs.currentIndex()
        is_sc = idx == 1
        src_short = "СК" if is_sc else "ЯМ"
        src_full = "SoundCloud" if is_sc else "Яндекс Музыки"
        self.btn_play_artist.setText(f"Слушать ({src_short})")
        self.btn_play_artist.setToolTip(f"Слушать популярные треки исполнителя из {src_full}")
        self.btn_shuffle_artist.setText(f"Перемешать ({src_short})")
        self.btn_shuffle_artist.setToolTip(f"Перемешать треки исполнителя из {src_full}")

    def _render_popular_tracks(self, ym_tracks: List[UnifiedTrack], sc_tracks: List[UnifiedTrack]):
        self.tracks_tabs.setTabText(0, f"Яндекс Музыка · {len(ym_tracks)}")
        self.tracks_tabs.setTabText(1, f"SoundCloud · {len(sc_tracks)}")

        if not ym_tracks and not sc_tracks:
            self.ym_tracks_list.clear()
            self.sc_tracks_list.clear()
            self.tracks_section.hide()
            return

        if ym_tracks:
            self._populate_track_list(self.ym_tracks_list, ym_tracks)
        else:
            self.ym_tracks_list.clear()
        ym_height = sum(
            max(56, self.ym_tracks_list.item(i).sizeHint().height())
            for i in range(self.ym_tracks_list.count())
        ) + 8
        self.ym_tracks_list.setFixedHeight(max(62, ym_height))

        if sc_tracks:
            self._populate_track_list(self.sc_tracks_list, sc_tracks)
        else:
            self.sc_tracks_list.clear()
        sc_height = sum(
            max(56, self.sc_tracks_list.item(i).sizeHint().height())
            for i in range(self.sc_tracks_list.count())
        ) + 8
        self.sc_tracks_list.setFixedHeight(max(62, sc_height))

        if len(ym_tracks) == 0 and len(sc_tracks) > 0:
            self.tracks_tabs.setCurrentIndex(1)
        elif len(sc_tracks) == 0 and len(ym_tracks) > 0:
            self.tracks_tabs.setCurrentIndex(0)

        self._sync_tracks_tabs_height()
        self._update_play_buttons_labels()
        self.tracks_section.show()
        active_list = self.ym_tracks_list if self.tracks_tabs.currentIndex() == 0 else self.sc_tracks_list
        QTimer.singleShot(0, active_list.sync_item_widget_widths)

    def _populate_track_list(self, target: ResponsiveListWidget, tracks: List[UnifiedTrack]):
        populate_tracks(
            target,
            tracks,
            self._play_tracks,
            ym_backend=self.ym_backend,
            audio_player=self.audio_player,
            message_callback=self.message_requested.emit,
            fb_backend=self.fb_backend,
        )
        for index in range(target.count()):
            widget = target.itemWidget(target.item(index))
            sig = getattr(widget, "artist_requested", None)
            if sig is not None:
                sig.connect(self.artist_requested.emit)

    def _play_tracks(self, tracks: List[UnifiedTrack], row: int):
        if not tracks or not (0 <= row < len(tracks)):
            return
        self._cancel_catalog_refill()
        if self.audio_player:
            self.audio_player.set_queue(list(tracks), row)

    def _open_album(self, album: ArtistAlbum, autoplay: bool = False):
        if self._closed or album is None:
            return
        self._cancel_task("_album_task")
        self._album_generation += 1
        agen = self._album_generation
        self._visuals_released = False
        self._current_album = album
        self._album_tracks = []

        if not autoplay:
            self.stack.setCurrentIndex(1)
            self.album_cover.load_url(album.cover_url)
            self.album_title.setText(album.title)
            meta_parts = [album.artist]
            if album.year:
                meta_parts.append(str(album.year))
            if album.track_count:
                meta_parts.append(f"{album.track_count} треков")
            self.album_meta_lbl.setText(" · ".join(part for part in meta_parts if part))
            self.btn_play_album.setEnabled(False)
            self.album_tracks_list.clear()
            self.album_status_label.setText("Загружаем треки альбома…")
            self.album_status_label.show()

        self._album_task = self.runner.submit(
            lambda: self.backend.fetch_album_tracks(album),
            lambda tracks, g=agen, play=autoplay: self._on_album_tracks_loaded(g, tracks, play),
            lambda error, g=agen, play=autoplay: self._on_album_tracks_error(g, error, play),
        )

    def _on_album_tracks_loaded(self, agen: int, tracks: List[UnifiedTrack], autoplay: bool):
        if self._closed or agen != self._album_generation:
            return
        self._album_task = None
        self._album_tracks = list(tracks or [])

        if autoplay:
            if self._album_tracks and self.audio_player:
                self._cancel_catalog_refill()
                self.audio_player.set_queue(list(self._album_tracks), 0)
            elif not self._album_tracks:
                self.message_requested.emit("В этом альбоме не найдено доступных треков.")
            if self.stack.currentIndex() != 1:
                return

        self._populate_track_list(self.album_tracks_list, self._album_tracks)
        self.btn_play_album.setEnabled(bool(self._album_tracks))
        if self._album_tracks:
            self.album_status_label.hide()
            if self._current_album is not None:
                meta_parts = [self._current_album.artist]
                if self._current_album.year:
                    meta_parts.append(str(self._current_album.year))
                meta_parts.append(f"{len(self._album_tracks)} треков")
                self.album_meta_lbl.setText(" · ".join(part for part in meta_parts if part))
        else:
            self.album_status_label.setText("Треки альбома не найдены.")
            self.album_status_label.show()
        QTimer.singleShot(0, self.album_tracks_list.sync_item_widget_widths)

    def _on_album_tracks_error(self, agen: int, error: Exception, autoplay: bool):
        if self._closed or agen != self._album_generation:
            return
        self._album_task = None
        if autoplay:
            self.message_requested.emit(f"Не удалось загрузить альбом: {type(error).__name__}")
        if self.stack.currentIndex() == 1:
            self.album_status_label.setText(f"Ошибка загрузки альбома: {type(error).__name__}")
            self.album_status_label.show()

    def _back_to_artist(self):
        self._cancel_task("_album_task")
        self._album_generation += 1
        self.stack.setCurrentIndex(0)

    def _play_current_album(self):
        if not self._album_tracks:
            return
        self._cancel_catalog_refill()
        if self.audio_player:
            self.audio_player.set_queue(list(self._album_tracks), 0)

    def play_artist_only(self, shuffle: bool = False):
        if self._closed or self._profile is None:
            return
        active_idx = self.tracks_tabs.currentIndex()
        if active_idx == 1:
            active_source = "soundcloud"
            tracks = list(self._sc_tracks)
            if not tracks:
                active_source = "yandex"
                tracks = list(self._ym_tracks)
        else:
            active_source = "yandex"
            tracks = list(self._ym_tracks)
            if not tracks:
                active_source = "soundcloud"
                tracks = list(self._sc_tracks)
        if not tracks:
            tracks = list(self._profile.popular_tracks or [])
        if not tracks:
            self.message_requested.emit("Нет доступных треков этого исполнителя.")
            return
        if shuffle:
            random.shuffle(tracks)

        self._cancel_catalog_refill()
        self._catalog_generation += 1
        cgen = self._catalog_generation
        gen = self._generation

        self._artist_queue_keys = {_track_key(track) for track in tracks}
        artist_tag = {
            "name": self._profile.name,
            "meta": {
                "source": active_source,
                "ym_artist_id": self._profile.ym_artist_id,
                "sc_user_id": self._profile.sc_user_id,
            },
        }
        for track in tracks:
            if getattr(track, "extra", None) is None:
                track.extra = {}
            track.extra["artist_wave"] = dict(artist_tag)
        if self.audio_player:
            self.audio_player.set_queue(tracks, 0)

        self._catalog_batches_left = 5
        ym_page = 1 if active_source == "yandex" else None
        sc_cursor = None if active_source == "soundcloud" else ""
        self._submit_catalog_batch(
            profile=self._profile,
            generation=gen,
            catalog_generation=cgen,
            ym_page=ym_page,
            sc_cursor=sc_cursor,
            shuffle=shuffle,
            active_source=active_source,
        )

    def _submit_catalog_batch(self, profile: ArtistProfile, generation: int, catalog_generation: int,
                              ym_page: Optional[int], sc_cursor: Optional[str], shuffle: bool,
                              active_source: Optional[str] = None):
        if self._closed or self._catalog_batches_left <= 0:
            return
        self._catalog_batches_left -= 1
        exclude = set(self._artist_queue_keys)
        self._catalog_task = self.runner.submit(
            lambda: self.backend.fetch_artist_catalog_batch(
                profile, ym_page=ym_page, sc_cursor=sc_cursor, exclude_keys=exclude,
            ),
            lambda res, g=generation, cg=catalog_generation, sh=shuffle, src=active_source: self._on_catalog_batch(
                g, cg, res, sh, active_source=src,
            ),
            lambda _err, cg=catalog_generation: self._on_catalog_error(cg),
            lane="wave",
        )

    def _is_artist_queue_active(self) -> bool:
        if not self.audio_player:
            return False
        queue = getattr(self.audio_player, "queue", None)
        if queue is not None:
            if not queue:
                return False
            queue_keys = {_track_key(track) for track in queue}
            if not (queue_keys & self._artist_queue_keys):
                return False
        current = getattr(self.audio_player, "current_track", None)
        if current is not None and _track_key(current) not in self._artist_queue_keys:
            return False
        return True

    def _on_catalog_batch(self, generation: int, catalog_generation: int, result, shuffle: bool,
                          active_source: Optional[str] = None):
        if self._closed or generation != self._generation or catalog_generation != self._catalog_generation:
            return
        self._catalog_task = None
        if not self._is_artist_queue_active():
            return

        new_tracks, next_ym_page, next_sc_cursor = result
        filtered = [
            track for track in (new_tracks or [])
            if _track_key(track) not in self._artist_queue_keys
        ]
        if active_source:
            filtered = [
                track for track in filtered
                if str(getattr(track, "source", "")).lower() == active_source
            ]
        if shuffle and len(filtered) > 1:
            random.shuffle(filtered)
        if filtered and self.audio_player:
            artist_tag = {
                "name": self._profile.name if self._profile else "",
                "meta": {
                    "source": active_source or (self._profile.source if self._profile else "yandex"),
                    "ym_artist_id": self._profile.ym_artist_id if self._profile else None,
                    "sc_user_id": self._profile.sc_user_id if self._profile else None,
                },
            }
            for track in filtered:
                self._artist_queue_keys.add(_track_key(track))
                if artist_tag["name"]:
                    if getattr(track, "extra", None) is None:
                        track.extra = {}
                    track.extra["artist_wave"] = dict(artist_tag)
            self.audio_player.enqueue(filtered)

        if active_source == "yandex":
            next_sc_cursor = ""
        elif active_source == "soundcloud":
            next_ym_page = None

        has_more = (next_ym_page is not None) or (next_sc_cursor not in (None, ""))
        if has_more and self._catalog_batches_left > 0:
            if self._profile is not None:
                self._submit_catalog_batch(
                    profile=self._profile,
                    generation=generation,
                    catalog_generation=catalog_generation,
                    ym_page=next_ym_page,
                    sc_cursor=next_sc_cursor,
                    shuffle=shuffle,
                    active_source=active_source,
                )

    def _on_catalog_error(self, catalog_generation: int):
        if catalog_generation == self._catalog_generation:
            self._catalog_task = None

    def _cancel_task(self, attr_name: str):
        task = getattr(self, attr_name, None)
        if task is not None:
            self.runner.cancel(task)
            setattr(self, attr_name, None)

    def _cancel_catalog_refill(self):
        self._catalog_generation += 1
        self._catalog_batches_left = 0
        self._cancel_task("_catalog_task")

    def release_visual_caches(self):
        """Drop rendered album cards and track rows while keeping artist state."""
        self._clear_albums()
        self.ym_tracks_list.clear()
        self.sc_tracks_list.clear()
        self.album_tracks_list.clear()
        self._visuals_released = True

    def restore_visual_caches(self):
        """Rebuild artist page widgets after returning from background mode."""
        if not getattr(self, "_visuals_released", False):
            return
        self._visuals_released = False
        if self._profile is not None:
            self._render_albums(list(self._profile.albums or []))
            self._render_popular_tracks(self._ym_tracks, self._sc_tracks)
        if self._album_tracks and self.stack.currentWidget() is self.album_page:
            self._populate_track_list(self.album_tracks_list, self._album_tracks)
            QTimer.singleShot(0, self.album_tracks_list.sync_item_widget_widths)

    def showEvent(self, event):
        super().showEvent(event)
        self.restore_visual_caches()

    def shutdown(self):
        self._closed = True
        self._generation += 1
        self._album_generation += 1
        self._catalog_generation += 1
        self._cancel_task("_task")
        self._cancel_task("_album_task")
        self._cancel_task("_catalog_task")
