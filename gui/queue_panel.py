from contextlib import nullcontext

from PyQt6.QtCore import Qt, QSize, QTimer, QSignalBlocker, pyqtSignal
from PyQt6.QtWidgets import QFrame, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QListWidgetItem, QSizePolicy

from core.cover_loader import TrackCoverWidget
from core.artist_backend import parse_track_artists
from .components import ElidingLabel, ClickableArtistLabel, EmptyState, DraggableTrackListWidget, icon_button
from .icons import render_close_icon, render_play_icon, render_trash_icon
from .search_view import format_sec


class QueueRow(QWidget):
    selected = pyqtSignal(int)
    play_requested = pyqtSignal(int)
    artist_requested = pyqtSignal(str, dict)

    def __init__(self, track, index, current=False, playing=False, parent=None):
        super().__init__(parent)
        self.index = index
        self.track = track
        self.current = bool(current)
        self.playing = bool(playing)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        row = QHBoxLayout(self)
        row.setContentsMargins(5, 4, 7, 4)
        row.setSpacing(7)
        self.btn_play = icon_button(render_play_icon(size=16), "Воспроизвести этот трек из очереди", 26)
        self.btn_play.clicked.connect(lambda: self.play_requested.emit(self.index))
        row.addWidget(self.btn_play)
        cover = TrackCoverWidget(size=34, radius=6)
        cover.load_url(track.cover_url)
        row.addWidget(cover)
        meta = QWidget()
        meta.setMinimumWidth(0)
        meta.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        column = QVBoxLayout(meta)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(1)
        title = ElidingLabel(track.title)
        title.setObjectName("AccentLabel" if current else "TrackTitle")
        title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        column.addWidget(title)
        prefix = "Сейчас играет" if playing else "Текущий трек"
        display_artist = f"{prefix} · {track.artist}" if current else f"{index + 1} · {track.artist}"
        artist = ClickableArtistLabel(display_artist)
        artist.setObjectName("MutedLabel")
        artist.set_artists(parse_track_artists(track), display_artist)
        artist.artist_clicked.connect(self.artist_requested.emit)
        column.addWidget(artist)
        self.title_label = title
        self.artist_label = artist
        row.addWidget(meta, 1)
        duration = QLabel(format_sec(track.duration_sec))
        duration.setObjectName("PlayerTimer")
        duration.setFixedWidth(33)
        duration.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        row.addWidget(duration)

    def set_playing(self, playing):
        if not self.current:
            return
        self.playing = bool(playing)
        prefix = "Сейчас играет" if playing else "Текущий трек"
        self.artist_label.set_artists(parse_track_artists(self.track), f"{prefix} · {self.track.artist}")

    def set_row_state(self, index, current=False, playing=False):
        self.index = index
        self.current = bool(current)
        self.playing = bool(playing)
        target_name = "AccentLabel" if self.current else "TrackTitle"
        if self.title_label.objectName() != target_name:
            self.title_label.setObjectName(target_name)
            st = self.title_label.style()
            if st is not None:
                st.unpolish(self.title_label)
                st.polish(self.title_label)
        prefix = "Сейчас играет" if self.playing else "Текущий трек"
        display_artist = f"{prefix} · {self.track.artist}" if self.current else f"{index + 1} · {self.track.artist}"
        self.artist_label.set_artists(parse_track_artists(self.track), display_artist)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.selected.emit(self.index)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        event.ignore()

    def mouseReleaseEvent(self, event):
        event.ignore()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.play_requested.emit(self.index)
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)


class QueuePanel(QFrame):
    closed = pyqtSignal()
    queue_cleared = pyqtSignal()
    artist_requested = pyqtSignal(str, dict)

    def __init__(self, audio_player, parent=None):
        super().__init__(parent)
        self.audio_player = audio_player
        self.setObjectName("QueuePanel")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        header = QHBoxLayout()
        title = QLabel("Очередь")
        title.setObjectName("SectionTitle")
        header.addWidget(title, 1)
        self.count_label = QLabel("0 треков")
        self.count_label.setObjectName("MutedLabel")
        header.addWidget(self.count_label)
        self.btn_close = icon_button(render_close_icon(), "Закрыть очередь", 28)
        self.btn_close.clicked.connect(self.close_panel)
        header.addWidget(self.btn_close)
        layout.addLayout(header)
        self.status_label = QLabel("Треки, которые будут звучать дальше")
        self.status_label.setObjectName("MutedLabel")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self.track_list = DraggableTrackListWidget()
        self.track_list.setObjectName("QueueList")
        self.track_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.track_list.currentRowChanged.connect(self._update_actions)
        self.track_list.row_reordered.connect(self._on_row_reordered)
        self.track_list.itemActivated.connect(lambda item: self.audio_player.play_track_at(self.track_list.row(item)))
        layout.addWidget(self.track_list, 1)
        self.empty_state = EmptyState("Очередь пуста", "Добавляй треки через меню ⋯ в поиске, любимых или медиатеке.")
        layout.addWidget(self.empty_state)
        actions = QHBoxLayout()
        self.btn_clear = QPushButton("Очистить следующие")
        self.btn_clear.clicked.connect(self._clear_upcoming)
        actions.addWidget(self.btn_clear)
        actions.addStretch(1)
        self.btn_remove = icon_button(render_trash_icon(), "Удалить выбранный трек из очереди", 32)
        self.btn_remove.clicked.connect(self._remove_selected)
        actions.addWidget(self.btn_remove)
        layout.addLayout(actions)
        hint = QLabel("Перетаскивай треки для изменения порядка · двойной щелчок — играть")
        hint.setObjectName("MutedLabel")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self.refresh)
        self._queue_keys = []
        self._last_current_index = -1
        audio_player.queue_updated.connect(self._schedule_refresh)
        audio_player.track_changed.connect(self._on_track_changed)
        audio_player.state_changed.connect(self._on_state_changed)
        self.hide()

    @staticmethod
    def _track_key(track):
        return (str(getattr(track, "source", "") or ""), str(getattr(track, "track_id", "") or ""))

    def _on_track_changed(self, *args):
        if not self.isVisible():
            return
        queue = self.audio_player.queue
        new_keys = [self._track_key(t) for t in queue]
        if new_keys != self._queue_keys or self.track_list.count() != len(queue):
            self._schedule_refresh()
            return
        current = self.audio_player.current_index
        playing = bool(self.audio_player.is_playing)
        for idx in {self._last_current_index, current}:
            if 0 <= idx < self.track_list.count():
                item = self.track_list.item(idx)
                widget = self.track_list.itemWidget(item) if item is not None else None
                if widget is not None and hasattr(widget, "set_row_state"):
                    widget.set_row_state(idx, idx == current, playing and idx == current)
        self._last_current_index = current
        self.status_label.setText(
            f"Текущий трек {current + 1} из {len(queue)} · далее {max(0, len(queue) - current - 1)}"
            if queue
            else "Треки, которые будут звучать дальше"
        )
        self._update_actions()

    def _schedule_refresh(self, *args):
        if self.isVisible():
            self._refresh_timer.start(0)

    def _on_state_changed(self, playing):
        # Pause/resume only changes the label of the current row; rebuilding a
        # long queue (with cover disk reads) on every Space press was a freeze.
        if not self.isVisible():
            return
        item = self.track_list.item(self.audio_player.current_index)
        widget = self.track_list.itemWidget(item) if item is not None else None
        if widget is not None and hasattr(widget, "set_playing"):
            widget.set_playing(bool(playing))

    def refresh(self):
        queue = self.audio_player.queue
        selected_row = self.track_list.currentRow()
        selected_item = self.track_list.currentItem()
        selected_track = selected_item.data(Qt.ItemDataRole.UserRole) if selected_item else None
        blocker = QSignalBlocker(self.track_list)
        bulk = getattr(self.track_list, "bulk_update", None)
        with (bulk() if bulk is not None else nullcontext()):
            self.track_list.clear()
            for index, track in enumerate(queue):
                item = QListWidgetItem(self.track_list)
                item.setSizeHint(QSize(0, 56))
                item.setData(Qt.ItemDataRole.UserRole, track)
                widget = QueueRow(track, index, index == self.audio_player.current_index, self.audio_player.is_playing)
                widget.selected.connect(self._select_row)
                widget.play_requested.connect(self.audio_player.play_track_at)
                widget.artist_requested.connect(self.artist_requested.emit)
                self.track_list.setItemWidget(item, widget)
        if selected_track in queue:
            selected_row = queue.index(selected_track)
        elif selected_row < 0:
            selected_row = self.audio_player.current_index
        self.track_list.setCurrentRow(min(selected_row, len(queue) - 1))
        del blocker
        self.track_list.setVisible(bool(queue))
        self.empty_state.setVisible(not queue)
        self.count_label.setText(f"{len(queue)} треков")
        current = self.audio_player.current_index
        self._queue_keys = [self._track_key(t) for t in queue]
        self._last_current_index = current
        self.status_label.setText(f"Текущий трек {current + 1} из {len(queue)} · далее {max(0, len(queue) - current - 1)}" if queue else "Треки, которые будут звучать дальше")
        self._update_actions()

    def _select_row(self, index):
        self.track_list.setCurrentRow(index)
        self.track_list.setFocus(Qt.FocusReason.MouseFocusReason)

    def _update_actions(self, *args):
        row = self.track_list.currentRow()
        count = len(self.audio_player.queue)
        self.btn_remove.setEnabled(0 <= row < count and row != self.audio_player.current_index)
        self.btn_clear.setEnabled(count > self.audio_player.current_index + 1)

    def _on_row_reordered(self, from_idx, to_idx):
        if self.audio_player.move_in_queue(from_idx, to_idx):
            self.refresh()

    def _remove_selected(self):
        if self.audio_player.remove_from_queue(self.track_list.currentRow()):
            self.refresh()

    def _clear_upcoming(self):
        self.queue_cleared.emit()  # Stop infinite radio refilling before clearing it.
        self.audio_player.clear_upcoming()
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def close_panel(self):
        self.hide()
        self.closed.emit()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close_panel()
            event.accept()
        elif event.key() == Qt.Key.Key_Delete:
            self._remove_selected()
            event.accept()
        else:
            super().keyPressEvent(event)

    def shutdown(self):
        self._refresh_timer.stop()
        for sig, slot in (
            (self.audio_player.queue_updated, self._schedule_refresh),
            (self.audio_player.track_changed, self._on_track_changed),
            (self.audio_player.state_changed, self._on_state_changed),
        ):
            try:
                sig.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        self.hide()
