"""Modern, interactive dialog for synchronizing Yandex Music and SoundCloud libraries."""

import logging
import threading
from typing import Optional

from PyQt6.QtCore import pyqtSignal, QObject
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QProgressBar, QListWidget, QListWidgetItem, QFrame,
)

from core.sync_manager import SyncManager, SyncResult, SyncMatchItem
from core.tasks import TaskRunner
from core.theme_manager import get_system_theme_colors

logger = logging.getLogger(__name__)


class _SyncWorkerSignals(QObject):
    progress = pyqtSignal(int, int, object)  # current, total, SyncMatchItem
    finished = pyqtSignal(object)           # SyncResult
    error = pyqtSignal(str)


class SyncDialog(QDialog):
    """Interactive modal dialog displaying real-time synchronization progress and results."""

    sync_applied = pyqtSignal(int)  # emits number of newly added tracks

    def __init__(self, ym_backend, fb_backend, parent=None):
        super().__init__(parent)
        self.ym_backend = ym_backend
        self.fb_backend = fb_backend
        self.sync_manager = SyncManager(ym_backend=ym_backend, fb_backend=fb_backend)
        self.sync_result: Optional[SyncResult] = None
        self._cancel_event = threading.Event()
        self._is_running = False
        self._closed = False
        self.runner = TaskRunner.get_instance()
        self._task = None

        self.setWindowTitle("Импорт и сопоставление библиотек")
        self.setMinimumSize(680, 560)
        self.resize(720, 600)
        colors = get_system_theme_colors()
        accent = colors.get("accent_1", "#550000")
        panel = colors.get("bg_panel", "#151a17")
        card = colors.get("bg_card", "#1b201c")
        dark = colors.get("bg_dark", "#101512")
        border = colors.get("border", "#2e3731")
        muted = colors.get("muted", "#9aaba4")
        self.setStyleSheet(f"""
            QDialog {{ background-color: {dark}; color: #f1f2ef; }}
            QFrame#MetricCard {{
                background-color: {card};
                border: 1px solid {border};
                border-radius: 10px;
                padding: 10px 14px;
            }}
            QLabel#MetricVal {{ font-size: 20px; font-weight: 700; color: #f1f2ef; }}
            QLabel#MetricLbl {{ font-size: 12px; color: {muted}; }}
            QProgressBar {{
                background-color: {card};
                border: 1px solid {border};
                border-radius: 6px;
                height: 12px;
                text-align: center;
                color: transparent;
            }}
            QProgressBar::chunk {{
                background-color: {accent};
                border-radius: 5px;
            }}
            QListWidget#LogList {{
                background-color: {panel};
                border: 1px solid {border};
                border-radius: 10px;
                padding: 6px;
                color: #f1f2ef;
                font-size: 13px;
            }}
            QListWidget#LogList::item {{
                padding: 6px 10px;
                border-radius: 6px;
                margin-bottom: 2px;
            }}
            QListWidget#LogList::item:hover {{ background-color: {card}; }}
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(16)

        # Header
        header_layout = QVBoxLayout()
        header_layout.setSpacing(4)
        title = QLabel("Импорт и сопоставление библиотек")
        title.setObjectName("PageTitle")
        subtitle = QLabel("Находит треки из Яндекс Музыки в SoundCloud и добавляет их в локальную библиотеку. Лайки в аккаунте ставятся сердечком при прослушивании.")
        subtitle.setObjectName("MutedLabel")
        subtitle.setWordWrap(True)
        header_layout.addWidget(title)
        header_layout.addWidget(subtitle)
        layout.addLayout(header_layout)

        # Metrics cards row
        metrics_row = QHBoxLayout()
        metrics_row.setSpacing(10)

        self.card_ym = self._create_metric_card("В Яндексе", "0", "#38bdf8")
        self.card_existing = self._create_metric_card("Уже в SoundCloud", "0", muted)
        self.card_found = self._create_metric_card("Найдено новых", "0", "#22c55e")
        self.card_missing = self._create_metric_card("Не найдено", "0", "#f43f5e")

        metrics_row.addWidget(self.card_ym)
        metrics_row.addWidget(self.card_existing)
        metrics_row.addWidget(self.card_found)
        metrics_row.addWidget(self.card_missing)
        layout.addLayout(metrics_row)

        # Progress bar & status label
        progress_box = QVBoxLayout()
        progress_box.setSpacing(6)
        self.status_lbl = QLabel("Нажми «Найти и импортировать» для сопоставления треков ЯМ в локальной библиотеке.")
        self.status_lbl.setWordWrap(True)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        progress_box.addWidget(self.status_lbl)
        progress_box.addWidget(self.progress_bar)
        layout.addLayout(progress_box)

        # Log List
        self.log_list = QListWidget()
        self.log_list.setObjectName("LogList")
        layout.addWidget(self.log_list, 1)

        # Bottom buttons row
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        btn_row.addStretch(1)

        self.btn_cancel = QPushButton("Отмена")
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)
        btn_row.addWidget(self.btn_cancel)

        self.btn_start = QPushButton("Найти и импортировать")
        self.btn_start.setProperty("class", "accent-btn")
        self.btn_start.clicked.connect(self.start_sync)
        btn_row.addWidget(self.btn_start)

        layout.addLayout(btn_row)

        self._signals = _SyncWorkerSignals(self)
        self._signals.progress.connect(self._on_progress)
        self._signals.finished.connect(self._on_finished)
        self._signals.error.connect(self._on_error)

        self._init_counts()

    def _create_metric_card(self, label: str, initial_val: str, color: str) -> QFrame:
        card = QFrame()
        card.setObjectName("MetricCard")
        l = QVBoxLayout(card)
        l.setContentsMargins(12, 10, 12, 10)
        l.setSpacing(2)

        val = QLabel(initial_val)
        val.setObjectName("MetricVal")
        val.setStyleSheet(f"font-size: 20px; font-weight: 700; color: {color};")
        lbl = QLabel(label)
        lbl.setObjectName("MetricLbl")
        lbl.setStyleSheet("font-size: 11px; color: #a1a1aa;")

        l.addWidget(val)
        l.addWidget(lbl)
        setattr(card, "val_lbl", val)
        return card

    def _init_counts(self):
        favs = self.sync_manager.stats.get_local_favorites()
        ym_tracks = [t for t in favs if t.source != "soundcloud"]
        sc_tracks = [t for t in favs if t.source == "soundcloud"]
        self.card_ym.val_lbl.setText(str(len(ym_tracks)))
        self.card_existing.val_lbl.setText(str(len(sc_tracks)))

    def start_sync(self):
        if self._is_running:
            return
        self._is_running = True
        self._cancel_event.clear()
        self.btn_start.setEnabled(False)
        self.btn_start.setText("Синхронизируем…")
        self.btn_cancel.setText("Остановить")
        self.log_list.clear()
        self.progress_bar.setValue(0)
        self.status_lbl.setText("Подготовка треков и проверка дубликатов…")

        def worker():
            try:
                # 1. Fetch fresh likes (SQLite writes happen back on the GUI thread)
                favs = self.sync_manager.stats.get_local_favorites()
                ym_tracks = [t for t in favs if t.source != "soundcloud"]
                sc_tracks = [t for t in favs if t.source == "soundcloud"]
                cloud_sc = []

                # If cloud likes available, fetch them here and merge in memory
                if self.fb_backend and self.fb_backend.is_authorized:
                    try:
                        fetched = self.fb_backend.get_user_likes(limit=None)
                        if fetched:
                            cloud_sc = list(fetched)
                            existing_ids = {t.track_id for t in sc_tracks}
                            for item in cloud_sc:
                                if item.track_id not in existing_ids:
                                    sc_tracks.append(item)
                                    existing_ids.add(item.track_id)
                    except Exception as e:
                        logger.warning("Could not fetch cloud SC likes: %s", e)

                def _emit_progress(cur, tot, item):
                    if self._cancel_event.is_set() or self._closed:
                        return
                    try:
                        self._signals.progress.emit(cur, tot, item)
                    except RuntimeError:
                        pass

                result = self.sync_manager.scan_and_match(
                    ym_tracks=ym_tracks,
                    sc_tracks=sc_tracks,
                    progress_cb=_emit_progress,
                    cancel_event=self._cancel_event
                )
                return result, cloud_sc
            except Exception as e:
                logger.exception("Sync failed: %s", e)
                raise

        def on_result(payload):
            self._task = None
            if not self._is_running or self._closed:
                return
            result, cloud_sc = payload
            if cloud_sc:
                try:
                    self.sync_manager.stats.import_cloud_favorites(cloud_sc)
                except Exception as e:
                    logger.warning("Could not persist cloud SC likes: %s", e)
            self._on_finished(result)

        def on_error(error):
            self._task = None
            if not self._is_running or self._closed:
                return
            self._on_error(str(error))

        # Long bulk work belongs to the wave lane: it must never occupy the
        # interactive workers used by search, likes and auth.
        self._task = self.runner.submit(worker, on_result, on_error, lane="wave")

    def _cancel_running(self):
        self._cancel_event.set()
        self._is_running = False
        if self._task is not None:
            self.runner.cancel(self._task)
            self._task = None

    def closeEvent(self, event):
        self._closed = True
        self._cancel_running()
        super().closeEvent(event)

    def reject(self):
        self._closed = True
        self._cancel_running()
        super().reject()

    def _on_progress(self, current: int, total: int, item: SyncMatchItem):
        if not self._is_running:
            return
        pct = int((current / total) * 100) if total > 0 else 0
        self.progress_bar.setValue(pct)

        status_text = f"Обработка {current} из {total}: {item.ym_track.artist} — {item.ym_track.title}"
        self.status_lbl.setText(status_text)

        # Update counter badge
        if item.status == "already_in_sc":
            prefix = "⚡ [УЖЕ В SC]"
            color = "#a1a1aa"
            msg = f"{prefix} {item.ym_track.artist} — {item.ym_track.title}"
        elif item.status == "found" and item.sc_track:
            prefix = "✅ [НАЙДЕН]"
            color = "#22c55e"
            msg = f"{prefix} {item.ym_track.artist} — {item.ym_track.title} ➔ SC: {item.sc_track.title}"
        elif item.status == "not_found":
            prefix = "❓ [НЕ НАЙДЕН]"
            color = "#f43f5e"
            msg = f"{prefix} {item.ym_track.artist} — {item.ym_track.title}"
        else:
            prefix = "•"
            color = "#d4d4d8"
            msg = f"{prefix} {item.ym_track.artist} — {item.ym_track.title}"

        list_item = QListWidgetItem(msg)
        list_item.setForeground(QColor(color))
        self.log_list.addItem(list_item)
        self.log_list.scrollToBottom()

    def _on_finished(self, result: SyncResult):
        if not self._is_running:
            return
        self._is_running = False
        self.sync_result = result
        self.btn_cancel.setText("Закрыть")
        self.btn_start.setEnabled(True)
        self.btn_start.setText("Повторить")

        # Apply locally
        added_count = self.sync_manager.apply_local_import(result)
        self.sync_applied.emit(added_count)

        # Update metrics
        self.card_existing.val_lbl.setText(str(len(result.already_in_sc)))
        self.card_found.val_lbl.setText(str(len(result.matched_to_import)))
        self.card_missing.val_lbl.setText(str(len(result.not_found)))

        summary = (
            f"Синхронизация завершена! Уже было в SoundCloud: {len(result.already_in_sc)}. "
            f"Найдено и добавлено в локальную библиотеку: {len(result.matched_to_import)}. "
            f"Не найдено: {len(result.not_found)}."
        )
        self.status_lbl.setText(summary)
        self.progress_bar.setValue(100)

    def _on_error(self, err_msg: str):
        if not self._is_running:
            return
        self._is_running = False
        self.btn_cancel.setText("Закрыть")
        self.btn_start.setEnabled(True)
        self.btn_start.setText("Повторить")
        self.status_lbl.setText(f"Ошибка синхронизации: {err_msg}")

    def _on_cancel_clicked(self):
        if self._is_running:
            self._cancel_event.set()
            self.status_lbl.setText("Остановка процесса…")
            self.btn_cancel.setEnabled(False)
        else:
            self.accept()
