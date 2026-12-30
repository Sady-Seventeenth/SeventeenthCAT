from pathlib import Path
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon, QPixmap, QPainter, QColor, QAction
from PyQt6.QtWidgets import QSystemTrayIcon, QMenu
from core.audio_player import AudioPlayer
from core.theme_manager import get_system_theme_colors
from gui.icons import (
    render_play_icon, render_pause_icon, render_next_icon,
    render_prev_icon, render_window_icon, render_exit_icon
)

def get_app_icon() -> QIcon:
    # Try loading from assets (supports both dev and frozen PyInstaller)
    import sys
    if getattr(sys, 'frozen', False):
        base_dirs = [
            Path(getattr(sys, '_MEIPASS', '')),
            Path(sys.executable).parent,
            Path(sys.executable).parent / "_internal"
        ]
    else:
        base_dirs = [Path(__file__).resolve().parent.parent]

    for b in base_dirs:
        if not b or not b.exists():
            continue
        ico_path = b / "assets" / "icon.ico"
        png_path = b / "assets" / "icon.png"
        if ico_path.exists() and png_path.exists():
            icon = QIcon(str(ico_path))
            icon.addFile(str(png_path))
            return icon
        elif ico_path.exists():
            return QIcon(str(ico_path))
        elif png_path.exists():
            return QIcon(str(png_path))

    # Fallback to generated pixmap
    pix = QPixmap(32, 32)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor(get_system_theme_colors()["accent_1"]))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(2, 2, 28, 28, 8, 8)
    painter.setPen(QColor(255, 255, 255))
    font = painter.font()
    font.setBold(True)
    font.setPixelSize(18)
    painter.setFont(font)
    painter.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, "17")
    painter.end()
    return QIcon(pix)

def create_tray_icon() -> QIcon:
    return get_app_icon()

class PlayerTray(QSystemTrayIcon):
    def __init__(self, main_window, audio_player: AudioPlayer, parent=None):
        super().__init__(get_app_icon(), parent)
        self.main_window = main_window
        self.audio_player = audio_player

        self.setToolTip("SeventeethCAT")

        # Vector icons for tray context menu
        self.icon_play = render_play_icon(color="#FFFFFF", size=15)
        self.icon_pause = render_pause_icon(color="#FFFFFF", size=15)
        self.icon_next = render_next_icon(color="#CBD5E1", size=15)
        self.icon_prev = render_prev_icon(color="#CBD5E1", size=15)
        self.icon_window = render_window_icon(color="#CBD5E1", size=15)
        self.icon_exit = render_exit_icon(color="#EF4444", size=15)

        # Tray Context Menu
        self.menu = QMenu(main_window)
        self.menu.setObjectName("TrayMenu")
        self.menu.setMaximumWidth(196)

        # Current track label
        self.action_track_info = QAction("Ничего не играет", self)
        self.action_track_info.setEnabled(False)
        self.menu.addAction(self.action_track_info)
        self.menu.addSeparator()

        # Vector Actions
        self.action_play_pause = QAction(self.icon_play, "Играть", self)
        self.action_play_pause.triggered.connect(self.audio_player.toggle_play_pause)
        self.menu.addAction(self.action_play_pause)

        self.action_next = QAction(self.icon_next, "Следующий", self)
        self.action_next.triggered.connect(self.audio_player.next_track)
        self.menu.addAction(self.action_next)

        self.action_prev = QAction(self.icon_prev, "Предыдущий", self)
        self.action_prev.triggered.connect(self.audio_player.prev_track)
        self.menu.addAction(self.action_prev)

        self.menu.addSeparator()

        self.action_toggle_window = QAction(self.icon_window, "Показать / Скрыть", self)
        self.action_toggle_window.triggered.connect(self._toggle_window)
        self.menu.addAction(self.action_toggle_window)

        self.menu.addSeparator()

        self.action_exit = QAction(self.icon_exit, "Выход", self)
        if self.main_window and hasattr(self.main_window, 'force_exit'):
            self.action_exit.triggered.connect(self.main_window.force_exit)
        else:
            from PyQt6.QtWidgets import QApplication
            self.action_exit.triggered.connect(QApplication.quit)
        self.menu.addAction(self.action_exit)

        self.setContextMenu(self.menu)
        self.activated.connect(self._on_tray_activated)

        # Connect signals
        self.audio_player.state_changed.connect(self._on_state_changed)
        self.audio_player.loading_changed.connect(self._on_loading_changed)
        self.audio_player.track_changed.connect(self._on_track_changed)
        self.audio_player.queue_updated.connect(self._update_controls)
        self._on_track_changed(self.audio_player.current_track)
        self._update_controls()

    def _toggle_window(self):
        if not self.main_window or self.main_window._closed:
            return
        if self.main_window.isVisible() and not self.main_window.isMinimized():
            if hasattr(self.main_window, 'animated_minimize'):
                self.main_window.animated_minimize()
            else:
                self.main_window.hide()
        else:
            if hasattr(self.main_window, 'animated_restore'):
                self.main_window.animated_restore()
            else:
                self.main_window.show()
                self.main_window.activateWindow()

    def _on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick or reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._toggle_window()

    def _on_state_changed(self, is_playing: bool):
        if is_playing or (self.audio_player.is_loading and self.audio_player._want_play):
            self.action_play_pause.setIcon(self.icon_pause)
            self.action_play_pause.setText("Пауза")
        else:
            self.action_play_pause.setIcon(self.icon_play)
            self.action_play_pause.setText("Играть")

    def _on_track_changed(self, track):
        if track is None:
            self.action_track_info.setText("Ничего не играет")
            self.setToolTip("SeventeethCAT")
            return
        info = f"{track.artist} — {track.title}"
        self.action_track_info.setText(info[:22] + ("…" if len(info) > 22 else ""))
        self.setToolTip(f"Играет: {info}\nИсточник: {track.source.upper()}")

    def _on_loading_changed(self, loading):
        self._on_state_changed(self.audio_player.is_playing)

    def _update_controls(self):
        for action in (self.action_play_pause, self.action_next, self.action_prev):
            action.setEnabled(bool(self.audio_player.queue))
        self._on_state_changed(self.audio_player.is_playing)

    def refresh_theme(self):
        muted = get_system_theme_colors()["muted"]
        self.action_next.setIcon(render_next_icon(color=muted, size=15))
        self.action_prev.setIcon(render_prev_icon(color=muted, size=15))
        self.action_toggle_window.setIcon(render_window_icon(color=muted, size=15))

    def shutdown(self):
        self.hide()
        self.menu.hide()
