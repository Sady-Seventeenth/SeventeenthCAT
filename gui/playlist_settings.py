"""Dedicated settings page for a playlist or the Favorites collection."""

from typing import List, Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QVBoxLayout, QWidget,
)

from .playlist_cover import PlaylistCoverWidget


class PlaylistSettingsPage(QWidget):
    """Settings sub-page reached from the gear button in Favorites / Playlists."""

    back_requested = pyqtSignal()
    sync_requested = pyqtSignal()
    rename_requested = pyqtSignal(str)
    delete_requested = pyqtSignal()
    cover_changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._is_favorites = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(12)

        top_bar = QHBoxLayout()
        top_bar.setContentsMargins(0, 0, 0, 0)
        top_bar.setSpacing(12)
        self.btn_back = QPushButton("← Назад к трекам")
        self.btn_back.setObjectName("TextButton")
        self.btn_back.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_back.clicked.connect(self.back_requested.emit)
        top_bar.addWidget(self.btn_back)
        self.title_label = QLabel("Настройки плейлиста")
        self.title_label.setObjectName("SectionTitle")
        top_bar.addWidget(self.title_label, 1)
        layout.addLayout(top_bar)

        # Card 1: Cover
        self.cover_card = QFrame()
        self.cover_card.setObjectName("SettingsCard")
        cover_card_layout = QVBoxLayout(self.cover_card)
        cover_card_layout.setContentsMargins(16, 16, 16, 16)
        cover_card_layout.setSpacing(12)
        cover_heading = QLabel("Обложка плейлиста")
        cover_heading.setObjectName("SectionTitle")
        cover_card_layout.addWidget(cover_heading)

        cover_row = QHBoxLayout()
        cover_row.setSpacing(16)
        self.cover_widget = PlaylistCoverWidget(
            mode="default", radius=12, fixed_size=128, editable=True
        )
        self.cover_widget.setToolTip("Нажмите, чтобы задать обложку плейлиста")
        cover_row.addWidget(self.cover_widget, 0, Qt.AlignmentFlag.AlignTop)

        cover_actions_col = QVBoxLayout()
        cover_actions_col.setSpacing(8)
        cover_note = QLabel(
            "Без собственной картинки автоматически собирается мозаика из первых 8 обложек треков"
        )
        cover_note.setObjectName("MutedLabel")
        cover_note.setWordWrap(True)
        cover_actions_col.addWidget(cover_note)

        btns_row = QHBoxLayout()
        btns_row.setSpacing(8)
        self.btn_set_cover = QPushButton("Задать обложку…")
        btns_row.addWidget(self.btn_set_cover)
        self.btn_reset_cover = QPushButton("Сбросить обложку")
        btns_row.addWidget(self.btn_reset_cover)
        btns_row.addStretch(1)
        cover_actions_col.addLayout(btns_row)
        cover_actions_col.addStretch(1)
        cover_row.addLayout(cover_actions_col, 1)
        cover_card_layout.addLayout(cover_row)
        layout.addWidget(self.cover_card)

        # Card 2: Favorites library sync
        self.sync_card = QFrame()
        self.sync_card.setObjectName("SettingsCard")
        sync_layout = QVBoxLayout(self.sync_card)
        sync_layout.setContentsMargins(16, 16, 16, 16)
        sync_layout.setSpacing(12)
        sync_heading = QLabel("Синхронизация библиотек")
        sync_heading.setObjectName("SectionTitle")
        sync_layout.addWidget(sync_heading)
        sync_desc = QLabel(
            "Объединяет лайки Яндекс Музыки и SoundCloud, убирая дубликаты и сохраняя резервные ссылки"
        )
        sync_desc.setObjectName("MutedLabel")
        sync_desc.setWordWrap(True)
        sync_layout.addWidget(sync_desc)
        self.btn_sync = QPushButton("Синхронизировать библиотеки")
        self.btn_sync.setProperty("class", "accent-btn")
        self.btn_sync.clicked.connect(self.sync_requested.emit)
        sync_layout.addWidget(self.btn_sync, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.sync_card)

        # Card 3: User playlist management
        self.manage_card = QFrame()
        self.manage_card.setObjectName("SettingsCard")
        manage_layout = QVBoxLayout(self.manage_card)
        manage_layout.setContentsMargins(16, 16, 16, 16)
        manage_layout.setSpacing(12)
        manage_heading = QLabel("Управление плейлистом")
        manage_heading.setObjectName("SectionTitle")
        manage_layout.addWidget(manage_heading)

        rename_row = QHBoxLayout()
        rename_row.setSpacing(8)
        self.title_input = QLineEdit()
        self.title_input.setPlaceholderText("Название плейлиста")
        rename_row.addWidget(self.title_input, 1)
        self.btn_rename = QPushButton("Сохранить название")
        self.btn_rename.clicked.connect(self._emit_rename)
        rename_row.addWidget(self.btn_rename)
        manage_layout.addLayout(rename_row)

        self.btn_delete = QPushButton("Удалить плейлист")
        self.btn_delete.clicked.connect(self.delete_requested.emit)
        manage_layout.addWidget(self.btn_delete, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.manage_card)

        layout.addStretch(1)

    def _emit_rename(self):
        new_title = self.title_input.text().strip()
        if new_title:
            self.rename_requested.emit(new_title)

    def configure(
        self,
        *,
        title: str,
        is_favorites: bool,
        custom_path: str = "",
        cover_urls: Optional[List[str]] = None,
        cover_pool: Optional[List[str]] = None,
        mode: str = "default",
    ):
        self._is_favorites = bool(is_favorites)
        self.title_label.setText(f"Настройки · {title}" if title else "Настройки плейлиста")
        self.cover_widget.set_cover_data(
            custom_path=custom_path,
            cover_urls=cover_urls,
            cover_pool=cover_pool,
            mode=mode,
        )
        self.btn_reset_cover.setEnabled(bool(custom_path))
        self.sync_card.setVisible(self._is_favorites)
        self.manage_card.setVisible(not self._is_favorites)
        self.title_input.setText(title or "")
