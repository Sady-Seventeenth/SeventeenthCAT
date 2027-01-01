from PyQt6.QtCore import Qt, QSize, pyqtSignal
from PyQt6.QtWidgets import QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QListWidgetItem, QTabWidget, QMenu, QInputDialog, QSizePolicy

from core.search_ranker import prepare_search_results
from core.stats_manager import StatsManager
from core.cover_loader import TrackCoverWidget
from core.artist_backend import parse_track_artists
from core.tasks import TaskRunner
from .components import ElidingLabel, ClickableArtistLabel, PageHeader, EmptyState, ResponsiveListWidget, icon_button
from .icons import render_play_icon, render_pause_icon, render_heart_icon, render_options_icon, render_trash_icon


def format_sec(seconds):
    seconds = max(0, int(seconds or 0))
    return f"{seconds // 60}:{seconds % 60:02d}" if seconds else "—"


def track_signature(track):
    """Persisted row metadata, independent of transient decoder/API objects."""
    return (str(track.track_id), track.source, track.title, track.artist,
            track.duration_sec, track.cover_url or "", track.stream_url or "")


def toggle_favorite(track, backend=None, fb_backend=None) -> bool:
    stats = StatsManager.get_instance()
    liked = not stats.is_favorite(track.track_id, track.source)
    if liked:
        stats.add_favorite(track)
    else:
        # Keep tombstone=True so one-way GET import from SoundCloud does not
        # re-add a track the user explicitly removed locally.
        stats.remove_favorite(track.track_id, source=track.source, tombstone=True)
    if track.source == "yandex" and backend and getattr(backend, "is_authorized", False):
        backend.sync_like(track.track_id, liked)
    return liked


class TrackItemWidget(QWidget):
    play_requested = pyqtSignal(object)
    message_requested = pyqtSignal(str)
    remove_requested = pyqtSignal(object)
    artist_requested = pyqtSignal(str, dict)

    def __init__(self, track, parent=None, ym_backend=None, audio_player=None,
                 compact=False, show_favorite=True, show_more=True, removable=False, fb_backend=None,
                 click_on_release: bool = False, show_source: bool = False):
        super().__init__(parent)
        self.track = track
        self.ym_backend = ym_backend
        self.audio_player = audio_player
        self.fb_backend = fb_backend or getattr(audio_player, "fb_backend", None)
        self.stats = StatsManager.get_instance()
        self.compact = compact
        self._always_show_source = bool(show_source)
        self._click_on_release = bool(click_on_release)
        self._press_pos = None
        self.setObjectName("TrackRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumWidth(0)
        self.setFixedHeight(48 if compact else 58)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(f"{track.artist} — {track.title}")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 3, 7, 3)
        layout.setSpacing(8)
        self.btn_play = icon_button(render_play_icon(size=18), "Воспроизвести этот трек", 28)
        self.btn_play.setObjectName("QuickPlayBtn")
        self.btn_play.clicked.connect(self._on_play_btn_clicked)
        layout.addWidget(self.btn_play)
        self.cover_widget = TrackCoverWidget(size=36 if compact else 42, radius=6)
        self.cover_widget.load_url(track.cover_url)
        layout.addWidget(self.cover_widget)

        metadata = QWidget()
        metadata.setMinimumWidth(0)
        metadata.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        column = QVBoxLayout(metadata)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(1)
        self.title_lbl = ElidingLabel(track.title)
        self.title_lbl.setObjectName("TrackTitle")
        self.title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.artist_lbl = ClickableArtistLabel(track.artist)
        self.artist_lbl.setObjectName("TrackArtist")
        self.artist_lbl.set_artists(parse_track_artists(track), track.artist)
        self.artist_lbl.artist_clicked.connect(self.artist_requested.emit)
        column.addWidget(self.title_lbl)
        column.addWidget(self.artist_lbl)
        layout.addWidget(metadata, 1)

        self.source_badge = QLabel(self._source_badge_text(track.source))
        self.source_badge.setObjectName("SourceBadge")
        self.source_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.source_badge.setToolTip("Есть резервная версия SoundCloud" if track.fallback_stream_url else f"Источник: {self._source_display_name(track.source)}")
        self.source_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self.source_badge)
        self.source_badge.setVisible(self._always_show_source or not compact)

        self.btn_fav = icon_button(render_heart_icon(size=18), "Добавить в любимые треки", 30, checkable=True)
        self.btn_fav.setObjectName("TrackHeartBtn")
        self.btn_fav.clicked.connect(self._toggle_like)
        layout.addWidget(self.btn_fav)
        self.btn_fav.setVisible(show_favorite)
        self.duration_label = QLabel(format_sec(track.duration_sec))
        self.duration_label.setObjectName("PlayerTimer")
        self.duration_label.setFixedWidth(36)
        self.duration_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.duration_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self.duration_label)
        self.btn_more = icon_button(render_options_icon(size=18), "Действия с треком", 28)
        self.btn_more.clicked.connect(self._show_track_menu)
        layout.addWidget(self.btn_more)
        self.btn_more.setVisible(show_more)
        self.btn_remove = icon_button(render_trash_icon(size=16), "Убрать трек из этого плейлиста", 28)
        self.btn_remove.clicked.connect(lambda: self.remove_requested.emit(self.track))
        layout.addWidget(self.btn_remove)
        self.btn_remove.setVisible(removable)
        self.stats.favorite_changed.connect(self._on_favorite_changed)
        self._refresh_like()
        if self.audio_player:
            self.audio_player.track_changed.connect(self._on_audio_state_changed)
            self.audio_player.state_changed.connect(self._on_audio_state_changed)
            self._refresh_play_state()

    def _is_this_track_active(self):
        if not self.audio_player or not getattr(self.audio_player, "current_track", None):
            return False
        current = self.audio_player.current_track
        return (
            str(current.track_id) == str(self.track.track_id)
            and getattr(current, "source", "") == getattr(self.track, "source", "")
        )

    def _on_audio_state_changed(self, *args):
        self._refresh_play_state()

    def _refresh_play_state(self):
        is_active = self._is_this_track_active()
        is_playing = bool(is_active and getattr(self.audio_player, "is_playing", False))
        if is_playing:
            self.btn_play.setIcon(render_pause_icon(color="#FFFFFF", size=18))
            self.btn_play.setToolTip("Приостановить воспроизведение")
        else:
            self.btn_play.setIcon(render_play_icon(color="#FFFFFF", size=18))
            self.btn_play.setToolTip("Возобновить воспроизведение" if is_active else "Воспроизвести этот трек")

    def _on_play_btn_clicked(self):
        if self._is_this_track_active() and self.audio_player:
            self.audio_player.toggle_play_pause()
        else:
            self.play_requested.emit(self.track)

    def _source_badge_text(self, source: str) -> str:
        return {"yandex": "ЯМ", "soundcloud": "СК", "local": "ФАЙЛ"}.get(source, source.upper())

    @staticmethod
    def _source_display_name(source: str) -> str:
        return {"yandex": "Яндекс Музыка", "soundcloud": "SoundCloud", "local": "Локальный файл"}.get(source, source)

    def set_track(self, track):
        """Refresh changed metadata without discarding the row or its cover."""
        previous_cover = self.track.cover_url
        self.track = track
        self.setAccessibleName(f"{track.artist} — {track.title}")
        self.title_lbl.setText(track.title)
        self.artist_lbl.set_artists(parse_track_artists(track), track.artist)
        self.duration_label.setText(format_sec(track.duration_sec))
        self.source_badge.setText(self._source_badge_text(track.source))
        self.source_badge.setToolTip("Есть резервная версия SoundCloud" if track.fallback_stream_url else f"Источник: {self._source_display_name(track.source)}")
        if previous_cover != track.cover_url:
            self.cover_widget.load_url(track.cover_url)
        self._refresh_like()
        self._refresh_play_state()

    def _refresh_like(self):
        self.is_liked = self.stats.is_favorite(self.track.track_id, self.track.source)
        self.btn_fav.setChecked(self.is_liked)
        self.btn_fav.setIcon(render_heart_icon(liked=self.is_liked, liked_color="#d94e69", size=18))
        self.btn_fav.setToolTip("Удалить из любимых треков" if self.is_liked else "Добавить в любимые треки")

    def _on_favorite_changed(self, changed, liked):
        track_id = getattr(changed, "track_id", changed)
        if changed is None or str(track_id) == str(self.track.track_id):
            self._refresh_like()

    def _toggle_like(self):
        fb = getattr(self, "fb_backend", None) or getattr(self.audio_player, "fb_backend", None)
        toggle_favorite(self.track, self.ym_backend, fb_backend=fb)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.source_badge.setVisible(True if self._always_show_source else (not self.compact and self.width() >= 510))

    def _show_track_menu(self):
        menu = QMenu(self)
        if self.audio_player:
            add = menu.addAction("Добавить в очередь")
            add.triggered.connect(self._enqueue)
        playlists = menu.addMenu("Добавить в плейлист")
        for playlist in self.stats.get_playlists():
            action = playlists.addAction(playlist["title"])
            action.triggered.connect(lambda checked=False, pid=playlist["id"]: self._add_to_playlist(pid))
        playlists.addSeparator()
        playlists.addAction("Новый плейлист…").triggered.connect(self._new_playlist)
        menu.addAction("Удалить из любимых" if self.is_liked else "В любимые треки").triggered.connect(self._toggle_like)
        menu.exec(self.btn_more.mapToGlobal(self.btn_more.rect().bottomLeft()))

    def _enqueue(self):
        added = self.audio_player.enqueue([self.track])
        self.message_requested.emit("Трек добавлен в очередь." if added else "Этот трек уже есть в очереди.")

    def _add_to_playlist(self, playlist_id):
        added = self.stats.add_to_playlist(playlist_id, self.track)
        if added is False:
            self.message_requested.emit("Этот трек уже есть в плейлисте.")
        else:
            self.message_requested.emit("Трек добавлен в плейлист.")

    def _new_playlist(self):
        title, accepted = QInputDialog.getText(self, "Новый плейлист", "Название:")
        if accepted and title.strip():
            try:
                playlist_id = self.stats.create_playlist(title)
            except ValueError as exc:
                self.message_requested.emit(str(exc))
                return
            self._add_to_playlist(playlist_id)

    def contextMenuEvent(self, event):
        self._show_track_menu()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self._click_on_release:
                self._press_pos = event.position().toPoint()
                event.accept()
                return
            if self._is_this_track_active() and self.audio_player:
                self.audio_player.toggle_play_pause()
            else:
                self.play_requested.emit(self.track)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self._click_on_release and event.button() == Qt.MouseButton.LeftButton:
            press_pos = self._press_pos
            self._press_pos = None
            if (
                press_pos is not None
                and (event.position().toPoint() - press_pos).manhattanLength() < QApplication.startDragDistance()
            ):
                if self._is_this_track_active() and self.audio_player:
                    self.audio_player.toggle_play_pause()
                else:
                    self.play_requested.emit(self.track)
            event.accept()
            return
        super().mouseReleaseEvent(event)


def _play_selected(tracks, on_play, selected) -> None:
    """Resolve the clicked row at play time so inserted rows cannot shift it."""
    try:
        row = tracks.index(selected)
    except ValueError:
        return
    on_play(tracks, row)


def _make_track_row(track_list, tracks, index, track, on_play, ym_backend=None, audio_player=None,
                    compact=False, message_callback=None, show_favorite=True, show_more=True,
                    on_remove=None, fb_backend=None, artist_callback=None, click_on_release: bool = False,
                    show_source: bool = False):
    item = QListWidgetItem()
    item.setSizeHint(QSize(0, 52 if compact else 62))
    item.setData(Qt.ItemDataRole.UserRole, index)
    track_list.insertItem(index, item)
    widget = TrackItemWidget(track, ym_backend=ym_backend, audio_player=audio_player,
                             compact=compact, show_favorite=show_favorite, show_more=show_more,
                             removable=on_remove is not None, fb_backend=fb_backend,
                             click_on_release=click_on_release, show_source=show_source)
    widget.play_requested.connect(
        lambda selected, lst=tracks, cb=on_play: _play_selected(lst, cb, selected))
    if message_callback:
        widget.message_requested.connect(message_callback)
    if on_remove:
        widget.remove_requested.connect(on_remove)
    if artist_callback:
        widget.artist_requested.connect(artist_callback)
    track_list.setItemWidget(item, widget)
    return item


def insert_track_row(track_list, tracks, index, track, on_play, *, ym_backend=None, audio_player=None,
                     compact=False, message_callback=None, show_favorite=True, show_more=True,
                     on_remove=None, fb_backend=None, artist_callback=None, click_on_release: bool = False,
                     show_source: bool = False):
    """Insert one row without rebuilding the rest of the list."""
    index = max(0, min(int(index), len(tracks)))
    tracks.insert(index, track)
    return _make_track_row(track_list, tracks, index, track, on_play, ym_backend, audio_player,
                           compact, message_callback, show_favorite, show_more, on_remove, fb_backend,
                           artist_callback, click_on_release=click_on_release, show_source=show_source)


def remove_track_row(track_list, tracks, index):
    """Remove one row without rebuilding the rest of the list."""
    if not 0 <= index < len(tracks):
        return False
    item = track_list.item(index)
    widget = track_list.itemWidget(item) if item is not None else None
    track_list.takeItem(index)
    if widget is not None:
        widget.deleteLater()
    tracks.pop(index)
    return True


def populate_tracks(track_list, tracks, on_play, ym_backend=None, audio_player=None, compact=False,
                    message_callback=None, show_favorite=True, show_more=True, on_remove=None, fb_backend=None,
                    artist_callback=None, click_on_release: bool = False, show_source: bool = False):
    bulk = getattr(track_list, "bulk_update", None)
    if bulk is not None:
        with bulk():
            track_list.clear()
            for index, track in enumerate(tracks):
                _make_track_row(track_list, tracks, index, track, on_play, ym_backend, audio_player,
                                compact, message_callback, show_favorite, show_more,
                                on_remove, fb_backend, artist_callback, click_on_release=click_on_release,
                                show_source=show_source)
        return
    track_list.clear()
    for index, track in enumerate(tracks):
        _make_track_row(track_list, tracks, index, track, on_play, ym_backend, audio_player,
                        compact, message_callback, show_favorite, show_more,
                        on_remove, fb_backend, artist_callback, click_on_release=click_on_release,
                        show_source=show_source)
    if hasattr(track_list, "sync_item_widget_widths"):
        track_list.sync_item_widget_widths()


class SearchView(QWidget):
    track_selected = pyqtSignal(list, int)
    message_requested = pyqtSignal(str)
    artist_requested = pyqtSignal(str, dict)

    def __init__(self, ym_backend, fb_backend, parent=None, audio_player=None):
        super().__init__(parent)
        self.ym_backend = ym_backend
        self.fb_backend = fb_backend
        self.audio_player = audio_player
        self.runner = TaskRunner.get_instance()
        self._tasks = []
        self._generation = 0
        self.query = ""
        self.ym_tracks = []
        self.sc_tracks = []
        self.current_tracks = []
        self._pending = set()
        self._errors = {}
        self._closed = False
        self._visuals_released = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)
        self.header = PageHeader("Поиск музыки", "Введите трек или исполнителя в овальном поиске сверху.")
        self.btn_refresh = QPushButton("Повторить поиск")
        self.btn_refresh.setEnabled(False)
        self.btn_refresh.clicked.connect(lambda: self.start_search(self.query))
        self.header.add_action(self.btn_refresh)
        layout.addWidget(self.header)
        self.status_label = QLabel("Яндекс Музыка и SoundCloud — в отдельных вкладках.")
        self.status_label.setObjectName("MutedLabel")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self.tabs = QTabWidget()
        self.ym_list = ResponsiveListWidget()
        self.sc_list = ResponsiveListWidget()
        for track_list in (self.ym_list, self.sc_list):
            track_list.setObjectName("TrackList")
            track_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            track_list.itemActivated.connect(lambda item, target=track_list: self._activate_item(target, item))
        self.tabs.addTab(self.ym_list, "Яндекс Музыка")
        self.tabs.addTab(self.sc_list, "SoundCloud")
        layout.addWidget(self.tabs, 1)
        self.empty_state = EmptyState("Музыка найдётся", "Начните с имени исполнителя или названия песни.")
        layout.addWidget(self.empty_state)
        self.track_list = self.ym_list

    def show_recent_tracks(self):
        if self._closed or self.query or self._pending:
            return
        self.header.title_label.setText("Поиск музыки")
        self.header.description_label.setText("Недавно прослушанное. Для нового запроса нажми строку поиска сверху.")
        self._on_results_ready(StatsManager.get_instance().get_recent_tracks(limit=100))
        self.btn_refresh.setEnabled(False)

    def start_search(self, query=None, *, remember=True):
        query = (query if query is not None else self.query).strip()
        if not query or self._closed:
            return
        self.cancel_tasks()
        self.query = query
        self._generation += 1
        generation = self._generation
        if remember:
            StatsManager.get_instance().add_recent_search(query)
        self.header.title_label.setText("Результаты поиска")
        self.header.description_label.setText(f"«{query}»")
        self.ym_tracks, self.sc_tracks, self.current_tracks = [], [], []
        self._raw_ym_tracks, self._raw_sc_tracks = [], []
        self._rendered_ym_sig = None
        self._rendered_sc_sig = None
        self._errors = {}
        self._pending = {"yandex", "soundcloud"}
        self.ym_list.clear()
        self.sc_list.clear()
        self.empty_state.hide()
        self.btn_refresh.setEnabled(False)
        self.status_label.setText("Ищем в Яндекс Музыке и SoundCloud…")
        for source, backend in (("yandex", self.ym_backend), ("soundcloud", self.fb_backend)):
            self._tasks.append(self.runner.submit(
                lambda b=backend, q=query: b.search_tracks(q, limit=30) if b else [],
                lambda tracks, s=source, g=generation: self._source_ready(g, s, tracks),
                lambda error, s=source, g=generation: self._source_ready(g, s, [], error),
            ))

    def _source_ready(self, generation, source, tracks, error=None):
        if generation != self._generation or self._closed:
            return
        self._pending.discard(source)
        if error:
            self._errors[source] = type(error).__name__
        if source == "yandex":
            self._raw_ym_tracks = list(tracks or [])
        else:
            self._raw_sc_tracks = list(tracks or [])
        results = prepare_search_results(self._raw_ym_tracks, self._raw_sc_tracks, self.query)
        self.ym_tracks = results.ym_tracks
        self.sc_tracks = results.sc_tracks
        self.current_tracks = results.merged_tracks
        self._render_results()

    @staticmethod
    def _tracks_signature(tracks):
        return tuple(
            (
                str(getattr(t, "source", "") or ""),
                str(getattr(t, "track_id", "") or ""),
                str(getattr(t, "title", "") or ""),
                str(getattr(t, "artist", "") or ""),
                bool((getattr(t, "extra", None) or {}).get("is_fallback_active")),
            )
            for t in (tracks or ())
        )

    def _render_results(self):
        self._visuals_released = False
        ym_sig = self._tracks_signature(self.ym_tracks)
        if ym_sig != getattr(self, "_rendered_ym_sig", None):
            self._rendered_ym_sig = ym_sig
            populate_tracks(self.ym_list, self.ym_tracks, self.track_selected.emit, self.ym_backend, self.audio_player,
                            message_callback=self.message_requested.emit,
                            artist_callback=self.artist_requested.emit)
        sc_sig = self._tracks_signature(self.sc_tracks)
        if sc_sig != getattr(self, "_rendered_sc_sig", None):
            self._rendered_sc_sig = sc_sig
            populate_tracks(self.sc_list, self.sc_tracks, self.track_selected.emit, self.ym_backend, self.audio_player,
                            message_callback=self.message_requested.emit,
                            artist_callback=self.artist_requested.emit)
        self.tabs.setTabText(0, f"Яндекс Музыка · {len(self.ym_tracks)}")
        self.tabs.setTabText(1, f"SoundCloud · {len(self.sc_tracks)}")
        total = len(self.ym_tracks) + len(self.sc_tracks)
        if self._pending:
            pending = "SoundCloud" if "soundcloud" in self._pending else "Яндекс Музыке"
            self.status_label.setText(f"Найдено {total}. Ещё ищем в {pending}… Уже можно выбрать трек.")
        else:
            self.btn_refresh.setEnabled(True)
            reserves = sum(bool(track.fallback_stream_url) for track in self.ym_tracks)
            self.status_label.setText(f"Найдено {total} треков. Резервных версий: {reserves}. Нажмите на трек, чтобы слушать.")
            if self._errors:
                names = ", ".join("Яндекс Музыка" if source == "yandex" else "SoundCloud" for source in self._errors)
                self.status_label.setText(f"Найдено {total} треков. Не ответили: {names}. Уже найденную музыку можно слушать.")
            self.empty_state.setVisible(total == 0)
            if total == 0:
                self.empty_state.title_label.setText("Ничего не найдено")
                self.empty_state.description_label.setText("Попробуйте другой запрос. Проверьте сервисы и прокси в настройках.")
                self.status_label.setText("Поиск завершён без результатов.")
            if not self.ym_tracks and self.sc_tracks:
                self.tabs.setCurrentIndex(1)

    def _on_results_ready(self, tracks):
        self.ym_tracks = [track for track in tracks if track.source != "soundcloud"]
        self.sc_tracks = [track for track in tracks if track.source == "soundcloud"]
        self.current_tracks = tracks
        self._pending.clear()
        self._render_results()

    def _activate_item(self, target, item):
        tracks = self.ym_tracks if target is self.ym_list else self.sc_tracks
        row = target.row(item)
        if 0 <= row < len(tracks):
            self.track_selected.emit(tracks, row)

    def cancel_tasks(self):
        for task in self._tasks:
            self.runner.cancel(task)
        self._tasks.clear()

    def release_visual_caches(self):
        """Drop rendered search track rows while keeping lightweight metadata."""
        self.ym_list.clear()
        self.sc_list.clear()
        self._rendered_ym_sig = None
        self._rendered_sc_sig = None
        self._visuals_released = True

    def restore_visual_caches(self):
        """Rebuild search rows after returning from background mode."""
        if not getattr(self, "_visuals_released", False):
            return
        self._visuals_released = False
        if self.ym_tracks or self.sc_tracks:
            self._render_results()

    def showEvent(self, event):
        super().showEvent(event)
        self.restore_visual_caches()

    def shutdown(self):
        self._closed = True
        self._generation += 1
        self.cancel_tasks()
