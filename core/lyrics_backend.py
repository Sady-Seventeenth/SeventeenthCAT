import hashlib
import json
import logging
import re
from collections import OrderedDict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import List, Optional, Tuple
import requests

from core.deduplicator import UnifiedTrack, clean_string
from core.yandex_backend import YandexBackend
from core.config import CONFIG_DIR
from core.version import APP_VERSION

logger = logging.getLogger(__name__)

LYRICS_DIR = CONFIG_DIR / "lyrics"
LYRICS_DIR.mkdir(parents=True, exist_ok=True)

TIME_TAG_RE = re.compile(r"\[(\d{1,2}):(\d{2})(?:[.:](\d{1,3}))?\]")
META_TAG_RE = re.compile(r"^\[([a-zA-Z_-]+):.*\]$")


@dataclass
class LyricsLine:
    timestamp_ms: int
    text: str


@dataclass
class LyricsData:
    track_id: str
    title: str
    artist: str
    is_synced: bool
    lines: List[LyricsLine]
    plain_text: str
    source: str  # 'yandex' or 'lrclib'

    def to_dict(self) -> dict:
        return {
            "track_id": self.track_id,
            "title": self.title,
            "artist": self.artist,
            "is_synced": self.is_synced,
            "lines": [asdict(line) for line in self.lines],
            "plain_text": self.plain_text,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "LyricsData":
        lines = [LyricsLine(line["timestamp_ms"], line["text"]) for line in data.get("lines", [])]
        return cls(
            track_id=data.get("track_id", ""),
            title=data.get("title", ""),
            artist=data.get("artist", ""),
            is_synced=data.get("is_synced", False),
            lines=lines,
            plain_text=data.get("plain_text", ""),
            source=data.get("source", ""),
        )


def parse_lrc(lrc_text: str) -> Tuple[List[LyricsLine], str]:
    """
    Parses LRC formatted text with timestamps like [01:23.45].
    Returns (lines_list, plain_text).
    """
    if not lrc_text:
        return [], ""

    parsed_lines: List[LyricsLine] = []
    plain_lines: List[str] = []

    for raw in lrc_text.splitlines():
        line = raw.strip()
        if not line or META_TAG_RE.match(line):
            continue

        matches = list(TIME_TAG_RE.finditer(line))
        if not matches:
            plain_lines.append(line)
            continue

        clean_text = TIME_TAG_RE.sub("", line).strip()
        for m in matches:
            try:
                mins = int(m.group(1))
                secs = int(m.group(2))
                frac_str = m.group(3) or "0"
                frac = int(frac_str.ljust(3, "0")[:3])
                ms = mins * 60000 + secs * 1000 + frac
                parsed_lines.append(LyricsLine(timestamp_ms=ms, text=clean_text))
            except Exception:
                logger.debug("Ignored exception in %s", "parse_lrc", exc_info=True)

        if clean_text:
            plain_lines.append(clean_text)

    parsed_lines.sort(key=lambda x: x.timestamp_ms)
    plain_content = "\n".join(plain_lines)
    return parsed_lines, plain_content


class LyricsBackend:
    _instance: Optional["LyricsBackend"] = None

    @classmethod
    def get_instance(cls, proxy: Optional[str] = None) -> "LyricsBackend":
        if cls._instance is None:
            cls._instance = LyricsBackend(proxy or "")
        elif proxy is not None:
            cls._instance.set_proxy(proxy)
        return cls._instance

    def __init__(self, proxy: str = ""):
        import threading
        self.proxy = (proxy or "").strip()
        self._memory_cache = OrderedDict()
        self._cache_lock = threading.Lock()

    def set_proxy(self, proxy: Optional[str]):
        self.proxy = (proxy or "").strip()

    def _get_proxies_dict(self) -> Optional[dict]:
        if self.proxy:
            return {"http": self.proxy, "https": self.proxy}
        return None

    def _get_cache_path(self, track: UnifiedTrack) -> Path:
        key = f"{track.source}_{track.track_id}_{clean_string(track.artist)}_{clean_string(track.title)}"
        h = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return LYRICS_DIR / f"{h}.json"

    def get_lyrics(self, track: UnifiedTrack, ym_backend: Optional[YandexBackend] = None) -> Optional[LyricsData]:
        """
        Fetches lyrics for the given track.
        Order of precedence:
        1. Local disk/memory cache.
        2. Yandex Music API (if track is from Yandex or track_id is valid).
        3. LRCLIB API (open global lyrics repository with synced LRC).
        """
        if not track:
            return None

        # 1. Check disk cache key & LRU memory cache (unified key)
        cache_file = self._get_cache_path(track)
        cache_key = cache_file.stem
        with self._cache_lock:
            if cache_key in self._memory_cache:
                self._memory_cache.move_to_end(cache_key)
                return self._memory_cache[cache_key]

        # 2. Check disk cache
        if cache_file.exists():
            try:
                data = json.loads(cache_file.read_text(encoding="utf-8"))
                lyrics_obj = LyricsData.from_dict(data)
                with self._cache_lock:
                    if len(self._memory_cache) >= 256:
                        self._memory_cache.popitem(last=False)
                    self._memory_cache[cache_key] = lyrics_obj
                return lyrics_obj
            except Exception:
                logger.debug("Ignored exception in %s", "get_lyrics", exc_info=True)

        result: Optional[LyricsData] = None

        # 3. Try Yandex Music API if track is from Yandex
        if ym_backend and ym_backend.client:
            result = self._fetch_from_yandex(track, ym_backend)

        # 4. Fallback to LRCLIB (if no Yandex lyrics or SoundCloud track)
        if not result or (not result.lines and not result.plain_text):
            result = self._fetch_from_lrclib(track)

        # 5. Cache result if found
        if result and (result.lines or result.plain_text):
            with self._cache_lock:
                if len(self._memory_cache) >= 256:
                    self._memory_cache.popitem(last=False)
                self._memory_cache[cache_key] = result
            try:
                cache_file.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                logger.debug("Ignored exception in %s", "get_lyrics", exc_info=True)

        return result

    def _fetch_from_yandex(self, track: UnifiedTrack, ym_backend: YandexBackend) -> Optional[LyricsData]:
        client = ym_backend.client
        if not client:
            return None

        target_id = str(track.track_id or "") if track.source == "yandex" else ""
        if ":" in target_id:
            target_id = target_id.split(":")[0]

        # Check if track_id is numeric or if stored in extra
        if not target_id.isdigit():
            extra_t = track.extra.get("yandex_track")
            if extra_t and hasattr(extra_t, "id"):
                cand = str(extra_t.id)
                if ":" in cand:
                    cand = cand.split(":")[0]
                if cand.isdigit():
                    target_id = cand

        if not target_id.isdigit():
            # If not a Yandex numeric id, search Yandex for this track
            try:
                s = client.search(f"{track.artist} {track.title}", type_="track")
                if s and s.tracks and s.tracks.results:
                    cand_id = str(s.tracks.results[0].id)
                    if ":" in cand_id:
                        cand_id = cand_id.split(":")[0]
                    if cand_id.isdigit():
                        target_id = cand_id
            except Exception:
                logger.debug("Ignored exception in %s", "_fetch_from_yandex", exc_info=True)

        # If still not numeric, abort Yandex query to avoid API errors
        if not target_id.isdigit():
            return None

        # 1) Try synchronized LRC if client is authorized
        if ym_backend.is_authorized:
            try:
                lrc_res = client.tracks_lyrics(target_id, format_="LRC")
                if lrc_res and hasattr(lrc_res, "fetch_lyrics"):
                    raw_lrc = lrc_res.fetch_lyrics()
                    if raw_lrc:
                        lines, plain = parse_lrc(raw_lrc)
                        if lines:
                            return LyricsData(
                                track_id=track.track_id,
                                title=track.title,
                                artist=track.artist,
                                is_synced=True,
                                lines=lines,
                                plain_text=plain,
                                source="yandex",
                            )
            except Exception:
                logger.debug("Ignored exception in %s", "_fetch_from_yandex", exc_info=True)

            # Try TEXT format from tracks_lyrics
            try:
                text_res = client.tracks_lyrics(target_id, format_="TEXT")
                if text_res and hasattr(text_res, "fetch_lyrics"):
                    raw_text = text_res.fetch_lyrics()
                    if raw_text:
                        return LyricsData(
                            track_id=track.track_id,
                            title=track.title,
                            artist=track.artist,
                            is_synced=False,
                            lines=[],
                            plain_text=raw_text.strip(),
                            source="yandex",
                        )
            except Exception:
                logger.debug("Ignored exception in %s", "_fetch_from_yandex", exc_info=True)

        # 2) Try track_supplement (works even unauthenticated)
        try:
            supp = client.track_supplement(target_id)
            if supp and supp.lyrics:
                full_lyrics = getattr(supp.lyrics, "full_lyrics", None) or getattr(supp.lyrics, "lyrics", None)
                if full_lyrics:
                    lines, plain = parse_lrc(full_lyrics)
                    is_synced = len(lines) > 0
                    return LyricsData(
                        track_id=track.track_id,
                        title=track.title,
                        artist=track.artist,
                        is_synced=is_synced,
                        lines=lines,
                        plain_text=plain or full_lyrics.strip(),
                        source="yandex",
                    )
        except Exception:
            logger.debug("Ignored exception in %s", "_fetch_from_yandex", exc_info=True)

        return None

    def _fetch_from_lrclib(self, track: UnifiedTrack) -> Optional[LyricsData]:
        """Queries open global LRCLIB API for synced or plain lyrics."""
        clean_title = clean_string(track.title)
        clean_artist = clean_string(track.artist)
        if not clean_title:
            return None

        headers = {"User-Agent": f"SeventeenthCAT/{APP_VERSION}"}
        proxies = self._get_proxies_dict()

        # 1. Exact get query
        get_params = {
            "artist_name": clean_artist or track.artist,
            "track_name": clean_title or track.title,
        }
        if track.duration_sec > 0:
            get_params["duration"] = track.duration_sec

        try:
            resp = requests.get(
                "https://lrclib.net/api/get",
                params=get_params,
                headers=headers,
                proxies=proxies,
                timeout=6,
            )
            if resp.status_code == 200:
                data = resp.json()
                if data.get("instrumental") is True:
                    return LyricsData(
                        track_id=track.track_id,
                        title=track.title,
                        artist=track.artist,
                        is_synced=False,
                        lines=[],
                        plain_text="🎶 Инструментальная композиция (без слов)",
                        source="lrclib",
                    )

                synced = data.get("syncedLyrics")
                plain = data.get("plainLyrics")
                if synced:
                    lines, plain_parsed = parse_lrc(synced)
                    if lines:
                        return LyricsData(
                            track_id=track.track_id,
                            title=track.title,
                            artist=track.artist,
                            is_synced=True,
                            lines=lines,
                            plain_text=plain or plain_parsed,
                            source="lrclib",
                        )
                if plain:
                    return LyricsData(
                        track_id=track.track_id,
                        title=track.title,
                        artist=track.artist,
                        is_synced=False,
                        lines=[],
                        plain_text=plain.strip(),
                        source="lrclib",
                    )
        except Exception:
            logger.debug("Ignored exception in %s", "_fetch_from_lrclib", exc_info=True)

        # 2. Search fallback: prioritize syncedLyrics across candidate results
        try:
            search_query = f"{track.artist} {track.title}".strip()
            resp = requests.get(
                "https://lrclib.net/api/search",
                params={"q": search_query},
                headers=headers,
                proxies=proxies,
                timeout=6,
            )
            if resp.status_code == 200:
                items = resp.json()
                if isinstance(items, list) and items:
                    # Pass 1: find synced lyrics
                    for item in items[:5]:
                        synced = item.get("syncedLyrics")
                        if synced:
                            lines, plain_parsed = parse_lrc(synced)
                            if lines:
                                return LyricsData(
                                    track_id=track.track_id,
                                    title=track.title,
                                    artist=track.artist,
                                    is_synced=True,
                                    lines=lines,
                                    plain_text=item.get("plainLyrics") or plain_parsed,
                                    source="lrclib",
                                )

                    # Pass 2: fallback to plain lyrics or instrumental
                    for item in items[:5]:
                        if item.get("instrumental") is True:
                            return LyricsData(
                                track_id=track.track_id,
                                title=track.title,
                                artist=track.artist,
                                is_synced=False,
                                lines=[],
                                plain_text="🎶 Инструментальная композиция (без слов)",
                                source="lrclib",
                            )
                        plain = item.get("plainLyrics")
                        if plain:
                            return LyricsData(
                                track_id=track.track_id,
                                title=track.title,
                                artist=track.artist,
                                is_synced=False,
                                lines=[],
                                plain_text=plain.strip(),
                                source="lrclib",
                            )
        except Exception:
            logger.debug("Ignored exception in %s", "_fetch_from_lrclib", exc_info=True)

        return None
