"""Wallpaper-themed lyrics/karaoke with safe asynchronous track switching."""

from bisect import bisect_right

from PyQt6.QtCore import Qt, QPoint, QTimer, QPropertyAnimation, QEasingCurve, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QFrame, QApplication, QSizeGrip, QSizePolicy,
)

from core.lyrics_backend import LyricsBackend, LyricsData
from core.cover_loader import TrackCoverWidget
from core.tasks import TaskRunner
from core.artist_backend import parse_track_artists
from .components import ElidingLabel, ClickableArtistLabel, icon_button, repolish
from .icons import render_close_icon


class LyricLineWidget(QLabel):
    clicked = pyqtSignal(int)

    def __init__(self, line, index, parent=None):
        super().__init__(line.text or "•••", parent)
        self.line, self.index = line, index
        self.is_active = False
        self.setObjectName("LyricLine")
        self.setProperty("active", False)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Перейти к этой строке")
        self.setAccessibleName(line.text or "Музыкальная пауза")

    def set_active(self, active):
        if self.is_active != active:
            self.is_active = bool(active)
            self.setProperty("active", self.is_active)
            repolish(self)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.line.timestamp_ms)
            event.accept()
        else:
            super().mousePressEvent(event)


class LyricsDialog(QDialog):
    dialog_closed = pyqtSignal()
    artist_requested = pyqtSignal(str, dict)

    def __init__(self, audio_player, parent=None):
        super().__init__(parent)
        self.audio_player = audio_player
        self.runner = TaskRunner.get_instance()
        self.current_lyrics = None
        self.current_track_id = ""
        self._track_key = ""
        self.active_line_index = -1
        self.line_widgets = []
        self._timestamps = []
        self._generation = 0
        self._task = None
        self._closed = False
        self._drag_pos = None
        self.setWindowTitle("Текст песни — SeventeenthCAT")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(470, 440)
        self.resize(660, 650)
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        self.card = QFrame()
        self.card.setObjectName("LyricsCard")
        root.addWidget(self.card)
        column = QVBoxLayout(self.card)
        column.setContentsMargins(18, 15, 18, 12)
        column.setSpacing(12)
        header = QHBoxLayout()
        header.setSpacing(10)
        self.cover_widget = TrackCoverWidget(size=44, radius=8)
        header.addWidget(self.cover_widget)
        metadata = QWidget()
        metadata.setMinimumWidth(0)
        metadata.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        meta = QVBoxLayout(metadata)
        meta.setContentsMargins(0, 0, 0, 0)
        meta.setSpacing(3)
        self.title_lbl = ElidingLabel("Текст песни")
        self.title_lbl.setObjectName("SectionTitle")
        self.artist_lbl = ClickableArtistLabel("SeventeenthCAT")
        self.artist_lbl.setObjectName("MutedLabel")
        self.artist_lbl.set_artists([], "SeventeenthCAT")
        self.artist_lbl.artist_clicked.connect(self.artist_requested.emit)
        meta.addWidget(self.title_lbl)
        meta.addWidget(self.artist_lbl)
        header.addWidget(metadata, 1)
        self.btn_copy = QPushButton("Скопировать")
        self.btn_copy.setEnabled(False)
        self.btn_copy.clicked.connect(self._copy_to_clipboard)
        header.addWidget(self.btn_copy)
        self.btn_close = icon_button(render_close_icon(size=16), "Закрыть текст песни (Esc)", 28)
        self.btn_close.clicked.connect(self.hide)
        header.addWidget(self.btn_close)
        column.addLayout(header)
        badges = QHBoxLayout()
        self.badge_sync = QLabel("")
        self.badge_sync.setObjectName("AccentLabel")
        self.badge_source = QLabel("")
        self.badge_source.setObjectName("SourceBadge")
        badges.addWidget(self.badge_sync)
        badges.addWidget(self.badge_source)
        badges.addStretch()
        column.addLayout(badges)
        self.badge_sync.hide()
        self.badge_source.hide()
        self.status_lbl = QLabel("")
        self.status_lbl.setObjectName("MutedLabel")
        self.status_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        column.addWidget(self.status_lbl)
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_content = QWidget()
        self.lines_layout = QVBoxLayout(self.scroll_content)
        self.lines_layout.setContentsMargins(0, 10, 0, 30)
        self.lines_layout.setSpacing(8)
        self.lines_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll_area.setWidget(self.scroll_content)
        column.addWidget(self.scroll_area, 1)
        bottom = QHBoxLayout()
        hint = QLabel("Нажми на строку караоке, чтобы перейти к ней.")
        hint.setObjectName("MutedLabel")
        hint.setWordWrap(True)
        bottom.addWidget(hint, 1)
        self.size_grip = QSizeGrip(self)
        self.size_grip.setFixedSize(16, 16)
        bottom.addWidget(self.size_grip)
        column.addLayout(bottom)
        self.scroll_anim = QPropertyAnimation(self.scroll_area.verticalScrollBar(), b"value", self)
        self.scroll_anim.setDuration(240)
        self.scroll_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.copy_timer = QTimer(self)
        self.copy_timer.setSingleShot(True)
        self.copy_timer.timeout.connect(lambda: self.btn_copy.setText("Скопировать"))
        audio_player.track_changed.connect(self._on_track_changed)
        audio_player.position_changed.connect(self._on_position_changed)
        self._show_status("Выбери трек, чтобы увидеть слова.")

    def show_lyrics(self):
        if self._closed:
            return
        track = self.audio_player.current_track
        if track:
            self._load_for_track(track)
        else:
            self._clear_track()
        if self.parentWidget() and not self.isVisible():
            center = self.parentWidget().frameGeometry().center()
            pos = center - QPoint(self.width() // 2, self.height() // 2)
            screen = self.parentWidget().screen() or self.screen() or QApplication.primaryScreen()
            if screen is not None:
                avail = screen.availableGeometry()
                max_x = max(avail.left(), avail.right() - self.width() + 1)
                max_y = max(avail.top(), avail.bottom() - self.height() + 1)
                pos.setX(max(avail.left(), min(pos.x(), max_x)))
                pos.setY(max(avail.top(), min(pos.y(), max_y)))
            self.move(pos)
        self.show()
        self.raise_()
        self.activateWindow()

    def _on_track_changed(self, track):
        if track is None:
            self._clear_track()
        elif self.isVisible() and not self._closed:
            self._load_for_track(track)

    def _clear_track(self):
        self._cancel_task()
        self.current_track_id = self._track_key = ""
        self.current_lyrics = None
        self.title_lbl.setText("Текст песни")
        self.artist_lbl.set_artists([], "SeventeenthCAT")
        self.cover_widget.load_url("")
        self.btn_copy.setEnabled(False)
        self.badge_sync.hide()
        self.badge_source.hide()
        self._show_status("Сейчас ничего не играет. Включи трек, чтобы увидеть слова.")

    def _load_for_track(self, track):
        key = f"{track.source}:{track.track_id}"
        if self.current_lyrics and key == self._track_key:
            self._on_position_changed(self.audio_player.position())
            return
        self._cancel_task()
        generation = self._generation
        self._track_key, self.current_track_id = key, str(track.track_id)
        self.title_lbl.setText(track.title)
        self.artist_lbl.set_artists(parse_track_artists(track), track.artist)
        self.cover_widget.load_url(track.cover_url)
        self.current_lyrics = None
        self.btn_copy.setEnabled(False)
        self.badge_sync.hide()
        self.badge_source.hide()
        self._show_status("Ищем слова в Яндекс Музыке и LRCLIB…")
        backend, yandex = LyricsBackend.get_instance(), self.audio_player.ym_backend
        self._task = self.runner.submit(
            lambda: backend.get_lyrics(track, yandex),
            lambda data, g=generation, k=key: self._on_result(g, k, data),
            lambda error, g=generation: self._on_error(g))

    def _on_result(self, generation, key, lyrics):
        if self._closed or generation != self._generation or key != self._track_key:
            return
        self._task = None
        self._on_lyrics_loaded(self.current_track_id, lyrics)

    def _on_error(self, generation):
        if generation == self._generation and not self._closed:
            self._task = None
            self._show_status("Не удалось получить текст. Закрой и открой слова, чтобы попробовать снова.")

    def _show_status(self, message):
        self._clear_lines()
        self.status_lbl.setText(message)
        self.status_lbl.show()
        self.scroll_area.hide()

    def _clear_lines(self):
        self.scroll_anim.stop()
        self.active_line_index = -1
        self.line_widgets.clear()
        self._timestamps.clear()
        while self.lines_layout.count():
            item = self.lines_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def _on_lyrics_loaded(self, track_id_or_lyrics, lyrics=None):
        if self._closed:
            return
        if isinstance(track_id_or_lyrics, LyricsData) or track_id_or_lyrics is None:
            lyrics = track_id_or_lyrics
            track_id = lyrics.track_id if lyrics else self.current_track_id
        else:
            track_id = str(track_id_or_lyrics)
        if self.current_track_id and track_id != self.current_track_id:
            return
        self.current_lyrics = lyrics
        if not lyrics or (not lyrics.lines and not lyrics.plain_text):
            self.btn_copy.setEnabled(False)
            self._show_status("Текст не найден в Яндекс Музыке или LRCLIB.")
            return
        self.status_lbl.hide()
        self.scroll_area.show()
        self._clear_lines()
        self.btn_copy.setEnabled(True)
        self.badge_sync.setText("КАРАОКЕ" if lyrics.is_synced else "ТЕКСТ")
        self.badge_sync.show()
        self.badge_source.setText("Яндекс Музыка" if lyrics.source == "yandex" else "LRCLIB")
        self.badge_source.show()
        if lyrics.is_synced and lyrics.lines:
            for index, line in enumerate(lyrics.lines):
                widget = LyricLineWidget(line, index)
                widget.clicked.connect(self._on_line_seek)
                self.lines_layout.addWidget(widget)
                self.line_widgets.append(widget)
                self._timestamps.append(line.timestamp_ms)
            QTimer.singleShot(0, self._sync_position)
        else:
            text = lyrics.plain_text or "\n".join(line.text for line in lyrics.lines)
            label = QLabel(text)
            label.setObjectName("LyricText")
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.lines_layout.addWidget(label)

    def _sync_position(self):
        if not self._closed:
            self._on_position_changed(self.audio_player.position())

    def _on_line_seek(self, timestamp):
        self.audio_player.seek(timestamp)
        self._on_position_changed(timestamp)

    def _on_position_changed(self, position):
        if not self.isVisible() or not self.current_lyrics or not self.current_lyrics.is_synced or not self.line_widgets:
            return
        index = bisect_right(self._timestamps, position) - 1
        if index == self.active_line_index:
            return
        if 0 <= self.active_line_index < len(self.line_widgets):
            self.line_widgets[self.active_line_index].set_active(False)
        self.active_line_index = index
        if index < 0:
            target = 0
        else:
            active = self.line_widgets[index]
            active.set_active(True)
            target = active.y() - self.scroll_area.viewport().height() // 2 + active.height() // 2
        scrollbar = self.scroll_area.verticalScrollBar()
        self.scroll_anim.stop()
        self.scroll_anim.setStartValue(scrollbar.value())
        self.scroll_anim.setEndValue(max(0, min(scrollbar.maximum(), target)))
        self.scroll_anim.start()

    def _copy_to_clipboard(self):
        if self.current_lyrics:
            text = self.current_lyrics.plain_text or "\n".join(line.text for line in self.current_lyrics.lines if line.text)
            if text:
                QApplication.clipboard().setText(text)
                self.btn_copy.setText("Скопировано")
                self.copy_timer.start(2000)

    def _cancel_task(self):
        self._generation += 1
        if self._task is not None:
            self.runner.cancel(self._task)
        self._task = None

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton and self._drag_pos is not None:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            event.accept()
        else:
            super().keyPressEvent(event)

    def hideEvent(self, event):
        self._cancel_task()
        self.scroll_anim.stop()
        self.copy_timer.stop()
        self.btn_copy.setText("Скопировать")
        self.dialog_closed.emit()
        super().hideEvent(event)

    def shutdown(self):
        self._closed = True
        self._cancel_task()
        self.scroll_anim.stop()
        self.copy_timer.stop()
        self.hide()
