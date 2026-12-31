"""Windows System Media Transport Controls bridge for the native player.

Lets Windows show the current track in the volume overlay, on the lock screen
and let media keys / headset buttons drive playback. The feature idea comes
from NeDotify (MIT); their WebView mediaSession code was re-implemented as
WinRT interop suitable for a native PyQt6 + QtMultimedia app.

The bridge is strictly optional: when the winrt-* packages are missing or the
window handle cannot be registered, every method degrades to a no-op and
playback keeps working without any system integration.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path

logger = logging.getLogger(__name__)

from PyQt6.QtCore import QObject, pyqtSignal

try:  # pragma: no cover - exercised only on Windows 10+ with winrt wheels
    import winrt._winrt as _winrt_ext
    import winrt.windows.foundation as wfoundation
    import winrt.windows.media as wmedia
    import winrt.windows.media.interop as wmedia_interop
    import winrt.windows.storage.streams as wstreams
    _IMPORT_ERROR = ""
except Exception as exc:  # pragma: no cover
    _IMPORT_ERROR = str(exc)


_BUTTON_SIGNALS = {
    "PLAY": "play_requested",
    "PAUSE": "pause_requested",
    "STOP": "stop_requested",
    "NEXT": "next_requested",
    "PREVIOUS": "prev_requested",
}


class SMTCBridge(QObject):
    """Register the main window with Windows and mirror playback state into it."""

    play_requested = pyqtSignal()
    pause_requested = pyqtSignal()
    stop_requested = pyqtSignal()
    next_requested = pyqtSignal()
    prev_requested = pyqtSignal()
    seek_requested = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._smtc = None
        self._button_handler = None
        self._button_token = None
        self._position_handler = None
        self._position_token = None
        self._duration_ms = 0
        self._position_ms = 0
        self._playing = False
        self._metadata_signature = None

    @classmethod
    def is_supported(cls):
        return _IMPORT_ERROR == ""

    @property
    def active(self):
        return self._smtc is not None

    def start(self, hwnd: int):
        """Attach SMTC to the given top-level window handle."""
        if not self.is_supported() or self._smtc is not None:
            return
        try:
            self._ensure_apartment()
            smtc = wmedia_interop.get_for_window(int(hwnd))
            smtc.is_enabled = True
            smtc.is_play_enabled = True
            smtc.is_pause_enabled = True
            smtc.is_next_enabled = True
            smtc.is_previous_enabled = True
            smtc.is_channel_up_enabled = False
            smtc.is_channel_down_enabled = False
            self._button_handler = wfoundation.TypedEventHandler[
                wmedia.SystemMediaTransportControls,
                wmedia.SystemMediaTransportControlsButtonPressedEventArgs,
            ](self._on_button_pressed)
            self._button_token = smtc.add_button_pressed(self._button_handler)
            self._position_handler = wfoundation.TypedEventHandler[
                wmedia.SystemMediaTransportControls,
                wmedia.PlaybackPositionChangeRequestedEventArgs,
            ](self._on_position_change_requested)
            self._position_token = smtc.add_playback_position_change_requested(self._position_handler)
            self._smtc = smtc
            self._apply_status()
        except Exception:
            self._smtc = None

    def shutdown(self):
        """Clear the system entry so the overlay does not keep a stale track."""
        smtc, self._smtc = self._smtc, None
        if smtc is None:
            return
        self._metadata_signature = None
        try:
            smtc.playback_status = wmedia.MediaPlaybackStatus.STOPPED
        except Exception:
            logger.debug("Ignored exception in %s", "shutdown", exc_info=True)
        try:
            if self._button_token is not None:
                smtc.remove_button_pressed(self._button_token)
            if self._position_token is not None:
                smtc.remove_playback_position_change_requested(self._position_token)
        except Exception:
            logger.debug("Ignored exception in %s", "shutdown", exc_info=True)
        self._button_token = None
        self._position_token = None
        self._button_handler = None
        self._position_handler = None
        try:
            smtc.close()
        except Exception:
            logger.debug("Ignored exception in %s", "shutdown", exc_info=True)

    # ------------------------------------------------------------------ state

    def set_track(self, title: str, artist: str, cover: str = "", duration_ms: int = 0):
        """Show track metadata and cover in the Windows media overlay."""
        if self._smtc is None:
            return
        title = (title or "Неизвестный трек").strip()
        artist = (artist or "").strip()
        cover = (cover or "").strip()
        duration_ms = max(0, int(duration_ms or 0))
        signature = (title, artist, cover, duration_ms)
        if signature == self._metadata_signature:
            self.set_position(self._position_ms, duration_ms)
            return
        try:
            updater = self._smtc.display_updater
            music = updater.music_properties
            music.title = title
            music.artist = artist
            thumbnail = self._make_thumbnail(cover)
            updater.thumbnail = thumbnail
            updater.type = wmedia.MediaPlaybackType.MUSIC
            updater.update()
            self._metadata_signature = signature
            self._duration_ms = duration_ms
            self.set_position(self._position_ms, duration_ms)
        except Exception:
            logger.debug("Ignored exception in %s", "set_track", exc_info=True)

    def set_state(self, playing: bool, position_ms: int = 0, duration_ms: int = 0, stopped: bool = False):
        self._playing = bool(playing)
        self._stopped = bool(stopped) and not self._playing
        self._position_ms = max(0, int(position_ms or 0))
        if duration_ms:
            self._duration_ms = max(0, int(duration_ms))
        self._apply_status()
        self.set_position(self._position_ms, self._duration_ms)

    def set_position(self, position_ms: int, duration_ms: int = 0):
        """Refresh the system seek bar. Windows extrapolates between updates."""
        if self._smtc is None:
            return
        position_ms = max(0, int(position_ms or 0))
        if duration_ms:
            self._duration_ms = max(0, int(duration_ms))
        self._position_ms = position_ms
        if self._duration_ms <= 0:
            return
        duration = timedelta(milliseconds=self._duration_ms)
        position = timedelta(milliseconds=min(position_ms, self._duration_ms))
        try:
            timeline = wmedia.SystemMediaTransportControlsTimelineProperties()
            timeline.start_time = timedelta(0)
            timeline.min_seek_time = timedelta(0)
            timeline.position = position
            timeline.max_seek_time = duration
            timeline.end_time = duration
            self._smtc.update_timeline_properties(timeline)
        except Exception:
            logger.debug("Ignored exception in %s", "set_position", exc_info=True)

    # ---------------------------------------------------------------- helpers

    def _apply_status(self):
        if self._smtc is None:
            return
        try:
            if self._playing:
                self._smtc.playback_status = wmedia.MediaPlaybackStatus.PLAYING
            elif getattr(self, "_stopped", False):
                self._smtc.playback_status = wmedia.MediaPlaybackStatus.STOPPED
            else:
                self._smtc.playback_status = wmedia.MediaPlaybackStatus.PAUSED
        except Exception:
            logger.debug("Ignored exception in %s", "_apply_status", exc_info=True)

    def _make_thumbnail(self, cover: str):
        try:
            if cover.startswith(("http://", "https://")):
                return wstreams.RandomAccessStreamReference.create_from_uri(wfoundation.Uri(cover))
            path = Path(cover)
            if cover.startswith("file:") or (path.is_absolute() and path.is_file()):
                return wstreams.RandomAccessStreamReference.create_from_uri(
                    wfoundation.Uri(path.as_uri() if not cover.startswith("file:") else cover))
        except Exception:
            logger.debug("Ignored exception in %s", "_make_thumbnail", exc_info=True)
        return None

    # ----------------------------------------------------------- winrt events

    def _on_button_pressed(self, sender, args):
        """Runs on a WinRT worker thread; only emits a thread-safe Qt signal."""
        try:
            signal_name = _BUTTON_SIGNALS.get(args.button.name)
            if signal_name:
                getattr(self, signal_name).emit()
        except Exception:
            logger.debug("Ignored exception in %s", "_on_button_pressed", exc_info=True)

    def _on_position_change_requested(self, sender, args):
        """The system seek bar was dragged; forward the requested position."""
        try:
            target = args.target_position
            self.seek_requested.emit(int(target.total_seconds() * 1000))
        except Exception:
            logger.debug("Ignored exception in %s", "_on_position_change_requested", exc_info=True)

    @staticmethod
    def _ensure_apartment():
        try:
            _winrt_ext.init_apartment(_winrt_ext.STA)
        except Exception:
            # Qt already initialized the GUI thread apartment (OleInitialize).
            pass
