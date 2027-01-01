import os
import json
import concurrent.futures
import logging
import urllib.parse
import requests
import hashlib
import random
import re
import threading
import time
from pathlib import Path
from typing import List, Optional

from PyQt6.QtCore import QObject, Qt, QUrl, QTimer, pyqtSignal
from PyQt6.QtMultimedia import QAudioBufferOutput, QAudioOutput, QMediaDevices, QMediaPlayer

from .config import CONFIG_DIR, load_config, update_config
from .deduplicator import UnifiedTrack, deduplicate_and_merge, is_track_censored, normalize_song_title
from .spectrum import SpectrumAnalyzer
from .equalizer import EqualizerOutput, normalize_equalizer
from .fallback_backend import find_soundcloud_full_version, pick_full_version
from .stats_manager import StatsManager
from .tasks import BackgroundExecutor

try:
    import cat_audio_core
except ImportError:
    cat_audio_core = None

logger = logging.getLogger(__name__)

# Cache lookups and integrity checks share one list so a file saved with any
# detected extension can be found again on the next play.
AUDIO_CACHE_EXTS = (".m4a", ".mp3", ".ogg", ".ts", ".wav")
# Short tracks (jingles, voice notes) are legitimate; header validity matters
# more than an arbitrary byte count. Keep a small floor for truncated downloads.
MIN_AUDIO_BYTES = 8192
# SoundCloud teasers are capped at 30 seconds. Anything at or below that is
# treated as a preview and replaced by a full upload when one can be found.
PREVIEW_MAX_MS = 30000
PREVIEW_MIN_SEC = 30


class AudioPlayer(QObject):
    position_changed = pyqtSignal(int)
    duration_changed = pyqtSignal(int)
    state_changed = pyqtSignal(bool)
    track_changed = pyqtSignal(object)
    fallback_triggered = pyqtSignal(str)
    playback_error = pyqtSignal(str)
    loading_changed = pyqtSignal(bool)
    queue_updated = pyqtSignal()
    queue_finished = pyqtSignal()
    volume_changed = pyqtSignal(int)
    shuffle_toggled = pyqtSignal(bool)
    repeat_toggled = pyqtSignal(bool)
    spectrum_changed = pyqtSignal(list, float)
    equalizer_changed = pyqtSignal(dict)
    equalizer_error = pyqtSignal(str)
    _stream_ready = pyqtSignal(int, object, str, int)
    _preview_ready = pyqtSignal(int, object, object)
    _preload_finished = pyqtSignal()

    def __init__(self, yandex_backend, fallback_backend):
        super().__init__()
        self.ym_backend = yandex_backend
        self.fb_backend = fallback_backend
        self.stats = StatsManager.get_instance()
        self._player = None
        self._audio_output = None
        self._buffer_output = None
        self._equalizer_output = None
        self._volume = 80
        self._eq_settings = normalize_equalizer(load_config().get("equalizer"))
        self._background_mode = False
        self.analyzer = SpectrumAnalyzer(self)
        self.analyzer.spectrum_ready.connect(self.spectrum_changed.emit)

        self.queue: List[UnifiedTrack] = []
        self.original_queue: List[UnifiedTrack] = []
        self.current_index = -1
        self.current_track: Optional[UnifiedTrack] = None
        self.is_playing = False
        self.repeat = False
        self.shuffle = False
        self.is_loading = False
        self._want_play = False
        self._closed = False
        self._request_id = 0
        self._stream_cache = {}
        self._cache_lock = threading.Lock()
        self._executor = BackgroundExecutor(max_workers=3, thread_name_prefix="audio-resolver")
        # Preloads download whole files: keeping them off the foreground pool is
        # what prevents "next" from waiting behind five background downloads.
        self._preload_executor = BackgroundExecutor(max_workers=2, thread_name_prefix="audio-preload")
        self._stats_executor = BackgroundExecutor(max_workers=1, thread_name_prefix="audio-stats")
        self._failed_indices = set()
        self._preloading = set()
        self.preload_enabled = bool(load_config().get("preload_enabled", True))
        self._preload_generation = 0
        self._fallback_attempted = False
        self._direct_refresh_attempted = False
        self._download_locks = {}
        self._download_locks_guard = threading.Lock()
        self._preload_executor.submit(self._repair_cached_extensions)
        self._pending_seek = 0
        self._recent_recorded = False
        self._play_start_time = None
        self._accumulated_listen_sec = 0.0
        self._natural_end = False
        self._network_disconnected = False
        self._disconnect_resume_pos = 0
        self._reconnect_in_progress = False
        self._retry_count = 0
        self._expected_source = None
        self._advance_pending = False
        self._last_progress_at = time.monotonic()
        self._pending_volume = None
        self._retry_timer = QTimer(self)
        self._retry_timer.setInterval(4000)
        self._retry_timer.timeout.connect(self._try_auto_reconnect)
        self._end_timer = QTimer(self)
        self._end_timer.setSingleShot(True)
        self._end_timer.timeout.connect(self._advance_after_end)
        self._end_request = None
        # Resolution and buffering watchdogs: without them a stalled resolver or
        # an unsupported stream leaves is_loading True forever.
        self._load_timer = QTimer(self)
        self._load_timer.setSingleShot(True)
        self._load_timer.timeout.connect(self._on_load_timeout)
        self._stall_timer = QTimer(self)
        self._stall_timer.setSingleShot(True)
        self._stall_timer.timeout.connect(self._on_stall_timeout)
        self._volume_timer = QTimer(self)
        self._volume_timer.setSingleShot(True)
        self._volume_timer.setInterval(450)
        self._volume_timer.timeout.connect(self._persist_volume)
        self._eq_timer = QTimer(self)
        self._eq_timer.setInterval(1500)
        self._eq_timer.timeout.connect(self._check_equalizer_output)

        self._rust_engine = None
        if cat_audio_core is not None and bool(load_config().get("use_rust_audio", True)):
            try:
                self._rust_engine = cat_audio_core.RustAudioBackend()
                logger.info("Rust audio core initialized (%d Hz)", self._rust_engine.sample_rate)
            except Exception:
                logger.warning("Rust audio core unavailable, using QMediaPlayer", exc_info=True)
                self._rust_engine = None
        self._rust_active = False
        self._rust_pending_path = None
        self._rust_current_path: Optional[Path] = None
        self._rust_seq_counter = 0
        self._rust_track_seq = 0
        self._rust_next_seq = 0
        self._rust_next_index = None
        self._rust_next_key = None
        self._rust_next_map = {}
        self._rust_next_paths: dict[int, Path] = {}
        self._last_device_recovery_at = 0.0
        self._rust_position_ms = 0
        self._rust_duration_ms = 0
        self._rust_poll_timer = QTimer(self)
        self._rust_poll_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._rust_poll_timer.setInterval(16)
        self._rust_poll_timer.timeout.connect(self._poll_rust_engine)
        if self._rust_engine is not None:
            self._sync_rust_eq_and_vol()

        self._stream_ready.connect(self._on_stream_ready, Qt.ConnectionType.QueuedConnection)
        self._preview_ready.connect(self._on_preview_ready, Qt.ConnectionType.QueuedConnection)
        self._preload_finished.connect(self._sync_rust_next_track, Qt.ConnectionType.QueuedConnection)
        if self._rust_engine is None:
            self._ensure_qt_multimedia()

    def _ensure_qt_multimedia(self):
        if self._player is not None:
            return
        self._player = QMediaPlayer(self)
        default_device = QMediaDevices.defaultAudioOutput()
        self._audio_output = QAudioOutput(default_device, self) if not default_device.isNull() else QAudioOutput(self)
        self._audio_output.setVolume(self._volume / 100.0)
        self._player.setAudioOutput(self._audio_output)
        self._buffer_output = QAudioBufferOutput(EqualizerOutput.preferred_format(), self)
        self._player.setAudioBufferOutput(self._buffer_output)
        self._equalizer_output = EqualizerOutput(self._audio_output, self._eq_settings, self)
        self._equalizer_output.set_volume(self._volume / 100.0)
        self._equalizer_output.error.connect(self._on_equalizer_failed)
        self._equalizer_output.devices.audioOutputsChanged.connect(self._refresh_capture_format)
        self._buffer_output.audioBufferReceived.connect(self._on_audio_buffer)
        self._player.positionChanged.connect(self._on_position_changed)
        self._player.durationChanged.connect(self._on_duration_changed)
        self._player.playbackStateChanged.connect(self._on_state_changed)
        self._player.mediaStatusChanged.connect(self._on_media_status_changed)
        self._player.errorOccurred.connect(self._on_player_error)

    @property
    def player(self):
        self._ensure_qt_multimedia()
        return self._player

    @property
    def audio_output(self):
        self._ensure_qt_multimedia()
        return self._audio_output

    @property
    def buffer_output(self):
        self._ensure_qt_multimedia()
        return self._buffer_output

    @property
    def equalizer_output(self):
        self._ensure_qt_multimedia()
        return self._equalizer_output

    def set_background_mode(self, enabled: bool):
        enabled = bool(enabled)
        if enabled == self._background_mode:
            return
        self._background_mode = enabled
        self._rust_poll_timer.setInterval(250 if enabled else 16)

    def _persist_volume(self):
        if self._pending_volume is not None:
            volume, self._pending_volume = self._pending_volume, None
            try:
                update_config(volume=volume)
            except Exception:
                logger.debug("Не удалось сохранить громкость", exc_info=True)

    def position(self) -> int:
        if self._rust_active:
            return int(self._rust_position_ms)
        if self._player is None:
            return 0
        return int(self._player.position())

    def duration(self) -> int:
        if self._rust_active:
            return int(self._rust_duration_ms)
        if self._player is None:
            return 0
        return int(self._player.duration())

    def _sync_rust_eq_and_vol(self):
        if self._rust_engine is None:
            return
        self._rust_engine.set_volume(self._volume / 100.0)
        eq = self.get_equalizer()
        self._rust_engine.set_equalizer(
            bool(eq.get("enabled", False)),
            [float(b) for b in eq.get("bands", [0.0] * 10)],
            float(eq.get("preamp", 0.0)),
            bool(eq.get("auto_headroom", True)),
        )

    def set_volume(self, vol: int):
        vol = max(0, min(100, int(vol)))
        self._volume = vol
        if self._audio_output is not None:
            self._audio_output.setVolume(vol / 100)
        if self._equalizer_output is not None:
            self._equalizer_output.set_volume(vol / 100)
        if self._rust_engine is not None:
            self._rust_engine.set_volume(vol / 100.0)
        # A wheel notch or slider pixel must not rewrite the whole config file.
        self._pending_volume = vol
        self._volume_timer.start()
        self.volume_changed.emit(vol)

    def get_volume(self) -> int:
        if self._audio_output is not None:
            return round(self._audio_output.volume() * 100)
        return int(self._volume)

    def get_equalizer(self):
        settings = self._equalizer_output.settings if self._equalizer_output is not None else self._eq_settings
        return normalize_equalizer(settings)

    def set_equalizer(self, settings, *, persist=True):
        if self._closed:
            return
        settings = normalize_equalizer(settings)
        self._eq_settings = settings
        if self._equalizer_output is not None:
            self._equalizer_output.set_settings(settings)
        if (self._player is not None and self._buffer_output is not None
                and settings.get("enabled")
                and self._player.audioBufferOutput() is not self._buffer_output):
            self._player.setAudioBufferOutput(self._buffer_output)
        if self._rust_engine is not None:
            self._rust_engine.set_equalizer(
                bool(settings.get("enabled", False)),
                [float(b) for b in settings.get("bands", [0.0] * 10)],
                float(settings.get("preamp", 0.0)),
                bool(settings.get("auto_headroom", True)),
            )
        if not self._rust_active and settings.get("enabled") and self.is_playing:
            self._eq_timer.start()
        if persist:
            update_config(equalizer=settings)
        self.equalizer_changed.emit(settings)

    def _on_audio_buffer(self, buffer):
        if (not self._closed and self._player is not None and self._equalizer_output is not None
                and self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState):
            self.analyzer.on_audio_buffer(self._equalizer_output.process_buffer(buffer))

    def _on_equalizer_failed(self, message: str):
        """Detach broken capture EQ output and keep unprocessed audio playing."""
        self._eq_timer.stop()
        if self._audio_output is not None:
            try:
                device = QMediaDevices.defaultAudioOutput()
                if not device.isNull():
                    self._audio_output.setDevice(device)
            except Exception:
                logger.debug("Failed to update QAudioOutput device after EQ error", exc_info=True)
            self._audio_output.setMuted(False)
            self._audio_output.setVolume(self._volume / 100.0)
        if self._player is not None and not self._rust_active:
            try:
                self._player.setAudioBufferOutput(None)
                if self._audio_output is not None:
                    self._player.setAudioOutput(self._audio_output)
                if self._want_play and not self._player.source().isEmpty():
                    if self._player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                        self._player.play()
                    else:
                        pos = self._player.position()
                        if pos >= 0:
                            self._player.setPosition(pos)
            except Exception:
                logger.debug("Failed to recover unprocessed playback after EQ error", exc_info=True)
        self.equalizer_error.emit(message)
        self.playback_error.emit(message)

    def _refresh_capture_format(self):
        if self._closed or self._player is None or self._buffer_output is None:
            return
        if self._audio_output is not None:
            try:
                device = QMediaDevices.defaultAudioOutput()
                if not device.isNull():
                    self._audio_output.setDevice(device)
                self._audio_output.setVolume(self._volume / 100.0)
            except Exception:
                logger.debug("Failed to rebind QAudioOutput on device change", exc_info=True)
        fmt = EqualizerOutput.preferred_format()
        if fmt.isValid() and fmt != self._buffer_output.format():
            previous = self._buffer_output
            previous.audioBufferReceived.disconnect(self._on_audio_buffer)
            self._buffer_output = QAudioBufferOutput(fmt, self)
            self._buffer_output.audioBufferReceived.connect(self._on_audio_buffer)
            if self._equalizer_output is None or not self._equalizer_output._failed:
                self._player.setAudioBufferOutput(self._buffer_output)
            previous.deleteLater()
        self.equalizer_changed.emit(self.get_equalizer())

    def set_queue(self, tracks: List[UnifiedTrack], start_index: int = 0):
        self._preload_generation += 1
        self._failed_indices.clear()
        self.original_queue = list(tracks)
        self.queue = list(tracks)
        self.current_index = max(0, min(len(tracks) - 1, start_index)) if tracks else -1
        if self.shuffle and len(tracks) > 1:
            current = self.queue.pop(self.current_index)
            random.shuffle(self.queue)
            self.queue.insert(0, current)
            self.current_index = 0
        self.queue_updated.emit()
        if self.current_index >= 0:
            self.play_track_at(self.current_index)
        else:
            self.stop(clear_track=True)

    def _flush_stats(self, finished=False):
        if self._play_start_time is not None:
            self._accumulated_listen_sec += time.monotonic() - self._play_start_time
            self._play_start_time = None
        natural_end, self._natural_end = self._natural_end, False
        finished = bool(finished or natural_end)
        track = self.current_track
        seconds = int(self._accumulated_listen_sec)
        self._accumulated_listen_sec = 0.0
        if track is None or seconds < 15:
            return
        # Telemetry must never block or abort a track switch on the GUI thread.
        def write():
            try:
                self.stats.record_play(track, seconds)
                if hasattr(self.ym_backend, "radio_feedback"):
                    self.ym_backend.radio_feedback(
                        track, "finished" if finished else "skip", seconds)
            except Exception:
                logger.debug("Не удалось записать статистику прослушивания", exc_info=True)
        self._stats_executor.submit(write)

    def play_track_at(self, index: int):
        if self._closed or not 0 <= index < len(self.queue):
            return
        self._flush_stats()
        self._want_play = False
        self._end_timer.stop()
        self._load_timer.stop()
        self._stall_timer.stop()
        self._advance_pending = False
        self._expected_source = None
        self._direct_refresh_attempted = False
        was_rust_active = self._rust_active
        self._reset_rust_playback()
        if self._equalizer_output is not None:
            self._equalizer_output.reset(retry=True)
        if self._player is not None:
            self._player.stop()
            self._player.setSource(QUrl())
        if was_rust_active:
            self._apply_playing_state(False)
        self._pending_seek = 0
        self.analyzer._last_frame = 0.0
        self.spectrum_changed.emit([0.0] * 44, 0.0)
        self._retry_timer.stop()
        self._network_disconnected = False
        self._reconnect_in_progress = False
        self._retry_count = 0
        self._fallback_attempted = False
        self.current_index = index
        self.current_track = self.queue[index]
        self.current_track.extra["is_fallback_active"] = False
        self._recent_recorded = False
        # A deliberate selection is also a retry for a previously failed track.
        self._failed_indices.discard(index)
        self.track_changed.emit(self.current_track)
        self.position_changed.emit(0)
        self.duration_changed.emit(0)
        self.queue_updated.emit()
        self._want_play = True
        self._submit_resolution(self.current_track)

    def _set_loading(self, loading):
        self.is_loading = loading
        self.loading_changed.emit(loading)

    def _submit_resolution(self, track, resume_pos=0, fallback_only=False):
        self._request_id += 1
        request = self._request_id
        self._set_loading(True)
        self._load_timer.start(25000)

        def resolve():
            try:
                try:
                    url = self._resolve_stream(track, fallback_only=fallback_only) if fallback_only else self._resolve_stream(track)
                except TypeError:
                    url = self._resolve_stream(track)
            except Exception as exc:
                logger.debug("Audio resolution failed: %s", type(exc).__name__, exc_info=True)
                url = None
            if not self._closed:
                self._stream_ready.emit(request, track, url or "", resume_pos)

        self._executor.submit(resolve)

    def _on_load_timeout(self):
        if self._closed or not self.is_loading or not self._want_play:
            return
        # Invalidate the in-flight request so a late answer cannot resurrect it.
        self._request_id += 1
        self._set_loading(False)
        self._failed_indices.add(self.current_index)
        self.playback_error.emit(
            "Не удалось получить поток за 25 секунд. Пробуем следующий трек.")
        self._schedule_advance()

    def _on_stall_timeout(self):
        if self._closed or not self._want_play or self.is_loading or not self.current_track:
            return
        if time.monotonic() - self._last_progress_at < 18:
            return
        if self._network_disconnected:
            return
        self._network_disconnected = True
        self._disconnect_resume_pos = self.position()
        self._retry_timer.start()
        self.playback_error.emit("Поток остановился. Плеер попробует восстановить соединение.")

    def _on_position_changed(self, position):
        self._last_progress_at = time.monotonic()
        if self._want_play and not self.is_loading:
            self._stall_timer.start(20000)
        self.position_changed.emit(position)

    def _check_equalizer_output(self):
        if self._closed or self._rust_active or not self.want_play_for_eq():
            self._eq_timer.stop()
            return
        if not self.equalizer_output.settings.get("enabled"):
            self._eq_timer.stop()
            return
        if self._player is not None:
            if (self._player.playbackState() != QMediaPlayer.PlaybackState.PlayingState
                    or self._player.mediaStatus() in (
                        QMediaPlayer.MediaStatus.BufferingMedia,
                        QMediaPlayer.MediaStatus.StalledMedia,
                        QMediaPlayer.MediaStatus.LoadingMedia,
                    )):
                self.equalizer_output._last_buffer_at = time.monotonic()
                return
        if self.equalizer_output.buffer_age() > 4.0:
            # The equalizer sink is muted until buffers arrive; if the backend
            # never delivers them, fall back to unprocessed audio instead of
            # leaving the player silent.
            self._eq_timer.stop()
            self.equalizer_output.force_fallback()

    def want_play_for_eq(self):
        return bool(self._want_play and self.is_playing)

    def _on_stream_ready(self, request, track, url, resume_pos):
        # All QMediaPlayer operations happen on its owning GUI thread.
        if self._closed or request != self._request_id or track is not self.current_track:
            return
        self._load_timer.stop()
        self._set_loading(False)
        self._reconnect_in_progress = False
        if not url:
            if self._network_disconnected:
                self._retry_timer.start()
                return
            self.playback_error.emit(f"Не удалось воспроизвести «{track.title}». Пробуем следующий трек.")
            self._failed_indices.add(self.current_index)
            self._schedule_advance()
            return
        # A seek made while the stream was resolving must win over the resume
        # position captured before it.
        self._pending_seek = resume_pos or self._pending_seek
        self._start_playback(url)
        if track.extra.get("is_fallback_active"):
            tooltip = track.extra.get("fallback_tooltip", "SoundCloud резерв")
            self.fallback_triggered.emit(tooltip)
        self._maybe_replace_preview(track)
        self._preload_upcoming_tracks()

    def _maybe_replace_preview(self, track, duration_ms=0):
        """Look for a full upload when SoundCloud only served a short teaser."""
        if self._closed or track is None or track is not self.current_track:
            return
        if str(getattr(track, "source", "")).lower() != "soundcloud":
            return
        extra = track.extra
        if extra.get("preview_full_checked") or extra.get("preview_full_of"):
            return
        declared_ms = int(getattr(track, "duration_sec", 0) or 0) * 1000
        actual_ms = int(duration_ms or 0)
        short_preview = 0 < actual_ms <= PREVIEW_MAX_MS or (
            actual_ms <= 0 and 0 < declared_ms <= PREVIEW_MAX_MS)
        if not short_preview:
            return

        # Mark before the search: both the declared-duration and the decoded-
        # duration hooks may fire for the same track.
        extra["preview_full_checked"] = True
        request = self._request_id
        logged_ms = actual_ms or declared_ms
        logger.info("Короткий фрагмент SoundCloud (%.1f с) для «%s — %s»; ищу полную версию",
                    logged_ms / 1000.0, track.artist, track.title)

        def work():
            replacement = None
            try:
                replacement = find_soundcloud_full_version(
                    self.fb_backend, track.artist, track.title,
                    PREVIEW_MIN_SEC, track.track_id)
            except Exception:
                logger.debug("Поиск полной версии в SoundCloud не удался", exc_info=True)
            if replacement is None:
                try:
                    query = f"{track.artist} {track.title}".strip()
                    try:
                        candidates = self.ym_backend.search_tracks(query, limit=10)
                    except TypeError:
                        candidates = self.ym_backend.search_tracks(query)
                    replacement = pick_full_version(
                        candidates, track.artist, track.title,
                        PREVIEW_MIN_SEC, track.track_id)
                except Exception:
                    logger.debug("Поиск полной версии в Яндексе не удался", exc_info=True)
            if replacement is None:
                logger.info("Полная версия для «%s — %s» не найдена", track.artist, track.title)
                return
            if not self._closed:
                self._preview_ready.emit(request, track, replacement)

        self._executor.submit(work)

    def _on_preview_ready(self, request, track, replacement):
        if self._closed or request != self._request_id or track is not self.current_track:
            return
        if not self._want_play or not self.queue or self.current_index < 0:
            return
        if self.current_index >= len(self.queue) or self.queue[self.current_index] is not track:
            return
        if replacement is None or int(getattr(replacement, "duration_sec", 0) or 0) <= PREVIEW_MIN_SEC:
            return
        self._flush_stats()
        self._end_timer.stop()
        self._end_request = None
        self._advance_pending = False
        self._expected_source = None
        self._reset_rust_playback()
        if self._equalizer_output is not None:
            self._equalizer_output.reset(retry=True)
        if self._player is not None:
            self._player.stop()
            self._player.setSource(QUrl())
        self._recent_recorded = False
        self._pending_seek = 0
        self._apply_playing_state(False)
        replacement.extra["preview_full_of"] = track.track_id
        replacement.extra["preview_full_checked"] = True
        self.queue[self.current_index] = replacement
        for index, queued in enumerate(self.original_queue):
            if queued is track:
                self.original_queue[index] = replacement
        self._failed_indices.discard(self.current_index)
        self.current_track = replacement
        self.track_changed.emit(replacement)
        self.queue_updated.emit()
        logger.info("Заменяю короткий фрагмент «%s — %s» полной версией из %s",
                    track.artist, track.title, replacement.source)
        self._submit_resolution(replacement)

    def _reset_rust_playback(self):
        self._rust_poll_timer.stop()
        self._rust_active = False
        self._rust_pending_path = None
        self._rust_current_path = None
        self._rust_next_seq = 0
        self._rust_next_index = None
        self._rust_next_key = None
        self._rust_next_map.clear()
        self._rust_next_paths.clear()
        self._rust_position_ms = 0
        self._rust_duration_ms = 0
        if self._rust_engine is not None:
            try:
                self._rust_engine.stop()
            except Exception:
                logger.debug("Rust engine stop failed", exc_info=True)

    @staticmethod
    def _local_path_for_rust(url: str) -> Optional[Path]:
        if not url:
            return None
        lower = url.lower()
        if lower.startswith("http://") or lower.startswith("https://"):
            return None
        if lower.startswith("file:"):
            local = QUrl(url).toLocalFile()
            path = Path(local) if local else None
        else:
            path = Path(url)
        if path is not None and path.is_file() and path.suffix.lower() != ".ts":
            return path
        return None

    def _cached_local_path_for_track(self, track: Optional[UnifiedTrack]) -> Optional[Path]:
        if track is None:
            return None
        if getattr(track, "source", "") == "local" and getattr(track, "stream_url", ""):
            p = Path(track.stream_url)
            if p.is_file() and p.suffix.lower() != ".ts":
                return p
        name = hashlib.sha256(self._key(track).encode()).hexdigest()
        cache_dir = CONFIG_DIR / "audio_cache"
        for ext in AUDIO_CACHE_EXTS:
            if ext == ".ts":
                continue
            candidate = cache_dir / f"{name}{ext}"
            if self._is_valid_audio_cache(candidate):
                return candidate
        return None

    def _next_playable_index(self) -> Optional[int]:
        if self.repeat:
            return None
        for index in range(self.current_index + 1, len(self.queue)):
            if index not in self._failed_indices:
                return index
        return None

    def _sync_rust_next_track(self):
        if self._closed or not self._rust_active or self._rust_engine is None:
            return
        next_idx = self._next_playable_index()
        if next_idx is None or not (0 <= next_idx < len(self.queue)):
            if self._rust_next_key is not None:
                self._rust_next_seq = 0
                self._rust_next_index = None
                self._rust_next_key = None
                try:
                    self._rust_engine.set_next_file(None, 0)
                except Exception:
                    pass
            return
        next_path = self._cached_local_path_for_track(self.queue[next_idx])
        if next_path is None:
            if self._rust_next_key is not None:
                self._rust_next_seq = 0
                self._rust_next_index = None
                self._rust_next_key = None
                try:
                    self._rust_engine.set_next_file(None, 0)
                except Exception:
                    pass
            return
        key = (next_idx, str(next_path))
        if key == self._rust_next_key and self._rust_next_seq:
            return
        self._rust_seq_counter += 1
        seq = self._rust_seq_counter
        track_key = self._key(self.queue[next_idx])
        try:
            self._rust_engine.set_next_file(str(next_path), seq)
            self._rust_next_seq = seq
            self._rust_next_index = next_idx
            self._rust_next_key = key
            self._rust_next_map[seq] = (next_idx, track_key)
            self._rust_next_paths[seq] = Path(next_path)
            if len(self._rust_next_map) > 16:
                evicted = next(iter(self._rust_next_map))
                self._rust_next_map.pop(evicted, None)
                self._rust_next_paths.pop(evicted, None)
        except Exception:
            self._rust_next_seq = 0
            self._rust_next_index = None
            self._rust_next_key = None

    def _start_rust_file(self, local_path: Path, start_ms: Optional[int] = None) -> bool:
        if self._rust_engine is None:
            return False
        if self._equalizer_output is not None:
            self._equalizer_output.reset(retry=True)
        if self._player is not None:
            self._player.stop()
            self._player.setSource(QUrl())
        self._eq_timer.stop()
        self._sync_rust_eq_and_vol()
        self._rust_seq_counter += 1
        seq = self._rust_seq_counter
        effective_start_ms = max(0, int(start_ms if start_ms is not None else (self._pending_seek or 0)))
        try:
            dur_ms = int(self._rust_engine.play_file(str(local_path), seq, effective_start_ms))
        except Exception as exc:
            logger.debug("Rust decoder fallback to QMediaPlayer for %s: %s", local_path.name, exc)
            self._rust_active = False
            self._rust_current_path = None
            return False
        self._pending_seek = 0
        self._rust_active = True
        self._rust_pending_path = None
        self._rust_current_path = Path(local_path)
        self._rust_track_seq = seq
        self._rust_next_seq = 0
        self._rust_next_index = None
        self._rust_next_key = None
        self._rust_next_map.clear()
        self._rust_next_paths.clear()
        self._rust_duration_ms = max(0, dur_ms)
        self._rust_position_ms = effective_start_ms
        self.duration_changed.emit(self._rust_duration_ms)
        if self._rust_duration_ms > 0:
            self._maybe_replace_preview(self.current_track, self._rust_duration_ms)
        if effective_start_ms > 0:
            self.position_changed.emit(effective_start_ms)
        self._apply_playing_state(True)
        self._rust_poll_timer.start()
        self._sync_rust_next_track()
        return True

    def _poll_rust_engine(self):
        if self._closed or not self._rust_active or self._rust_engine is None:
            self._rust_poll_timer.stop()
            return
        state, seq_id, pos_ms, dur_ms, err = self._rust_engine.poll_state()
        if err:
            logger.warning("Rust audio engine error: %s", err)
            is_device_err = isinstance(err, str) and err.startswith("device:")
            clean_err = err[len("device:"):] if is_device_err else err
            prev_pos_ms = self._rust_position_ms
            prev_path = self._rust_current_path
            prev_track = self.current_track
            self._reset_rust_playback()
            self._apply_playing_state(False)
            if is_device_err:
                self._rust_engine = None
                if cat_audio_core is not None and bool(load_config().get("use_rust_audio", True)):
                    try:
                        self._rust_engine = cat_audio_core.RustAudioBackend()
                        logger.info("Rust audio backend recreated after device error (%d Hz)", self._rust_engine.sample_rate)
                        now = time.monotonic()
                        if (
                            prev_path
                            and prev_track is self.current_track
                            and Path(prev_path).is_file()
                            and now - getattr(self, "_last_device_recovery_at", 0.0) >= 3.0
                        ):
                            self._last_device_recovery_at = now
                            if self._start_rust_file(prev_path, start_ms=prev_pos_ms):
                                logger.info("Recovered playback after device error at %d ms", prev_pos_ms)
                                return
                    except Exception:
                        logger.warning("Rust audio backend recreation failed, falling back to QMediaPlayer", exc_info=True)
                        self._rust_engine = None
                if prev_path and prev_track is self.current_track and Path(prev_path).is_file() and self._want_play:
                    self._pending_seek = prev_pos_ms
                    self._start_playback(str(prev_path))
                    return
                self.playback_error.emit(f"Ошибка аудиоустройства: {clean_err}")
                return
            self._failed_indices.add(self.current_index)
            self.playback_error.emit(f"Ошибка воспроизведения: {clean_err}")
            self._schedule_advance()
            return
        if state == 1 and seq_id != self._rust_track_seq:
            matched_idx = None
            if seq_id == self._rust_next_seq and self._rust_next_index is not None:
                matched_idx = self._rust_next_index
            elif seq_id in self._rust_next_map:
                cand_idx, cand_key = self._rust_next_map[seq_id]
                if 0 <= cand_idx < len(self.queue) and self._key(self.queue[cand_idx]) == cand_key:
                    matched_idx = cand_idx
                else:
                    for idx, q_track in enumerate(self.queue):
                        if self._key(q_track) == cand_key:
                            matched_idx = idx
                            break
            if matched_idx is not None and 0 <= matched_idx < len(self.queue):
                # Gapless transition completed inside Rust audio callback.
                self._flush_stats(finished=True)
                self._rust_track_seq = seq_id
                self._rust_next_seq = 0
                self._rust_next_index = None
                self._rust_next_key = None
                self._rust_next_map.pop(seq_id, None)
                next_path = self._rust_next_paths.pop(seq_id, None)
                self.current_index = matched_idx
                self.current_track = self.queue[matched_idx]
                self._rust_current_path = next_path or self._cached_local_path_for_track(self.current_track)
                self.current_track.extra["is_fallback_active"] = False
                self._fallback_attempted = False
                self._direct_refresh_attempted = False
                self._pending_seek = 0
                self._recent_recorded = False
                self._play_start_time = time.monotonic()
                self._rust_duration_ms = max(0, int(dur_ms or 0))
                self._rust_position_ms = max(0, int(pos_ms or 0))
                self.track_changed.emit(self.current_track)
                self.queue_updated.emit()
                self.duration_changed.emit(self._rust_duration_ms)
                if self._rust_duration_ms > 0:
                    self._maybe_replace_preview(self.current_track, self._rust_duration_ms)
                self.position_changed.emit(self._rust_position_ms)
                self._record_started_track()
                self._preload_upcoming_tracks()
                self._sync_rust_next_track()
        if state == 1:
            pos = max(0, int(pos_ms or 0))
            dur = max(0, int(dur_ms or 0))
            if dur <= 0 and self.current_track is not None:
                dur = max(0, int(getattr(self.current_track, "duration_sec", 0) or 0) * 1000)
            if pos > dur and dur > 0:
                dur = pos
            if dur > 0 and dur != self._rust_duration_ms:
                self._rust_duration_ms = dur
                self.duration_changed.emit(dur)
            self._rust_position_ms = pos
            self._last_progress_at = time.monotonic()
            self._stall_timer.start(20000)
            self.position_changed.emit(pos)
            if not self._background_mode:
                bands, bass = self._rust_engine.get_spectrum()
                self.spectrum_changed.emit(bands, bass)
        elif state == 0:
            self._rust_poll_timer.stop()
            self._rust_active = False
            self._rust_position_ms = 0
            self._apply_playing_state(False)
            if not self._closed and self._want_play:
                self._end_request = self._request_id
                self._advance_after_end()

    def _start_playback(self, url: str):
        # A reconnect/fallback is a new decoder source too: never retain PCM
        # or filter history from the interrupted source.
        self._end_timer.stop()
        self._expected_source = QUrl(url)
        self._last_progress_at = time.monotonic()
        local_path = self._local_path_for_rust(url)
        if self._rust_engine is not None and local_path is not None:
            if not self._want_play:
                self._rust_active = True
                self._rust_pending_path = local_path
                return
            if self._start_rust_file(local_path):
                return
        self._reset_rust_playback()
        self._ensure_qt_multimedia()
        self.equalizer_output.reset(retry=True)
        if (self._buffer_output is not None
                and self._player.audioBufferOutput() is not self._buffer_output):
            self._player.setAudioBufferOutput(self._buffer_output)
        self.player.setSource(QUrl(url))
        if self._want_play:
            self.player.play()
            self._stall_timer.start(20000)
            if self.equalizer_output.settings.get("enabled"):
                self._eq_timer.start()

    @staticmethod
    def _key(track):
        return f"{track.source}:{track.track_id}"

    def _remember_stream(self, key, url):
        with self._cache_lock:
            self._stream_cache[key] = (url, time.monotonic())
            if len(self._stream_cache) > 200:
                oldest = min(self._stream_cache, key=lambda k: self._stream_cache[k][1])
                if oldest != key:
                    self._stream_cache.pop(oldest, None)

    @staticmethod
    def _detect_audio_ext(header_bytes: bytes) -> str:
        if header_bytes.startswith(b'ID3') or (len(header_bytes) >= 2 and header_bytes[0] == 0xFF and (header_bytes[1] & 0xE0) == 0xE0):
            return ".mp3"
        if b'ftyp' in header_bytes[:32] or b'styp' in header_bytes[:32]:
            return ".m4a"
        if header_bytes.startswith(b'OggS'):
            return ".ogg"
        if header_bytes.startswith(b'\x47'):
            return ".ts"
        if header_bytes.startswith(b'RIFF'):
            return ".wav"
        return ".m4a"

    def _get_download_lock(self, lock_key: str) -> threading.Lock:
        with self._download_locks_guard:
            lock = self._download_locks.get(lock_key)
            if lock is None:
                lock = threading.Lock()
                self._download_locks[lock_key] = lock
            return lock

    def _repair_cached_extensions(self):
        try:
            cache_dir = CONFIG_DIR / "audio_cache"
            if not cache_dir.is_dir():
                return
            tmp_dir = cache_dir / ".tmp"
            if tmp_dir.is_dir():
                now = time.time()
                for p in list(tmp_dir.glob("*.part")):
                    try:
                        if p.is_file() and (now - p.stat().st_mtime > 1800):
                            p.unlink(missing_ok=True)
                    except Exception:
                        logger.debug("Не удалось убрать старый .part файл %s", p, exc_info=True)
            for p in list(cache_dir.glob("*")):
                if not p.is_file() or p.name.startswith(".") or p.suffix.lower() in (".part", ".tmp", ".meta"):
                    continue
                with self._get_download_lock(p.stem):
                    if not p.is_file() or p.stat().st_size < 1024:
                        continue
                    try:
                        with p.open("rb") as f:
                            hdr = f.read(256)
                        proper_ext = self._detect_audio_ext(hdr)
                        if p.suffix.lower() != proper_ext:
                            target = p.with_suffix(proper_ext)
                            if target.exists():
                                p.unlink(missing_ok=True)
                            else:
                                p.replace(target)
                    except Exception:
                        logger.debug("Не удалось исправить расширение кеша %s", p, exc_info=True)
        except Exception:
            logger.debug("Проверка кеша аудио не завершена", exc_info=True)

    def _is_valid_audio_cache(self, file_path: Path) -> bool:
        try:
            if not file_path.is_file() or file_path.stat().st_size < MIN_AUDIO_BYTES:
                return False
            if file_path.suffix.lower() in (".part", ".tmp") or file_path.name.startswith("."):
                return False
            with file_path.open("rb") as f:
                header = f.read(256)
            if (header.startswith(b'#EXTM3U') or 
                header.startswith(b'<!DOCTYPE') or 
                header.startswith(b'<html') or 
                header.startswith(b'{"') or
                b'pssh' in header or b'sinf' in header):
                try:
                    file_path.unlink(missing_ok=True)
                except PermissionError:
                    logger.debug("Нет доступа к повреждённому кешу %s", file_path, exc_info=True)
                return False
            proper_ext = self._detect_audio_ext(header)
            if file_path.suffix.lower() != proper_ext:
                target = file_path.with_suffix(proper_ext)
                try:
                    if not target.exists():
                        file_path.replace(target)
                    else:
                        file_path.unlink(missing_ok=True)
                except PermissionError:
                    logger.debug("Нет доступа к файлу кеша %s", file_path, exc_info=True)
                return False
            return True
        except Exception:
            logger.debug("Проверка аудиокеша не удалась: %s", file_path, exc_info=True)
            return False

    def _save_cache_meta(self, cache_file: Path, track: Optional[UnifiedTrack]):
        if not track or not cache_file:
            return
        try:
            meta_file = cache_file.with_name(f"{cache_file.name}.meta")
            meta = {
                "track_id": str(track.track_id),
                "source": getattr(track, "source", ""),
                "artist": getattr(track, "artist", ""),
                "title": getattr(track, "title", ""),
                "duration_sec": getattr(track, "duration_sec", 0),
                "timestamp": time.time(),
            }
            with meta_file.open("w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False)
        except Exception:
            logger.debug("Не удалось сохранить метаданные кеша %s", cache_file, exc_info=True)

    def _cache_file(self, track, ext=None) -> Path:
        name = hashlib.sha256(self._key(track).encode()).hexdigest()
        cache_dir = CONFIG_DIR / "audio_cache"
        with self._get_download_lock(name):
            for candidate_ext in AUDIO_CACHE_EXTS:
                candidate = cache_dir / f"{name}{candidate_ext}"
                if candidate.is_file():
                    try:
                        with candidate.open("rb") as f:
                            hdr = f.read(256)
                        proper_ext = self._detect_audio_ext(hdr)
                        if candidate.suffix.lower() != proper_ext:
                            target = candidate.with_suffix(proper_ext)
                            if not target.exists():
                                candidate.replace(target)
                                c_meta = candidate.with_name(f"{candidate.name}.meta")
                                if c_meta.exists():
                                    try:
                                        c_meta.replace(target.with_name(f"{target.name}.meta"))
                                    except Exception:
                                        logger.debug("Не удалось перенести .meta для %s", candidate, exc_info=True)
                                candidate = target
                            else:
                                try:
                                    candidate.unlink(missing_ok=True)
                                    candidate.with_name(f"{candidate.name}.meta").unlink(missing_ok=True)
                                except PermissionError:
                                    logger.debug("Ignored exception in %s", "_cache_file", exc_info=True)
                                candidate = target
                    except Exception:
                        logger.debug("Ignored exception in %s", "_cache_file", exc_info=True)
                    if self._is_valid_audio_cache(candidate):
                        return candidate
                    else:
                        try:
                            candidate.unlink(missing_ok=True)
                        except PermissionError:
                            logger.debug("Нет доступа к устаревшему кешу %s", candidate, exc_info=True)
        return cache_dir / f"{name}{ext or '.m4a'}"

    def _download_to_cache(self, url: str, cache_file: Path, proxies=None, force: bool = False, track: Optional[UnifiedTrack] = None, generation=None) -> Optional[Path]:
        if not url or not url.startswith("http"):
            return None
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_dir = cache_file.parent / ".tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)

        file_lock = self._get_download_lock(str(cache_file.stem))

        with file_lock:
            if not force:
                if self._is_valid_audio_cache(cache_file):
                    return cache_file
                for alt_ext in AUDIO_CACHE_EXTS:
                    alt_p = cache_file.with_suffix(alt_ext)
                    if self._is_valid_audio_cache(alt_p):
                        return alt_p

            tmp = tmp_dir / f"{cache_file.stem}_{os.getpid()}_{threading.get_ident()}_{int(time.time()*1000)}.part"
            use_rust_dl = (
                cat_audio_core is not None
                and hasattr(cat_audio_core, "download_audio_to_cache")
                and getattr(requests.Session.get, "__module__", "") == "requests.sessions"
            )
            session = None if use_rust_dl else requests.Session()
            if session is not None and proxies:
                session.proxies.update(proxies)
            try:
                rust_ok = False
                if use_rust_dl:
                    proxy_str = None
                    if isinstance(proxies, dict):
                        proxy_str = proxies.get("https") or proxies.get("http")
                    try:
                        cat_audio_core.download_audio_to_cache(url, str(tmp), proxy_str)
                        rust_ok = True
                    except Exception as exc:
                        logger.debug("Rust downloader failed for %s, falling back to Python: %s", url, exc)
                    if self._closed or (generation is not None and generation != self._preload_generation):
                        return None
                if not rust_ok and ".m3u8" in url:
                    if session is None:
                        session = requests.Session()
                        if proxies:
                            session.proxies.update(proxies)
                    r = session.get(url, timeout=(5, 10))
                    if r.status_code != 200:
                        return None
                    m3u8_text = r.text
                    if "#EXT-X-STREAM-INF:" in m3u8_text:
                        best_bw = -1
                        pending_bw = 0
                        variant_url = None
                        for raw_line in m3u8_text.splitlines():
                            line = raw_line.strip()
                            if line.startswith("#EXT-X-STREAM-INF:"):
                                bw_match = re.search(r"BANDWIDTH=(\d+)", line)
                                pending_bw = int(bw_match.group(1)) if bw_match else 0
                            elif line and not line.startswith("#"):
                                if pending_bw > best_bw or variant_url is None:
                                    best_bw = pending_bw
                                    variant_url = urllib.parse.urljoin(url, line)
                                pending_bw = 0
                        if variant_url:
                            r_var = session.get(variant_url, timeout=(5, 10))
                            if r_var.status_code == 200:
                                m3u8_text = r_var.text
                                url = variant_url

                    segments = []
                    for line in m3u8_text.strip().splitlines():
                        line = line.strip()
                        if line.startswith('#EXT-X-KEY:'):
                            attrs = line[len('#EXT-X-KEY:'):]
                            is_none = any(p.strip().upper() == 'METHOD=NONE' for p in attrs.split(','))
                            if not is_none:
                                logger.warning("Зашифрованный HLS-поток (#EXT-X-KEY) не поддерживается: %s", url)
                                return None
                        elif line.startswith('#EXT-X-MAP:URI='):
                            m_uri = re.search(r'URI="([^"]+)"|URI=([^,\s]+)', line)
                            if m_uri:
                                init_url = m_uri.group(1) or m_uri.group(2)
                                segments.append(urllib.parse.urljoin(url, init_url))
                        elif line and not line.startswith('#'):
                            segments.append(urllib.parse.urljoin(url, line))
                    if not segments:
                        return None

                    tls = threading.local()
                    seg_sessions = []
                    seg_sessions_lock = threading.Lock()

                    def _get_seg_session():
                        s = getattr(tls, "session", None)
                        if s is None:
                            s = requests.Session()
                            if proxies:
                                s.proxies.update(proxies)
                            tls.session = s
                            with seg_sessions_lock:
                                seg_sessions.append(s)
                        return s

                    def _fetch_segment(seg_url):
                        if self._closed:
                            return None
                        seg_session = _get_seg_session()
                        for _ in range(2):
                            try:
                                sresp = seg_session.get(seg_url, timeout=(4, 6))
                                if sresp.status_code == 200:
                                    return sresp.content
                            except Exception:
                                logger.debug("Сегмент HLS не скачался: %s", seg_url, exc_info=True)
                        return None

                    try:

                        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
                            chunks = list(executor.map(_fetch_segment, segments))
                    finally:
                        for s in seg_sessions:
                            try:
                                s.close()
                            except Exception:
                                pass

                    if any(c is None for c in chunks) or self._closed:
                        return None
                    if generation is not None and generation != self._preload_generation:
                        return None

                    with tmp.open("wb") as file:
                        for chunk in chunks:
                            file.write(chunk)
                elif not rust_ok:
                    if session is None:
                        session = requests.Session()
                        if proxies:
                            session.proxies.update(proxies)
                    with session.get(url, stream=True, timeout=(4, 8)) as response:
                        response.raise_for_status()
                        with tmp.open("wb") as file:
                            for chunk in response.iter_content(65536):
                                if self._closed:
                                    return None
                                if generation is not None and generation != self._preload_generation:
                                    return None
                                file.write(chunk)

                if tmp.is_file() and tmp.stat().st_size >= MIN_AUDIO_BYTES:
                    with tmp.open("rb") as f:
                        header = f.read(256)
                    if (header.startswith(b'#EXTM3U') or 
                        header.startswith(b'<!DOCTYPE') or 
                        header.startswith(b'<html') or 
                        header.startswith(b'{"') or
                        b'pssh' in header or b'sinf' in header):
                        return None

                    detected_ext = self._detect_audio_ext(header)
                    final_target = cache_file.with_suffix(detected_ext)
                    replaced = False
                    for _ in range(3):
                        try:
                            tmp.replace(final_target)
                            replaced = True
                            break
                        except (PermissionError, OSError):
                            time.sleep(0.05)

                    if not replaced:
                        if not force and self._is_valid_audio_cache(final_target):
                            self._save_cache_meta(final_target, track)
                            return final_target
                        return None

                    if self._is_valid_audio_cache(final_target):
                        self._save_cache_meta(final_target, track)
                        return final_target
            except Exception as e:
                logger.warning("Скачивание в кеш не удалось: %s", type(e).__name__, exc_info=True)
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    logger.debug("Не удалось удалить временный файл %s", tmp, exc_info=True)
                if session is not None:
                    session.close()
            return None

    def _resolve_stream(self, track: UnifiedTrack, fallback_only: bool = False) -> Optional[str]:
        if not fallback_only:
            cache_file = self._cache_file(track)
            if cache_file and cache_file.is_file():
                with self._get_download_lock(cache_file.stem):
                    if cache_file.is_file():
                        meta_file = cache_file.with_name(f"{cache_file.name}.meta")
                        if meta_file.is_file():
                            try:
                                with meta_file.open("r", encoding="utf-8") as mf:
                                    meta = json.load(mf)
                                from .deduplicator import clean_string, fuzzy_ratio
                                meta_artist = clean_string(meta.get("artist", ""))
                                track_artist = clean_string(track.artist or "")
                                if meta_artist and track_artist and fuzzy_ratio(meta_artist, track_artist) < 60:
                                    bad_cache = cache_file
                                    cache_file = None
                                    bad_cache.unlink(missing_ok=True)
                                    meta_file.unlink(missing_ok=True)
                                    for extra_m in bad_cache.parent.glob(f"{bad_cache.stem}*meta*"):
                                        try:
                                            extra_m.unlink(missing_ok=True)
                                        except Exception:
                                            logger.debug("Не удалось удалить .meta %s", extra_m, exc_info=True)
                            except Exception:
                                logger.debug("Не удалось проверить метаданные кеша %s", cache_file, exc_info=True)
            if cache_file and self._is_valid_audio_cache(cache_file):
                return QUrl.fromLocalFile(str(cache_file)).toString()
            # Preserve safe pre-existing legacy caches without allowing path traversal.
            if re.fullmatch(r"[A-Za-z0-9_-]{1,120}", str(track.track_id)):
                for legacy_name in (f"{track.source}_{track.track_id}.mp3",
                                    f"{track.track_id}.mp3"):
                    legacy = CONFIG_DIR / "audio_cache" / legacy_name
                    if self._is_valid_audio_cache(legacy):
                        return QUrl.fromLocalFile(str(legacy)).toString()
            if track.source == "local":
                if QUrl(track.stream_url).isLocalFile():
                    return track.stream_url
                if Path(track.stream_url).is_file():
                    return QUrl.fromLocalFile(track.stream_url).toString()
                return None
            with self._cache_lock:
                cached = self._stream_cache.get(self._key(track))
            # Yandex direct links expire after a few minutes; reusing them for
            # 15 minutes turns a refresh into a source substitution.
            ttl = 120 if track.source == "yandex" else 900
            if cached and time.monotonic() - cached[1] < ttl:
                if ".m3u8" not in cached[0] and track.source != "soundcloud":
                    return cached[0]
        url = self._resolve_stream_raw(track, fallback_only=fallback_only)
        if url:
            self._remember_stream(self._key(track), url)
            # For SoundCloud streams or HLS playlists (.m3u8), download to local cache
            # so Windows QMediaPlayer never encounters 'Could not open file' or 403 Forbidden.
            if (".m3u8" in url or track.source == "soundcloud" or track.extra.get("is_fallback_active")) and not track.extra.get("is_ym_fallback"):
                target_cache = self._cache_file(track)
                proxy = getattr(self.fb_backend, "proxy", "")
                proxies = {"http": proxy, "https": proxy} if proxy else None
                force_download = fallback_only or bool(track.extra.get("reupload_alt_id"))
                saved_cache = self._download_to_cache(url, target_cache, proxies, force=force_download, track=track)
                if saved_cache and self._is_valid_audio_cache(saved_cache):
                    return QUrl.fromLocalFile(str(saved_cache)).toString()

                # If download failed on SoundCloud (e.g. 403 during segment fetching / Go+):
                if (track.source == "soundcloud" or track.extra.get("is_fallback_active")) and not track.extra.get("reupload_alt_id"):
                    # Check Yandex Music fallback first!
                    if self.ym_backend:
                        ym_alt = self._find_yandex_fallback(track)
                        if ym_alt:
                            ym_url = self.ym_backend.get_stream_url(ym_alt)
                            if ym_url:
                                track.fallback_stream_url = ym_url
                                track.fallback_title = ym_alt.title
                                track.fallback_source = "Яндекс Музыка (резерв)"
                                track.extra["is_fallback_active"] = True
                                track.extra["is_ym_fallback"] = True
                                track.extra["fallback_tooltip"] = f"SoundCloud недоступен → играет из Яндекс Музыки: {ym_alt.artist} - {ym_alt.title}"
                                return ym_url

                    # Check alternative SoundCloud re-upload
                    if hasattr(self.fb_backend, "find_alternative_reupload"):
                        alt = self.fb_backend.find_alternative_reupload(track.artist, track.title, track.duration_sec, track.track_id)
                        if alt:
                            alt_url = self.fb_backend.resolve_stream_url(alt)
                            if alt_url:
                                alt_cache = self._cache_file(alt)
                                saved_alt = self._download_to_cache(alt_url, alt_cache, proxies, force=True, track=alt)
                                if saved_alt and self._is_valid_audio_cache(saved_alt):
                                    track.fallback_stream_url = alt.stream_url
                                    track.fallback_title = alt.title
                                    track.fallback_source = "SoundCloud (перезалив)"
                                    track.extra["reupload_alt_id"] = alt.track_id
                                    track.extra["is_fallback_active"] = True
                                    track.extra["fallback_tooltip"] = f"Включён рабочий перезалив: {alt.artist} - {alt.title}"
                                    return QUrl.fromLocalFile(str(saved_alt)).toString()

                if ".m3u8" not in url and track.source != "soundcloud":
                    return url
                with self._cache_lock:
                    self._stream_cache.pop(self._key(track), None)
                return None
        else:
            with self._cache_lock:
                self._stream_cache.pop(self._key(track), None)
        return url

    def _find_yandex_fallback(self, track: UnifiedTrack) -> Optional[UnifiedTrack]:
        if not self.ym_backend or not track.artist or not track.title:
            return None
        if not hasattr(self.ym_backend, "search_tracks") or not hasattr(self.ym_backend, "get_stream_url"):
            return None
        try:
            results = self.ym_backend.search_tracks(f"{track.artist} {track.title}", limit=5)
            if not results:
                return None
            from .deduplicator import clean_string, normalize_song_title, fuzzy_ratio
            clean_sc_artist = clean_string(track.artist)
            clean_sc_title = normalize_song_title(track.title)

            for ym_cand in results:
                if not getattr(ym_cand, "available", True):
                    continue
                clean_ym_artist = clean_string(ym_cand.artist)
                clean_ym_title = normalize_song_title(ym_cand.title)

                a_sim = fuzzy_ratio(clean_sc_artist, clean_ym_artist)
                artist_match = (a_sim >= 65) or (clean_sc_artist and clean_sc_artist in clean_ym_artist) or (clean_ym_artist and clean_ym_artist in clean_sc_artist)
                if not artist_match:
                    continue

                t_sim = fuzzy_ratio(clean_sc_title, clean_ym_title)
                title_match = (t_sim >= 70) or (clean_sc_title in clean_ym_title) or (clean_ym_title in clean_sc_title)
                if not title_match:
                    continue

                if track.duration_sec > 0 and ym_cand.duration_sec > 0:
                    dur_diff = abs(track.duration_sec - ym_cand.duration_sec)
                    if dur_diff > 60:
                        continue

                return ym_cand
        except Exception as e:
            logger.debug("Ошибка поиска резерва в Яндекс Музыке: %s", e)
        return None

    def _resolve_stream_raw(self, track: UnifiedTrack, is_preload=False, fallback_only=False):
        if track.source == "yandex":
            if is_track_censored(track):
                fallback_only = True
            if track.available and not fallback_only:
                url = self.ym_backend.get_stream_url(track)
                if url:
                    track.extra["is_fallback_active"] = False
                    return url
            if track.fallback_stream_url:
                fallback = UnifiedTrack(track.track_id, track.fallback_title or track.title, track.artist,
                                        track.duration_sec, "soundcloud", stream_url=track.fallback_stream_url)
                url = self.fb_backend.resolve_stream_url(fallback)
                if url:
                    track.extra["is_fallback_active"] = True
                    track.extra["fallback_tooltip"] = f"SoundCloud резерв: {track.fallback_title or track.title}"
                    return url
            # Try searching uncensored alternative in SoundCloud
            if hasattr(self.fb_backend, "search_uncensored_alternative"):
                alt = self.fb_backend.search_uncensored_alternative(track.artist, track.title)
                if alt:
                    url = self.fb_backend.resolve_stream_url(alt)
                    if url:
                        track.fallback_stream_url = alt.stream_url
                        track.fallback_title = alt.title
                        track.fallback_source = "soundcloud"
                        track.extra["is_fallback_active"] = True
                        track.extra["fallback_tooltip"] = f"SoundCloud резерв: {alt.artist} - {alt.title}"
                        return url
            matches = self.fb_backend.search_tracks(f"{track.artist} {track.title}", limit=5)
            # Do not silently substitute an unrelated first search result.
            merged = deduplicate_and_merge([track], matches)
            if merged[0].fallback_stream_url:
                fallback = UnifiedTrack(track.track_id, track.fallback_title, track.artist, track.duration_sec,
                                        "soundcloud", stream_url=track.fallback_stream_url)
                url = self.fb_backend.resolve_stream_url(fallback)
                if url:
                    track.fallback_stream_url = fallback.stream_url
                    track.fallback_title = fallback.title
                    track.fallback_source = "soundcloud"
                    track.extra["is_fallback_active"] = True
                    track.extra["fallback_tooltip"] = f"SoundCloud резерв: {track.artist} - {track.title}"
                    return url
        elif track.source == "soundcloud":
            if not fallback_only:
                url = self.fb_backend.resolve_stream_url(track)
                if url:
                    track.extra["is_fallback_active"] = False
                    return url
            # If resolve_stream_url failed (e.g. SoundCloud Go+ / snipped / 403 / DRM):
            # 1. Primary fallback: Check Yandex Music!
            if self.ym_backend:
                ym_alt = self._find_yandex_fallback(track)
                if ym_alt:
                    ym_url = self.ym_backend.get_stream_url(ym_alt)
                    if ym_url:
                        track.fallback_stream_url = ym_url
                        track.fallback_title = ym_alt.title
                        track.fallback_source = "Яндекс Музыка (резерв)"
                        track.extra["is_fallback_active"] = True
                        track.extra["is_ym_fallback"] = True
                        track.extra["fallback_tooltip"] = f"SoundCloud недоступен → играет из Яндекс Музыки: {ym_alt.artist} - {ym_alt.title}"
                        return ym_url

            # 2. Secondary fallback: Search SoundCloud for a real, working re-upload of the SAME song by the SAME artist
            if hasattr(self.fb_backend, "find_alternative_reupload"):
                alt = self.fb_backend.find_alternative_reupload(track.artist, track.title, track.duration_sec, track.track_id)
                if alt:
                    alt_url = self.fb_backend.resolve_stream_url(alt)
                    if alt_url:
                        track.fallback_stream_url = alt.stream_url
                        track.fallback_title = alt.title
                        track.fallback_source = "SoundCloud (перезалив)"
                        track.extra["reupload_alt_id"] = alt.track_id
                        track.extra["is_fallback_active"] = True
                        track.extra["fallback_tooltip"] = f"Включён рабочий перезалив: {alt.artist} - {alt.title}"
                        return alt_url
            return None
        elif track.source == "local":
            track.extra["is_fallback_active"] = False
            return track.stream_url
        return None

    def _preload_upcoming_tracks(self):
        # Resolution, downloads and lyrics are background-only. No QPixmap creation here.
        if self._closed or not self.preload_enabled or not self._want_play:
            return
        upcoming = self.queue[self.current_index + 1:self.current_index + 6]
        for track in upcoming:
            key = self._key(track)
            with self._cache_lock:
                if key in self._preloading:
                    continue
                self._preloading.add(key)
            self._preload_executor.submit(self._preload_one, track, key, self._preload_generation)

    def set_preload_enabled(self, enabled):
        enabled = bool(enabled)
        if enabled != self.preload_enabled:
            self.preload_enabled = enabled
            self._preload_generation += 1
            if enabled and self.current_track and not self.is_loading:
                self._preload_upcoming_tracks()

    def _preload_one(self, track, key, generation):
        try:
            if self._closed or not self.preload_enabled or generation != self._preload_generation:
                return
            cache_file = self._cache_file(track)
            if cache_file.exists():
                return
            url = self._resolve_stream_raw(track, is_preload=True)
            if url:
                self._remember_stream(key, url)
            if self._closed or not self.preload_enabled or generation != self._preload_generation or not url:
                return
            proxy = getattr(self.fb_backend, "proxy", "")
            proxies = {"http": proxy, "https": proxy} if proxy and (track.source == "soundcloud" or track.fallback_stream_url) else None
            self._download_to_cache(url, cache_file, proxies, generation=generation)
        except Exception:
            logger.debug("Предзагрузка трека не удалась: %s", track.track_id, exc_info=True)
        finally:
            with self._cache_lock:
                self._preloading.discard(key)
            if not self._closed:
                self._preload_finished.emit()

    def toggle_play_pause(self):
        if self.is_loading:
            self._want_play = not self._want_play
            self.loading_changed.emit(True)
        elif self._rust_active and self._rust_engine is not None:
            if self.is_playing:
                self._want_play = False
                self._network_disconnected = False
                self._retry_timer.stop()
                self._rust_poll_timer.stop()
                self._rust_engine.pause()
                self._apply_playing_state(False)
            elif self._rust_pending_path is not None:
                pending = self._rust_pending_path
                self._want_play = True
                if not self._start_rust_file(pending):
                    self._reset_rust_playback()
                    self.equalizer_output.reset(retry=True)
                    self.player.setSource(QUrl.fromLocalFile(str(pending)))
                    self.player.play()
                    self._stall_timer.start(20000)
                    if self.equalizer_output.settings.get("enabled"):
                        self._eq_timer.start()
            else:
                self._want_play = True
                self._rust_engine.resume()
                self._apply_playing_state(True)
                self._rust_poll_timer.start()
        elif self.is_playing:
            self._want_play = False
            self._network_disconnected = False
            self._retry_timer.stop()
            if self._player is not None:
                self._player.pause()
        elif self._player is not None and self._player.playbackState() == QMediaPlayer.PlaybackState.PausedState:
            self._want_play = True
            self._player.play()
        elif self.queue:
            self._failed_indices.clear()
            self.play_track_at(max(0, self.current_index))

    def pause(self):
        if self.is_playing:
            self.toggle_play_pause()

    def resume(self):
        if not self.is_playing and self.current_track:
            self.toggle_play_pause()

    def play(self):
        if not self.is_playing:
            self.toggle_play_pause()

    def stop(self, clear_track=False):
        self._flush_stats()
        self._preload_generation += 1
        self._request_id += 1
        self._want_play = False
        self._retry_timer.stop()
        self._end_timer.stop()
        self._load_timer.stop()
        self._stall_timer.stop()
        self._eq_timer.stop()
        self._advance_pending = False
        self._expected_source = None
        self._pending_seek = 0
        self._network_disconnected = False
        was_rust_active = self._rust_active
        self._reset_rust_playback()
        if self._equalizer_output is not None:
            self._equalizer_output.reset()
        if self._player is not None:
            self._player.stop()
        if was_rust_active or self.is_playing:
            self._apply_playing_state(False)
        self._set_loading(False)
        if clear_track:
            self.current_track = None
            self.current_index = -1
            self.track_changed.emit(None)

    def set_shuffle(self, enable: bool):
        enable = bool(enable)
        if self.shuffle == enable:
            return
        self.shuffle = enable
        self.shuffle_queue() if enable else self._restore_original_queue()
        self._sync_rust_next_track()
        self.shuffle_toggled.emit(enable)

    def toggle_shuffle(self):
        self.set_shuffle(not self.shuffle)

    def shuffle_queue(self):
        if len(self.queue) <= 1:
            return
        if 0 <= self.current_index < len(self.queue):
            current = self.queue.pop(self.current_index)
            random.shuffle(self.queue)
            self.queue.insert(0, current)
            self.current_index = 0
        else:
            random.shuffle(self.queue)
        self._sync_rust_next_track()
        self.queue_updated.emit()

    def _restore_original_queue(self):
        self.queue = list(self.original_queue)
        if self.current_track in self.queue:
            self.current_index = self.queue.index(self.current_track)
        self.queue_updated.emit()

    def toggle_repeat(self):
        self.repeat = not self.repeat
        self._sync_rust_next_track()
        self.repeat_toggled.emit(self.repeat)

    def next_track(self):
        for index in range(self.current_index + 1, len(self.queue)):
            if index not in self._failed_indices:
                self.play_track_at(index)
                return
        if self.repeat and self.queue:
            self._failed_indices.clear()
            self.play_track_at(0)
            return
        if self.queue:
            self.stop()
            self.queue_finished.emit()

    def _schedule_advance(self):
        if self._advance_pending:
            return
        self._advance_pending = True
        QTimer.singleShot(0, self._advance_after_failure)

    def _advance_after_failure(self):
        self._advance_pending = False
        if self._closed or not self._want_play or not self.queue:
            return
        remaining = [i for i in range(len(self.queue)) if i not in self._failed_indices]
        if remaining:
            # Prefer the next track after the current one, then wrap around.
            target = next((i for i in remaining if i > self.current_index), remaining[0])
            self.play_track_at(target)
            return
        # Every track has failed at least once. Clear the blacklist so the next
        # refill/retry can try them again, and let the wave refill (it listens
        # to queue_finished) instead of dying silently.
        self._failed_indices.clear()
        self.stop()
        self.playback_error.emit(
            "В очереди не осталось доступных треков. Проверьте подключение и аккаунт.")
        self.queue_finished.emit()

    def prev_track(self):
        if not self.queue:
            return
        if self.position() > 3000:
            self.seek(0)
        else:
            self.play_track_at(max(0, self.current_index - 1))

    def seek(self, pos_ms: int):
        target = max(0, int(pos_ms))
        if self._rust_active and self._rust_engine is not None:
            duration = self._rust_duration_ms
            if self.is_loading or self._rust_pending_path is not None:
                self._pending_seek = target
                self._rust_position_ms = target
                self.position_changed.emit(target)
                return
            if duration > 0:
                target = min(target, max(0, duration - 150))
            self._pending_seek = 0
            try:
                actual = int(self._rust_engine.seek(target))
            except Exception:
                logger.debug("Rust seek failed", exc_info=True)
                return
            self._rust_position_ms = actual
            self.position_changed.emit(actual)
            self._last_progress_at = time.monotonic()
            self._sync_rust_next_track()
            return
        duration = self.player.duration()
        if self.is_loading or duration <= 0:
            # setPosition() on a source-less player is discarded; remember the
            # request and let the first durationChanged apply it.
            self._pending_seek = target
            self.position_changed.emit(target)
            return
        self._end_timer.stop()
        # Never land exactly on EndOfMedia: that window has no advance timer
        # and would leave the player parked at the end of the track.
        target = min(target, max(0, duration - 150))
        self._pending_seek = 0
        self.equalizer_output.flush()
        self.player.setPosition(target)
        self.position_changed.emit(target)
        self._last_progress_at = time.monotonic()
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PausedState:
            self.equalizer_output.pause()

    def remove_from_queue(self, index: int) -> bool:
        if not 0 <= index < len(self.queue) or index == self.current_index:
            return False
        track = self.queue.pop(index)
        if track in self.original_queue:
            self.original_queue.remove(track)
        if index < self.current_index:
            self.current_index -= 1
        self._failed_indices.clear()
        self._sync_rust_next_track()
        self.queue_updated.emit()
        return True

    def move_in_queue(self, index: int, target: int) -> bool:
        if not (0 <= index < len(self.queue) and 0 <= target < len(self.queue)) or index == target:
            return False
        current = self.current_track
        self.queue.insert(target, self.queue.pop(index))
        if current in self.queue:
            self.current_index = self.queue.index(current)
        self.original_queue = list(self.queue)
        self._failed_indices.clear()
        self._sync_rust_next_track()
        self.queue_updated.emit()
        return True

    def clear_upcoming(self):
        self.queue = self.queue[:self.current_index + 1]
        self.original_queue = list(self.queue)
        self._failed_indices.clear()
        self._sync_rust_next_track()
        self.queue_updated.emit()

    def enqueue(self, tracks, deduplicate=True):
        seen = {self._key(track) for track in self.queue} if deduplicate else set()
        added = []
        for track in tracks:
            if self._key(track) not in seen:
                added.append(track)
                if deduplicate:
                    seen.add(self._key(track))
        self.queue.extend(added)
        self.original_queue.extend(added)
        if added:
            self._sync_rust_next_track()
            self.queue_updated.emit()
        return len(added)

    def _on_duration_changed(self, duration):
        self.duration_changed.emit(duration)
        if duration > 0 and self._pending_seek:
            pos, self._pending_seek = self._pending_seek, 0
            self.seek(pos)
        if duration > 0:
            self._maybe_replace_preview(self.current_track, duration)

    def _record_started_track(self):
        if self.current_track and not self._recent_recorded:
            self._recent_recorded = True
            track = self.current_track
            def record():
                try:
                    self.stats.record_recent(track)
                    if hasattr(self.ym_backend, "radio_feedback"):
                        self.ym_backend.radio_feedback(track, "started")
                except Exception:
                    logger.debug("Не удалось записать недавний трек", exc_info=True)
            self._stats_executor.submit(record)

    @property
    def wants_play(self) -> bool:
        return bool(self._want_play)

    def _apply_playing_state(self, playing: bool):
        if self.is_playing == playing:
            return
        self.is_playing = playing
        if playing:
            self._play_start_time = time.monotonic()
            self._network_disconnected = False
            self._retry_timer.stop()
            # A successful start proves the network recovered: do not count
            # old blips toward the "give up" threshold.
            self._retry_count = 0
            self._last_progress_at = time.monotonic()
            self._stall_timer.start(20000)
            eq_enabled = (
                self._equalizer_output.settings.get("enabled")
                if self._equalizer_output is not None else self._eq_settings.get("enabled")
            )
            if not self._rust_active and eq_enabled:
                self._eq_timer.start()
            self._record_started_track()
        else:
            self._stall_timer.stop()
            self._eq_timer.stop()
            if self._play_start_time is not None:
                self._accumulated_listen_sec += time.monotonic() - self._play_start_time
                self._play_start_time = None
            self.spectrum_changed.emit([0.0] * 44, 0.0)
        self.state_changed.emit(playing)

    def _on_state_changed(self, state):
        if self._rust_active:
            return
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        if playing:
            self.equalizer_output.resume()
        elif state == QMediaPlayer.PlaybackState.PausedState:
            self.equalizer_output.pause()
        self._apply_playing_state(playing)

    def _on_media_status_changed(self, status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            if self._closed or not self._want_play or self._end_timer.isActive():
                return
            self._end_request = self._request_id
            try:
                finish_delay = self.equalizer_output.finish()
            except Exception:
                logger.debug("Equalizer finish failed", exc_info=True)
                finish_delay = 0
            self._end_timer.start(max(0, int(finish_delay or 0)))
        elif status in (QMediaPlayer.MediaStatus.BufferingMedia,
                        QMediaPlayer.MediaStatus.StalledMedia):
            if self._want_play and not self.is_loading:
                self._stall_timer.start(20000)

    def _advance_after_end(self):
        if self._closed or self._end_request != self._request_id or not self._want_play:
            return
        self._natural_end = True
        if self.repeat and self.current_index >= 0:
            self.play_track_at(self.current_index)
        else:
            self.next_track()

    def _on_player_error(self, error, error_string):
        if self._closed or not self.current_track or not self._want_play or self.is_loading:
            return
        # Errors are delivered asynchronously; an error queued for the previous
        # source must not fail the track that is already installed.
        if self._expected_source is not None and not self.player.source().isEmpty():
            if self.player.source() != self._expected_source:
                return
        self._end_timer.stop()
        self._stall_timer.stop()
        self.equalizer_output.reset()
        self._set_loading(False)
        with self._cache_lock:
            self._stream_cache.pop(self._key(self.current_track), None)
        if self.current_track.source == "yandex":
            if error in (QMediaPlayer.Error.NetworkError, QMediaPlayer.Error.ResourceError) and self._retry_count < 3:
                self._network_disconnected = True
                self._disconnect_resume_pos = self.position()
                self._retry_timer.start()
                self.playback_error.emit("Поток прерван. Плеер попробует восстановить соединение.")
                return
            if not self._direct_refresh_attempted:
                # A Yandex direct link expires after a few minutes. Refresh it
                # once before substituting a different source.
                self._direct_refresh_attempted = True
                self._submit_resolution(self.current_track, self.position())
                return
            if not self._fallback_attempted:
                self._fallback_attempted = True
                self._submit_resolution(self.current_track, self.position(), fallback_only=True)
                return
        elif self.current_track.source == "soundcloud" and not self._fallback_attempted:
            self._fallback_attempted = True
            self._submit_resolution(self.current_track, self.position(), fallback_only=True)
            return
        elif error in (QMediaPlayer.Error.NetworkError, QMediaPlayer.Error.ResourceError) and self.current_track.source != "local":
            self._network_disconnected = True
            self._disconnect_resume_pos = self.position()
            self._retry_timer.start()
            self.playback_error.emit("Поток прерван. Плеер попробует восстановить соединение.")
        else:
            self._failed_indices.add(self.current_index)
            self.playback_error.emit(f"Ошибка воспроизведения: {error_string}")
            self._schedule_advance()

    def on_network_status_changed(self, is_online: bool):
        if not is_online and self._want_play and self.current_track and self.current_track.source != "local":
            self._network_disconnected = True
            self._disconnect_resume_pos = self.position()
            self._retry_timer.start()
        elif is_online:
            self.on_network_restored()

    def on_network_restored(self):
        if not self._network_disconnected or not self.current_track or self._reconnect_in_progress or not self._want_play:
            return
        self._network_disconnected = False
        self._retry_timer.stop()
        self._reconnect_in_progress = True
        with self._cache_lock:
            self._stream_cache.pop(self._key(self.current_track), None)
        self._submit_resolution(self.current_track, self._disconnect_resume_pos)

    def _try_auto_reconnect(self):
        if not self._network_disconnected or not self._want_play:
            self._retry_timer.stop()
            return
        self._retry_count += 1
        if self._retry_count > 3:
            self._retry_timer.stop()
            self._network_disconnected = False
            if self.current_track and self.current_track.source == "yandex" and not self._fallback_attempted:
                self._fallback_attempted = True
                self._submit_resolution(self.current_track, self._disconnect_resume_pos, fallback_only=True)
            else:
                self._failed_indices.add(self.current_index)
                self._advance_after_failure()
        else:
            # The resolver tests connectivity off-thread; never block Qt with socket probes.
            self.on_network_restored()

    def shutdown(self):
        if self._closed:
            return
        self.stop()
        self._persist_volume()
        self._closed = True
        self._rust_engine = None
        if self._equalizer_output is not None:
            self._equalizer_output.shutdown()
        self._executor.shutdown(wait=False, cancel_futures=True)
        self._preload_executor.shutdown(wait=False, cancel_futures=True)
        # Let already queued history writes finish; they are a single quick
        # transaction and losing them would drop the last track from history.
        self._stats_executor.shutdown(wait=True, cancel_futures=False)
