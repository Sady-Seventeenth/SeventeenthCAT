"""Library Synchronization & Import Engine for Yandex Music and SoundCloud.

Matches liked tracks between services, avoids duplicate likes, links fallback streams,
and coordinates local and cloud-based library synchronization.
"""

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

from .deduplicator import is_duplicate_song, parse_sc_title, clean_string, normalize_song_title, UnifiedTrack

logger = logging.getLogger(__name__)


@dataclass
class SyncMatchItem:
    ym_track: UnifiedTrack
    sc_track: Optional[UnifiedTrack] = None
    status: str = "pending"  # "already_in_sc", "found", "not_found", "failed"
    reason: str = ""


@dataclass
class SyncResult:
    already_in_sc: List[Tuple[UnifiedTrack, UnifiedTrack]] = field(default_factory=list)
    matched_to_import: List[Tuple[UnifiedTrack, UnifiedTrack]] = field(default_factory=list)
    not_found: List[UnifiedTrack] = field(default_factory=list)
    total_processed: int = 0
    cancelled: bool = False


class SyncManager:
    """Coordinates track matching and library import between Yandex Music and SoundCloud."""

    def __init__(self, ym_backend=None, fb_backend=None, stats=None):
        self.ym_backend = ym_backend
        self.fb_backend = fb_backend
        from .stats_manager import StatsManager
        self.stats = stats or StatsManager.get_instance()

    def is_song_matching(self, ym: UnifiedTrack, sc: UnifiedTrack) -> bool:
        """Determines if a Yandex track and a SoundCloud track represent the same song."""
        if not ym or not sc:
            return False

        # Direct duplicate check
        if is_duplicate_song(ym.title, ym.duration_sec, sc.title, sc.duration_sec, ym.artist, sc.artist):
            return True

        # Check with parsed SoundCloud title / artist (e.g. "Artist - Title")
        p_art, p_title = parse_sc_title(sc.title, sc.artist)
        if is_duplicate_song(ym.title, ym.duration_sec, p_title, sc.duration_sec, ym.artist, p_art):
            return True

        # Inverted title check (e.g. uploader put "Title - Artist" instead of "Artist - Title")
        c_ym_art = clean_string(ym.artist)
        c_ym_title = normalize_song_title(ym.title)
        c_sc_art = clean_string(p_art)
        c_sc_title = normalize_song_title(p_title)
        raw_sc_art = clean_string(sc.artist)
        raw_sc_title = normalize_song_title(sc.title)

        dur_diff = abs(ym.duration_sec - sc.duration_sec) if (ym.duration_sec > 0 and sc.duration_sec > 0) else 0

        # Check if artist is in title and title is in artist
        if dur_diff <= 35:
            if (c_ym_art and c_ym_art in c_sc_title) and (c_ym_title and (c_ym_title in c_sc_art or c_ym_title in raw_sc_art)):
                return True
            if (c_ym_art and (c_ym_art in raw_sc_title or c_ym_art in raw_sc_art)) and (c_ym_title and c_ym_title in c_sc_title):
                return True

        return False

    def scan_and_match(
        self,
        ym_tracks: List[UnifiedTrack],
        sc_tracks: List[UnifiedTrack],
        progress_cb: Optional[Callable[[int, int, SyncMatchItem], None]] = None,
        cancel_event=None,
    ) -> SyncResult:
        """
        Scans Yandex Music tracks against SoundCloud.
        1. Identifies tracks already present in user's SoundCloud library (no-op, keep both).
        2. Searches SoundCloud for missing tracks and finds the best match.
        """
        result = SyncResult(total_processed=len(ym_tracks))
        if not ym_tracks:
            return result

        # Step 1: Filter tracks already in user's existing SoundCloud library
        missing_ym: List[UnifiedTrack] = []
        rust_matches = None
        if ym_tracks and sc_tracks:
            try:
                import cat_audio_core
                if hasattr(cat_audio_core, "match_track_pairs"):
                    queries = [
                        (ym.title or "", ym.artist or "", int(ym.duration_sec or 0))
                        for ym in ym_tracks
                    ]
                    targets = []
                    for sc in sc_tracks:
                        p_art, p_title = parse_sc_title(sc.title, sc.artist)
                        targets.append((
                            sc.title or "", sc.artist or "",
                            p_title or "", p_art or "",
                            int(sc.duration_sec or 0),
                        ))
                    rust_matches = cat_audio_core.match_track_pairs(queries, targets, True)
            except Exception:
                rust_matches = None

        for idx, ym in enumerate(ym_tracks):
            matched_existing = None
            if rust_matches is not None:
                m_idx = rust_matches[idx]
                if m_idx is not None:
                    matched_existing = sc_tracks[m_idx]
            else:
                for sc in sc_tracks:
                    if self.is_song_matching(ym, sc):
                        matched_existing = sc
                        break

            if matched_existing:
                result.already_in_sc.append((ym, matched_existing))
            else:
                missing_ym.append(ym)

        # Emit initial progress for already matched tracks
        processed_count = 0
        total_tracks = len(ym_tracks)

        for ym, sc in result.already_in_sc:
            processed_count += 1
            if progress_cb:
                item = SyncMatchItem(ym_track=ym, sc_track=sc, status="already_in_sc", reason="Уже есть в SoundCloud")
                progress_cb(processed_count, total_tracks, item)

        # Step 2: Search SoundCloud for missing tracks
        if not self.fb_backend:
            # Cannot search without SoundCloud backend
            for ym in missing_ym:
                processed_count += 1
                result.not_found.append(ym)
                if progress_cb:
                    item = SyncMatchItem(ym_track=ym, status="not_found", reason="SoundCloud не подключён")
                    progress_cb(processed_count, total_tracks, item)
            return result

        for ym in missing_ym:
            if cancel_event and cancel_event.is_set():
                result.cancelled = True
                break

            processed_count += 1
            query = f"{ym.artist} - {ym.title}".strip()
            candidates = []
            try:
                candidates = self.fb_backend.search_tracks(query, limit=8)
            except Exception as e:
                logger.warning("SoundCloud search failed for '%s': %s", query, e)

            best_candidate = None
            for cand in candidates:
                if self.is_song_matching(ym, cand):
                    best_candidate = cand
                    break

            if best_candidate:
                result.matched_to_import.append((ym, best_candidate))
                if progress_cb:
                    item = SyncMatchItem(ym_track=ym, sc_track=best_candidate, status="found", reason="Найден аналог в SoundCloud")
                    progress_cb(processed_count, total_tracks, item)
            else:
                result.not_found.append(ym)
                if progress_cb:
                    item = SyncMatchItem(ym_track=ym, status="not_found", reason="Трек не найден на SoundCloud")
                    progress_cb(processed_count, total_tracks, item)

            # Polite delay to prevent rate limits
            time.sleep(0.18)

        return result

    def apply_local_import(self, sync_result: SyncResult) -> int:
        """
        Applies synchronization results to the local player library:
        1. Links SoundCloud fallback stream URLs on Yandex tracks.
        2. Inserts matched SoundCloud tracks into local favorites so they appear in the player.
        """
        fallback_updates = []
        # 1. Update fallback streams for tracks that were already in SC
        for ym, sc in sync_result.already_in_sc:
            stream = sc.stream_url or getattr(ym, "fallback_stream_url", "")
            if not stream and sc.track_id:
                stream = f"https://api-v2.soundcloud.com/tracks/{sc.track_id}"
            if stream:
                fallback_updates.append((stream, "SoundCloud", str(ym.track_id), str(ym.source or "yandex")))

        # 2. Add newly matched SC tracks to local favorites and link fallback
        sc_tracks_to_add = []
        for ym, sc in sync_result.matched_to_import:
            stream = sc.stream_url or f"https://api-v2.soundcloud.com/tracks/{sc.track_id}"
            sc_tracks_to_add.append(sc)
            if stream:
                fallback_updates.append((stream, "SoundCloud", str(ym.track_id), str(ym.source or "yandex")))

        if fallback_updates:
            if hasattr(self.stats, "set_fallback_streams"):
                self.stats.set_fallback_streams(fallback_updates)
            else:
                with self.stats._connection() as conn:
                    for stream, src_name, tid, src in fallback_updates:
                        conn.execute("""
                            UPDATE local_favorites
                            SET fallback_stream_url = ?, fallback_source = ?
                            WHERE track_id = ? AND source = ?
                        """, (stream, src_name, tid, src))
                    conn.commit()

        added_count = 0
        if sc_tracks_to_add:
            added_count = self.stats.add_imported_sc_tracks(sc_tracks_to_add)

        return added_count
