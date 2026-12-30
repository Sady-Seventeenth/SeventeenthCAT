"""Local and cached cloud likes, usable even without a Yandex account."""

import time

from PyQt6.QtCore import Qt, QSize, QPoint, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTabWidget, QListWidgetItem, QFrame, QStackedWidget, QFileDialog, QMessageBox,
)

from core.stats_manager import StatsManager, FAVORITES_PLAYLIST_ID
from core.tasks import TaskRunner
from .components import PageHeader, EmptyState, ResponsiveListWidget, icon_button
from .icons import render_settings_icon
from .playlist_settings import PlaylistSettingsPage
from .search_view import (
    populate_tracks, track_signature, insert_track_row, remove_track_row, _play_selected)


class FavoritesView(QWidget):
    track_selected = pyqtSignal(list, int)
    tracks_changed = pyqtSignal()
    auth_requested = pyqtSignal()
    message_requested = pyqtSignal(str)
    artist_requested = pyqtSignal(str, dict)

    def __init__(self, ym_backend, parent=None, audio_player=None, fb_backend=None):
        super().__init__(parent)
        self.ym_backend = ym_backend
        self.fb_backend = fb_backend or getattr(parent, "fb_backend", None)
        self.audio_player = audio_player
        self.stats = StatsManager.get_instance()
        self.runner = TaskRunner.get_instance()
        self.tracks = []
        self.ym_tracks = []
        self.sc_tracks = []
        self._incoming_tracks = []
        self._local_dirty = True
        self._signatures = {}
        self._order = ()
        self._task = None
        self._task_token = None
        self._sc_task = None
        self._sc_task_token = None
        self._sc_generation = 0
        self._sync_task = None
        self._sync_dialog = None
        self._generation = 0
        self._closed = False
        self._last_attempt = 0.0
        self._last_sc_attempt = 0.0
        self._attempted_token = None
        self._attempted_sc_token = None
        self._synced_token = None
        self._synced_sc_token = None
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self._render_local)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)
        self.header = PageHeader("Любимые треки", "Твои лайки из Яндекс Музыки, SoundCloud и локальных файлов")
        self.sub_title = self.header.description_label

        self.btn_play_all = QPushButton("Слушать всё")
        self.btn_play_all.setProperty("class", "accent-btn")
        self.btn_play_all.clicked.connect(self._play_all)
        self.header.add_action(self.btn_play_all)

        self.btn_refresh = QPushButton("Обновить")
        self.btn_refresh.clicked.connect(lambda: self.load_favorites(force=True))
        self.header.add_action(self.btn_refresh)

        self.btn_playlist_settings = icon_button(
            render_settings_icon(size=18), "Настройки плейлиста", 34
        )
        self.btn_playlist_settings.clicked.connect(self._open_settings_page)
        self.header.add_action(self.btn_playlist_settings)
        layout.addWidget(self.header)

        self.content_stack = QStackedWidget()
        layout.addWidget(self.content_stack, 1)

        self.tracks_page = QWidget()
        tracks_page_layout = QVBoxLayout(self.tracks_page)
        tracks_page_layout.setContentsMargins(0, 0, 0, 0)
        tracks_page_layout.setSpacing(12)

        self.auth_banner = QFrame()
        self.auth_banner.setObjectName("SettingsCard")
        auth_row = QHBoxLayout(self.auth_banner)
        auth_row.setContentsMargins(14, 10, 14, 10)
        description = QLabel("Локальные лайки доступны всегда. Войди, чтобы добавить любимую музыку из Яндекса.")
        description.setObjectName("MutedLabel")
        description.setWordWrap(True)
        auth_row.addWidget(description, 1)
        self.btn_qr_login = QPushButton("Войти по QR")
        self.btn_qr_login.clicked.connect(self.auth_requested.emit)
        auth_row.addWidget(self.btn_qr_login)
        tracks_page_layout.addWidget(self.auth_banner)

        self.status_lbl = QLabel("")
        self.status_lbl.setObjectName("MutedLabel")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setTextFormat(Qt.TextFormat.PlainText)
        tracks_page_layout.addWidget(self.status_lbl)

        # Double playlist tabs: Yandex Music and SoundCloud (same as SearchView)
        self.tabs = QTabWidget()
        self.ym_list = ResponsiveListWidget()
        self.sc_list = ResponsiveListWidget()
        for track_list in (self.ym_list, self.sc_list):
            track_list.setObjectName("TrackList")
            track_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.ym_list.itemActivated.connect(lambda item: self._activate_item(self.ym_list, self.ym_tracks, item))
        self.sc_list.itemActivated.connect(lambda item: self._activate_item(self.sc_list, self.sc_tracks, item))
        self.tabs.addTab(self.ym_list, "Яндекс Музыка")
        self.tabs.addTab(self.sc_list, "SoundCloud")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        tracks_page_layout.addWidget(self.tabs, 1)

        # Backwards compatibility alias for external references
        self.track_list = self.ym_list

        self.empty_state = EmptyState("Здесь будут твои любимые", "Нажми сердечко у любого трека. Лайки сохраняются и после перезапуска.")
        tracks_page_layout.addWidget(self.empty_state)
        self.content_stack.addWidget(self.tracks_page)

        self.settings_page = PlaylistSettingsPage()
        self.settings_page.back_requested.connect(lambda: self.content_stack.setCurrentWidget(self.tracks_page))
        self.settings_page.sync_requested.connect(self.sync_libraries)
        self.settings_page.cover_widget.clicked.connect(self._choose_favorites_cover)
        self.settings_page.btn_set_cover.clicked.connect(self._choose_favorites_cover)
        self.settings_page.btn_reset_cover.clicked.connect(self._reset_favorites_cover)
        self.btn_sync = self.settings_page.btn_sync
        self.content_stack.addWidget(self.settings_page)

        self.stats.favorite_changed.connect(self._schedule_refresh)
        # The first paint happens in showEvent; building every favorite row in
        # the constructor delays startup for large libraries.
        self.update_auth_state()

    def _schedule_refresh(self, *args):
        if self._closed:
            return
        self._local_dirty = True
        # Hidden pages must not rebuild thousands of rows; showEvent renders
        # the pending change when the page becomes visible.
        if not self.isVisible():
            return
        self._refresh_timer.start(0)

    def _insert_row(self, track, global_index):
        is_sc = track.source == "soundcloud"
        sublist = self.sc_tracks if is_sc else self.ym_tracks
        list_widget = self.sc_list if is_sc else self.ym_list
        sub_index = sum(1 for t in self.tracks[:global_index]
                        if (t.source == "soundcloud") == is_sc)
        insert_track_row(
            list_widget, sublist, sub_index, track,
            self._play_sc_row if is_sc else self._play_ym_row,
            ym_backend=self.ym_backend, audio_player=self.audio_player,
            message_callback=self.message_requested.emit, fb_backend=self.fb_backend,
            artist_callback=self.artist_requested.emit)
        self.tracks.insert(global_index, track)
        return True

    def _remove_row(self, global_index):
        track = self.tracks[global_index]
        is_sc = track.source == "soundcloud"
        sublist = self.sc_tracks if is_sc else self.ym_tracks
        list_widget = self.sc_list if is_sc else self.ym_list
        sub_index = sum(1 for t in self.tracks[:global_index]
                        if (t.source == "soundcloud") == is_sc)
        remove_track_row(list_widget, sublist, sub_index)
        if 0 <= global_index < len(self.tracks):
            self.tracks.pop(global_index)
        return True

    def _apply_single_change(self, order):
        old = self._order
        if not old:
            return False
        if len(order) == len(old) + 1:
            added = [tid for tid in order if tid not in set(old)]
            if len(added) != 1:
                return False
            track_id = added[0]
            track = next((t for t in self._incoming_tracks
                          if f"{t.source}:{t.track_id}" == track_id), None)
            if track is None:
                return False
            return self._insert_row(track, order.index(track_id))
        if len(order) == len(old) - 1:
            gone = [tid for tid in old if tid not in set(order)]
            if len(gone) != 1:
                return False
            global_index = old.index(gone[0])
            if not 0 <= global_index < len(self.tracks):
                return False
            return self._remove_row(global_index)
        return False

    def _rebuild_lists(self, tracks):
        self.tracks = tracks
        self.ym_tracks = [t for t in tracks if t.source != "soundcloud"]
        self.sc_tracks = [t for t in tracks if t.source == "soundcloud"]
        for target in (self.ym_list, self.sc_list):
            target.setUpdatesEnabled(False)
        try:
            populate_tracks(
                self.ym_list, self.ym_tracks, self._play_ym_row,
                self.ym_backend, self.audio_player, message_callback=self.message_requested.emit,
                fb_backend=self.fb_backend, artist_callback=self.artist_requested.emit
            )
            populate_tracks(
                self.sc_list, self.sc_tracks, self._play_sc_row,
                self.ym_backend, self.audio_player, message_callback=self.message_requested.emit,
                fb_backend=self.fb_backend, artist_callback=self.artist_requested.emit
            )
        finally:
            for target in (self.ym_list, self.sc_list):
                target.setUpdatesEnabled(True)

    def _render_local(self):
        if self._closed or not self._local_dirty:
            return
        if not self.isVisible():
            # Keep the data model current for callers (cloud sync, tests) but
            # do not build widgets for a page the user is not looking at.
            tracks = self.stats.get_local_favorites()
            self.tracks = tracks
            self.ym_tracks = [t for t in tracks if t.source != "soundcloud"]
            self.sc_tracks = [t for t in tracks if t.source == "soundcloud"]
            self._order = ()
            self._signatures = {}
            return
        self._refresh_timer.stop()
        tracks = self.stats.get_local_favorites()
        order = tuple(f"{track.source}:{track.track_id}" for track in tracks)
        signatures = {f"{track.source}:{track.track_id}": track_signature(track) for track in tracks}
        self._local_dirty = False
        if order == self._order and signatures == self._signatures:
            self._update_local_status()
            return
        self._incoming_tracks = tracks
        incremental = self._apply_single_change(order)
        if not incremental:
            self._rebuild_lists(tracks)
        self.tabs.setTabText(0, f"Яндекс Музыка · {len(self.ym_tracks)}")
        self.tabs.setTabText(1, f"SoundCloud · {len(self.sc_tracks)}")
        self._order = order
        self._signatures = signatures
        self._update_local_status()
        self.tracks_changed.emit()

    def _update_local_status(self):
        total = len(self.tracks)
        has_tracks = total > 0
        self.tabs.setVisible(has_tracks)
        self.empty_state.setVisible(not has_tracks)
        self.btn_play_all.setEnabled(has_tracks)
        if not self.ym_tracks and self.sc_tracks:
            self.tabs.setCurrentIndex(1)
        elif not self.sc_tracks and self.ym_tracks and self.tabs.currentIndex() == 1:
            self.tabs.setCurrentIndex(0)
        if self._task is None and self._sync_task is None:
            reserves = sum(bool(getattr(t, "fallback_stream_url", None)) for t in self.ym_tracks)
            status_text = f"{total} любимых треков (Яндекс: {len(self.ym_tracks)}, SoundCloud: {len(self.sc_tracks)})"
            if reserves:
                status_text += f" · Резервных версий SC: {reserves}"
            status_text += " · нажми на трек, чтобы слушать."
            self.status_lbl.setText(status_text)

    def _play_ym_row(self, tracks, row):
        if 0 <= row < len(self.ym_tracks):
            self.track_selected.emit(self.ym_tracks, row)

    def _play_sc_row(self, tracks, row):
        if 0 <= row < len(self.sc_tracks):
            self.track_selected.emit(self.sc_tracks, row)

    def _activate_item(self, target_list, tracks, item):
        row = target_list.row(item)
        if 0 <= row < len(tracks):
            self.track_selected.emit(tracks, row)

    def _play_all(self):
        active = self.ym_tracks if self.tabs.currentIndex() == 0 else self.sc_tracks
        if not active:
            active = self.sc_tracks if self.tabs.currentIndex() == 0 else self.ym_tracks
        if not active:
            active = self.tracks
        if active:
            self.track_selected.emit(active, 0)

    def showEvent(self, event):
        super().showEvent(event)
        self._render_local()

    def update_auth_state(self):
        authorized = bool(self.ym_backend and self.ym_backend.is_authorized)
        token = self.ym_backend.token if authorized else None
        self.auth_banner.setVisible(not authorized)
        self.btn_qr_login.setVisible(not authorized)
        if self._task is not None and token != self._task_token:
            self._generation += 1
            self.runner.cancel(self._task)
            self._task = None
            self._task_token = None
            self.btn_refresh.setEnabled(True)
        if not authorized:
            self._synced_token = None
            self._attempted_token = None
            self._last_attempt = 0.0
            self.btn_refresh.setEnabled(True)
        sc_authorized = bool(self.fb_backend and self.fb_backend.is_authorized)
        sc_token = getattr(self.fb_backend, "soundcloud_token", "") if sc_authorized else None
        if self._sc_task is not None and sc_token != self._sc_task_token:
            self._sc_generation += 1
            self.runner.cancel(self._sc_task)
            self._sc_task = None
            self._sc_task_token = None
            self.btn_refresh.setEnabled(True)
        if not sc_authorized:
            self._synced_sc_token = None
            self._attempted_sc_token = None
            self._last_sc_attempt = 0.0

    def _on_tab_changed(self, index):
        if index == 1 and self.fb_backend and self.fb_backend.is_authorized:
            self._load_sc_favorites()

    def load_favorites(self, force=False):
        if self._closed:
            return
        self.update_auth_state()
        self._render_local()
        if self.fb_backend and self.fb_backend.is_authorized:
            self._load_sc_favorites(force=force)
        if not self.ym_backend or not self.ym_backend.is_authorized:
            return
        token = self.ym_backend.token
        if self._task is not None and not force:
            return
        if not force and token == self._synced_token:
            return
        if not force and token == self._attempted_token and time.monotonic() - self._last_attempt < 60:
            return
        if self._task is not None:
            self.runner.cancel(self._task)
        self._generation += 1
        generation = self._generation
        self._attempted_token = token
        self._last_attempt = time.monotonic()
        self._task_token = token
        self.btn_refresh.setEnabled(False)
        self.status_lbl.setText("Синхронизируем лайки с Яндексом… Сохранённые треки уже можно слушать.")
        self._task = self.runner.submit(
            lambda: self.ym_backend.get_liked_tracks(limit=None, strict=True),
            lambda tracks, g=generation, t=token: self._on_cloud_loaded(g, t, tracks),
            lambda error, g=generation, t=token: self._on_sync_error(g, t, error),
        )

    def _load_sc_favorites(self, force=False):
        if self._closed or not self.fb_backend or not self.fb_backend.is_authorized:
            return
        token = getattr(self.fb_backend, "soundcloud_token", "")
        if self._sc_task is not None and not force:
            return
        if not force and token == self._synced_sc_token:
            return
        if not force and token == self._attempted_sc_token and time.monotonic() - self._last_sc_attempt < 60:
            return
        if self._sc_task is not None:
            self.runner.cancel(self._sc_task)
        self._sc_generation += 1
        generation = self._sc_generation
        self._attempted_sc_token = token
        self._last_sc_attempt = time.monotonic()
        self._sc_task_token = token
        self.btn_refresh.setEnabled(False)
        self.status_lbl.setText("Импортируем лайки из SoundCloud…")
        self._sc_task = self.runner.submit(
            lambda: self.fb_backend.get_user_likes(limit=None),
            lambda tracks, g=generation, t=token: self._on_sc_cloud_loaded(g, t, tracks),
            lambda error, g=generation, t=token: self._on_sc_sync_error(g, t, error),
        )

    def _on_sc_cloud_loaded(self, generation, token, tracks):
        if self._closed or generation != self._sc_generation:
            return
        self._sc_task = None
        self._sc_task_token = None
        self._synced_sc_token = token
        if tracks:
            self.stats.import_cloud_favorites(tracks)
        self.btn_refresh.setEnabled(self._task is None and self._sc_task is None)
        self._local_dirty = True
        self._render_local()
        total = self.stats.get_favorite_count()
        self.status_lbl.setText(
            f"{total} любимых треков · лайки SoundCloud импортированы.")

    def _on_sc_sync_error(self, generation, token, error):
        if self._closed or generation != self._sc_generation:
            return
        self._sc_task = None
        self._sc_task_token = None
        self.btn_refresh.setEnabled(self._task is None and self._sc_task is None)
        message = str(error) if error else "SoundCloud не ответил."
        if "токен" in message.lower() or "авториз" in message.lower():
            message += " Войдите в SoundCloud заново в настройках."
        self.status_lbl.setText(f"Импорт лайков SoundCloud не удался: {message}")

    def _on_cloud_loaded(self, generation, token, tracks):
        if self._closed or generation != self._generation or token != self.ym_backend.token:
            return
        self._task = None
        self._task_token = None
        self._synced_token = token
        self.stats.import_cloud_favorites(tracks)
        self.btn_refresh.setEnabled(self._task is None and self._sc_task is None)
        self._render_local()
        self.status_lbl.setText(f"{len(self.tracks)} любимых треков · облачные лайки синхронизированы.")

    def _on_sync_error(self, generation, token, error):
        if self._closed or generation != self._generation or token != self.ym_backend.token:
            return
        self._task = None
        self._task_token = None
        self.btn_refresh.setEnabled(self._task is None and self._sc_task is None)
        self.status_lbl.setText("Яндекс не ответил. Сохранённые лайки остались на месте; попробуй обновить позже.")

    def _open_settings_page(self):
        self._refresh_settings_page()
        self.content_stack.setCurrentWidget(self.settings_page)

    def _refresh_settings_page(self):
        info = self.stats.get_playlist_cover_info(FAVORITES_PLAYLIST_ID, max_covers=8, pool_limit=16)
        self.settings_page.configure(
            title="Любимые треки",
            is_favorites=True,
            custom_path=info.get("custom_path", ""),
            cover_urls=info.get("track_cover_urls", []),
            cover_pool=info.get("cover_pool", []),
            mode="favorites",
        )

    def _choose_favorites_cover(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите обложку плейлиста",
            "",
            "Изображения (*.png *.jpg *.jpeg *.webp)",
        )
        if not path:
            return
        try:
            self.stats.set_playlist_cover(FAVORITES_PLAYLIST_ID, path)
            self._refresh_settings_page()
            self.message_requested.emit("Обложка плейлиста обновлена.")
        except Exception as exc:
            QMessageBox.warning(self, "Не удалось загрузить обложку", str(exc))

    def _reset_favorites_cover(self):
        self.stats.clear_playlist_cover(FAVORITES_PLAYLIST_ID)
        self._refresh_settings_page()
        self.message_requested.emit("Обложка плейлиста сброшена.")

    def sync_libraries(self):
        """Opens interactive synchronization and import dialog."""
        if self._closed:
            return
        from .sync_dialog import SyncDialog
        dlg = SyncDialog(self.ym_backend, self.fb_backend, parent=self.window())
        self._sync_dialog = dlg
        dlg.sync_applied.connect(self._on_sync_applied)
        try:
            dlg.exec()
        finally:
            if self._sync_dialog is dlg:
                self._sync_dialog = None
            dlg.deleteLater()

    def _on_sync_applied(self, added_count: int):
        self._local_dirty = True
        self._render_local()
        msg = f"Библиотеки синхронизированы. Найдено и добавлено новых треков: {added_count}."
        self.status_lbl.setText(f"{msg} Всего любимых треков: {len(self.tracks)}.")
        self.message_requested.emit(msg)

    def shutdown(self):
        self._closed = True
        self._generation += 1
        self._refresh_timer.stop()
        if self._sync_dialog is not None:
            self._sync_dialog.reject()
            self._sync_dialog = None
        if self._task is not None:
            self.runner.cancel(self._task)
        if self._sc_task is not None:
            self.runner.cancel(self._sc_task)
        if self._sync_task is not None:
            self.runner.cancel(self._sync_task)
        self._task = None
        self._task_token = None
        self._sc_task = None
        self._sc_task_token = None
        self._sync_task = None
