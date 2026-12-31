import logging
from typing import Any, List, Optional

from .deduplicator import UnifiedTrack
from .tasks import BackgroundExecutor

logger = logging.getLogger(__name__)

# Lazily populated on first prepare_client() call so guest mode avoids importing
# yandex_music at startup while keeping module attributes patchable in tests.
Client = None
Request = None


class YandexBackend:
    def __init__(self, token: str = "", initialize: bool = True):
        self.token = token.strip()
        self.client: Any = None
        self.is_authorized = False
        self.last_error = ""
        self._closed = False
        self._feedback_executor = BackgroundExecutor(max_workers=1, thread_name_prefix="yandex-feedback")
        if initialize:
            self.initialize()

    @staticmethod
    def prepare_client(token):
        """Network-only phase. Call off-thread; it never changes the active account."""
        global Client, Request
        if Client is None:
            from yandex_music import Client as _Client
            Client = _Client
        if Request is None:
            from yandex_music.utils.request import Request as _Request
            Request = _Request

        token = token.strip()
        try:
            client = Client(token or None, request=Request(timeout=(4, 8)))
            if token:
                client.init()
            return client, bool(token), ""
        except Exception as error:
            # No tokens, credentials or authenticated request URLs in logs/UI.
            return Client(request=Request(timeout=(4, 8))), False, (
                f"Не удалось войти в Яндекс Музыку ({type(error).__name__}).")

    def apply_client(self, token, prepared):
        """Commit a prepared session on the GUI thread after its generation check."""
        if self._closed:
            return False
        self.token = token.strip()
        self.client, self.is_authorized, self.last_error = prepared
        return self.is_authorized

    def initialize(self):
        token = self.token
        prepared = self.prepare_client(token)
        if token != self.token or self._closed:
            return False
        return self.apply_client(token, prepared)

    def update_token(self, new_token: str):
        return self.apply_client(new_token, self.prepare_client(new_token))

    def account_login(self):
        account = getattr(getattr(self.client, "me", None), "account", None)
        return getattr(account, "login", "") or ""

    @staticmethod
    def unify_track(track, extra=None):
        cover_uri = getattr(track, "cover_uri", None) or getattr(track, "og_image", None)
        raw_title = (track.title or "Без названия").strip()
        version = (getattr(track, "version", None) or "").strip()
        if version and version.lower() not in raw_title.lower():
            display_title = f"{raw_title} ({version})"
        else:
            display_title = raw_title
        return UnifiedTrack(
            track_id=str(track.id),
            title=display_title,
            artist=", ".join(artist.name for artist in track.artists) if track.artists else "Неизвестный исполнитель",
            duration_sec=int((track.duration_ms or 0) / 1000),
            source="yandex",
            cover_url="https://" + cover_uri.replace("%%", "200x200") if cover_uri else "",
            available=getattr(track, "available", True),
            extra={"yandex_track": track, "raw_title": raw_title, "version": version, **(extra or {})},
        )

    def search_tracks(self, query: str, limit: int = 25, strict=False) -> List[UnifiedTrack]:
        client = self.client
        if not client or not query.strip() or self._closed:
            return []
        try:
            def _fetch(q: str) -> list:
                result = client.search(q, type_="track", page=0)
                tracks_obj = getattr(result, "tracks", None) if result else None
                items = list(getattr(tracks_obj, "results", None) or [])
                total = int(getattr(tracks_obj, "total", 0) or 0)
                if limit > len(items) and len(items) >= 20 and total > len(items):
                    try:
                        page1 = client.search(q, type_="track", page=1)
                        p1_items = list(getattr(getattr(page1, "tracks", None), "results", None) or [])
                        items.extend(p1_items)
                    except Exception:
                        logger.debug("Yandex search page 1 fetch failed", exc_info=True)
                return items

            items = _fetch(query)
            if not items:
                from .deduplicator import fix_keyboard_layout
                alt = fix_keyboard_layout(query)
                if alt:
                    items = _fetch(alt)
            return [self.unify_track(track) for track in items[:limit] if track]
        except Exception as error:
            if strict:
                raise
            logger.warning("Yandex search failed: %s", type(error).__name__)
            return []

    def get_liked_tracks(self, limit: Optional[int] = 100, strict=False) -> List[UnifiedTrack]:
        """Fetch likes in API batches; None keeps the complete saved collection."""
        client = self.client
        if not client or not self.is_authorized or self._closed:
            return []
        try:
            likes = client.users_likes_tracks()
            if not likes:
                return []
            ids = getattr(likes, "tracks_ids", None) or [
                getattr(track, "id", None) or getattr(track, "track_id", None)
                for track in (getattr(likes, "tracks", None) or [])]
            ids = [str(track_id) for track_id in ids if track_id][:limit]
            result = []
            for offset in range(0, len(ids), 50):
                if self._closed:
                    break
                tracks = client.tracks(ids[offset:offset + 50])
                result.extend(self.unify_track(track) for track in (tracks or []) if track)
            return result
        except Exception as error:
            if strict:
                raise
            logger.warning("Yandex likes failed: %s", type(error).__name__)
            return []

    @staticmethod
    def _send_like(client, track_id, liked):
        try:
            method = client.users_likes_tracks_add if liked else client.users_likes_tracks_remove
            return bool(method(track_id))
        except Exception as error:
            logger.warning("Yandex like sync failed: %s", type(error).__name__)
            return False

    def like_track(self, track_id: str) -> bool:
        return self._send_like(self.client, track_id, True) if self.client and self.is_authorized else False

    def unlike_track(self, track_id: str) -> bool:
        return self._send_like(self.client, track_id, False) if self.client and self.is_authorized else False

    def sync_like(self, track_id, liked):
        # Capture the account as well as the action: queued clicks must never be
        # sent to a different account after the user signs out or signs in again.
        if not self.client or not self.is_authorized or self._closed:
            return None
        return self._feedback_executor.submit(self._send_like, self.client, track_id, liked)

    def radio_feedback(self, track, event, listened_sec=0):
        station = track.extra.get("radio_station")
        client = self.client
        if not client or not station or not self.is_authorized or self._closed:
            return

        def send():
            try:
                kwargs = {"batch_id": track.extra.get("batch_id")}
                if event == "started":
                    client.rotor_station_feedback_track_started(station, track.track_id, **kwargs)
                elif event == "finished":
                    client.rotor_station_feedback_track_finished(station, track.track_id, listened_sec, **kwargs)
                elif event == "skip":
                    client.rotor_station_feedback_skip(station, track.track_id, listened_sec, **kwargs)
            except Exception:
                logger.debug("Ignored exception in %s", "send", exc_info=True)
        self._feedback_executor.submit(send)

    def get_stream_url(self, track: UnifiedTrack) -> Optional[str]:
        client = self.client
        if not client or self._closed:
            return None
        try:
            ym_track = track.extra.get("yandex_track")
            if not ym_track or getattr(ym_track, "client", None) is not client:
                found = client.tracks([track.track_id])
                ym_track = found[0] if found else None
            if not ym_track:
                return None
            infos = ym_track.get_download_info()
            if not infos:
                return None
            mp3 = [info for info in infos if info.codec == "mp3"]
            best = max(mp3, key=lambda info: info.bitrate_in_kbps or 0) if mp3 else infos[0]
            return best.direct_link or best.get_direct_link()
        except Exception as error:
            logger.warning("Yandex stream resolution failed: %s", type(error).__name__)
            return None

    def shutdown(self):
        self._closed = True
        self._feedback_executor.shutdown()
