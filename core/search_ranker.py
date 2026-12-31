"""Relevance ranking, intra-source deduplication, and cross-source search merging."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .deduplicator import (
    SECONDARY_VARIANTS,
    UNWANTED_COMMUNITY_VARIANTS,
    UnifiedTrack,
    clean_string,
    deduplicate_and_merge,
    extract_track_variants,
    fold_yo,
    fuzzy_ratio,
    is_duplicate_song,
    is_duplicate_track,
    is_track_censored,
    normalize_core_title,
    phonetic_key,
    transliterate_ru_to_lat,
)

_MIX_QUERY_RE = re.compile(r"\b(?:mix|set|dj\s*set|podcast|playlist|микс|сет|подкаст|плейлист)\b", re.IGNORECASE)


def _tokenize_search(text: str) -> List[str]:
    return [t for t in re.split(r"[^\w]+", fold_yo(text or "").lower()) if t]


def _query_wants_long_form(query: str) -> bool:
    return bool(_MIX_QUERY_RE.search(query or ""))


def track_quality_score(track: UnifiedTrack) -> float:
    """Score intrinsic upload quality (popularity, verified, artwork, duration sanity)."""
    if not track:
        return -100.0
    extra = getattr(track, "extra", None) or {}
    score = 0.0

    plays = int(extra.get("playback_count") or 0)
    likes = int(extra.get("likes_count") or 0)
    if plays > 0:
        score += min(12.0, math.log10(plays + 1) * 2.2)
    if likes > 0:
        score += min(6.0, math.log10(likes + 1) * 1.5)
    if extra.get("verified"):
        score += 5.0
    if extra.get("has_artwork") or bool(track.cover_url):
        score += 3.0
    if getattr(track, "available", True) and not is_track_censored(track):
        score += 4.0

    dur = int(getattr(track, "duration_sec", 0) or 0)
    if 0 < dur < 35:
        score -= 25.0
    elif dur > 1200:
        score -= 18.0

    variants = extract_track_variants(track.title or "", (extra.get("version") or "").strip())
    if variants & UNWANTED_COMMUNITY_VARIANTS:
        score -= 15.0
    return score


def score_track_for_query(track: UnifiedTrack, query: str, source_rank: int = 0) -> float:
    """Score a track's relevance and quality for a user search query."""
    if not track:
        return -1000.0

    extra = getattr(track, "extra", None) or {}
    q_clean = clean_string(query)
    if not q_clean:
        return track_quality_score(track) + max(0.0, 8.0 - source_rank * 0.25)

    q_core = normalize_core_title(query) or q_clean
    q_tr = transliterate_ru_to_lat(q_core)
    q_tokens = _tokenize_search(q_core)
    q_tokens_tr = [transliterate_ru_to_lat(t) for t in q_tokens]
    q_tokens_pk = [phonetic_key(t) for t in q_tokens]
    q_variants = extract_track_variants(query)

    title_raw = track.title or ""
    version = (extra.get("version") or "").strip()
    artist_raw = track.artist or ""
    t_core = normalize_core_title(title_raw)
    t_artist = clean_string(artist_raw)
    t_core_tr = transliterate_ru_to_lat(t_core)
    t_artist_tr = transliterate_ru_to_lat(t_artist)
    t_variants = extract_track_variants(title_raw, version)

    combined = f"{t_artist} {t_core}".strip()
    combined_tr = f"{t_artist_tr} {t_core_tr}".strip()
    combined_tokens = _tokenize_search(combined)
    combined_tokens_tr = [transliterate_ru_to_lat(t) for t in combined_tokens]
    combined_tokens_pk = [phonetic_key(t) for t in combined_tokens]

    score = 0.0

    # 1. Exact & prefix matches
    #    Exact "artist title" wins highest; exact artist match slightly beats
    #    exact title match so searching an artist name ("кишлак") keeps the real
    #    artist above unrelated songs sharing that word as a title.
    if q_core == combined or (q_tr and q_tr == combined_tr):
        score += 68.0
    elif q_core == t_artist or (q_tr and q_tr == t_artist_tr):
        score += 58.0
    elif q_core == t_core or (q_tr and q_tr == t_core_tr):
        score += 56.0
    elif t_core and (t_core.startswith(q_core) or (q_tr and t_core_tr.startswith(q_tr))):
        score += 34.0
    elif t_artist and (t_artist.startswith(q_core) or (q_tr and t_artist_tr.startswith(q_tr))):
        score += 32.0

    # 2. Query token coverage across artist + title (direct, transliterated, phonetic)
    if q_tokens:
        matched_tokens = 0.0
        for qt, qt_tr, qt_pk in zip(q_tokens, q_tokens_tr, q_tokens_pk):
            if qt in combined_tokens or (qt_tr and qt_tr in combined_tokens_tr):
                matched_tokens += 1.0
            elif len(qt_pk) >= 3 and qt_pk in combined_tokens_pk:
                matched_tokens += 0.95
            elif len(qt) >= 3 and any(ct.startswith(qt) or ct_tr.startswith(qt_tr) for ct, ct_tr in zip(combined_tokens, combined_tokens_tr)):
                matched_tokens += 0.72
            elif len(qt) >= 4 and any(fuzzy_ratio(qt_tr, ct_tr) >= 82.0 for ct_tr in combined_tokens_tr):
                matched_tokens += 0.65
        coverage = matched_tokens / len(q_tokens)
        score += coverage * 45.0

    # 3. Fuzzy similarity on title, artist, and combined "artist title"
    title_sim = max(fuzzy_ratio(q_core, t_core), fuzzy_ratio(q_tr, t_core_tr)) if t_core else 0.0
    artist_sim = max(fuzzy_ratio(q_core, t_artist), fuzzy_ratio(q_tr, t_artist_tr)) if t_artist else 0.0
    comb_sim = max(fuzzy_ratio(q_core, combined), fuzzy_ratio(q_tr, combined_tr)) if combined else 0.0
    score += max(title_sim, artist_sim, comb_sim) * 0.30

    # 4. Variant policy
    if not q_variants:
        if not t_variants:
            score += 18.0
        else:
            if t_variants & UNWANTED_COMMUNITY_VARIANTS:
                score -= 38.0
            elif t_variants & SECONDARY_VARIANTS:
                score -= 12.0
    else:
        matched_v = q_variants & t_variants
        if matched_v:
            score += 32.0
        allowed_extra = set(q_variants)
        if "slowed" in q_variants:
            allowed_extra.add("reverb")
        extra_unwanted = (t_variants - allowed_extra) & UNWANTED_COMMUNITY_VARIANTS
        if extra_unwanted:
            score -= 15.0

    # 5. Quality & authenticity signals
    plays = int(extra.get("playback_count") or 0)
    likes = int(extra.get("likes_count") or 0)
    if plays > 0:
        score += min(12.0, math.log10(plays + 1) * 2.1)
    if likes > 0:
        score += min(6.0, math.log10(likes + 1) * 1.4)
    if extra.get("verified"):
        score += 5.0
    if extra.get("has_artwork") or bool(track.cover_url):
        score += 2.5

    dur = int(getattr(track, "duration_sec", 0) or 0)
    if 0 < dur < 35:
        score -= 30.0
    elif dur > 1200 and not _query_wants_long_form(query):
        score -= 25.0

    if is_track_censored(track) and not getattr(track, "fallback_stream_url", ""):
        score -= 15.0

    # Upstream API rank carries real global popularity signals (especially for
    # Yandex Music, which omits play counts from search responses).
    score += max(0.0, 14.0 - source_rank * 0.55)
    return score


def deduplicate_within_source(tracks: List[UnifiedTrack], query: str = "") -> List[UnifiedTrack]:
    """Collapse duplicate tracks within a single source, keeping the highest-quality match."""
    if not tracks:
        return []

    clusters: List[Tuple[UnifiedTrack, float, int]] = []
    seen_ids = set()

    for idx, track in enumerate(tracks):
        if not track:
            continue
        tid = (track.source, str(track.track_id))
        if tid in seen_ids:
            continue
        seen_ids.add(tid)

        rank_score = score_track_for_query(track, query, source_rank=idx)
        quality_score = track_quality_score(track)
        combined = rank_score + quality_score * 0.5

        dup_index: Optional[int] = None
        for c_idx, (rep, _, _) in enumerate(clusters):
            if is_duplicate_track(rep, track):
                dup_index = c_idx
                break

        if dup_index is None:
            clusters.append((track, combined, idx))
        else:
            rep, rep_score, rep_idx = clusters[dup_index]
            if combined > rep_score:
                clusters[dup_index] = (track, combined, rep_idx)

    # Sort descending by score (using original position as deterministic tie-breaker).
    scored = [
        (score_track_for_query(t, query, source_rank=orig_idx), -orig_idx, t)
        for t, _, orig_idx in clusters
    ]
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [t for _, _, t in scored]


@dataclass
class SearchResults:
    ym_tracks: List[UnifiedTrack] = field(default_factory=list)
    sc_tracks: List[UnifiedTrack] = field(default_factory=list)
    popup_tracks: List[UnifiedTrack] = field(default_factory=list)
    merged_tracks: List[UnifiedTrack] = field(default_factory=list)


def _attach_sc_fallbacks(ym_tracks: List[UnifiedTrack], sc_tracks: List[UnifiedTrack]) -> None:
    """Attach the best matching SoundCloud stream as fallback on each Yandex track without mutating sc_tracks."""
    if not ym_tracks or not sc_tracks:
        return

    best_score: Dict[Tuple[str, str], float] = {}
    for sc in sc_tracks:
        extra = getattr(sc, "extra", None) or {}
        raw_title = extra.get("raw_title") or ""
        uploader = extra.get("uploader") or ""
        sc_q = track_quality_score(sc)

        for ym in ym_tracks:
            matched = is_duplicate_song(ym.title, ym.duration_sec, sc.title, sc.duration_sec, ym.artist, sc.artist)
            if not matched and raw_title:
                matched = is_duplicate_song(ym.title, ym.duration_sec, raw_title, sc.duration_sec, ym.artist, uploader)
            if not matched:
                continue

            key = (ym.source, str(ym.track_id))
            if not ym.fallback_stream_url or sc_q > best_score.get(key, -1e9):
                ym.fallback_stream_url = sc.stream_url
                ym.fallback_source = "SoundCloud"
                ym.fallback_title = raw_title or sc.title
                best_score[key] = sc_q
            if not ym.cover_url and sc.cover_url:
                ym.cover_url = sc.cover_url
            break


def prepare_search_results(
    ym_tracks: List[UnifiedTrack],
    sc_tracks: List[UnifiedTrack],
    query: str,
    *,
    popup_limit: int = 12,
) -> SearchResults:
    """Deduplicate within each source, cross-attach SC fallbacks, rank tabs, and build a unified popup top."""
    clean_ym = deduplicate_within_source(list(ym_tracks or []), query=query)
    clean_sc = deduplicate_within_source(list(sc_tracks or []), query=query)

    _attach_sc_fallbacks(clean_ym, clean_sc)

    merged = deduplicate_and_merge(list(clean_ym), list(clean_sc))

    # Unified popup ranking: true cross-source relevance with only a tiny +2 YM tie-breaker.
    ym_rank_map = {(t.source, str(t.track_id)): i for i, t in enumerate(clean_ym)}
    sc_rank_map = {(t.source, str(t.track_id)): i for i, t in enumerate(clean_sc)}

    scored_popup = []
    for t in merged:
        key = (t.source, str(t.track_id))
        src_rank = ym_rank_map.get(key, sc_rank_map.get(key, 10))
        s = score_track_for_query(t, query, source_rank=src_rank)
        if t.source == "yandex":
            s += 2.0
        scored_popup.append((s, -src_rank, t))

    scored_popup.sort(key=lambda item: (item[0], item[1]), reverse=True)
    popup_tracks = [t for _, _, t in scored_popup[:popup_limit]]

    return SearchResults(
        ym_tracks=clean_ym,
        sc_tracks=clean_sc,
        popup_tracks=popup_tracks,
        merged_tracks=merged,
    )
