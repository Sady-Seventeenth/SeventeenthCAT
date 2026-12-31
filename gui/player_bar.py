import time

from PyQt6.QtCore import Qt, QPoint, QPointF, QRectF, QTimer, pyqtSignal, QEvent
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QLinearGradient, QCursor
from PyQt6.QtWidgets import QApplication, QWidget, QFrame, QHBoxLayout, QVBoxLayout, QGridLayout, QLabel, QSizePolicy, QToolTip, QStyle

from core.config import load_config
from core.stats_manager import StatsManager
from core.theme_manager import get_system_theme_colors
from core.cover_loader import TrackCoverWidget
from core.artist_backend import parse_track_artists
from .components import ElidingLabel, ClickableArtistLabel, icon_button, WheelSafeSlider, repolish
from .doodles import draw_ambient_doodles, draw_pixel_textured_backdrop
from .search_view import toggle_favorite
from .icons import (
    render_play_icon, render_pause_icon, render_prev_icon, render_next_icon,
    render_shuffle_icon, render_repeat_icon, render_heart_icon, render_volume_icon,
    render_lyrics_booklet_icon, render_queue_icon,
)


def format_time(ms):
    seconds = max(0, int(ms or 0) // 1000)
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


class TopEdgeScrubber(WheelSafeSlider):
    """A native accessible slider with a thin painted line and a fixed hit area."""
    seek_requested = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setAccessibleName("Позиция воспроизведения")
        self.setFixedHeight(12)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSingleStep(5000)
        self.setPageStep(15000)
        self.setRange(0, 0)
        self.setEnabled(False)
        self.duration_ms = 0
        self.position_ms = 0
        self.is_dragging = False
        self.is_hovered = False
        self._colors = get_system_theme_colors()
        self._pending_target = None
        self._pending_until = 0.0

    def mark_seek(self, target):
        """Remember a seek target so stale positionChanged ticks cannot snap back."""
        self._pending_target = int(target)
        self._pending_until = time.monotonic() + 1.0
        self.position_ms = int(target)
        self.setValue(self.position_ms)
        self.update()

    def reset(self):
        self.is_dragging = False
        self._pending_target = None
        self._pending_until = 0.0
        self.position_ms = 0
        self.setSliderDown(False)
        self.setValue(0)
        self.update()

    def set_theme_colors(self, colors):
        self._colors = colors
        self.update()

    def set_duration(self, duration):
        self.duration_ms = max(0, int(duration))
        self.setRange(0, self.duration_ms)
        self.setEnabled(self.duration_ms > 0)
        self.update()

    def set_position(self, position):
        if not self.is_dragging:
            if self._pending_target is not None:
                if (abs(position - self._pending_target) <= 1500
                        or time.monotonic() >= self._pending_until):
                    self._pending_target = None
                else:
                    return
            self.position_ms = max(0, min(self.duration_ms, position))
            self.setValue(self.position_ms)
            self.setToolTip(f"{format_time(self.position_ms)} / {format_time(self.duration_ms)}")
            self.update()

    def enterEvent(self, event):
        self.is_hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.is_hovered = False
        self.update()
        super().leaveEvent(event)

    def _position_from_event(self, event):
        ratio = max(0.0, min(1.0, event.position().x() / max(1, self.width())))
        self.position_ms = round(ratio * self.duration_ms)
        self.setValue(self.position_ms)
        self.sliderMoved.emit(self.position_ms)
        self.setToolTip(f"{format_time(self.position_ms)} / {format_time(self.duration_ms)}")
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.duration_ms > 0:
            self.is_dragging = True
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.setSliderDown(True)
            self._position_from_event(event)
            event.accept()
        else:
            event.ignore()

    def mouseMoveEvent(self, event):
        if self.is_dragging:
            self._position_from_event(event)
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.is_dragging:
            self._position_from_event(event)
            self.is_dragging = False
            self.setSliderDown(False)
            self.mark_seek(self.position_ms)
            self.seek_requested.emit(self.position_ms)
            event.accept()
        else:
            event.ignore()

    def keyPressEvent(self, event):
        previous = self.value()
        super().keyPressEvent(event)
        self._commit_step(previous)

    def wheelEvent(self, event):
        # Ignore mouse-wheel scrolling on the progress bar so accidental
        # wheel gestures neither seek the track nor change volume.
        event.accept()

    def _commit_step(self, previous):
        if self.value() != previous and self.duration_ms > 0:
            self.position_ms = self.value()
            self.sliderMoved.emit(self.position_ms)
            self.setToolTip(f"{format_time(self.position_ms)} / {format_time(self.duration_ms)}")
            self.mark_seek(self.position_ms)
            self.seek_requested.emit(self.position_ms)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        colors = self._colors
        thickness = 4.0 if self.is_hovered or self.is_dragging else 2.0
        y = (self.height() - thickness) / 2
        painter.fillRect(QRectF(0, y, self.width(), thickness), QColor(colors["border"]))
        elapsed = self.width() * self.value() / self.duration_ms if self.duration_ms else 0
        if elapsed > 0:
            gradient = QLinearGradient(0, 0, max(1.0, elapsed), 0)
            gradient.setColorAt(0, QColor(colors["accent_1"]))
            gradient.setColorAt(1, QColor(colors["accent_2"]))
            painter.fillRect(QRectF(0, y, elapsed, thickness), gradient)
        if self.duration_ms and (self.is_hovered or self.is_dragging or self.hasFocus()):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#e5e8df"))
            painter.drawEllipse(QPointF(max(4, min(self.width() - 4, elapsed)), self.height() / 2), 4, 4)


class PlayerBar(QFrame):
    like_toggled = pyqtSignal(object, bool)
    lyrics_toggled = pyqtSignal()
    queue_toggled = pyqtSignal()
    artist_requested = pyqtSignal(str, dict)

    def __init__(self, audio_player, parent=None):
        super().__init__(parent)
        self.audio_player = audio_player
        self.stats = StatsManager.get_instance()
        self.current_track = None
        self.is_current_liked = False
        self.is_lyrics_active = False
        self.is_queue_active = False
        self._colors = get_system_theme_colors()
        self._config = load_config()
        self._last_nonzero_volume = audio_player.get_volume() or 40
        self._volume_popup = None
        self._volume_hover_timer = QTimer(self)
        self._volume_hover_timer.setSingleShot(True)
        self._volume_hover_timer.setInterval(650)
        self._volume_hover_timer.timeout.connect(self._on_volume_hover_timeout)
        self._volume_popup_timer = QTimer(self)
        self._volume_popup_timer.setSingleShot(True)
        self._volume_popup_timer.setInterval(1300)
        self._volume_popup_timer.timeout.connect(self._on_volume_popup_timeout)
        self.setObjectName("PlayerBar")
        self.setFixedHeight(76)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.edge_scrubber = TopEdgeScrubber()
        self.edge_scrubber.seek_requested.connect(audio_player.seek)
        self.edge_scrubber.sliderMoved.connect(self._preview_position)
        root.addWidget(self.edge_scrubber)
        self.progress_slider = self.edge_scrubber

        controls = QWidget()
        grid = QGridLayout(controls)
        grid.setContentsMargins(16, 0, 16, 12)
        grid.setHorizontalSpacing(12)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(2, 1)

        self.left_widget = QWidget()
        self.left_widget.setMinimumWidth(0)
        self.left_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        left = QHBoxLayout(self.left_widget)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(9)
        self.cover_widget = TrackCoverWidget(size=44, radius=8)
        self.cover_label = self.cover_widget
        left.addWidget(self.cover_widget)
        metadata = QWidget()
        metadata.setMinimumWidth(0)
        metadata.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        column = QVBoxLayout(metadata)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(2)
        self.title_label = ElidingLabel("Ничего не играет")
        self.title_label.setObjectName("TrackTitle")
        column.addWidget(self.title_label)
        self.artist_label = ClickableArtistLabel("Выбери трек или включи волну")
        self.artist_label.setObjectName("TrackArtist")
        self.artist_label.set_artists([], "Выбери трек или включи волну")
        self.artist_label.artist_clicked.connect(self.artist_requested.emit)
        column.addWidget(self.artist_label)
        left.addWidget(metadata, 1)

        # The source belongs to the transport row, not the lower artist line.
        # Keep a deliberate gap before the heart at every window/font size.
        source_controls = QWidget()
        source_row = QHBoxLayout(source_controls)
        source_row.setSizeConstraint(QHBoxLayout.SizeConstraint.SetFixedSize)
        source_row.setContentsMargins(0, 0, 0, 0)
        source_row.setSpacing(18)
        self.badge_label = QLabel("")
        self.badge_label.setObjectName("SourceBadge")
        self.badge_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge_label.setFixedHeight(22)
        self.badge_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.badge_label.hide()
        source_row.addWidget(self.badge_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_like = icon_button(render_heart_icon(size=18), "В любимые треки", 32, checkable=True)
        self.btn_like.setObjectName("HeartBtn")
        self.btn_like.setEnabled(False)
        self.btn_like.clicked.connect(self._toggle_like)
        source_row.addWidget(self.btn_like)
        left.addWidget(source_controls, 0, Qt.AlignmentFlag.AlignVCenter)
        grid.addWidget(self.left_widget, 0, 0)

        # Equal-width left/right columns keep play at the window's true centre.
        self.center_widget = QWidget()
        self.center_widget.setFixedWidth(220)
        center = QHBoxLayout(self.center_widget)
        center.setContentsMargins(0, 0, 0, 0)
        center.setSpacing(12)
        self.shuffle_slot = QWidget()
        self.shuffle_slot.setFixedSize(32, 32)
        slot = QHBoxLayout(self.shuffle_slot)
        slot.setContentsMargins(0, 0, 0, 0)
        self.btn_shuffle = icon_button(render_shuffle_icon(size=18), "Перемешать очередь", 32, checkable=True)
        self.btn_shuffle.setObjectName("ControlBtn")
        self.btn_shuffle.clicked.connect(audio_player.toggle_shuffle)
        slot.addWidget(self.btn_shuffle)
        center.addWidget(self.shuffle_slot)
        self.btn_prev = icon_button(render_prev_icon(size=18), "Предыдущий трек", 32)
        self.btn_prev.setObjectName("ControlBtn")
        self.btn_prev.clicked.connect(audio_player.prev_track)
        center.addWidget(self.btn_prev)
        self.btn_play = icon_button(render_play_icon(size=20), "Воспроизведение / пауза (Пробел)", 44)
        self.btn_play.setObjectName("PlayButton")
        self.btn_play.clicked.connect(audio_player.toggle_play_pause)
        center.addWidget(self.btn_play)
        self.btn_next = icon_button(render_next_icon(size=18), "Следующий трек", 32)
        self.btn_next.setObjectName("ControlBtn")
        self.btn_next.clicked.connect(audio_player.next_track)
        center.addWidget(self.btn_next)
        self.btn_repeat = icon_button(render_repeat_icon(size=18), "Повтор текущего трека", 32, checkable=True)
        self.btn_repeat.setObjectName("ControlBtn")
        self.btn_repeat.clicked.connect(audio_player.toggle_repeat)
        center.addWidget(self.btn_repeat)
        grid.addWidget(self.center_widget, 0, 1)

        self.right_widget = QWidget()
        right = QHBoxLayout(self.right_widget)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(9)
        right.addStretch()
        volume_group = QWidget()
        volume_row = QHBoxLayout(volume_group)
        volume_row.setContentsMargins(0, 0, 0, 0)
        volume_row.setSpacing(5)
        self.vol_btn = icon_button(render_volume_icon(vol=audio_player.get_volume(), size=18), "Выключить звук", 28)
        self.vol_btn.setObjectName("ControlBtn")
        self.vol_btn.clicked.connect(self._toggle_mute)
        volume_row.addWidget(self.vol_btn)
        self.vol_slider = WheelSafeSlider(Qt.Orientation.Horizontal)
        self.vol_slider.setAccessibleName("Громкость")
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setSingleStep(1)
        self.vol_slider.set_precise_wheel_step(1)
        self.vol_slider.setValue(audio_player.get_volume())
        self.vol_slider.setToolTip(f"Громкость: {self.vol_slider.value()}%")
        self.vol_slider.set_wheel_tooltip_enabled(True)
        self.vol_slider._custom_tooltip = True
        self.vol_slider.setFixedWidth(82)
        self.vol_slider.valueChanged.connect(self._on_volume_slider_changed)
        self.vol_slider.sliderReleased.connect(self._on_volume_slider_released)
        volume_row.addWidget(self.vol_slider)
        right.addWidget(volume_group)

        # A compact overlay directly below the full-width progress line. Its
        # labels cannot stretch a separator into the old, oversized gap.
        self.time_display = QWidget(self)
        self.time_display.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        timer_row = QHBoxLayout(self.time_display)
        timer_row.setContentsMargins(0, 0, 0, 0)
        timer_row.setSpacing(3)
        self.time_current = QLabel("00:00")
        self.time_total = QLabel("00:00")
        for label in (self.time_current, self.time_total):
            label.setObjectName("PlayerProgressTime")
            label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        timer_row.addWidget(self.time_current)
        separator = QLabel("/")
        separator.setObjectName("PlayerProgressTime")
        separator.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        timer_row.addWidget(separator)
        timer_row.addWidget(self.time_total)
        self.btn_lyrics = icon_button(render_lyrics_booklet_icon(size=18), "Текст песни / караоке (Ctrl+L)", 32, checkable=True)
        self.btn_lyrics.setObjectName("ControlBtn")
        self.btn_lyrics.clicked.connect(self.lyrics_toggled.emit)
        right.addWidget(self.btn_lyrics)
        self.btn_queue = icon_button(render_queue_icon(size=18), "Очередь треков (Ctrl+Q)", 32, checkable=True)
        self.btn_queue.setObjectName("ControlBtn")
        self.btn_queue.clicked.connect(self.queue_toggled.emit)
        right.addWidget(self.btn_queue)
        grid.addWidget(self.right_widget, 0, 2)
        root.addWidget(controls, 1)

        audio_player.track_changed.connect(self._on_track_changed)
        audio_player.position_changed.connect(self._on_position_changed)
        audio_player.duration_changed.connect(self._on_duration_changed)
        audio_player.state_changed.connect(self._update_play_button)
        audio_player.loading_changed.connect(self._update_play_button)
        audio_player.volume_changed.connect(self._sync_volume)
        audio_player.shuffle_toggled.connect(self._on_shuffle_toggled)
        audio_player.repeat_toggled.connect(self._on_repeat_toggled)
        audio_player.queue_updated.connect(self._update_queue_controls)
        audio_player.fallback_triggered.connect(self._on_fallback_triggered)
        self.stats.favorite_changed.connect(self._on_favorite_changed)
        self.vol_slider.installEventFilter(self)
        self.refresh_theme()
        self._on_track_changed(audio_player.current_track)
        self._update_queue_controls()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        width, height = self.width(), self.height()
        path.moveTo(0, 0)
        path.lineTo(width, 0)
        path.lineTo(width, height - 12)
        path.quadTo(width, height, width - 12, height)
        path.lineTo(12, height)
        path.quadTo(0, height, 0, height - 12)
        path.closeSubpath()
        colors = self._colors
        painter.save()
        painter.setClipPath(path)
        background = QColor(colors["bg_panel"])
        painter.fillPath(path, background)
        draw_pixel_textured_backdrop(
            painter,
            QRectF(0, 0, width, max(1, height)),
            colors,
            seed=41,
            scratches=False,
        )
        if self._config.get("background_doodles", True):
            # Faint multi-directional pixel motifs in empty background margins.
            draw_ambient_doodles(
                painter,
                QRectF(0, 0, width, max(1, height - 10)),
                colors,
                seed=41,
                step=126,
                alpha=26,
                min_size=12,
                max_size=18,
            )
        painter.restore()

    def set_shuffle_visible(self, visible):
        self.btn_shuffle.setVisible(visible)  # The fixed slot stays, so nothing jumps.

    def _on_shuffle_toggled(self, active):
        self.btn_shuffle.setChecked(active)
        self.btn_shuffle.setIcon(render_shuffle_icon(active=active, active_color=self._colors["accent_1"], size=18))

    def _on_repeat_toggled(self, active):
        self.btn_repeat.setChecked(active)
        self.btn_repeat.setIcon(render_repeat_icon(active=active, active_color=self._colors["accent_1"], size=18))
        self.btn_repeat.setToolTip("Повтор трека включён" if active else "Повтор текущего трека")

    def _toggle_mute(self):
        volume = self.audio_player.get_volume()
        if volume:
            self._last_nonzero_volume = volume
            self.audio_player.set_volume(0)
        else:
            self.audio_player.set_volume(self._last_nonzero_volume)

    def _sync_volume(self, volume):
        if volume:
            self._last_nonzero_volume = volume
        self.vol_slider.blockSignals(True)
        self.vol_slider.setValue(volume)
        self.vol_slider.blockSignals(False)
        self.vol_btn.setIcon(render_volume_icon(vol=volume, size=18))
        self.vol_btn.setToolTip("Выключить звук" if volume else f"Вернуть громкость {self._last_nonzero_volume}%")
        self.vol_slider.setToolTip(f"Громкость: {volume}%")

    def _on_volume_slider_changed(self, value):
        self.vol_slider.setToolTip(f"Громкость: {value}%")
        self.audio_player.set_volume(value)
        if self.isVisible():
            self._show_volume_popup(value, reposition=self.vol_slider.isSliderDown())

    def _on_volume_slider_released(self):
        if not self.vol_slider.underMouse():
            self._hide_volume_popup()

    def _ensure_volume_popup(self):
        if self._volume_popup is None:
            popup = QLabel(
                self,
                Qt.WindowType.ToolTip
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowDoesNotAcceptFocus,
            )
            popup.setObjectName("VolumePopup")
            popup.setTextFormat(Qt.TextFormat.PlainText)
            popup.setAlignment(Qt.AlignmentFlag.AlignCenter)
            popup.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            popup.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            popup.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            popup.setMargin(1 + popup.style().pixelMetric(QStyle.PixelMetric.PM_ToolTipLabelFrameWidth, None, popup))
            popup.hide()
            self._volume_popup = popup
        return self._volume_popup

    def _place_volume_popup(self, popup, global_pos=None):
        if global_pos is not None:
            anchor = global_pos
        elif self.vol_slider.underMouse() or self.vol_slider.isSliderDown():
            anchor = QCursor.pos()
        else:
            anchor = self.vol_slider.mapToGlobal(
                QPoint(self.vol_slider.width() // 2, self.vol_slider.height() // 2)
            )
        x = anchor.x()
        y = anchor.y() + 16
        screen = QApplication.screenAt(anchor) or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            if y + popup.height() > avail.bottom():
                y = anchor.y() - popup.height() - 10
            x = max(avail.left() + 4, min(avail.right() - popup.width() - 4, x))
            y = max(avail.top() + 4, y)
        popup.move(x, y)

    def _show_volume_popup(self, volume, global_pos=None, *, auto_hide=True, reposition=False):
        self._volume_hover_timer.stop()
        QToolTip.hideText()
        popup = self._ensure_volume_popup()
        was_visible = popup.isVisible()
        popup.setText(f"Громкость: {int(volume)}%")
        popup.ensurePolished()
        popup.resize(popup.sizeHint())
        if not was_visible or reposition:
            self._place_volume_popup(popup, global_pos)
        if not was_visible:
            popup.show()
            popup.raise_()
        if auto_hide:
            self._volume_popup_timer.start(1300)
        else:
            self._volume_popup_timer.stop()

    def _on_volume_hover_timeout(self):
        if self.isVisible() and self.vol_slider.underMouse():
            self._show_volume_popup(self.vol_slider.value(), auto_hide=False, reposition=True)

    def _on_volume_popup_timeout(self):
        if not self.vol_slider.underMouse() and not self.vol_slider.isSliderDown():
            self._hide_volume_popup()

    def _hide_volume_popup(self):
        if self._volume_popup is not None:
            self._volume_popup.hide()

    def hideEvent(self, event):
        self._volume_hover_timer.stop()
        self._volume_popup_timer.stop()
        self._hide_volume_popup()
        super().hideEvent(event)

    def _step_volume(self, delta: int, global_pos=None):
        if delta == 0:
            return
        notches = delta / 120.0
        step = int(round(notches)) if abs(notches) >= 1.0 else (1 if delta > 0 else -1)
        if step == 0:
            step = 1 if delta > 0 else -1
        current = self.audio_player.get_volume()
        new_vol = max(0, min(100, current + step))
        self.audio_player.set_volume(new_vol)
        if self.vol_slider.value() != new_vol:
            self._sync_volume(new_vol)
        self._show_volume_popup(new_vol, global_pos=global_pos)

    def eventFilter(self, watched, event):
        if watched is self.vol_slider:
            ev_type = event.type()
            if ev_type == QEvent.Type.Enter:
                if not (self._volume_popup and self._volume_popup.isVisible()):
                    self._volume_hover_timer.start(650)
            elif ev_type == QEvent.Type.Leave:
                self._volume_hover_timer.stop()
                if not self.vol_slider.isSliderDown():
                    self._volume_popup_timer.stop()
                    self._hide_volume_popup()
            elif ev_type == QEvent.Type.Wheel:
                delta = event.angleDelta().y() or event.angleDelta().x()
                if delta != 0:
                    self._step_volume(delta, event.globalPosition().toPoint())
                    event.accept()
                    return True
        return super().eventFilter(watched, event)

    def _toggle_like(self):
        if self.current_track:
            fb = getattr(self.audio_player, "fb_backend", None)
            liked = toggle_favorite(self.current_track, self.audio_player.ym_backend, fb_backend=fb)
            self.like_toggled.emit(self.current_track, liked)

    def _on_favorite_changed(self, changed, liked):
        if self.current_track and (changed is None or str(getattr(changed, "track_id", changed)) == str(self.current_track.track_id)):
            self._refresh_like()

    def _refresh_like(self):
        self.is_current_liked = bool(self.current_track and self.stats.is_favorite(
            self.current_track.track_id, self.current_track.source))
        self.btn_like.setChecked(self.is_current_liked)
        self.btn_like.setIcon(render_heart_icon(liked=self.is_current_liked, liked_color="#d94e69", size=18))
        self.btn_like.setToolTip("Удалить из любимых треков" if self.is_current_liked else "Добавить в любимые треки")

    def _on_track_changed(self, track):
        self.current_track = track
        self.edge_scrubber.reset()
        self.title_label.setText(track.title if track else "Ничего не играет")
        if track:
            self.artist_label.set_artists(parse_track_artists(track), track.artist)
        else:
            self.artist_label.set_artists([], "Выбери трек или включи волну")
        self.cover_widget.load_url(track.cover_url if track else "")
        self.btn_like.setEnabled(track is not None)
        self.badge_label.setVisible(track is not None)
        self.badge_label.setText({"yandex": "ЯМ", "soundcloud": "СК", "local": "ФАЙЛ"}.get(track.source, "") if track else "")
        self.badge_label.setToolTip({"yandex": "Яндекс Музыка", "soundcloud": "SoundCloud", "local": "Локальный файл"}.get(track.source, "") if track else "")
        self._refresh_like()
        self._on_position_changed(0)
        self._on_duration_changed(0)
        self._update_queue_controls()

    def _on_position_changed(self, position):
        self.edge_scrubber.set_position(position)
        if not self.edge_scrubber.is_dragging:
            self._preview_position(position)

    def _preview_position(self, position):
        self.time_current.setText(format_time(position))
        self._position_time_display()

    def _on_duration_changed(self, duration):
        self.edge_scrubber.set_duration(duration)
        known_duration = duration or (self.current_track.duration_sec * 1000 if self.current_track else 0)
        self.time_total.setText(format_time(known_duration))
        self._position_time_display()

    def _position_time_display(self):
        self.time_display.adjustSize()
        self.time_display.move(max(0, self.width() - 16 - self.time_display.width()), self.edge_scrubber.height())
        self.time_display.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "time_display"):
            self._position_time_display()

    def _update_play_button(self, *args):
        playing = self.audio_player.is_playing or (self.audio_player.is_loading and self.audio_player.wants_play)
        self.btn_play.setIcon(render_pause_icon(size=20) if playing else render_play_icon(size=20))
        self.btn_play.setToolTip("Пауза (Пробел)" if playing else "Воспроизведение (Пробел)")

    def _update_queue_controls(self):
        populated = bool(self.audio_player.queue)
        for button in (self.btn_play, self.btn_prev, self.btn_next, self.btn_shuffle, self.btn_repeat):
            button.setEnabled(populated)
        self.btn_queue.setToolTip(f"Очередь · {len(self.audio_player.queue)} треков (Ctrl+Q)")
        self._update_play_button()

    def _on_fallback_triggered(self, message):
        msg_l = str(message or "").strip().lower()
        if msg_l.startswith(("яндекс", "ym", "ям")) or "резерв: яндекс" in msg_l or "из яндекс" in msg_l:
            self.badge_label.setText("ЯМ РЕЗЕРВ")
        else:
            self.badge_label.setText("СК РЕЗЕРВ")
        self.badge_label.setToolTip(message)
        self.badge_label.show()

    def set_lyrics_active(self, active):
        self.is_lyrics_active = bool(active)
        self.btn_lyrics.setChecked(active)
        self.btn_lyrics.setIcon(render_lyrics_booklet_icon(active=active, active_color=self._colors["accent_1"], size=18, bg_color=self._colors.get("bg_panel", "#13151B")))

    def set_queue_active(self, active):
        self.is_queue_active = bool(active)
        self.btn_queue.setChecked(active)
        self.btn_queue.setIcon(render_queue_icon(active=active, active_color=self._colors["accent_1"], size=18))

    def refresh_theme(self):
        self._colors = get_system_theme_colors()
        self._config = load_config()
        self.edge_scrubber.set_theme_colors(self._colors)
        self._on_shuffle_toggled(self.audio_player.shuffle)
        self._on_repeat_toggled(self.audio_player.repeat)
        self.set_lyrics_active(self.is_lyrics_active)
        self.set_queue_active(self.is_queue_active)
        self._sync_volume(self.audio_player.get_volume())
        if self._volume_popup is not None:
            repolish(self._volume_popup)
        self.edge_scrubber.update()
        self._position_time_display()
        self.update()
