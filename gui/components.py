"""Shared native widgets. Sizes live here/in layouts, never in global QSS."""

import re
from contextlib import contextmanager

from PyQt6.QtCore import Qt, QSize, QPoint, QPointF, QRectF, QEvent, QObject, QTimer, QPropertyAnimation, QEasingCurve, pyqtSignal
from PyQt6.QtGui import QPainter, QPalette, QColor, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QWidget, QAbstractButton,
    QFrame, QHBoxLayout, QVBoxLayout, QLabel, QPushButton, QSizePolicy,
    QStyleOption, QStyle, QStyleOptionSlider, QSlider, QComboBox, QAbstractScrollArea, QToolTip,
    QAbstractItemView, QListWidget, QScrollArea, QMenu,
)

from core.theme_manager import get_system_theme_colors


def frame_interval_ms(min_ms=6, max_ms=16):
    """Animation tick rate matched to the display instead of a fixed 120 FPS."""
    from PyQt6.QtWidgets import QApplication
    screen = QApplication.primaryScreen()
    try:
        hz = float(screen.refreshRate()) if screen is not None else 60.0
    except (AttributeError, TypeError, ValueError):
        hz = 60.0
    if hz < 30.0:
        hz = 60.0
    return int(max(min_ms, min(max_ms, round(1000.0 / hz))))


class WheelSafeComboBox(QComboBox):
    """Closed lists never consume page scrolling, even after keyboard focus.

    The opened popup is still a normal, scrollable Qt item view. Keyboard
    navigation and an explicit click continue to change the selected value.
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def wheelEvent(self, event):
        event.ignore()


class WheelSafeSlider(QSlider):
    """Native slider input/accessibility with a thin, transparent painted track.

    Painting only the groove/handle avoids the Windows stylesheet sub-page
    rectangle. Qt still owns dragging, keyboard/wheel steps and slider signals.
    Inside a scrolling page, click or keyboard-focus the slider before wheeling;
    transport sliders outside scroll areas work immediately under the pointer.
    """
    def __init__(self, orientation=Qt.Orientation.Horizontal, parent=None):
        super().__init__(orientation, parent)
        self._precise_wheel_step = None
        self._wheel_angle_remainder = 0
        self._wheel_pixel_remainder = 0
        self._show_wheel_tooltip = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setAutoFillBackground(False)
        if orientation == Qt.Orientation.Horizontal:
            self.setMinimumHeight(18)
        else:
            self.setMinimumWidth(18)

    def set_precise_wheel_step(self, step):
        """Use an exact value step per 120-unit mouse-wheel notch."""
        self._precise_wheel_step = None if step is None else max(1, int(step))
        self._wheel_angle_remainder = 0
        self._wheel_pixel_remainder = 0

    def set_wheel_tooltip_enabled(self, enabled=True):
        self._show_wheel_tooltip = bool(enabled)

    def _show_current_wheel_tooltip(self, global_pos: QPoint):
        if (self._show_wheel_tooltip and self.isVisible() and self.isEnabled()
                and self.underMouse() and self.toolTip()):
            QToolTip.showText(global_pos, self.toolTip(), self, self.rect(), 1800)

    def wheelEvent(self, event):
        event.ignore()

    def paintEvent(self, event):
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        handle = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider, option, QStyle.SubControl.SC_SliderHandle, self)
        radius = 4.5
        horizontal = self.orientation() == Qt.Orientation.Horizontal
        extent = handle.width() if horizontal else handle.height()
        start = max(radius, extent / 2)
        end = (self.width() if horizontal else self.height()) - start
        if end <= start:
            return
        center = max(start, min(end, (handle.center().x() if horizontal else handle.center().y()) + 0.5))
        cross = (self.height() if horizontal else self.width()) / 2
        origin = end if option.upsideDown else start
        centered = self.property("centered") and self.minimum() < 0 < self.maximum()
        if centered:
            origin = start + QStyle.sliderPositionFromValue(self.minimum(), self.maximum(), 0,
                                                            round(end - start), option.upsideDown)

        def point(position):
            return QPointF(position, cross) if horizontal else QPointF(cross, position)

        colors = get_system_theme_colors()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(colors["border"]), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(point(start), point(end))
        if centered:
            painter.setPen(QPen(QColor(colors["muted"]), 1))
            painter.drawLine(QPointF(origin, cross - 4) if horizontal else QPointF(cross - 4, origin),
                             QPointF(origin, cross + 4) if horizontal else QPointF(cross + 4, origin))
        painter.setPen(QPen(QColor(colors["accent_1"] if self.isEnabled() else "#535e56"),
                            3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(point(origin), point(center))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colors["accent_2"] if self.underMouse() and self.isEnabled() else
                               "#ebeee7" if self.isEnabled() else "#657169"))
        painter.drawEllipse(point(center), radius, radius)
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(colors["accent_1"]), 1))
            painter.drawEllipse(point(center), radius + 2, radius + 2)


class SmoothScrollAnimator(QObject):
    """Animate a scrollbar toward an accumulated wheel target (OutCubic).

    Successive notches extend the running animation instead of restarting it,
    so a fast wheel burst glides all the way without stutter.
    """

    def __init__(self, scrollbar, step_px=120, duration=250, parent=None):
        super().__init__(parent)
        self._sb = scrollbar
        self._step = max(1, int(step_px))
        self._target = scrollbar.value()
        self._anim = QPropertyAnimation(scrollbar, b"value", self)
        self._anim.setDuration(duration)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def wheel_step(self, event) -> bool:
        """Apply one wheel event; returns False when this scrollbar is idle-capable."""
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            return False  # Ctrl+wheel stays reserved for zoom/parents
        if not event.pixelDelta().isNull():
            return False  # touchpads already scroll natively smooth
        sb = self._sb
        if sb.maximum() <= 0:
            return False
        delta = event.angleDelta().y()
        if delta == 0:
            return False
        if self._anim.state() != QPropertyAnimation.State.Running:
            self._target = sb.value()
        self._target -= (delta / 120.0) * self._step
        self._target = min(sb.maximum(), max(sb.minimum(), self._target))
        self._anim.stop()
        self._anim.setStartValue(sb.value())
        self._anim.setEndValue(self._target)
        self._anim.start()
        return True

    def finish(self):
        """Snap any in-flight animation to its end immediately."""
        if self._anim.state() == QPropertyAnimation.State.Running:
            self._anim.stop()
            self._sb.setValue(self._sb.value())


class SmoothScrollArea(QScrollArea):
    """QScrollArea whose wheel scrolling is animated.

    Vertical wheel falls back to the horizontal bar (carousels); Shift+wheel
    always scrolls horizontally.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._smooth_v = SmoothScrollAnimator(self.verticalScrollBar(), step_px=120, parent=self)
        self._smooth_h = SmoothScrollAnimator(self.horizontalScrollBar(), step_px=120, parent=self)

    def wheelEvent(self, event):
        delta = event.angleDelta()
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier or (delta.x() != 0 and delta.y() == 0):
            primary, secondary = self._smooth_h, self._smooth_v
        else:
            primary, secondary = self._smooth_v, self._smooth_h
        if primary.wheel_step(event) or secondary.wheel_step(event):
            event.accept()
            return
        super().wheelEvent(event)


class ResponsiveListWidget(QListWidget):
    """Keep setItemWidget rows exactly as wide as the current viewport."""

    def __init__(self, parent=None):
        super().__init__(parent)
        # QListWidget defaults to ScrollPerItem: the scrollbar is measured in
        # items, so a "120 px" wheel step would jump 120 tracks at once.
        # Pixel mode keeps the scrollbar (and our animator) in pixels.
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        # Every row has the same height; letting the view know removes per-item
        # geometry queries and is also the prerequisite for delegate painting.
        self.setUniformItemSizes(True)
        self._smooth = SmoothScrollAnimator(self.verticalScrollBar(), step_px=180, parent=self)
        self._bulk = False
        self._bulk_items = []

    @contextmanager
    def bulk_update(self):
        """Populate/rebuild rows with one repaint and one width pass."""
        self._bulk = True
        self._bulk_items = []
        self.setUpdatesEnabled(False)
        try:
            yield
        finally:
            self._bulk = False
            for item in self._bulk_items:
                self._fit_item_widget(item)
            self._bulk_items = []
            self.setUpdatesEnabled(True)

    def wheelEvent(self, event):
        if self._smooth.wheel_step(event):
            event.accept()
            return
        super().wheelEvent(event)

    def setItemWidget(self, item, widget):
        super().setItemWidget(item, widget)
        if self._bulk:
            self._bulk_items.append(item)
        else:
            self._fit_item_widget(item)

    def _fit_item_widget(self, item):
        width = max(0, self.viewport().width())
        if width <= 0:
            return  # hidden/zero-width view: showEvent will size the rows
        widget = self.itemWidget(item)
        if widget is not None:
            widget.setFixedWidth(width)

    def sync_item_widget_widths(self):
        width = max(0, self.viewport().width())
        if width <= 0 or not self.isVisible():
            return
        for index in range(self.count()):
            widget = self.itemWidget(self.item(index))
            if widget is not None and widget.width() != width:
                widget.setFixedWidth(width)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "_sync_timer"):
            self._sync_timer = QTimer(self)
            self._sync_timer.setSingleShot(True)
            # Apply widths once the interactive resize settles instead of
            # resizing every row on every frame (sidebar collapse, window drag).
            self._sync_timer.setInterval(160)
            self._sync_timer.timeout.connect(self.sync_item_widget_widths)
        if self.isVisible():
            self._sync_timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self.sync_item_widget_widths)


class _DragOverlay(QWidget):
    """Transparent overlay painted above item widgets during pointer drag."""

    def __init__(self, list_widget: "DraggableTrackListWidget"):
        super().__init__(list_widget.viewport())
        self._list = list_widget
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.hide()

    def paintEvent(self, event):
        if not self._list._dragging:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        colors = get_system_theme_colors()
        accent = QColor(colors["accent_1"])

        # Highlight original row slot subtly
        src_item = self._list.item(self._list._drag_source_row)
        if src_item is not None:
            src_rect = self._list.visualItemRect(src_item)
            tint = QColor(accent)
            tint.setAlpha(30)
            painter.fillRect(src_rect, tint)

        # Draw crisp horizontal insertion indicator line
        insert_y = self._list._insertion_line_y()
        if insert_y is not None:
            pen = QPen(accent, 2.0)
            painter.setPen(pen)
            painter.drawLine(QPointF(8.0, float(insert_y)), QPointF(float(self.width() - 8), float(insert_y)))
            painter.setBrush(accent)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(8.0, float(insert_y)), 3.0, 3.0)
            painter.drawEllipse(QPointF(float(self.width() - 8), float(insert_y)), 3.0, 3.0)

        # Draw translucent ghost pixmap under cursor
        ghost = self._list._drag_pixmap
        if ghost is not None and not ghost.isNull():
            gy = int(self._list._drag_cursor_pos.y() - ghost.height() / (2.0 * max(1.0, ghost.devicePixelRatio())))
            painter.setOpacity(0.72)
            painter.drawPixmap(0, gy, ghost)

        painter.end()


class DraggableTrackListWidget(ResponsiveListWidget):
    """ResponsiveListWidget with custom in-widget pointer drag-and-drop.

    Avoids Qt OLE InternalMove, which destroys setItemWidget row widgets.
    """

    row_reordered = pyqtSignal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._drag_press_pos = None
        self._drag_source_row = -1
        self._drag_insert_row = -1
        self._drag_cursor_pos = QPoint()
        self._dragging = False
        self._drag_pixmap = None
        self._overlay = _DragOverlay(self)
        self._auto_scroll_timer = QTimer(self)
        self._auto_scroll_timer.setInterval(30)
        self._auto_scroll_timer.timeout.connect(self._on_auto_scroll)

    def setItemWidget(self, item, widget):
        super().setItemWidget(item, widget)
        if widget is not None:
            widget.installEventFilter(self)

    def _is_interactive_child(self, widget, vp_pos: QPoint) -> bool:
        if widget is None:
            return False
        target = widget.childAt(widget.mapFrom(self.viewport(), vp_pos))
        cur = target
        while cur is not None and cur is not widget:
            if isinstance(cur, (QAbstractButton, ClickableArtistLabel)):
                return True
            cur = cur.parentWidget()
        return False

    def _row_at_vp_pos(self, vp_pos: QPoint) -> int:
        item = self.itemAt(vp_pos)
        return self.row(item) if item is not None else -1

    def _compute_insert_row(self, vp_pos: QPoint) -> int:
        count = self.count()
        if count <= 0:
            return -1
        y = vp_pos.y()
        for row in range(count):
            rect = self.visualItemRect(self.item(row))
            if rect.isEmpty():
                continue
            if y < rect.center().y():
                return row
        return count

    def _insertion_line_y(self):
        count = self.count()
        if count <= 0 or self._drag_insert_row < 0:
            return None
        if self._drag_insert_row < count:
            rect = self.visualItemRect(self.item(self._drag_insert_row))
            if not rect.isEmpty():
                return max(2, min(self.viewport().height() - 2, rect.top()))
        last_rect = self.visualItemRect(self.item(count - 1))
        if not last_rect.isEmpty():
            return max(2, min(self.viewport().height() - 2, last_rect.bottom()))
        return None

    def _update_drag_visuals(self, vp_pos: QPoint):
        self._drag_cursor_pos = QPoint(vp_pos)
        self._drag_insert_row = self._compute_insert_row(vp_pos)
        self._overlay.setGeometry(self.viewport().rect())
        self._overlay.raise_()
        self._overlay.show()
        self._overlay.update()

    def _begin_drag(self, source_row: int, vp_pos: QPoint):
        item = self.item(source_row)
        widget = self.itemWidget(item) if item is not None else None
        if widget is not None:
            self._drag_pixmap = widget.grab()
        else:
            self._drag_pixmap = None
        self._dragging = True
        self._smooth.finish()
        self._auto_scroll_timer.start()
        self._update_drag_visuals(vp_pos)

    def _finish_drag(self, vp_pos: QPoint, emit_signal: bool = True):
        src = self._drag_source_row
        insert_row = self._compute_insert_row(vp_pos) if emit_signal else -1
        self._reset_drag()
        if not emit_signal or src < 0 or insert_row < 0:
            return
        # Convert insertion slot (0..count) to final list index (0..count-1)
        target = insert_row if insert_row <= src else insert_row - 1
        target = max(0, min(self.count() - 1, target))
        if target != src:
            self.row_reordered.emit(src, target)

    def _reset_drag(self):
        self._drag_press_pos = None
        self._drag_source_row = -1
        self._drag_insert_row = -1
        self._dragging = False
        self._drag_pixmap = None
        self._auto_scroll_timer.stop()
        self._overlay.hide()
        self.viewport().update()

    def _on_auto_scroll(self):
        if not self._dragging:
            self._auto_scroll_timer.stop()
            return
        vp_h = self.viewport().height()
        y = self._drag_cursor_pos.y()
        margin = 32
        sb = self.verticalScrollBar()
        delta = 0
        if y < margin:
            delta = -max(4, int((margin - y) * 0.45))
        elif y > vp_h - margin:
            delta = max(4, int((y - (vp_h - margin)) * 0.45))
        if delta != 0:
            sb.setValue(max(sb.minimum(), min(sb.maximum(), sb.value() + delta)))
            self._update_drag_visuals(self._drag_cursor_pos)

    def _handle_press(self, obj, event) -> bool:
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        vp_pos = obj.mapTo(self.viewport(), event.position().toPoint())
        if self._is_interactive_child(obj, vp_pos):
            self._drag_press_pos = None
            self._drag_source_row = -1
            return False
        row = self._row_at_vp_pos(vp_pos)
        if row >= 0:
            self._drag_press_pos = QPoint(vp_pos)
            self._drag_source_row = row
        else:
            self._drag_press_pos = None
            self._drag_source_row = -1
        return False

    def _handle_move(self, obj, event) -> bool:
        if self._drag_source_row < 0 or self._drag_press_pos is None:
            return False
        if not (event.buttons() & Qt.MouseButton.LeftButton):
            self._reset_drag()
            return False
        vp_pos = obj.mapTo(self.viewport(), event.position().toPoint())
        if not self._dragging:
            if (vp_pos - self._drag_press_pos).manhattanLength() >= QApplication.startDragDistance():
                self._begin_drag(self._drag_source_row, vp_pos)
                return True
            return False
        self._update_drag_visuals(vp_pos)
        return True

    def _handle_release(self, obj, event) -> bool:
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        if self._dragging:
            vp_pos = obj.mapTo(self.viewport(), event.position().toPoint())
            self._finish_drag(vp_pos, emit_signal=True)
            return True
        self._drag_press_pos = None
        self._drag_source_row = -1
        return False

    def eventFilter(self, obj, event):
        etype = event.type()
        if etype == QEvent.Type.MouseButtonPress:
            if self._handle_press(obj, event):
                return True
        elif etype == QEvent.Type.MouseMove:
            if self._handle_move(obj, event):
                return True
        elif etype == QEvent.Type.MouseButtonRelease:
            if self._handle_release(obj, event):
                return True
        return super().eventFilter(obj, event)

    def mousePressEvent(self, event):
        self._handle_press(self.viewport(), event)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._handle_move(self.viewport(), event):
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._handle_release(self.viewport(), event):
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._overlay.isVisible():
            self._overlay.setGeometry(self.viewport().rect())


class ElidingLabel(QLabel):
    """Keep the complete text for accessibility/tooltips without widening a row."""
    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setToolTip(text)
        self._elided_text = None
        self._cached_width = -1
        self._source_text = None

    def setText(self, text):
        super().setText(str(text))
        self.setToolTip(str(text))
        self._elided_text = None
        self._cached_width = -1

    def sizeHint(self):
        base = super().sizeHint()
        height = max(base.height(), self.fontMetrics().lineSpacing() + 4, 20)
        return QSize(base.width(), height)

    def minimumSizeHint(self):
        base = super().minimumSizeHint()
        height = max(base.height(), self.fontMetrics().lineSpacing() + 4, 20)
        return QSize(0, height)

    def paintEvent(self, event):
        rect = self.contentsRect()
        w = rect.width()
        txt = self.text()
        if self._cached_width != w or self._source_text != txt or self._elided_text is None:
            self._elided_text = self.fontMetrics().elidedText(txt, Qt.TextElideMode.ElideRight, w)
            self._cached_width = w
            self._source_text = txt
        painter = QPainter(self)
        painter.setFont(self.font())
        painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        painter.drawText(rect, self.alignment(), self._elided_text)


_ARTIST_SPLIT_RE = re.compile(r"\s*(?:,|feat\.?|ft\.?)\s*", re.IGNORECASE)


def _parse_artist_string(text: str):
    cleaned = str(text or "").strip()
    if not cleaned:
        return []
    parts = [part.strip() for part in _ARTIST_SPLIT_RE.split(cleaned)]
    return [{"name": part} for part in parts if part]


class ClickableArtistLabel(ElidingLabel):
    """Eliding artist label that opens an artist page (or picker menu for feats)."""

    artist_clicked = pyqtSignal(str, dict)

    def __init__(self, text="", parent=None):
        self._artists = []
        super().__init__(text, parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMouseTracking(True)
        self._sync_artists_from_text(text)

    def _sync_artists_from_text(self, text):
        self._artists = _parse_artist_string(text)
        self.setCursor(
            Qt.CursorShape.PointingHandCursor if self._artists else Qt.CursorShape.ArrowCursor
        )

    def setText(self, text):
        text_str = "" if text is None else str(text)
        super().setText(text_str)
        self._sync_artists_from_text(text_str)

    def set_artists(self, artists, display_text=None):
        normalized = []
        for entry in artists or []:
            if isinstance(entry, dict):
                name = str(entry.get("name") or "").strip()
                if name:
                    meta = dict(entry)
                    meta["name"] = name
                    normalized.append(meta)
            else:
                name = str(entry or "").strip()
                if name:
                    normalized.append({"name": name})
        self._artists = normalized
        if display_text is not None:
            super().setText(str(display_text))
        else:
            super().setText(", ".join(item["name"] for item in normalized))
        self.setCursor(
            Qt.CursorShape.PointingHandCursor if self._artists else Qt.CursorShape.ArrowCursor
        )

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if not self._artists:
                name = self.text().strip()
                if name:
                    self.artist_clicked.emit(name, {"name": name})
                    event.accept()
                    return
            elif len(self._artists) == 1:
                artist = dict(self._artists[0])
                self.artist_clicked.emit(artist["name"], artist)
                event.accept()
                return
            else:
                menu = QMenu(self)
                for artist in self._artists:
                    meta = dict(artist)
                    action = menu.addAction(f"Открыть исполнителя: {meta['name']}")
                    action.triggered.connect(
                        lambda checked=False, n=meta["name"], m=meta: self.artist_clicked.emit(n, m)
                    )
                menu.exec(event.globalPosition().toPoint())
                event.accept()
                return
        super().mousePressEvent(event)


def icon_button(icon, tooltip, size=32, parent=None, checkable=False):
    button = QPushButton(parent)
    button.setObjectName("IconButton")
    button.setFixedSize(size, size)
    button.setIcon(icon)
    button.setIconSize(QSize(min(20, size - 10), min(20, size - 10)))
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setToolTip(tooltip)
    button.setAccessibleName(tooltip)
    button.setCheckable(checkable)
    return button


def repolish(widget):
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


class PageHeader(QFrame):
    def __init__(self, title, description, parent=None):
        super().__init__(parent)
        self.setObjectName("PageHeader")
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(20, 16, 20, 16)
        self.row.setSpacing(14)
        column = QVBoxLayout()
        column.setSpacing(5)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("PageTitle")
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        column.addWidget(self.title_label)
        self.description_label = QLabel(description)
        self.description_label.setObjectName("MutedLabel")
        self.description_label.setWordWrap(True)
        self.description_label.setTextFormat(Qt.TextFormat.PlainText)
        column.addWidget(self.description_label)
        self.row.addLayout(column, 1)

    def add_action(self, button):
        self.row.addWidget(button, alignment=Qt.AlignmentFlag.AlignVCenter)


class EmptyState(QFrame):
    def __init__(self, title, description="", parent=None):
        super().__init__(parent)
        self.setObjectName("EmptyState")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(7)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("SectionTitle")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label.setWordWrap(True)
        layout.addWidget(self.title_label)
        self.description_label = QLabel(description)
        self.description_label.setObjectName("MutedLabel")
        self.description_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.description_label.setWordWrap(True)
        layout.addWidget(self.description_label)


def section_header(title, action_text="", callback=None, doodle=""):
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(7)
    if doodle:
        from .doodles import DoodleBadge
        row.addWidget(DoodleBadge(doodle, size=16, alpha=190))
    label = QLabel(title)
    label.setObjectName("SectionTitle")
    row.addWidget(label, 1)
    if action_text:
        action = QPushButton(action_text)
        action.setObjectName("TextButton")
        action.setCursor(Qt.CursorShape.PointingHandCursor)
        if callback:
            action.clicked.connect(callback)
        row.addWidget(action)
    return row
