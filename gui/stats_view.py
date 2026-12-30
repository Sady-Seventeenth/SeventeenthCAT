"""Listening history and statistics, with playlist details opened separately."""

from contextlib import nullcontext

from PyQt6.QtCore import Qt, QSize, QTimer, QSignalBlocker, pyqtSignal
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QListWidget,
    QListWidgetItem, QTabWidget, QStackedWidget, QMessageBox, QSizePolicy, QFileDialog,
)

from core.stats_manager import StatsManager, format_duration, FAVORITES_PLAYLIST_ID
from core.deduplicator import UnifiedTrack
from core.artist_backend import parse_track_artists
from .components import (
    PageHeader, EmptyState, ElidingLabel, ClickableArtistLabel,
    ResponsiveListWidget, DraggableTrackListWidget, icon_button, WheelSafeComboBox,
)
from .playlist_cover import PlaylistCoverWidget
from .playlist_settings import PlaylistSettingsPage
from .search_view import (
    TrackItemWidget, populate_tracks, track_signature, insert_track_row, remove_track_row)
from .icons import render_settings_icon, render_trash_icon


def stat_track(track_data):
    if isinstance(track_data, UnifiedTrack):
        return track_data
    return UnifiedTrack(
        track_id=str(track_data["track_id"]), title=track_data["title"], artist=track_data["artist"],
        duration_sec=track_data.get("duration_sec") or 0,
        source=track_data.get("source") or "yandex", cover_url=track_data.get("cover_url") or "",
        stream_url=track_data.get("stream_url") or "",
        extra={"play_count": track_data.get("play_count", 0), "total_duration_sec": track_data.get("total_duration_sec", 0)}
    )


class ArtistItemWidget(QWidget):
    search_requested = pyqtSignal(str)
    artist_requested = pyqtSignal(str, dict)

    def __init__(self, rank, artist_data, parent=None):
        super().__init__(parent)
        self.artist_name = artist_data["artist"]
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(f"{self.artist_name}, {artist_data['formatted_time']}")
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 8, 10, 8)
        row.setSpacing(10)
        rank_label = QLabel(f"{rank:02d}")
        rank_label.setObjectName("MutedLabel")
        rank_label.setFixedWidth(25)
        row.addWidget(rank_label)
        self.name_lbl = ClickableArtistLabel(self.artist_name)
        self.name_lbl.setObjectName("TrackTitle")
        self.name_lbl.set_artists([{"name": self.artist_name, "source": "yandex", "ym_artist_id": None, "sc_user_id": None}], self.artist_name)
        self.name_lbl.artist_clicked.connect(self.artist_requested.emit)
        row.addWidget(self.name_lbl, 1)
        duration = QLabel(artist_data["formatted_time"])
        duration.setObjectName("AccentLabel")
        row.addWidget(duration)
        count = QLabel(f"{artist_data['play_count']} прослуш.")
        count.setObjectName("MutedLabel")
        row.addWidget(count)
        for label in (rank_label, duration, count):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.search_requested.emit(self.artist_name)
            self.artist_requested.emit(self.artist_name, {})
            event.accept()
        else:
            super().mousePressEvent(event)


def format_plays(count: int) -> str:
    n = abs(int(count or 0))
    if 11 <= (n % 100) <= 14:
        return f"{count} раз"
    last = n % 10
    if 2 <= last <= 4:
        return f"{count} раза"
    return f"{count} раз"


class StatTrackItemWidget(TrackItemWidget):
    def __init__(self, rank, track_data, parent=None, ym_backend=None, audio_player=None, fb_backend=None):
        t = stat_track(track_data)
        super().__init__(t, parent, ym_backend, audio_player, fb_backend=fb_backend)
        self.track_data = track_data
        self.rank = rank
        rank_label = QLabel(f"{rank:02d}")
        rank_label.setObjectName("MutedLabel")
        rank_label.setFixedWidth(28)
        rank_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.layout().insertWidget(0, rank_label)
        count = t.extra.get("play_count", 0) if isinstance(t.extra, dict) else (track_data.get("play_count", 0) if isinstance(track_data, dict) else 0)
        self.plays_label = QLabel(format_plays(count))
        self.plays_label.setObjectName("AccentLabel")
        self.plays_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.layout().insertWidget(self.layout().count() - 2, self.plays_label)

    def set_track(self, track):
        super().set_track(track)
        count = track.extra.get("play_count", 0) if isinstance(getattr(track, "extra", None), dict) else 0
        self.plays_label.setText(format_plays(count))


def populate_stat_tracks(track_list, tracks, on_play, ym_backend=None, audio_player=None, message_callback=None, fb_backend=None, artist_callback=None):
    bulk = getattr(track_list, "bulk_update", None)
    with (bulk() if bulk is not None else nullcontext()):
        track_list.clear()
        for index, track in enumerate(tracks, 1):
            item = QListWidgetItem(track_list)
            item.setSizeHint(QSize(0, 62))
            item.setData(Qt.ItemDataRole.UserRole, index - 1)
            widget = StatTrackItemWidget(index, track, ym_backend=ym_backend, audio_player=audio_player, fb_backend=fb_backend)
            widget.play_requested.connect(lambda selected, row=index - 1: on_play(tracks, row))
            if message_callback:
                widget.message_requested.connect(message_callback)
            if artist_callback:
                widget.artist_requested.connect(artist_callback)
            track_list.setItemWidget(item, widget)
    if hasattr(track_list, "sync_item_widget_widths") and bulk is None:
        track_list.sync_item_widget_widths()


class StatsView(QWidget):
    artist_selected = pyqtSignal(str)
    artist_requested = pyqtSignal(str, dict)
    track_selected = pyqtSignal(list, int)
    playlist_selection_changed = pyqtSignal(object)
    auth_requested = pyqtSignal()
    favorites_requested = pyqtSignal()
    message_requested = pyqtSignal(str)
    TAB_NAMES = ("tracks", "history", "artists")

    def __init__(self, ym_backend, parent=None, audio_player=None, fb_backend=None):
        super().__init__(parent)
        self.ym_backend = ym_backend
        self.audio_player = audio_player
        self.fb_backend = fb_backend or getattr(parent, "fb_backend", None)
        self.stats = StatsManager.get_instance()
        self.current_playlist_id = None
        self.playlist_tracks = []
        self._user_playlist_tracks = []
        self.history_tracks = []
        self.top_tracks = []
        self.artists = []
        self._dirty_sections = {"summary", "playlists", "tracks", "history", "artists"}
        self._playlist_dirty = True
        self._loaded_playlist_id = None
        self._playlist_signature = None
        self._history_signature = None
        self._tracks_signature = None
        self.is_playlist_mode = False
        self._closed = False
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self.load_stats)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)
        self.header = PageHeader("Топ прослушиваний", "История и статистика твоих реальных прослушиваний.")
        self.btn_refresh = QPushButton("Обновить")
        self.btn_refresh.clicked.connect(self._refresh_library)
        self.header.add_action(self.btn_refresh)
        layout.addWidget(self.header)
        self.summary_label = QLabel("")
        self.summary_label.setObjectName("MutedLabel")
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)
        self.content_stack = QStackedWidget()
        layout.addWidget(self.content_stack, 1)
        self.analytics_page = QWidget()
        analytics_layout = QVBoxLayout(self.analytics_page)
        analytics_layout.setContentsMargins(0, 0, 0, 0)
        self.tabs = QTabWidget()
        analytics_layout.addWidget(self.tabs)
        self.content_stack.addWidget(self.analytics_page)

        playlists_page = QWidget()
        playlist_layout = QVBoxLayout(playlists_page)
        playlist_layout.setContentsMargins(0, 12, 0, 0)
        playlist_layout.setSpacing(10)
        selector_row = QHBoxLayout()
        selector_row.setSpacing(8)
        self.combo_playlists = WheelSafeComboBox()
        self.combo_playlists.setAccessibleName("Мои плейлисты")
        self.combo_playlists.setMinimumWidth(0)
        self.combo_playlists.currentIndexChanged.connect(self._on_playlist_selected)
        selector_row.addWidget(self.combo_playlists, 1)
        self.btn_play_playlist = QPushButton("Слушать")
        self.btn_play_playlist.setProperty("class", "accent-btn")
        self.btn_play_playlist.clicked.connect(self._play_playlist)
        selector_row.addWidget(self.btn_play_playlist)
        self.btn_playlist_settings = icon_button(
            render_settings_icon(size=18), "Настройки плейлиста", 34
        )
        self.btn_playlist_settings.clicked.connect(self._open_playlist_settings)
        selector_row.addWidget(self.btn_playlist_settings)
        playlist_layout.addLayout(selector_row)
        self.playlist_status = QLabel("Добавляй треки через меню ⋯ в поиске или любимых")
        self.playlist_status.setObjectName("MutedLabel")
        self.playlist_status.setWordWrap(True)
        playlist_layout.addWidget(self.playlist_status)
        self.playlist_list = DraggableTrackListWidget()
        self.playlist_list.setObjectName("TrackList")
        self.playlist_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.playlist_list.row_reordered.connect(self._reorder_playlist_track)
        self.playlist_list.itemActivated.connect(lambda item: self._activate(self.playlist_list, self.playlist_tracks, item))
        self.user_playlist_page = QWidget()
        user_playlist_layout = QVBoxLayout(self.user_playlist_page)
        user_playlist_layout.setContentsMargins(0, 0, 0, 0)
        user_playlist_layout.addWidget(self.playlist_list, 1)
        self.playlist_empty = EmptyState("Создай свою подборку", "Плейлисты сохраняются на этом компьютере и доступны без аккаунта.")
        user_playlist_layout.addWidget(self.playlist_empty)
        self.settings_page = PlaylistSettingsPage()
        self.settings_page.back_requested.connect(self._close_playlist_settings)
        self.settings_page.cover_widget.clicked.connect(self._choose_playlist_cover)
        self.settings_page.btn_set_cover.clicked.connect(self._choose_playlist_cover)
        self.settings_page.btn_reset_cover.clicked.connect(self._reset_playlist_cover)
        self.settings_page.rename_requested.connect(self._rename_playlist)
        self.settings_page.delete_requested.connect(self._delete_playlist)
        self.playlist_cover_widget = self.settings_page.cover_widget
        self.btn_set_cover = self.settings_page.btn_set_cover
        self.btn_reset_cover = self.settings_page.btn_reset_cover
        self.btn_delete_playlist = self.settings_page.btn_delete
        self.collection_stack = QStackedWidget()
        self.collection_stack.addWidget(self.user_playlist_page)
        self.collection_stack.addWidget(self.settings_page)
        playlist_layout.addWidget(self.collection_stack, 1)
        self.playlists_page = playlists_page
        self.content_stack.addWidget(self.playlists_page)

        self.tracks_page, self.tracks_list, self.tracks_empty = self._list_page(
            "Треки", "Сначала послушай музыку", "Слушай треки — здесь появятся те, которые ты включаешь чаще всего.")
        self.tracks_list.itemActivated.connect(lambda item: self._activate(self.tracks_list, self.top_tracks, item))
        self.history_page, self.history_list, self.history_empty = self._list_page(
            "История", "Пока нет истории", "Здесь появятся только треки, которые действительно начали играть.")
        self.history_list.itemActivated.connect(lambda item: self._activate(self.history_list, self.history_tracks, item))
        self.artists_widget, self.artists_list, self.artists_empty = self._list_page(
            "Исполнители", "Сначала немного музыки", "Слушай треки дольше 15 секунд — время прослушивания начнёт учитываться.")
        self.artists_list.itemActivated.connect(self._activate_artist)
        self.fav_page = QWidget()
        fav_layout = QVBoxLayout(self.fav_page)
        fav_layout.setContentsMargins(0, 16, 0, 0)
        fav_layout.setSpacing(12)
        self.fav_status = QLabel("")
        self.fav_status.setObjectName("MutedLabel")
        self.fav_status.setWordWrap(True)
        fav_layout.addWidget(self.fav_status)
        self.btn_open_favorites = QPushButton("Открыть раздел «Любимые»")
        self.btn_open_favorites.setProperty("class", "accent-btn")
        self.btn_open_favorites.clicked.connect(self.favorites_requested.emit)
        fav_layout.addWidget(self.btn_open_favorites, 0, Qt.AlignmentFlag.AlignLeft)
        fav_layout.addStretch()
        self.fav_collection_widget = self.fav_page
        self.tracks_widget = self.tracks_page
        self.collection_stack.addWidget(self.fav_collection_widget)
        self.stats.history_changed.connect(self._on_history_changed)
        self.stats.playlists_changed.connect(self._on_playlists_changed)
        self.stats.favorite_changed.connect(self._on_favorite_changed)
        self.tabs.currentChanged.connect(lambda index: self.load_stats())
        self.load_stats()

    @staticmethod
    def _track_list():
        track_list = ResponsiveListWidget()
        track_list.setObjectName("TrackList")
        track_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        return track_list

    def _list_page(self, title, empty_title, empty_description, add_tab=True):
        page = QWidget()
        column = QVBoxLayout(page)
        column.setContentsMargins(0, 12, 0, 0)
        track_list = self._track_list()
        column.addWidget(track_list, 1)
        empty = EmptyState(empty_title, empty_description)
        column.addWidget(empty)
        if add_tab:
            self.tabs.addTab(page, title)
        return page, track_list, empty

    def _schedule_refresh(self, *args):
        if not self._closed and self.isVisible():
            self._refresh_timer.start(0)

    def _on_history_changed(self):
        self._dirty_sections.update(("summary", "history", "artists", "tracks"))
        self._schedule_refresh()

    def _on_playlists_changed(self):
        self._dirty_sections.add("playlists")
        self._playlist_dirty = True
        self._schedule_refresh()

    def _on_favorite_changed(self, track=None, liked=False):
        self._favorites_dirty = True
        self._on_favorites_updated()

    def _on_favorites_updated(self):
        self._dirty_sections.add("summary")
        fav_count = self.stats.get_favorite_count()
        index = self.combo_playlists.findData(FAVORITES_PLAYLIST_ID)
        if index >= 0:
            self.combo_playlists.setItemText(index, f"Любимые треки · {fav_count} треков")
        if self.current_playlist_id == FAVORITES_PLAYLIST_ID:
            self._update_favorites_controls()
        self._schedule_refresh()

    def load_stats(self, force=False):
        """Refresh only invalidated data and only the currently displayed list."""
        if self._closed:
            return
        if force:
            self._dirty_sections.update(("summary", "playlists", "history", "artists", "tracks"))
            self._playlist_dirty = True
        if "summary" in self._dirty_sections:
            summary = self.stats.get_summary()
            self.summary_label.setText(
                f"Прослушано: {format_duration(summary['listened_sec'])} · "
                f"{summary['play_count']} прослушиваний · {summary['favorites']} лайков")
            self._dirty_sections.discard("summary")
        if self.is_playlist_mode:
            self._load_playlists()
            self._on_playlist_selected()
            return
        tab = self.TAB_NAMES[self.tabs.currentIndex()]
        if tab == "tracks":
            self._load_tracks()
        elif tab == "history":
            self._load_history()
        elif tab == "artists":
            self._load_artists()

    def _load_tracks(self):
        if "tracks" not in self._dirty_sections:
            return
        raw_tracks = self.stats.get_top_tracks(limit=50)
        tracks = [
            UnifiedTrack(
                track_id=str(r["track_id"]),
                title=r["title"],
                artist=r["artist"],
                duration_sec=r.get("duration_sec") or 0,
                source=r.get("source") or "yandex",
                cover_url=r.get("cover_url") or "",
                stream_url=r.get("stream_url") or "",
                extra={"play_count": r.get("play_count", 0), "total_duration_sec": r.get("total_duration_sec", 0)}
            )
            for r in raw_tracks
        ]
        signature = tuple((track_signature(track), track.extra.get("play_count", 0)) for track in tracks)
        if signature != self._tracks_signature:
            self.top_tracks = tracks
            populate_stat_tracks(self.tracks_list, self.top_tracks, self.track_selected.emit,
                                 self.ym_backend, self.audio_player, message_callback=self.message_requested.emit,
                                 fb_backend=self.fb_backend, artist_callback=self.artist_requested.emit)
            self._tracks_signature = signature
        self.tracks_list.setVisible(bool(self.top_tracks))
        self.tracks_empty.setVisible(not self.top_tracks)
        self._dirty_sections.discard("tracks")

    def _load_history(self):
        if "history" not in self._dirty_sections:
            return
        tracks = self.stats.get_recent_tracks(limit=100)
        signature = tuple(track_signature(track) for track in tracks)
        if signature != self._history_signature:
            if not self._update_history_incrementally(tracks):
                with self.history_list.bulk_update():
                    self.history_tracks = tracks
                    populate_tracks(self.history_list, self.history_tracks, self.track_selected.emit,
                                    self.ym_backend, self.audio_player,
                                    message_callback=self.message_requested.emit,
                                    artist_callback=self.artist_requested.emit)
            self._history_signature = signature
        self.history_list.setVisible(bool(self.history_tracks))
        self.history_empty.setVisible(not self.history_tracks)
        self._dirty_sections.discard("history")

    def _update_history_incrementally(self, tracks):
        """Patch add/remove/move cases instead of rebuilding 100 row widgets."""
        old = self.history_tracks
        if not old or not tracks:
            return False
        old_ids = [f"{t.source}:{t.track_id}" for t in old]
        new_ids = [f"{t.source}:{t.track_id}" for t in tracks]
        if old_ids == new_ids:
            return False  # metadata changed without reordering: full refresh
        old_set, new_set = set(old_ids), set(new_ids)
        added = [tid for tid in new_ids if tid not in old_set]
        removed = [tid for tid in old_ids if tid not in new_set]
        if len(added) > 1 or len(removed) > 1:
            return False
        if not added and not removed:
            # Pure reorder. Replaying an old track moves it to the top; moving
            # one row is enough for that and for the common tail shift.
            for position, track_id in enumerate(new_ids):
                if position < len(old_ids) and old_ids[position] == track_id:
                    continue
                current = [f"{t.source}:{t.track_id}" for t in self.history_tracks]
                if track_id not in current:
                    return False
                source = current.index(track_id)
                track = self.history_tracks[source]
                remove_track_row(self.history_list, self.history_tracks, source)
                insert_track_row(self.history_list, self.history_tracks, position, track,
                                 self.track_selected.emit, ym_backend=self.ym_backend,
                                 audio_player=self.audio_player,
                                 message_callback=self.message_requested.emit,
                                 artist_callback=self.artist_requested.emit)
                break
        else:
            if added:
                index = new_ids.index(added[0])
                insert_track_row(self.history_list, self.history_tracks, index, tracks[index],
                                 self.track_selected.emit, ym_backend=self.ym_backend,
                                 audio_player=self.audio_player,
                                 message_callback=self.message_requested.emit,
                                 artist_callback=self.artist_requested.emit)
            if removed:
                current = [f"{t.source}:{t.track_id}" for t in self.history_tracks]
                if removed[0] in current:
                    remove_track_row(self.history_list, self.history_tracks, current.index(removed[0]))
        return [f"{t.source}:{t.track_id}" for t in self.history_tracks] == new_ids

    def _load_artists(self):
        if "artists" not in self._dirty_sections:
            return
        artists = self.stats.get_top_artists(limit=50)
        if artists != self.artists:
            self.artists = artists
            self.artists_list.clear()
            for index, artist in enumerate(self.artists, 1):
                item = QListWidgetItem(self.artists_list)
                item.setSizeHint(QSize(0, 52))
                widget = ArtistItemWidget(index, artist)
                widget.search_requested.connect(self.artist_selected.emit)
                widget.artist_requested.connect(self.artist_requested.emit)
                self.artists_list.setItemWidget(item, widget)
        self.artists_list.setVisible(bool(self.artists))
        self.artists_empty.setVisible(not self.artists)
        self._dirty_sections.discard("artists")

    def _refresh_library(self):
        self.load_stats(force=True)
        self._favorites_dirty = True
        self._on_favorites_updated()

    def update_auth_state(self):
        if self.current_playlist_id == FAVORITES_PLAYLIST_ID:
            self._update_favorites_controls()

    def _load_playlists(self):
        if "playlists" not in self._dirty_sections:
            return
        playlists = self.stats.get_library_playlists()
        blocker = QSignalBlocker(self.combo_playlists)
        current_ids = [self.combo_playlists.itemData(index) for index in range(self.combo_playlists.count())]
        if current_ids != [playlist["id"] for playlist in playlists]:
            self.combo_playlists.clear()
            for playlist in playlists:
                self.combo_playlists.addItem(f"{playlist['title']} · {playlist['track_count']} треков", playlist["id"])
        else:
            for index, playlist in enumerate(playlists):
                text = f"{playlist['title']} · {playlist['track_count']} треков"
                if self.combo_playlists.itemText(index) != text:
                    self.combo_playlists.setItemText(index, text)
        index = self.combo_playlists.findData(self.current_playlist_id)
        self.combo_playlists.setCurrentIndex(index if index >= 0 else (0 if playlists else -1))
        del blocker
        self._dirty_sections.discard("playlists")
        self.combo_playlists.setEnabled(bool(playlists))
        if self.combo_playlists.currentData() != self.current_playlist_id:
            self._on_playlist_selected()

    def _on_playlist_selected(self, *args):
        playlist_id = self.combo_playlists.currentData()
        changed = playlist_id != self.current_playlist_id
        self.current_playlist_id = playlist_id
        if self.is_playlist_mode:
            title = self.combo_playlists.currentText().rsplit(" · ", 1)[0] or "Плейлист"
            self.header.title_label.setText(title)
            self.header.description_label.setText(
                "Встроенная коллекция любимых треков." if playlist_id == FAVORITES_PLAYLIST_ID
                else "Локальный плейлист, сохранённый на этом компьютере.")
        protected = self.current_playlist_id == FAVORITES_PLAYLIST_ID
        self.btn_playlist_settings.setEnabled(self.current_playlist_id is not None)
        self.btn_delete_playlist.setEnabled(self.current_playlist_id is not None and not protected)
        self.btn_delete_playlist.setToolTip("Встроенный плейлист нельзя удалить" if protected else "Удалить выбранный плейлист")
        if changed or self.collection_stack.currentWidget() is not self.settings_page:
            self.collection_stack.setCurrentWidget(self.fav_collection_widget if protected else self.user_playlist_page)
        self._refresh_playlist_cover()
        if protected:
            self._update_favorites_controls()
            if changed:
                self.playlist_selection_changed.emit(self.current_playlist_id)
            return
        if self._loaded_playlist_id != playlist_id or self._playlist_dirty:
            tracks = self.stats.get_playlist_tracks(playlist_id) if playlist_id is not None else []
            signature = (playlist_id, tuple(track_signature(track) for track in tracks))
            if signature != self._playlist_signature:
                self._user_playlist_tracks = tracks
                populate_tracks(self.playlist_list, self._user_playlist_tracks, self.track_selected.emit,
                                self.ym_backend, self.audio_player, message_callback=self.message_requested.emit,
                                on_remove=self._remove_playlist_track, artist_callback=self.artist_requested.emit,
                                click_on_release=True)
                self._playlist_signature = signature
            self._loaded_playlist_id = playlist_id
            self._playlist_dirty = False
        self.playlist_tracks = self._user_playlist_tracks
        self.btn_play_playlist.setEnabled(bool(self.playlist_tracks))
        self.playlist_list.setVisible(bool(self.playlist_tracks))
        self.playlist_empty.setVisible(not self.playlist_tracks)
        self.playlist_empty.title_label.setText("Плейлист пока пуст" if self.current_playlist_id is not None else "Создай свою подборку")
        self.playlist_empty.description_label.setText(
            "Найди музыку и выбери ⋯ → «Добавить в плейлист»." if self.current_playlist_id is not None
            else "Плейлисты сохраняются на этом компьютере и доступны без аккаунта.")
        self.playlist_status.setText(f"{len(self.playlist_tracks)} треков · перетаскивай для сортировки · удаление из плейлиста не удаляет лайк или сам трек.")
        if changed:
            self.playlist_selection_changed.emit(self.current_playlist_id)

    def _open_playlist_settings(self):
        if self.current_playlist_id is None:
            return
        self._refresh_playlist_cover()
        self.collection_stack.setCurrentWidget(self.settings_page)

    def _close_playlist_settings(self):
        protected = self.current_playlist_id == FAVORITES_PLAYLIST_ID
        self.collection_stack.setCurrentWidget(self.fav_collection_widget if protected else self.user_playlist_page)

    def _rename_playlist(self, new_title: str):
        if self.current_playlist_id is None or self.current_playlist_id == FAVORITES_PLAYLIST_ID:
            return
        if self.stats.rename_playlist(self.current_playlist_id, new_title):
            self._dirty_sections.add("playlists")
            self._load_playlists()
            self._refresh_playlist_cover()
            if self.is_playlist_mode:
                self.header.title_label.setText(new_title.strip())
            self.message_requested.emit("Название плейлиста обновлено.")

    def _refresh_playlist_cover(self):
        playlist_id = self.current_playlist_id
        if playlist_id is None:
            self.settings_page.configure(
                title="",
                is_favorites=False,
                custom_path="",
                cover_urls=[],
                cover_pool=[],
                mode="default",
            )
            self.btn_set_cover.setEnabled(False)
            self.btn_reset_cover.setEnabled(False)
            return
        info = self.stats.get_playlist_cover_info(playlist_id, max_covers=8, pool_limit=16)
        custom_path = info.get("custom_path", "")
        urls = info.get("track_cover_urls", [])
        pool = info.get("cover_pool", [])
        is_fav = playlist_id == FAVORITES_PLAYLIST_ID
        mode = "favorites" if is_fav else "default"
        title = self.combo_playlists.currentText().rsplit(" · ", 1)[0] or "Плейлист"
        self.settings_page.configure(
            title=title,
            is_favorites=is_fav,
            custom_path=custom_path,
            cover_urls=urls,
            cover_pool=pool,
            mode=mode,
        )
        self.btn_set_cover.setEnabled(True)
        self.btn_reset_cover.setEnabled(bool(custom_path))

    def _choose_playlist_cover(self):
        if self.current_playlist_id is None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите обложку плейлиста",
            "",
            "Изображения (*.png *.jpg *.jpeg *.webp)",
        )
        if not path:
            return
        try:
            self.stats.set_playlist_cover(self.current_playlist_id, path)
            self._refresh_playlist_cover()
            self.message_requested.emit("Обложка плейлиста обновлена.")
        except Exception as exc:
            QMessageBox.warning(self, "Не удалось загрузить обложку", str(exc))

    def _reset_playlist_cover(self):
        if self.current_playlist_id is None:
            return
        self.stats.clear_playlist_cover(self.current_playlist_id)
        self._refresh_playlist_cover()
        self.message_requested.emit("Обложка плейлиста сброшена.")

    def _reorder_playlist_track(self, from_idx, to_idx):
        if self.current_playlist_id is None or self.current_playlist_id == FAVORITES_PLAYLIST_ID:
            return
        if self.stats.reorder_playlist_track(self.current_playlist_id, from_idx, to_idx):
            self._playlist_dirty = True
            self._on_playlist_selected()

    def _update_favorites_controls(self):
        self.playlist_tracks = self.stats.get_local_favorites()
        self.btn_play_playlist.setEnabled(bool(self.playlist_tracks))
        self.fav_status.setText(
            f"Любимые треки · {len(self.playlist_tracks)} треков. Полный список, вкладки сервисов "
            "и синхронизация находятся в разделе «Любимые».")
        self.playlist_status.setText(
            f"Любимые треки · {len(self.playlist_tracks)} треков · встроенный плейлист нельзя удалить.")

    def select_playlist(self, playlist_id):
        self.is_playlist_mode = True
        self.content_stack.setCurrentWidget(self.playlists_page)
        self._load_playlists()
        index = self.combo_playlists.findData(playlist_id)
        if index >= 0:
            self.combo_playlists.setCurrentIndex(index)
        self._on_playlist_selected()
        self.load_stats()

    def show_tab(self, name):
        if name == "playlists":
            if self.current_playlist_id is not None:
                self.select_playlist(self.current_playlist_id)
            else:
                self.show_tab("history")
            return
        if name in self.TAB_NAMES:
            self.is_playlist_mode = False
            self.content_stack.setCurrentWidget(self.analytics_page)
            self.header.title_label.setText("Топ прослушиваний")
            self.header.description_label.setText("История и статистика твоих реальных прослушиваний.")
            self.tabs.setCurrentIndex(self.TAB_NAMES.index(name))
            self.load_stats()

    def current_view_name(self):
        return "playlists" if self.is_playlist_mode else self.TAB_NAMES[self.tabs.currentIndex()]

    def _play_playlist(self):
        tracks = self.stats.get_local_favorites() if self.current_playlist_id == FAVORITES_PLAYLIST_ID else self.playlist_tracks
        if tracks:
            self.track_selected.emit(tracks, 0)

    def _remove_playlist_track(self, track):
        if self.current_playlist_id is not None and self.current_playlist_id != FAVORITES_PLAYLIST_ID:
            self.stats.remove_from_playlist(self.current_playlist_id, track)
            self.message_requested.emit("Трек убран из плейлиста.")

    def _delete_playlist(self):
        if self.current_playlist_id is None or self.current_playlist_id == FAVORITES_PLAYLIST_ID:
            return
        answer = QMessageBox.question(self, "Удалить плейлист?", "Удалить этот плейлист? Сами треки и лайки останутся.",
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes:
            self.stats.delete_playlist(self.current_playlist_id)
            self.current_playlist_id = None
            self.load_stats()
            self.message_requested.emit("Плейлист удалён.")

    def _activate_artist(self, item):
        row = self.artists_list.row(item)
        if 0 <= row < len(self.artists):
            name = self.artists[row]["artist"]
            self.artist_selected.emit(name)
            self.artist_requested.emit(name, {})

    def _activate(self, target, tracks, item):
        row = target.row(item)
        if 0 <= row < len(tracks):
            self.track_selected.emit(tracks, row)

    def _on_play_stat_track(self, track_data):
        self.track_selected.emit([stat_track(track_data)], 0)

    def showEvent(self, event):
        super().showEvent(event)
        self._schedule_refresh()

    def hideEvent(self, event):
        self._refresh_timer.stop()
        super().hideEvent(event)

    def shutdown(self):
        self._closed = True
        self._refresh_timer.stop()
