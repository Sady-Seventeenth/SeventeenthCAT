"""Vector window controls and a live, keyboard-friendly music search popup."""

from PyQt6.QtCore import Qt, QPoint, QPointF, QRectF, QSize, QEvent, QTimer, pyqtSignal
from PyQt6.QtGui import QPainter, QPainterPath, QColor, QPen, QIcon
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QVBoxLayout, QLabel, QPushButton, QLineEdit, QWidget, QMenu, QListWidgetItem, QApplication, QStyleOption, QStyle, QSizePolicy

from core.config import load_config
from core.stats_manager import StatsManager
from core.theme_manager import get_system_theme_colors
from core.tasks import TaskRunner
from core.search_ranker import prepare_search_results
from .components import ElidingLabel, ResponsiveListWidget, icon_button
from .search_view import populate_tracks
from .icons import (
    render_cat_head_icon, render_chevron_left_icon, render_chevron_right_icon,
    render_search_icon, render_close_icon, render_speedometer_icon, render_avatar_pixmap,
    render_trash_icon,
)


class SearchOverlayPopup(QFrame):
    """Results start at one character; stale replies never replace a newer query."""
    query_submitted = pyqtSignal(str)
    track_selected = pyqtSignal(list, int)
    artist_requested = pyqtSignal(str, dict)
    geometry_changed = pyqtSignal()
    DEBOUNCE_MS = 120

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("SearchOverlayPopup")
        self.stats = StatsManager.get_instance()
        self.runner = TaskRunner.get_instance()
        self.ym_backend = self.fb_backend = self.audio_player = None
        self.filter_text = ""
        self.queries = []
        self.tracks = []
        self._source_tracks = {"yandex": [], "soundcloud": []}
        self._generation = 0
        self._tasks = []
        self._pending = set()
        self._errors = set()
        self._completed_query = None
        self._closed = False
        self._available_height = 430
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.timeout.connect(self._start_search)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(7)
        header = QHBoxLayout()
        self.title = ElidingLabel("Недавние поиски")
        self.title.setObjectName("SectionTitle")
        header.addWidget(self.title, 1)
        self.btn_clear = QPushButton("Очистить всё")
        self.btn_clear.setObjectName("TextButton")
        self.btn_clear.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_clear.clicked.connect(self._clear_all_recent)
        header.addWidget(self.btn_clear)
        self.btn_all_results = QPushButton("Все результаты ›")
        self.btn_all_results.setObjectName("TextButton")
        self.btn_all_results.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_all_results.clicked.connect(self.submit_query)
        self.btn_all_results.hide()
        header.addWidget(self.btn_all_results)
        layout.addLayout(header)
        self.recent_list = ResponsiveListWidget()
        self.recent_list.setObjectName("TrackList")
        self.recent_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.recent_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.recent_list.itemActivated.connect(lambda item: self.choose(self.recent_list.row(item)))
        layout.addWidget(self.recent_list)
        self.hint = QLabel("Начни печатать — треки появятся здесь автоматически.")
        self.hint.setObjectName("MutedLabel")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.hide()

    def set_backends(self, ym, fb, player):
        self.ym_backend, self.fb_backend, self.audio_player = ym, fb, player
        self._completed_query = None

    def set_query(self, query):
        query = query.strip()
        if self._closed:
            return
        if not query:
            self.cancel_search()
            self.load_recent()
            return
        if query == self.filter_text and (self._pending or self.debounce.isActive() or self._completed_query == query):
            return
        self.cancel_search()
        self.filter_text = query
        self.queries, self.tracks = [], []
        self._source_tracks = {"yandex": [], "soundcloud": []}
        self._errors.clear()
        self._completed_query = None
        self.title.setText(f"Треки · {query}")
        self.btn_clear.hide()
        self.btn_all_results.show()
        self.recent_list.clear()
        self.hint.setText("Ищем в Яндекс Музыке и SoundCloud…")
        self._fit_height()
        self.debounce.start(self.DEBOUNCE_MS)

    def _start_search(self):
        if self._closed or not self.filter_text:
            return
        generation, query = self._generation, self.filter_text
        self._pending = {"yandex", "soundcloud"}
        for source, backend in (("yandex", self.ym_backend), ("soundcloud", self.fb_backend)):
            self._tasks.append(self.runner.submit(
                lambda b=backend, q=query: b.search_tracks(q, limit=15) if b else [],
                lambda tracks, s=source, g=generation: self._source_ready(g, s, tracks),
                lambda error, s=source, g=generation: self._source_ready(g, s, [], error),
            ))

    def _source_ready(self, generation, source, tracks, error=None):
        if generation != self._generation or self._closed:
            return
        current = self.recent_list.currentRow()
        selected = (self.tracks[current].source, self.tracks[current].track_id) if 0 <= current < len(self.tracks) else None
        self._pending.discard(source)
        if error:
            self._errors.add(source)
        self._source_tracks[source] = list(tracks or [])
        results = prepare_search_results(
            self._source_tracks["yandex"],
            self._source_tracks["soundcloud"],
            self.filter_text,
            popup_limit=12,
        )
        self.tracks = results.popup_tracks
        populate_tracks(self.recent_list, self.tracks, self._play_track,
                        self.ym_backend, self.audio_player, compact=True, show_favorite=False, show_more=False,
                        artist_callback=self._open_artist, show_source=True)
        # Mouse clicks must leave typing/arrow navigation in the search field.
        for index in range(self.recent_list.count()):
            widget = self.recent_list.itemWidget(self.recent_list.item(index))
            if widget is None:
                continue
            for button in widget.findChildren(QPushButton):
                button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        row = next((i for i, t in enumerate(self.tracks) if selected == (t.source, t.track_id)), -1)
        self.recent_list.setCurrentRow(row)
        if self._pending:
            self.hint.setText(f"Найдено {len(self.tracks)} · ещё ищем. Уже можно слушать.")
        else:
            self._tasks.clear()
            self._completed_query = self.filter_text
            self.hint.setText("↑ / ↓ — выбрать, Enter — слушать. Без выбора Enter открывает весь поиск." if self.tracks else
                              "Сервисы не ответили. Проверь подключение в меню профиля." if self._errors else
                              "Треков не найдено. Попробуй следующий символ или другой запрос.")
        self._fit_height()

    def _play_track(self, tracks, index):
        if not self._closed and 0 <= index < len(tracks):
            self.stats.add_recent_search(self.filter_text)
            self.hide()
            self.track_selected.emit(list(tracks), index)

    def _open_artist(self, artist_name, artist_meta):
        if not self._closed and artist_name:
            if self.filter_text:
                self.stats.add_recent_search(self.filter_text)
            self.hide()
            self.artist_requested.emit(artist_name, dict(artist_meta or {}))

    @property
    def item_count(self):
        return len(self.tracks) if self.filter_text else len(self.queries)

    def move_selection(self, direction):
        count = self.item_count
        if count:
            current = self.recent_list.currentRow()
            row = (0 if direction > 0 else count - 1) if current < 0 else max(0, min(count - 1, current + direction))
            self.recent_list.setCurrentRow(row)
            self.recent_list.scrollToItem(self.recent_list.item(row))

    def submit_query(self):
        if self.filter_text:
            query = self.filter_text
            self.hide()
            self.query_submitted.emit(query)

    def set_available_height(self, height):
        self._available_height = max(120, height)
        self._fit_height(notify=False)

    def _fit_height(self, notify=True):
        row_height = 52 if self.filter_text else 42
        height = min(self.item_count * row_height + 4, max(0, self._available_height - 100), 6 * row_height + 4)
        self.recent_list.setVisible(bool(self.item_count))
        self.recent_list.setFixedHeight(height)
        self.setFixedHeight(96 + height)
        if notify:
            self.geometry_changed.emit()

    def load_recent(self, filter_text=""):
        if filter_text.strip():
            self.set_query(filter_text)
            return
        self.filter_text = filter_text
        self.tracks = []
        self.queries = self.stats.get_recent_searches(filter_text=filter_text, limit=6)
        self.title.setText("Недавние поиски")
        self.btn_clear.show()
        self.btn_all_results.hide()
        self.hint.setText("Начни печатать — треки появятся здесь автоматически.")
        self.recent_list.clear()
        for index, query in enumerate(self.queries):
            item = QListWidgetItem(self.recent_list)
            item.setSizeHint(QSize(0, 40))
            row_widget = QWidget()
            row = QHBoxLayout(row_widget)
            row.setContentsMargins(0, 2, 0, 2)
            row.setSpacing(4)
            button = QPushButton()
            button.setObjectName("RecentQueryButton")
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setMinimumHeight(34)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.setToolTip(query)
            button.setAccessibleName(f"Повторить поиск: {query}")
            label_row = QHBoxLayout(button)
            label_row.setContentsMargins(8, 0, 8, 0)
            label = ElidingLabel(query)
            label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            label.setMinimumHeight(22)
            label_row.addWidget(label)
            button.clicked.connect(lambda checked=False, i=index: self.choose(i))
            row.addWidget(button, 1)
            delete = icon_button(render_trash_icon(size=14), f"Удалить из истории: {query}", 28)
            delete.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            delete.clicked.connect(lambda checked=False, text=query: self._delete_recent(text))
            row.addWidget(delete)
            self.recent_list.setItemWidget(item, row_widget)
        self.recent_list.sync_item_widget_widths()
        self.btn_clear.setEnabled(bool(self.stats.get_recent_searches(limit=1)))
        self.recent_list.setCurrentRow(-1)
        self._fit_height()

    def choose(self, row):
        if self.filter_text:
            self._play_track(self.tracks, row)
        elif 0 <= row < len(self.queries):
            query = self.queries[row]
            self.hide()
            self.query_submitted.emit(query)

    def _delete_recent(self, query):
        self.stats.delete_recent_search(query)
        self.load_recent(self.filter_text)

    def _clear_all_recent(self):
        self.stats.clear_recent_searches()
        self.load_recent(self.filter_text)

    def cancel_search(self):
        self._generation += 1
        self.debounce.stop()
        for task in self._tasks:
            self.runner.cancel(task)
        self._tasks.clear()
        self._pending.clear()

    def hideEvent(self, event):
        self.cancel_search()
        super().hideEvent(event)

    def shutdown(self):
        self._closed = True
        self.cancel_search()
        self.hide()


class WindowControlButton(QPushButton):
    """Flat OpenCode/Windows-style hit areas, independent of the UI font."""
    def __init__(self, kind, tooltip, callback, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.maximized = False
        self.setObjectName("CloseButton" if kind == "close" else "TitleButton")
        self.setFixedSize(46, 40)
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)
        self.clicked.connect(callback)

    def set_maximized(self, maximized):
        self.maximized = bool(maximized)
        text = "Восстановить размер" if maximized else "Развернуть окно"
        self.setToolTip(text)
        self.setAccessibleName(text)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        option = QStyleOption()
        option.initFrom(self)
        self.style().drawPrimitive(QStyle.PrimitiveElement.PE_Widget, option, painter, self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(self.width() / 2, self.height() / 2)
        painter.setPen(QPen(QColor("#f1f2ef"), 1.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.SquareCap))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self.kind == "minimize":
            painter.drawLine(QPointF(-5, 0.5), QPointF(5, 0.5))
        elif self.kind == "close":
            painter.drawLine(QPointF(-4.5, -4.5), QPointF(4.5, 4.5))
            painter.drawLine(QPointF(-4.5, 4.5), QPointF(4.5, -4.5))
        elif self.maximized:
            back = QPainterPath(QPointF(-2.5, -4.5))
            back.lineTo(4.5, -4.5)
            back.lineTo(4.5, 2.5)
            painter.drawPath(back)
            painter.drawRect(QRectF(-4.5, -2.5, 7, 7))
        else:
            painter.drawRect(QRectF(-4.5, -4.5, 9, 9))


class CustomTitleBar(QFrame):
    search_requested = pyqtSignal(str)
    track_selected = pyqtSignal(list, int)
    artist_requested = pyqtSignal(str, dict)
    nav_back = pyqtSignal()
    nav_forward = pyqtSignal()
    menu_action_triggered = pyqtSignal(str)
    health_check_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.parent_window = parent
        self.ym_backend = self.fb_backend = self.audio_player = None
        self._drag_pos = None
        self._authorized = False
        self._username = ""
        self._health = {}
        self._health_pending = False
        self._health_menu = None
        self._health_actions = {}
        self._immersive_mode = False
        self._content_start = 184
        self._colors = get_system_theme_colors()
        self._config = load_config()
        self.setObjectName("TitleBar")
        self.setFixedHeight(46)
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.brand_widget = QWidget()
        self.brand_widget.setFixedWidth(self._content_start)
        self.brand_layout = QHBoxLayout(self.brand_widget)
        self.brand_layout.setContentsMargins(14, 0, 7, 0)
        self.brand_layout.setSpacing(8)
        self.logo_label = QLabel()
        self.logo_label.setPixmap(render_cat_head_icon(size=22).pixmap(22, 22))
        self.logo_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.brand_layout.addWidget(self.logo_label)
        self.title_label = QLabel("SeventeenthCAT")
        self.title_label.setObjectName("TitleLabel")
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.brand_layout.addWidget(self.title_label)
        self.brand_layout.addStretch()
        root.addWidget(self.brand_widget)
        self.toolbar_widget = QWidget()
        row = QHBoxLayout(self.toolbar_widget)
        row.setContentsMargins(12, 0, 0, 0)
        row.setSpacing(8)
        self.btn_nav_back = icon_button(render_chevron_left_icon(size=16), "Назад (Alt+←)", 28)
        self.btn_nav_back.clicked.connect(self.nav_back.emit)
        self.btn_nav_back.setEnabled(False)
        row.addWidget(self.btn_nav_back)
        self.btn_nav_forward = icon_button(render_chevron_right_icon(size=16), "Вперёд (Alt+→)", 28)
        self.btn_nav_forward.clicked.connect(self.nav_forward.emit)
        self.btn_nav_forward.setEnabled(False)
        row.addWidget(self.btn_nav_forward)
        row.addStretch(1)
        self.search_input = QLineEdit()
        self.search_input.setObjectName("OvalSearchInput")
        self.search_input.setPlaceholderText("Поиск треков и исполнителей…")
        self.search_input.setAccessibleName("Поиск музыки")
        self.search_input.setToolTip("Живой поиск с первого символа · Ctrl+F")
        self.search_input.setFixedWidth(320)
        self.search_input.setFixedHeight(34)
        self.search_input.addAction(render_search_icon(size=16), QLineEdit.ActionPosition.LeadingPosition)
        self.clear_action = self.search_input.addAction(render_close_icon(size=14), QLineEdit.ActionPosition.TrailingPosition)
        self.clear_action.setToolTip("Очистить поиск")
        self.clear_action.triggered.connect(self._on_search_clear)
        self.clear_action.setVisible(False)
        self.search_input.textChanged.connect(self._on_search_text_changed)
        self.search_input.returnPressed.connect(self._on_search_submitted)
        self.search_input.installEventFilter(self)
        row.addWidget(self.search_input)
        self.btn_health = icon_button(render_speedometer_icon(size=18), "Измерить пинг сервисов", 30)
        self.btn_health.setIconSize(QSize(18, 18))
        self.btn_health.setAccessibleName("Измерить текущий пинг Яндекс Музыки и SoundCloud")
        self.btn_health.clicked.connect(self._show_health_popup)
        row.addWidget(self.btn_health)
        self.btn_avatar = icon_button(QIcon(), "Профиль и настройки", 32)
        self.btn_avatar.setIconSize(QSize(30, 30))
        self.btn_avatar.clicked.connect(self._show_avatar_menu)
        row.addWidget(self.btn_avatar)
        row.addSpacing(4)
        self.window_controls = QWidget()
        controls = QHBoxLayout(self.window_controls)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(0)
        self.btn_minimize = WindowControlButton("minimize", "Свернуть окно", self._minimize_window)
        self.btn_maximize = WindowControlButton("maximize", "Развернуть окно", self._toggle_maximize)
        self.btn_close = WindowControlButton("close", "Закрыть приложение", self._close_window)
        for button in (self.btn_minimize, self.btn_maximize, self.btn_close):
            controls.addWidget(button)
        row.addWidget(self.window_controls)
        root.addWidget(self.toolbar_widget, 1)
        self.search_overlay = SearchOverlayPopup(parent)
        self.search_overlay.query_submitted.connect(self._on_recent_submitted)
        self.search_overlay.track_selected.connect(self.track_selected.emit)
        self.search_overlay.artist_requested.connect(self.artist_requested.emit)
        self.search_overlay.geometry_changed.connect(self.position_search_overlay)
        QApplication.instance().installEventFilter(self)
        self.set_auth_status(False)

    def set_immersive_mode(self, enabled, content_start):
        enabled = bool(enabled)
        content_start = max(54, int(content_start))
        changed = (enabled, content_start) != (self._immersive_mode, self._content_start)
        if not changed:
            return
        self._immersive_mode = enabled
        self._content_start = content_start
        if self.brand_widget.width() != content_start:
            self.brand_widget.setFixedWidth(content_start)
        self.title_label.setVisible(content_start >= 118)
        self._resize_search()
        if changed:
            self.update()

    def _resize_search(self):
        available = max(0, self.width() - self._content_start)
        width = max(220, min(400, round(available * 0.30)))
        if self.search_input.width() != width:
            self.search_input.setFixedWidth(width)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "search_input"):
            self._resize_search()
            self.position_search_overlay()

    def _belongs_to_search_overlay(self, widget):
        current = widget
        while current is not None:
            if current is self.search_input or current is self.search_overlay:
                return True
            current = current.parentWidget()
        return False

    def eventFilter(self, obj, event):
        if obj is self.search_input:
            # Restoring the window can return focus to the line edit while the
            # user is actually clicking a track elsewhere.  Only a direct
            # press, Ctrl+F or typed text may open the popup.
            if event.type() == QEvent.Type.MouseButtonPress:
                self._show_search_overlay()
            elif event.type() == QEvent.Type.KeyPress and self.search_overlay.isVisible():
                key, count = event.key(), self.search_overlay.item_count
                current = self.search_overlay.recent_list.currentRow()
                if key in (Qt.Key.Key_Down, Qt.Key.Key_Up) and count:
                    self.search_overlay.move_selection(1 if key == Qt.Key.Key_Down else -1)
                    return True
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and current >= 0:
                    self.search_overlay.choose(current)
                    return True
                if key == Qt.Key.Key_Escape:
                    self.search_overlay.hide()
                    return True
        if event.type() == QEvent.Type.MouseButtonPress and isinstance(obj, QWidget) and self.search_overlay.isVisible():
            if not self._belongs_to_search_overlay(obj):
                self.search_overlay.hide()
        if obj is self.parent_window and (
            event.type() == QEvent.Type.Hide
            or (event.type() == QEvent.Type.WindowDeactivate and QApplication.activePopupWidget() is None)
        ):
            self.search_overlay.hide()
        if obj is self.parent_window and event.type() == QEvent.Type.WindowStateChange:
            self.btn_maximize.set_maximized(self.parent_window.isMaximized())
        return super().eventFilter(obj, event)

    def set_backends(self, ym, fb, player):
        self.ym_backend, self.fb_backend, self.audio_player = ym, fb, player
        self.search_overlay.set_backends(ym, fb, player)

    def focus_search(self):
        self.search_input.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search_input.selectAll()
        self._show_search_overlay()

    def position_search_overlay(self):
        parent = self.search_overlay.parentWidget()
        if parent:
            position = self.search_input.mapTo(parent, QPoint(0, self.search_input.height() + 5))
            width = min(max(360, self.search_input.width()), parent.width() - 20)
            position.setX(max(10, min(position.x(), parent.width() - width - 10)))
            self.search_overlay.setFixedWidth(width)
            player = getattr(self.parent_window, "player_bar", None)
            bottom = player.y() if player else parent.height()
            self.search_overlay.set_available_height(bottom - position.y() - 10)
            self.search_overlay.move(position)

    def _show_search_overlay(self):
        if not self.isVisible():
            return
        self.search_overlay.set_query(self.search_input.text())
        self.position_search_overlay()
        self.search_overlay.show()
        self.search_overlay.raise_()

    def _on_search_text_changed(self, text):
        self.clear_action.setVisible(bool(text))
        if self.search_input.hasFocus():
            self._show_search_overlay()
        else:
            self.search_overlay.cancel_search()

    def _on_search_clear(self):
        self.search_input.clear()
        self.search_input.setFocus()

    def _on_recent_submitted(self, query):
        self.search_input.setText(query)
        self._on_search_submitted()

    def _on_search_submitted(self):
        query = self.search_input.text().strip()
        if query:
            self.search_overlay.hide()
            self.search_requested.emit(query)

    def set_auth_status(self, is_auth, username=""):
        self._authorized, self._username = bool(is_auth), username
        pixmap = render_avatar_pixmap(size=30, text=username, is_guest=not is_auth)
        self.btn_avatar.setIcon(QIcon(pixmap))
        self.btn_avatar.setToolTip(f"{username or 'Яндекс Музыка'} · меню профиля" if is_auth else "Гость · войти или открыть настройки")

    def set_navigation_state(self, can_back, can_forward):
        self.btn_nav_back.setEnabled(can_back)
        self.btn_nav_forward.setEnabled(can_forward)

    def _show_avatar_menu(self):
        menu = QMenu(self)
        if self._authorized:
            account = menu.addAction(self._username or "Аккаунт Яндекс Музыки")
            account.setEnabled(False)
        else:
            menu.addAction("Войти по QR-коду").triggered.connect(lambda: self.menu_action_triggered.emit("login"))
        menu.addAction("Настройки").triggered.connect(lambda: self.menu_action_triggered.emit("settings"))
        menu.addAction("Пульт с телефона (QR)").triggered.connect(lambda: self.menu_action_triggered.emit("remote"))
        menu.addAction("Проверить обновления").triggered.connect(lambda: self.menu_action_triggered.emit("check_updates"))
        menu.addSeparator()
        menu.addAction("Выход").triggered.connect(lambda: self.menu_action_triggered.emit("exit"))
        menu.exec(self.btn_avatar.mapToGlobal(QPoint(-120, self.btn_avatar.height() + 5)))

    def _show_health_popup(self):
        self.search_overlay.hide()
        if self._health_menu:
            self._health_menu.close()
        self._health_pending = True
        menu = QMenu(self)
        self._health_menu = menu
        self._health_actions = {}
        for source, name in (("yandex", "Яндекс Музыка"), ("soundcloud", "SoundCloud")):
            action = menu.addAction(f"{name}: измеряем пинг…")
            action.setEnabled(False)
            self._health_actions[source] = action
        menu.addSeparator()
        menu.addAction("Свежий HTTP-пинг · подключение — в настройках профиля").setEnabled(False)
        menu.aboutToHide.connect(lambda: self._close_health_popup(menu))
        menu.popup(self.btn_health.mapToGlobal(QPoint(-200, self.btn_health.height() + 5)))
        self.btn_health.setToolTip("Измеряем пинг Яндекс Музыки и SoundCloud…")
        self._update_health_icon()
        self.health_check_requested.emit()

    def _close_health_popup(self, menu):
        if self._health_menu is menu:
            self._health_menu = None
            self._health_actions = {}
        menu.deleteLater()

    def update_health(self, report):
        self._health = report
        self._health_pending = False
        tooltip = "\n".join(f"{name}: {report.get(source, {}).get('msg', 'Ещё проверяем…')}"
                            for source, name in (("yandex", "Яндекс Музыка"), ("soundcloud", "SoundCloud")))
        self.btn_health.setToolTip(tooltip + "\nНажми, чтобы измерить заново.")
        for source, name in (("yandex", "Яндекс Музыка"), ("soundcloud", "SoundCloud")):
            if source in self._health_actions:
                self._health_actions[source].setText(f"{name}: {report.get(source, {}).get('msg', 'Нет ответа')}")
        self._update_health_icon()

    def _update_health_icon(self):
        colors = self._colors
        if self._health_pending or not self._health:
            icon_color = colors["muted"]
        else:
            statuses = [bool(service.get("ok")) for service in self._health.values()]
            if statuses and all(statuses):
                icon_color = colors["accent_1"]
            elif any(statuses):
                icon_color = "#f59e0b"
            else:
                icon_color = "#ef4444"
        self.btn_health.setIcon(render_speedometer_icon(color=icon_color, size=18))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width, height, radius = self.width(), self.height(), 12
        colors = self._colors
        color = QColor(colors["bg_panel"])
        painter.setPen(QPen(QColor(colors["border"]), 1))
        if self._immersive_mode:
            edge = min(width, self._content_start)
            path = QPainterPath(QPointF(0, height))
            path.lineTo(0, radius)
            path.quadTo(0, 0, radius, 0)
            path.lineTo(edge, 0)
            path.lineTo(edge, height)
            path.closeSubpath()
            painter.fillPath(path, color)
            painter.drawLine(0, height - 1, edge, height - 1)
            painter.drawLine(edge - 1, 0, edge - 1, height)
        else:
            path = QPainterPath(QPointF(0, height))
            path.lineTo(0, radius)
            path.quadTo(0, 0, radius, 0)
            path.lineTo(width - radius, 0)
            path.quadTo(width, 0, width, radius)
            path.lineTo(width, height)
            path.closeSubpath()
            painter.fillPath(path, color)
            painter.drawLine(0, height - 1, width, height - 1)

    def _minimize_window(self):
        if self.parent_window:
            self.search_overlay.hide()
            self.parent_window.animated_minimize()

    def _toggle_maximize(self):
        if self.parent_window:
            self.search_overlay.hide()
            if self.parent_window.isMaximized():
                self.parent_window.showNormal()
            else:
                self.parent_window.showMaximized()
            self.btn_maximize.set_maximized(self.parent_window.isMaximized())

    def _close_window(self):
        if self.parent_window:
            self.parent_window.close()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.parent_window:
            handle = self.parent_window.windowHandle()
            window_pos = self.parent_window.mapFromGlobal(event.globalPosition().toPoint())
            resize_edge = self.parent_window._get_resize_edge(window_pos)
            if (resize_edge is not None and not self.parent_window.isMaximized()
                    and handle and handle.startSystemResize(resize_edge)):
                event.accept()
                return
            if handle and handle.startSystemMove():
                event.accept()
                return
            self._drag_pos = event.globalPosition().toPoint() - self.parent_window.frameGeometry().topLeft()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton and self._drag_pos is not None and self.parent_window:
            if not self.parent_window.isMaximized():
                self.parent_window.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._toggle_maximize()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def refresh_theme(self):
        self._colors = get_system_theme_colors()
        self._config = load_config()
        self.set_auth_status(self._authorized, self._username)
        self._update_health_icon()
        self.update()

    def shutdown(self):
        if self._health_menu:
            self._health_menu.close()
        self.search_overlay.shutdown()
        QApplication.instance().removeEventFilter(self)
