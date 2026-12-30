"""Modal dialog for reviewing, downloading, and installing application updates."""

from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QObject, QUrl, Qt, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from core.theme_manager import get_system_theme_colors
from core.updater import UpdateInfo, download_update, prepare_and_launch_install

logger = logging.getLogger(__name__)


def _format_bytes(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "0 МБ"
    mb = num_bytes / (1024 * 1024)
    if mb >= 1.0:
        return f"{mb:.1f} МБ"
    return f"{num_bytes / 1024:.0f} КБ"


class _DownloadSignals(QObject):
    progress = pyqtSignal(int, int)  # downloaded_bytes, total_bytes
    finished = pyqtSignal(str)       # path to downloaded zip
    failed = pyqtSignal(str)         # error message
    cancelled = pyqtSignal()


class UpdateDialog(QDialog):
    """Dialog showing available update details and driving background download/install."""

    skip_version_requested = pyqtSignal(str)
    install_ready_to_quit = pyqtSignal()

    def __init__(self, update_info: UpdateInfo, proxy: str = "", parent=None):
        super().__init__(parent)
        self.update_info = update_info
        self.proxy = proxy or ""
        self._is_frozen = bool(getattr(sys, "frozen", False))
        self._cancel_event = threading.Event()
        self._downloading = False
        self._worker: Optional[threading.Thread] = None

        self._signals = _DownloadSignals(self)
        self._signals.progress.connect(self._on_download_progress)
        self._signals.finished.connect(self._on_download_finished)
        self._signals.failed.connect(self._on_download_failed)
        self._signals.cancelled.connect(self._on_download_cancelled)

        self.setWindowTitle("Доступно обновление")
        self.setMinimumSize(520, 420)
        self.resize(560, 460)

        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        title = QLabel(f"Новая версия SeventeenthCAT {self.update_info.latest_version}")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        version_card = QFrame()
        version_card.setObjectName("SettingsCard")
        vc_layout = QHBoxLayout(version_card)
        vc_layout.setContentsMargins(16, 12, 16, 12)
        vc_layout.setSpacing(16)

        current_lbl = QLabel(f"Текущая версия <b>{self.update_info.current_version}</b>")
        latest_lbl = QLabel(f"Новая версия <b>{self.update_info.latest_version}</b>")
        vc_layout.addWidget(current_lbl)
        vc_layout.addStretch(1)
        vc_layout.addWidget(latest_lbl)
        layout.addWidget(version_card)

        notes_lbl = QLabel("Что нового")
        notes_lbl.setObjectName("MutedLabel")
        layout.addWidget(notes_lbl)

        self.notes_edit = QPlainTextEdit()
        self.notes_edit.setObjectName("ReleaseNotes")
        self.notes_edit.setReadOnly(True)
        notes_text = self.update_info.release_notes.strip() or "Описание релиза не указано"
        self.notes_edit.setPlainText(notes_text)
        layout.addWidget(self.notes_edit, stretch=1)

        self.status_label = QLabel()
        self.status_label.setObjectName("MutedLabel")
        self.status_label.setWordWrap(True)
        if not self._is_frozen:
            self.status_label.setText(
                "Автоматическая установка доступна только в скомпилированной сборке (.exe). "
                "Откройте релиз на GitHub для ручного обновления"
            )
        elif not self.update_info.download_url:
            self.status_label.setText(
                "В релизе не найден ZIP-архив для автоматической установки. "
                "Скачайте обновление вручную на GitHub"
            )
        elif self.update_info.asset_size > 0:
            self.status_label.setText(
                f"Архив {self.update_info.asset_name} ({_format_bytes(self.update_info.asset_size)})"
            )
        layout.addWidget(self.status_label)

        accent = get_system_theme_colors().get("accent_1", "#550000")
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        self.progress_bar.setStyleSheet(
            f"QProgressBar::chunk {{ background-color: {accent}; border-radius: 4px; }}"
        )
        layout.addWidget(self.progress_bar)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.github_btn = QPushButton("Открыть на GitHub")
        self.github_btn.clicked.connect(self._open_github)
        btn_row.addWidget(self.github_btn)

        self.skip_btn = QPushButton("Пропустить версию")
        self.skip_btn.clicked.connect(self._on_skip_clicked)
        btn_row.addWidget(self.skip_btn)

        btn_row.addStretch(1)

        self.later_btn = QPushButton("Позже")
        self.later_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.later_btn)

        self.cancel_btn = QPushButton("Отмена")
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(self._on_cancel_clicked)
        btn_row.addWidget(self.cancel_btn)

        self.update_btn = QPushButton("Обновить сейчас")
        self.update_btn.setProperty("class", "accent-btn")
        self.update_btn.clicked.connect(self._start_download)
        self.update_btn.setEnabled(self._is_frozen and bool(self.update_info.download_url))
        btn_row.addWidget(self.update_btn)

        layout.addLayout(btn_row)

    def _open_github(self) -> None:
        if self.update_info.html_url:
            QDesktopServices.openUrl(QUrl(self.update_info.html_url))

    def _on_skip_clicked(self) -> None:
        self.skip_version_requested.emit(self.update_info.latest_version)
        self.reject()

    def _on_cancel_clicked(self) -> None:
        if self._downloading:
            self._cancel_event.set()
            self.cancel_btn.setEnabled(False)
            self.status_label.setText("Отмена загрузки...")

    def _set_downloading_state(self, active: bool) -> None:
        self._downloading = active
        self.progress_bar.setVisible(active)
        self.cancel_btn.setVisible(active)
        self.cancel_btn.setEnabled(active)
        self.update_btn.setVisible(not active)
        self.later_btn.setEnabled(not active)
        self.skip_btn.setEnabled(not active)

    def _start_download(self) -> None:
        if self._downloading or not self._is_frozen or not self.update_info.download_url:
            return

        self._cancel_event.clear()
        self._set_downloading_state(True)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.status_label.setText("Подготовка загрузки...")

        def _worker() -> None:
            try:
                zip_path = download_update(
                    self.update_info,
                    dest_dir=None,
                    progress_cb=lambda done, total: self._signals.progress.emit(done, total),
                    cancel_event=self._cancel_event,
                    proxy=self.proxy,
                )
                if self._cancel_event.is_set():
                    self._signals.cancelled.emit()
                    return
                self._signals.finished.emit(str(zip_path))
            except RuntimeError as exc:
                if self._cancel_event.is_set() or "cancel" in str(exc).lower():
                    self._signals.cancelled.emit()
                else:
                    self._signals.failed.emit(str(exc))
            except Exception as exc:
                logger.exception("Update download failed")
                self._signals.failed.emit(str(exc))

        self._worker = threading.Thread(target=_worker, name="update-downloader", daemon=True)
        self._worker.start()

    def _on_download_progress(self, downloaded: int, total: int) -> None:
        if total > 0:
            pct = max(0, min(100, int(downloaded * 100 / total)))
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(pct)
            self.status_label.setText(
                f"Загрузка: {_format_bytes(downloaded)} / {_format_bytes(total)} ({pct}%)"
            )
        else:
            self.progress_bar.setRange(0, 0)
            self.status_label.setText(f"Загрузка: {_format_bytes(downloaded)}")

    def _on_download_finished(self, zip_path_str: str) -> None:
        self.status_label.setText("Распаковка и подготовка установки...")
        try:
            app_dir = Path(sys.executable).resolve().parent
            exe_name = Path(sys.executable).name
            prepare_and_launch_install(
                zip_path=Path(zip_path_str),
                app_dir=app_dir,
                exe_name=exe_name,
            )
        except Exception as exc:
            logger.exception("Failed to prepare update installation")
            self._set_downloading_state(False)
            self.status_label.setText(f"Ошибка подготовки установки: {exc}")
            return

        self._downloading = False
        self.install_ready_to_quit.emit()
        self.accept()

    def _on_download_failed(self, error_msg: str) -> None:
        self._set_downloading_state(False)
        self.status_label.setText(f"Ошибка загрузки: {error_msg}")

    def _on_download_cancelled(self) -> None:
        self._set_downloading_state(False)
        self.progress_bar.setValue(0)
        self.status_label.setText("Загрузка отменена.")

    def closeEvent(self, event) -> None:
        if self._downloading:
            self._cancel_event.set()
        super().closeEvent(event)
