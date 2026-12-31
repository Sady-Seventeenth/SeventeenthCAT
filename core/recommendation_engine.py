import inspect
import re
import random
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Tuple, Dict, Optional

from .deduplicator import UnifiedTrack, deduplicate_and_merge, is_track_censored, is_duplicate_song, is_duplicate_track, arrange_with_artist_spacing, normalize_song_title, GENERIC_SHORT_TITLES
from .stats_manager import StatsManager

logger = logging.getLogger(__name__)

# Non-Latin and non-Cyrillic scripts to filter out foreign viral junk
FOREIGN_SCRIPT_REGEX = re.compile(
    r'[\u4e00-\u9fff'  # CJK
    r'\u3040-\u30ff'  # Japanese Hiragana/Katakana
    r'\u0600-\u06ff'  # Arabic
    r'\u0e00-\u0e7f'  # Thai
    r'\u0900-\u097f'  # Devanagari
    r'\u1100-\u11ff'  # Hangul
    r']'
)
CYRILLIC_REGEX = re.compile(r'[\u0400-\u04ff]')

VIRAL_JUNK_REGEX = re.compile(
    r'\b(?:vinahouse|viet\s*mix|vietmix|remix\s*tik\s*tok|tik\s*tok\s*remix|trend\s*tik\s*tok|bounc(?:e|y)\s*remix|dj\s*tik\s*tok|bass\s*boosted|mashup\s*tik\s*tok)\b',
    re.IGNORECASE
)


def matches_language_preference(track: UnifiedTrack, language: str = "any") -> bool:
    if not track or language == "any":
        return True
    text = f"{track.title or ''} {track.artist or ''}"
    has_cyrillic = bool(CYRILLIC_REGEX.search(text))
    if language == "russian":
        return has_cyrillic
    elif language == "not-russian":
        return not has_cyrillic
    return True


def is_clean_for_user(track: UnifiedTrack, allow_foreign_scripts: bool = False, language: str = "any") -> bool:
    if not track:
        return False
    title = track.title or ""
    artist = track.artist or ""
    if not allow_foreign_scripts:
        if FOREIGN_SCRIPT_REGEX.search(title) or FOREIGN_SCRIPT_REGEX.search(artist):
            return False
    if VIRAL_JUNK_REGEX.search(title):
        return False
    if not matches_language_preference(track, language):
        return False
    return True


MOOD_TAGS_SC = {
    "fun": ["upbeat funk", "indie pop", "synthpop", "groove"],
    "active": ["rock", "metal", "phonk", "drum and bass", "synthwave", "alternative rock"],
    "calm": ["ambient", "lo-fi chill", "acoustic relax", "downtempo", "piano ambient", "indie folk"],
    "sad": ["sad indie", "melancholy", "slowed reverb", "acoustic sad", "post-rock"],
    "all": ["alternative", "indie rock", "post-punk", "lo-fi", "indie"],
}


class HybridRecommendationEngine:
    """
    Multi-source recommendation engine blending Yandex Music and SoundCloud.
    Supports user preferences, diversity modes, mood tags, seed tracks,
    artist spacing / anti-clustering, and cross-batch deduplication.
    """
    def __init__(self, yandex_backend=None, fallback_backend=None, stats_manager=None):
        self.ym_backend = yandex_backend
        self.fb_backend = fallback_backend
        self.stats = stats_manager or StatsManager.get_instance()

    def _sc_search(self, query: str, limit: int) -> List[UnifiedTrack]:
        """Run SoundCloud search without blocking wave generation on yt-dlp fallback."""
        if not self.fb_backend:
            return []
        fn = self.fb_backend.search_tracks
        try:
            params = inspect.signature(fn).parameters
            if "allow_ytdlp" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            ):
                return fn(query, limit=limit, allow_ytdlp=False)
        except (TypeError, ValueError):
            pass
        return fn(query, limit=limit)

    def _sc_uncensored(self, artist: str, title: str) -> Optional[UnifiedTrack]:
        if not self.fb_backend:
            return None
        fn = self.fb_backend.search_uncensored_alternative
        try:
            params = inspect.signature(fn).parameters
            if "allow_ytdlp" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            ):
                return fn(artist, title, allow_ytdlp=False)
        except (TypeError, ValueError):
            pass
        return fn(artist, title)

    @staticmethod
    def _track_key(track: UnifiedTrack) -> Tuple[str, str]:
        return (str(getattr(track, "source", "") or ""), str(track.track_id))

    @classmethod
    def _is_excluded(cls, track: UnifiedTrack, exclude_set: set) -> bool:
        tid = str(track.track_id)
        return cls._track_key(track) in exclude_set or tid in exclude_set

    def fetch_batch(self, preset: dict, session: dict = None, exclude_ids: set = None, limit: int = 15) -> Tuple[List[UnifiedTrack], dict]:
        session = dict(session or {})
        for list_key in ("used_seeds", "seen_signatures", "last_artists"):
            if isinstance(session.get(list_key), list):
                session[list_key] = list(session[list_key])
        exclude = set()
        for item in (exclude_ids or ()):
            if isinstance(item, tuple) and len(item) == 2:
                exclude.add((str(item[0] or ""), str(item[1])))
            else:
                exclude.add(str(item))
        seen_ids = set(exclude)

        # If session already has an active preset (during refills), inherit unless explicit
        if "preset" in session and not preset:
            preset = session["preset"]
        else:
            session["preset"] = preset

        mood = preset.get("mood", "all")
        diversity = preset.get("diversity", "default")
        language = preset.get("language", "any")
        seed_likes = bool(preset.get("seed_likes", True))

        source_balance = int(preset.get("source_balance", 50))
        is_ym_auth = bool(self.ym_backend and getattr(self.ym_backend, "is_authorized", False) and getattr(self.ym_backend, "client", None))
        if not is_ym_auth:
            source_balance = 100

        # Load recent history to prevent recommending tracks the user just heard
        try:
            recent_history = self.stats.get_recent_tracks(limit=30)
        except Exception:
            recent_history = []

        # 1. Determine seed.  When the Yandex half is requested, prefer a
        # Yandex favorite so the radio station is a real Yandex track id.
        seed = self._select_seed(
            seed_likes, session, mood,
            prefer_source="yandex" if source_balance < 100 else None,
        )
        if seed:
            session["last_seed_id"] = str(seed.track_id)
            session["last_seed_source"] = seed.source

        # 2. Calculate targets
        sc_ratio = source_balance / 100.0
        target_sc = int(round(limit * sc_ratio))
        target_ym = limit - target_sc

        sc_candidates: List[UnifiedTrack] = []
        ym_candidates: List[UnifiedTrack] = []

        need_sc = bool(self.fb_backend and (target_sc > 0 or not is_ym_auth))
        need_ym = bool(target_ym > 0 and is_ym_auth)
        sc_count = max(target_sc + 5, limit + 4) if limit < 15 else max(target_sc + 12, 18)
        ym_count = max(target_ym + 4, limit + 3) if limit < 15 else max(target_ym + 10, 15)

        # 3 & 4. Gather SoundCloud and Yandex candidates in parallel
        if need_sc and need_ym:
            with ThreadPoolExecutor(max_workers=2, thread_name_prefix="wave-src") as pool:
                sc_fut = pool.submit(
                    self._fetch_sc_candidates,
                    seed, preset, sc_count, seen_ids, session, recent_history,
                )
                ym_fut = pool.submit(
                    self._fetch_ym_candidates,
                    seed, preset, ym_count, seen_ids, session,
                )
                sc_candidates = sc_fut.result()
                ym_candidates = ym_fut.result()
        elif need_sc:
            sc_candidates = self._fetch_sc_candidates(
                seed, preset, count=sc_count,
                exclude=seen_ids, session=session, recent_history=recent_history
            )
        elif need_ym:
            ym_candidates = self._fetch_ym_candidates(
                seed, preset, count=ym_count, exclude=seen_ids, session=session
            )

        # 5. Verify Yandex tracks for censorship / restrictions and substitute with SoundCloud originals
        if ym_candidates and self.fb_backend:
            censored_indices = [idx for idx, tr in enumerate(ym_candidates) if is_track_censored(tr)]
            if len(censored_indices) == 1:
                idx = censored_indices[0]
                try:
                    uncensored = self._sc_uncensored(ym_candidates[idx].artist, ym_candidates[idx].title)
                except Exception:
                    uncensored = None
                if uncensored and not self._is_excluded(uncensored, seen_ids):
                    uncensored.extra["uncensored_from_soundcloud"] = True
                    ym_candidates[idx] = uncensored
            elif len(censored_indices) > 1:
                with ThreadPoolExecutor(max_workers=4, thread_name_prefix="wave-uncensor") as pool:
                    fut_map = {
                        pool.submit(self._sc_uncensored, ym_candidates[idx].artist, ym_candidates[idx].title): idx
                        for idx in censored_indices
                    }
                    for fut in as_completed(fut_map):
                        idx = fut_map[fut]
                        try:
                            uncensored = fut.result()
                        except Exception:
                            uncensored = None
                        if uncensored and not self._is_excluded(uncensored, seen_ids):
                            uncensored.extra["uncensored_from_soundcloud"] = True
                            ym_candidates[idx] = uncensored

        # 6. Deduplicate across sources and within the candidates
        merged = deduplicate_and_merge(ym_candidates, sc_candidates)

        # Filter out any track already in session seen signatures or recent history
        seen_signatures = session.get("seen_signatures", [])
        verified_tracks: List[UnifiedTrack] = []
        batch_seen_titles = set()
        for t in merged:
            if self._is_excluded(t, seen_ids):
                continue
            norm_title = normalize_song_title(t.title)
            if norm_title not in GENERIC_SHORT_TITLES and norm_title in batch_seen_titles:
                continue
            is_dup = False
            for sig in seen_signatures:
                # sig is (title, dur, artist)
                if is_duplicate_song(t.title, t.duration_sec, sig[0], sig[1], t.artist, sig[2]):
                    is_dup = True
                    break
            if not is_dup:
                for hist in recent_history:
                    if is_duplicate_song(t.title, t.duration_sec, hist.title, hist.duration_sec, t.artist, hist.artist):
                        is_dup = True
                        break
            if not is_dup:
                batch_seen_titles.add(norm_title)
                verified_tracks.append(t)

        filtered_ym = [t for t in verified_tracks if t.source == "yandex"]
        filtered_sc = [t for t in verified_tracks if t.source == "soundcloud"]

        # 7. Apply diversity scoring
        filtered_ym = self._rank_by_diversity(filtered_ym, diversity)
        filtered_sc = self._rank_by_diversity(filtered_sc, diversity)

        # 8. Blend tracks and apply artist spacing (anti-clustering)
        last_artists = session.get("last_artists", [])
        result_tracks = self._blend_tracks(filtered_ym, filtered_sc, target_ym, target_sc, limit, last_artists=last_artists)

        # For initial batch seeded from liked track, ensure seed is included first (if appropriate)
        if "station" in session and seed and seed_likes and not session.get("started"):
            session["started"] = True
            if (
                not self._is_excluded(seed, seen_ids)
                and not is_track_censored(seed)
                and is_clean_for_user(seed, language=language)
                and not any(self._track_key(t) == self._track_key(seed) for t in result_tracks)
            ):
                seed.extra["radio_station"] = session["station"]
                result_tracks.insert(0, seed)
                if limit is not None and limit >= 0:
                    result_tracks = result_tracks[:limit]

        # Fallback guarantee: if result is empty, generate tracks from user top artists or safe mood
        if not result_tracks and self.fb_backend:
            fallback_tracks = []
            try:
                top_arts = self.stats.get_top_artists(limit=5)
                arts = [a.get("artist") for a in top_arts if a.get("artist")]
                if language != "any":
                    arts = [a for a in arts if matches_language_preference(UnifiedTrack("", "", a, 0, ""), language)]
                if arts:
                    fallback_tracks = self._sc_search(random.choice(arts), limit=limit)
            except Exception:
                logger.debug("Ignored exception in %s", "fetch_batch", exc_info=True)
            if not fallback_tracks:
                tags = MOOD_TAGS_SC.get(mood, MOOD_TAGS_SC["all"])
                fallback_tracks = self._sc_search(random.choice(tags), limit=limit)
            result_tracks = [
                t for t in fallback_tracks
                if not self._is_excluded(t, seen_ids) and is_clean_for_user(t, language=language)
            ][:limit]
            result_tracks = arrange_with_artist_spacing(result_tracks, last_artists=last_artists, min_distance=3)

        # 9. Report the real source split.  Silent backfilling is exactly what
        # made a broken 50/50 look like "SoundCloud only".
        ym_actual = sum(1 for t in result_tracks if t.source == "yandex")
        sc_actual = sum(1 for t in result_tracks if t.source == "soundcloud")
        report = {
            "target_ym": target_ym,
            "target_sc": target_sc,
            "actual_ym": ym_actual,
            "actual_sc": sc_actual,
            "ym_candidates": len(filtered_ym),
            "sc_candidates": len(filtered_sc),
            "ym_deficit": max(0, target_ym - ym_actual),
            "sc_deficit": max(0, target_sc - sc_actual),
        }
        session["source_report"] = report
        logger.info("Wave batch: %d tracks — Yandex %d/%d, SoundCloud %d/%d",
                    len(result_tracks), ym_actual, target_ym, sc_actual, target_sc)
        if report["ym_deficit"] and report["sc_deficit"]:
            logger.warning("Wave source deficit: Yandex %d/%d, SoundCloud %d/%d; "
                           "filled from the other source",
                           ym_actual, target_ym, sc_actual, target_sc)
        elif report["ym_deficit"]:
            logger.warning("Wave source deficit: Yandex %d/%d (missing %d), "
                           "filled with SoundCloud",
                           ym_actual, target_ym, report["ym_deficit"])
        elif report["sc_deficit"]:
            logger.warning("Wave source deficit: SoundCloud %d/%d (missing %d), "
                           "filled with Yandex",
                           sc_actual, target_sc, report["sc_deficit"])

        # Record seen tracks, signatures, and recent artists into session
        new_signatures = list(seen_signatures)
        for t in result_tracks:
            seen_ids.add(self._track_key(t))
            new_signatures.append((t.title, t.duration_sec, t.artist))
        session["seen_signatures"] = new_signatures[-100:]
        session["last_artists"] = [t.artist for t in result_tracks[-4:]] if result_tracks else last_artists

        return result_tracks, session

    def _select_seed(self, seed_likes: bool, session: dict, mood: str = "all",
                     prefer_source: Optional[str] = None) -> Optional[UnifiedTrack]:
        used_seeds = set(session.get("used_seeds", []))
        if seed_likes:
            try:
                favs = self.stats.get_local_favorites()
                if favs:
                    pool = favs
                    if prefer_source:
                        preferred = [t for t in favs if t.source == prefer_source]
                        if preferred:
                            pool = preferred
                    available_favs = [t for t in pool if str(t.track_id) not in used_seeds]
                    if not available_favs:
                        available_favs = pool
                        session["used_seeds"] = []
                    if mood != "all":
                        tags = MOOD_TAGS_SC.get(mood, [])
                        matched = [t for t in available_favs if any(k in t.title.lower() or k in t.artist.lower() for k in tags)]
                        if matched:
                            chosen = random.choice(matched)
                            session.setdefault("used_seeds", []).append(str(chosen.track_id))
                            return chosen
                    chosen = random.choice(available_favs[:50])
                    session.setdefault("used_seeds", []).append(str(chosen.track_id))
                    return chosen
            except Exception:
                logger.debug("Ignored exception in %s", "_select_seed", exc_info=True)
            if self.ym_backend and self.ym_backend.is_authorized:
                try:
                    liked = self.ym_backend.get_liked_tracks(limit=50)
                    if liked:
                        available_liked = [t for t in liked if str(t.track_id) not in used_seeds] or liked
                        chosen = random.choice(available_liked)
                        session.setdefault("used_seeds", []).append(str(chosen.track_id))
                        return chosen
                except Exception:
                    logger.debug("Ignored exception in %s", "_select_seed", exc_info=True)
        try:
            recents = self.stats.get_recent_tracks(limit=15)
            if recents:
                available_recents = [t for t in recents if str(t.track_id) not in used_seeds] or recents
                chosen = random.choice(available_recents)
                session.setdefault("used_seeds", []).append(str(chosen.track_id))
                return chosen
        except Exception:
            logger.debug("Ignored exception in %s", "_select_seed", exc_info=True)
        return None

    def _fetch_sc_candidates(self, seed: Optional[UnifiedTrack], preset: dict, count: int,
                             exclude: set, session: dict, recent_history: List[UnifiedTrack]) -> List[UnifiedTrack]:
        candidates: List[UnifiedTrack] = []
        if not self.fb_backend:
            return candidates

        mood = preset.get("mood", "all")
        language = preset.get("language", "any")
        tags = list(MOOD_TAGS_SC.get(mood, MOOD_TAGS_SC["all"]))
        random.shuffle(tags)

        # Build a diverse set of seed tracks from user favorites so one artist never dominates
        fav_seeds: List[UnifiedTrack] = []
        if seed:
            fav_seeds.append(seed)
        try:
            favs = self.stats.get_local_favorites()
            if favs:
                # Add up to 3 random different artists from favorites
                other_favs = [t for t in favs if not seed or t.artist.lower() != seed.artist.lower()]
                random.shuffle(other_favs)
                fav_seeds.extend(other_favs[:4])
        except Exception:
            logger.debug("Ignored exception in %s", "_fetch_sc_candidates", exc_info=True)

        seen_signatures = session.get("seen_signatures", [])
        seen_titles = {normalize_song_title(sig[0]) for sig in seen_signatures if sig and sig[0]}
        for hist in recent_history:
            seen_titles.add(normalize_song_title(hist.title))
        last_session_artists = [a.strip().lower() for a in session.get("last_artists", []) if a]
        artist_counts: Dict[str, int] = {}
        # Maximum tracks per artist: 1 if count <= 12, max 2 if larger batch
        max_per_artist = 2 if count > 12 else 1

        def can_add(track: UnifiedTrack) -> bool:
            if not is_clean_for_user(track, language=language):
                return False
            if self._is_excluded(track, exclude) or any(self._track_key(c) == self._track_key(track) for c in candidates):
                return False

            norm_title = normalize_song_title(track.title)
            if norm_title not in GENERIC_SHORT_TITLES and norm_title in seen_titles:
                return False

            # Anti-clustering / max tracks per artist constraint
            art = track.artist.strip().lower()
            if artist_counts.get(art, 0) >= max_per_artist:
                return False
            if art in last_session_artists[-2:]:
                return False

            # Duplicate track check against current candidates in batch
            for c in candidates:
                if is_duplicate_track(track, c):
                    return False

            # Duplicate track check against wave session history
            for sig in seen_signatures:
                if is_duplicate_song(track.title, track.duration_sec, sig[0], sig[1], track.artist, sig[2]):
                    return False

            # Duplicate track check against recent playback history
            for hist in recent_history:
                if is_duplicate_song(track.title, track.duration_sec, hist.title, hist.duration_sec, track.artist, hist.artist):
                    return False

            return True

        def add_track(track: UnifiedTrack):
            candidates.append(track)
            norm_title = normalize_song_title(track.title)
            seen_titles.add(norm_title)
            art = track.artist.strip().lower()
            artist_counts[art] = artist_counts.get(art, 0) + 1

        def _consume_tracks(tracks_list):
            for tr in tracks_list or ():
                if len(candidates) >= count:
                    break
                if can_add(tr):
                    add_track(tr)

        def _fetch_seed_related(seed_item: UnifiedTrack) -> List[UnifiedTrack]:
            if seed_item.source == "soundcloud":
                return self.fb_backend.get_related_tracks(seed_item.track_id, limit=8)
            if seed_item.source == "yandex" and seed_item.artist and seed_item.title:
                q = f"{seed_item.artist} {seed_item.title}"
                sc_matches = self._sc_search(q, limit=4)
                for sc_cand in sc_matches:
                    if is_duplicate_song(
                        seed_item.title, seed_item.duration_sec,
                        sc_cand.title, sc_cand.duration_sec,
                        seed_item.artist, sc_cand.artist,
                    ):
                        return self.fb_backend.get_related_tracks(sc_cand.track_id, limit=8)
            return []

        def _fetch_seed_search(seed_item: UnifiedTrack) -> List[UnifiedTrack]:
            if not seed_item.artist:
                return []
            query = f"{seed_item.artist} {random.choice(tags)}" if mood != "all" else seed_item.artist
            return self._sc_search(query, limit=5)

        # 1 & 2. Fetch related tracks and artist/mood searches for seeds in parallel
        if fav_seeds:
            pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="wave-sc-seed")
            try:
                related_futures = [pool.submit(_fetch_seed_related, s) for s in fav_seeds]
                search_futures = [pool.submit(_fetch_seed_search, s) for s in fav_seeds]
                for fut in as_completed(related_futures):
                    if len(candidates) >= count:
                        break
                    try:
                        _consume_tracks(fut.result())
                    except Exception:
                        logger.debug("Ignored exception in %s", "add_track", exc_info=True)
                if len(candidates) < count:
                    for fut in as_completed(search_futures):
                        if len(candidates) >= count:
                            break
                        try:
                            _consume_tracks(fut.result())
                        except Exception:
                            logger.debug("Ignored exception in %s", "add_track", exc_info=True)
            finally:
                pool.shutdown(wait=False, cancel_futures=True)

        # 3. Fill candidate slots by querying user's top/favorite artists from stats.db in parallel chunks
        if len(candidates) < count:
            try:
                top_artists = self.stats.get_top_artists(limit=25)
                artist_names = [a.get("artist") for a in top_artists if a.get("artist")]
                favs = self.stats.get_local_favorites()
                for f in favs:
                    if f.artist and f.artist not in artist_names:
                        artist_names.append(f.artist)
                if language != "any":
                    artist_names = [a for a in artist_names if matches_language_preference(UnifiedTrack("", "", a, 0, ""), language)]
                random.shuffle(artist_names)
                artist_names = artist_names[:12]

                if artist_names:
                    pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="wave-sc-art")
                    try:
                        for start in range(0, len(artist_names), 4):
                            if len(candidates) >= count:
                                break
                            chunk = artist_names[start:start + 4]
                            futs = [pool.submit(self._sc_search, art_name, 5) for art_name in chunk]
                            for fut in as_completed(futs):
                                if len(candidates) >= count:
                                    break
                                try:
                                    _consume_tracks(fut.result())
                                except Exception:
                                    logger.debug("Ignored exception in %s", "add_track", exc_info=True)
                    finally:
                        pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                logger.debug("Ignored exception in %s", "add_track", exc_info=True)

        # 4. Fallback only if user has no listening history/favorites at all
        if len(candidates) < count and not fav_seeds:
            pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="wave-sc-tag")
            try:
                futs = [pool.submit(self._sc_search, tag, 8) for tag in tags[:4]]
                for fut in as_completed(futs):
                    if len(candidates) >= count:
                        break
                    try:
                        _consume_tracks(fut.result())
                    except Exception:
                        logger.debug("Ignored exception in %s", "add_track", exc_info=True)
            finally:
                pool.shutdown(wait=False, cancel_futures=True)

        return candidates[:count]

    # Yandex returns only a handful of rotor tracks per call.  A 50/50 batch
    # needs ~7, so a single request can never satisfy it.
    ROTOR_MAX_PAGES = 4

    @staticmethod
    def _initial_ym_station(seed: Optional[UnifiedTrack], preset: dict, diversity: str) -> str:
        # A SoundCloud id is not a valid Yandex track id.  Only a real Yandex
        # seed may drive a "track:<id>" radio; everything else uses the
        # account's personal wave.
        if (seed and seed.source == "yandex" and preset.get("seed_likes", True)
                and diversity != "discover"):
            return f"track:{seed.track_id}"
        return "user:onyourwave"

    @staticmethod
    def _configure_ym_station(client, station, mood, diversity, language, session):
        attempts = [station]
        if station != "user:onyourwave":
            attempts.append("user:onyourwave")
        for attempt in attempts:
            try:
                client.rotor_station_settings2(
                    attempt, mood_energy=mood, diversity=diversity, language=language)
            except Exception as error:
                # Never swallow this: a rejected station used to leave the
                # whole batch without Yandex tracks, silently.
                logger.warning("Yandex rotor station %s setup failed: %s: %s",
                               attempt, type(error).__name__, error)
                continue
            try:
                client.rotor_station_feedback_radio_started(attempt, from_="SeventeenthCAT")
            except Exception as error:
                logger.debug("Yandex radio_started feedback failed for %s: %s", attempt, error)
            if attempt != station:
                logger.warning("Yandex rotor fell back to %s (requested %s)", attempt, station)
            session["station"] = attempt
            return attempt
        # Settings were rejected everywhere; the personal station is still the
        # safest choice for rotor_station_tracks.
        session["station"] = "user:onyourwave"
        return "user:onyourwave"

    def _fetch_ym_candidates(self, seed: Optional[UnifiedTrack], preset: dict, count: int, exclude: set, session: dict) -> List[UnifiedTrack]:
        candidates: List[UnifiedTrack] = []
        if not self.ym_backend or not self.ym_backend.client or not self.ym_backend.is_authorized:
            return candidates

        client = self.ym_backend.client
        mood = preset.get("mood", "all")
        diversity = preset.get("diversity", "default")
        language = preset.get("language", "any")

        station = session.get("station")
        if not station:
            station = self._initial_ym_station(seed, preset, diversity)
            station = self._configure_ym_station(
                client, station, mood, diversity, language, session)
        station = str(station)

        # Primary Yandex Rotor Station, paged until the requested count is met.
        seen = set()
        for item in exclude:
            if isinstance(item, tuple) and len(item) == 2:
                if item[0] in ("yandex", ""):
                    seen.add(str(item[1]))
            else:
                seen.add(str(item))
        queue = session.get("last_id")
        pages = 0
        try:
            while len(candidates) < count and pages < self.ROTOR_MAX_PAGES:
                radio = client.rotor_station_tracks(station, queue=queue)
                pages += 1
                if not radio or not getattr(radio, "sequence", None):
                    logger.info("Yandex rotor: station %s returned no tracks (page %d)",
                                station, pages)
                    break
                previous_queue = queue
                added = 0
                batch_id = getattr(radio, "batch_id", None)
                for item in radio.sequence:
                    raw = getattr(item, "track", None)
                    if not raw:
                        continue
                    track_id = str(getattr(raw, "id", ""))
                    if not track_id or track_id in seen:
                        continue
                    seen.add(track_id)
                    candidates.append(
                        self.ym_backend.unify_track(
                            raw,
                            extra={"radio_station": station, "batch_id": batch_id},
                        )
                    )
                    added += 1
                    if len(candidates) >= count:
                        break
                last = next((getattr(item, "track", None) for item in reversed(radio.sequence)
                             if getattr(item, "track", None) is not None), None)
                if last is not None and getattr(last, "id", None) is not None:
                    session["last_id"] = str(last.id)
                if session.get("last_id") == previous_queue:
                    break
                queue = session.get("last_id")
        except Exception as error:
            logger.warning("Yandex rotor failed for station %s: %s: %s",
                           station, type(error).__name__, error)

        # Similar tracks only exist for real Yandex ids.
        if len(candidates) < count and seed and seed.source == "yandex":
            try:
                similar = client.tracks_similar(seed.track_id)
                for item in (getattr(similar, "similar_tracks", None) or []):
                    if not item:
                        continue
                    track_id = str(getattr(item, "id", ""))
                    if not track_id or track_id in seen:
                        continue
                    seen.add(track_id)
                    candidates.append(self.ym_backend.unify_track(item))
                    if len(candidates) >= count:
                        break
            except Exception as error:
                logger.debug("Yandex similar tracks failed for %s: %s", seed.track_id, error)

        # Last resort: search Yandex for the seed itself.  This keeps the
        # Yandex half populated when the rotor is exhausted or rate-limited.
        if len(candidates) < count and seed and seed.artist:
            query = f"{seed.artist} {seed.title}".strip()
            try:
                for item in self.ym_backend.search_tracks(query, limit=count - len(candidates)):
                    track_id = str(getattr(item, "track_id", ""))
                    if track_id in seen:
                        continue
                    seen.add(track_id)
                    candidates.append(item)
                    if len(candidates) >= count:
                        break
            except Exception as error:
                logger.debug("Yandex search fill failed for %r: %s", query, error)

        logger.info("Yandex rotor: station=%s pages=%d candidates=%d target=%d",
                    station, pages, len(candidates), count)
        return candidates

    def _rank_by_diversity(self, tracks: List[UnifiedTrack], diversity: str) -> List[UnifiedTrack]:
        if not tracks:
            return []
        try:
            favs = self.stats.get_favorites()
            known_artists = {t.artist.lower() for t in favs}
        except Exception:
            known_artists = set()

        if diversity == "discover":
            unheard = [t for t in tracks if t.artist.lower() not in known_artists]
            heard = [t for t in tracks if t.artist.lower() in known_artists]
            return unheard + heard
        elif diversity == "favorite":
            heard = [t for t in tracks if t.artist.lower() in known_artists]
            unheard = [t for t in tracks if t.artist.lower() not in known_artists]
            return heard + unheard
        elif diversity == "popular":
            def _popularity_score(track: UnifiedTrack) -> tuple:
                extra = getattr(track, "extra", None) or {}
                plays = int(extra.get("playback_count") or extra.get("play_count") or 0)
                likes = int(extra.get("likes_count") or 0)
                in_favs = 1 if track.artist.lower() in known_artists else 0
                return (plays + likes * 5, in_favs)
            return sorted(tracks, key=_popularity_score, reverse=True)
        return tracks

    def _blend_tracks(self, ym: List[UnifiedTrack], sc: List[UnifiedTrack],
                      target_ym: int, target_sc: int, total_limit: int,
                      last_artists: Optional[List[str]] = None) -> List[UnifiedTrack]:
        raw_result: List[UnifiedTrack] = []
        i_ym, i_sc = 0, 0
        while len(raw_result) < total_limit and (i_ym < len(ym) or i_sc < len(sc)):
            added = False
            # Pick SC if we still need SC or if YM is depleted
            if (target_sc > 0 and len([t for t in raw_result if t.source == "soundcloud"]) < target_sc and i_sc < len(sc)) or (i_ym >= len(ym) and i_sc < len(sc)):
                raw_result.append(sc[i_sc])
                i_sc += 1
                added = True
            if len(raw_result) >= total_limit:
                break
            # Pick YM if we still need YM or if SC is depleted
            if (target_ym > 0 and len([t for t in raw_result if t.source == "yandex"]) < target_ym and i_ym < len(ym)) or (i_sc >= len(sc) and i_ym < len(ym)):
                raw_result.append(ym[i_ym])
                i_ym += 1
                added = True
            if not added:
                if i_sc < len(sc):
                    raw_result.append(sc[i_sc])
                    i_sc += 1
                elif i_ym < len(ym):
                    raw_result.append(ym[i_ym])
                    i_ym += 1
                else:
                    break

        # Apply artist spacing / anti-clustering to prevent adjacent tracks by the same artist
        return arrange_with_artist_spacing(raw_result, last_artists=last_artists, min_distance=3)
