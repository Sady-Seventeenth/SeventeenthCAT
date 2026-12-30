import re
from typing import List, Dict, Any, Optional

try:
    from rapidfuzz import fuzz
    def fuzzy_ratio(s1: str, s2: str) -> float:
        return fuzz.token_sort_ratio(s1, s2)
except ImportError:
    import difflib
    def fuzzy_ratio(s1: str, s2: str) -> float:
        return difflib.SequenceMatcher(None, s1.lower(), s2.lower()).ratio() * 100.0

CLEAN_PATTERNS = [
    r'\(official\s*(?:video|audio|music\s*video|lyric\s*video|lyrics|hd|4k)?\)',
    r'\[official\s*(?:video|audio|music\s*video|lyric\s*video|lyrics|hd|4k)?\]',
    r'\(lyrics?\)',
    r'\[lyrics?\]',
    r'\(audio\)',
    r'\[audio\]',
    r'\(visualizer\)',
    r'\[visualizer\]',
    r'\[hq\]',
    r'\[320\s*kbps\]',
    r'\(prod\.?\s*by[^\)]+\)',
    r'\[prod\.?\s*by[^\]]+\]',
    r'\(remaster(?:ed)?(?:\s*\d{4})?\)',
    r'\[remaster(?:ed)?(?:\s*\d{4})?\]',
    r'\(slowed\s*\+?\s*reverb\)',
    r'\(speed\s*up\)',
    r'\(sped\s*up\)',
    r'\(cover\)',
    r'\[cover\]',
    r'\(re-?upload\)',
    r'\[re-?upload\]',
    r'\(nightcore\)',
    r'\(bass\s*boosted\)',
]

COMPILED_CLEAN = [re.compile(p, re.IGNORECASE) for p in CLEAN_PATTERNS]

CENSOR_PATTERNS = [
    r'\b(?:clean(?:\s+version)?|censored|radio\s+edit|радиоверсия|радио-версия|радио\s+версия)\b',
    r'[\(\[\{](?:clean|clean version|censored|радиоверсия|радио версия)[\)\]\}]',
]
COMPILED_CENSOR = [re.compile(p, re.IGNORECASE) for p in CENSOR_PATTERNS]

def is_track_censored(track: 'UnifiedTrack') -> bool:
    if not track:
        return False
    if not getattr(track, "available", True):
        return True
    title = track.title or ""
    extra = getattr(track, "extra", {}) or {}
    ym_raw = extra.get("yandex_track")
    if ym_raw:
        if getattr(ym_raw, "error", None) == "no-rights":
            return True
        version = getattr(ym_raw, "version", "") or ""
        if version and any(p.search(version) for p in COMPILED_CENSOR):
            return True
        if getattr(ym_raw, "content_warning", None) in ("clean", "child-safe"):
            return True
    if any(p.search(title) for p in COMPILED_CENSOR):
        return True
    return False

def clean_string(s: str) -> str:
    if not s:
        return ""
    text = s
    for pattern in COMPILED_CLEAN:
        text = pattern.sub('', text)
    # Remove excessive whitespace and punctuation
    text = re.sub(r'[\(\)\[\]\{\}_]', ' ', text)
    text = re.sub(r'\s+', ' ', text).strip().lower()
    return text

def normalize_song_title(title: str) -> str:
    cleaned = (title or "").lower().strip()
    for pattern in COMPILED_CLEAN:
        cleaned = pattern.sub('', cleaned)
    # Remove punctuation and separators
    cleaned = re.sub(r'[\(\)\[\]\{\}_\-\–\—:,\.\?!/\\|]', ' ', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return cleaned

GENERIC_SHORT_TITLES = {
    "intro", "outro", "skit", "interlude", "prelude", "prologue", "epilogue",
    "track 1", "track 2", "track 3", "bonus track", "untitled", "demo", "instrumental",
    "hello", "time", "stay", "home", "changes", "one", "hero", "angel", "forever",
    "love", "alone", "run", "monster", "ghost", "breath", "alive", "bad", "creep",
    "somewhere", "always", "memories", "sorry", "shine", "stars", "fire", "radio",
    "hold on", "let go", "say yes", "all night", "without you",
    "звезда", "весна", "осень", "дождь", "ночь", "снег", "море", "солнце", "ветер",
    "сердце", "любовь", "память", "свет", "сон", "дом", "голос", "тишина", "город",
    "стена", "время", "песня", "мечта", "мама", "путь", "небо", "птица", "друг"
}

def make_acronym(text: str) -> str:
    words = [w for w in re.split(r'[\s\-_\.,]+', text) if w]
    return ''.join(w[0] for w in words).lower() if len(words) > 1 else ''

def is_duplicate_song(title1: str, dur1: int, title2: str, dur2: int, artist1: str = "", artist2: str = "") -> bool:
    nt1 = normalize_song_title(title1)
    nt2 = normalize_song_title(title2)
    if not nt1 or not nt2:
        return False

    ca1 = clean_string(artist1) if artist1 else ""
    ca2 = clean_string(artist2) if artist2 else ""

    acr1 = make_acronym(ca1)
    acr2 = make_acronym(ca2)
    rem1 = nt2.replace(nt1, '').strip()
    rem2 = nt1.replace(nt2, '').strip()
    acr_rem1 = make_acronym(rem1)
    acr_rem2 = make_acronym(rem2)

    artists_match = (
        bool(ca1 and ca2) and (
            ca1 in ca2 or ca2 in ca1 or
            fuzzy_ratio(ca1, ca2) >= 65 or
            (acr1 and (acr1 == ca2 or acr1 in ca2)) or
            (acr2 and (acr2 == ca1 or acr2 in ca1)) or
            (ca1 and (ca1 in nt2 or ca1 in clean_string(title2))) or
            (ca2 and (ca2 in nt1 or ca2 in clean_string(title1))) or
            (acr1 and (acr1 in nt2 or acr1 in clean_string(title2))) or
            (acr2 and (acr2 in nt1 or acr2 in clean_string(title1))) or
            (acr_rem1 and (acr_rem1 == ca1 or acr_rem1 in ca1)) or
            (acr_rem2 and (acr_rem2 == ca2 or acr_rem2 in ca2))
        )
    )

    dur_diff = abs(dur1 - dur2) if (dur1 > 0 and dur2 > 0) else 0
    dur_match_loose = (dur_diff <= 45 or dur1 == 0 or dur2 == 0)

    # 1. Exact normalized title match (e.g. 'рвота' == 'рвота')
    if nt1 == nt2:
        # If generic/common song title and different known artists, not dup
        if nt1 in GENERIC_SHORT_TITLES and ca1 and ca2 and not artists_match:
            return False
        # If known artists exist, do not match, and duration difference exceeds 45s, not dup
        if ca1 and ca2 and not artists_match and dur1 > 0 and dur2 > 0 and dur_diff > 45:
            # Allow only if title is highly unique (long or distinctive non-dictionary)
            if len(nt1) < 8 and not any(k in nt1 for k in ("рвота", "remix")):
                return False
        return True

    # 2. Containment match (e.g. 'автостопом по фазе сна рвота' contains 'рвота')
    if (len(nt1) >= 4 and nt1 in nt2) or (len(nt2) >= 4 and nt2 in nt1):
        if dur_match_loose and (artists_match or (ca1 and ca1 in nt2) or (ca2 and ca2 in nt1)):
            return True
        if artists_match and dur1 > 0 and dur2 > 0 and dur_diff <= 15:
            return True
        if ca1 and (ca1 in nt2 or ca1 in ca2 or (acr1 and acr1 in ca2) or (acr1 and acr1 in nt2)):
            return True
        if ca2 and (ca2 in nt1 or ca2 in ca1 or (acr2 and acr2 in ca1) or (acr2 and acr2 in nt1)):
            return True
        if not dur1 or not dur2:
            if artists_match or not ca1 or not ca2:
                return True

    # 3. Fuzzy match on normalized title
    sim = fuzzy_ratio(nt1, nt2)
    if sim >= 80:
        if dur_match_loose and (artists_match or (not ca1 or not ca2) or sim >= 90):
            if not artists_match and ca1 and ca2 and (nt1 in GENERIC_SHORT_TITLES or nt2 in GENERIC_SHORT_TITLES):
                return False
            return True
        if artists_match and dur1 > 0 and dur2 > 0 and dur_diff <= 15:
            return True
        elif sim >= 90 and (artists_match or not ca1 or not ca2):
            return True

    return False

def is_duplicate_track(t1: 'UnifiedTrack', t2: 'UnifiedTrack') -> bool:
    if not t1 or not t2:
        return False
    if str(t1.track_id) == str(t2.track_id) and t1.source == t2.source:
        return True
    return is_duplicate_song(t1.title, t1.duration_sec, t2.title, t2.duration_sec, t1.artist, t2.artist)

def parse_sc_title(raw_title: str, uploader_name: str) -> tuple[str, str]:
    """
    Parses SoundCloud titles like 'Artist - Song' or 'Artist-Song' or 'Artist : Song'.
    Returns (artist, title).
    """
    cleaned = raw_title.strip()
    for pattern in COMPILED_CLEAN:
        cleaned = pattern.sub('', cleaned)

    # Check for separator with optional whitespace around '-' or '–' or '—' or ':'
    sep_match = re.search(r'\s*[-–—:]\s*', cleaned)
    if sep_match:
        parts = cleaned.split(sep_match.group(0), 1)
        artist_cand = parts[0].strip()
        title_cand = parts[1].strip()
        if artist_cand and title_cand and len(artist_cand) > 1 and len(title_cand) > 1:
            return artist_cand, title_cand

    # If no separator, fallback to uploader and cleaned title
    return uploader_name, cleaned

def arrange_with_artist_spacing(tracks: List['UnifiedTrack'], last_artists: Optional[List[str]] = None, min_distance: int = 3) -> List['UnifiedTrack']:
    """
    Arranges tracks so that no two songs by the same artist are placed next to each other,
    maintaining a separation gap of at least min_distance tracks.
    """
    if not tracks:
        return []
    recent = [a.strip().lower() for a in (last_artists or []) if a]
    remaining = list(tracks)
    result: List['UnifiedTrack'] = []

    while remaining:
        best_idx = None
        # Priority 1: Pick an artist not in the last min_distance tracks
        for i, t in enumerate(remaining):
            art = t.artist.strip().lower()
            if not any(art == r for r in recent[-min_distance:]):
                best_idx = i
                break

        # Priority 2: Pick an artist different from the immediately preceding track
        if best_idx is None:
            for i, t in enumerate(remaining):
                art = t.artist.strip().lower()
                if not recent or art != recent[-1]:
                    best_idx = i
                    break

        # Fallback: take next
        if best_idx is None:
            best_idx = 0

        cand = remaining.pop(best_idx)
        result.append(cand)
        recent.append(cand.artist.strip().lower())

    return result

TrackExtra = Dict[str, Any]


class UnifiedTrack:
    def __init__(self,
                 track_id: str,
                 title: str,
                 artist: str,
                 duration_sec: int,
                 source: str,  # 'yandex', 'soundcloud' or 'local'
                 cover_url: str = "",
                 stream_url: str = "",
                 available: bool = True,
                 extra: Optional[TrackExtra] = None):
        self.track_id: str = track_id
        self.title: str = title
        self.artist: str = artist
        self.duration_sec: int = duration_sec
        self.source: str = source
        self.cover_url: str = cover_url
        self.stream_url: str = stream_url
        self.available: bool = available
        self.extra: TrackExtra = extra or {}
        
        # Fallback stream (e.g. from SoundCloud if Yandex fails)
        self.fallback_stream_url: str = ""
        self.fallback_source: str = ""
        self.fallback_title: str = ""

    def __repr__(self):
        return f"<UnifiedTrack [{self.source}] {self.artist} - {self.title} ({self.duration_sec}s)>"

def deduplicate_and_merge(yandex_tracks: List[UnifiedTrack], sc_tracks: List[UnifiedTrack]) -> List[UnifiedTrack]:
    """
    Merges Yandex and SoundCloud search results.
    Rules:
    1. Yandex tracks are primary.
    2. SoundCloud tracks are matched against Yandex tracks.
    3. If matched, the SC track is attached as a fallback stream to the YM track.
    4. If not matched, SC track is treated as unique/exclusive (or missing in YM) and added to results.
    """
    unique_yandex = list({(track.source, str(track.track_id)): track for track in yandex_tracks}.values())
    result: List[UnifiedTrack] = list(unique_yandex)
    
    # Pre-clean Yandex tracks for fast matching
    ym_normalized = []
    for ym in unique_yandex:
        c_artist = clean_string(ym.artist)
        c_title = clean_string(ym.title)
        ym_normalized.append((ym, c_artist, c_title, ym.duration_sec))

    seen_sc = set()
    for sc in sc_tracks:
        key = (sc.source, str(sc.track_id))
        if key in seen_sc:
            continue
        seen_sc.add(key)
        # Extract artist/title from SC metadata
        parsed_artist, parsed_title = parse_sc_title(sc.title, sc.artist)
        sc_clean_artist = clean_string(parsed_artist)
        sc_clean_title = clean_string(parsed_title)
        sc_duration = sc.duration_sec

        matched_ym: Optional[UnifiedTrack] = None

        for ym, ym_artist, ym_title, ym_duration in ym_normalized:
            # Check duration tolerance: up to 45 seconds (SC tracks often include intro/outro/skit)
            dur_diff = abs(ym_duration - sc_duration) if (ym_duration > 0 and sc_duration > 0) else 0
            if ym_duration > 0 and sc_duration > 0 and dur_diff > 45:
                continue

            # Compare titles and artists
            title_sim = fuzzy_ratio(ym_title, sc_clean_title)
            artist_sim = fuzzy_ratio(ym_artist, sc_clean_artist)

            # High confidence match or duplicate song check
            if (title_sim >= 80 and artist_sim >= 65) or is_duplicate_song(ym.title, ym_duration, sc.title, sc_duration, ym.artist, sc.artist):
                matched_ym = ym
                break
            
            # Also check if title contains artist and title together
            combined_ym = f"{ym_artist} {ym_title}"
            combined_sc = f"{sc_clean_artist} {sc_clean_title}"
            combined_sim = fuzzy_ratio(combined_ym, combined_sc)
            if combined_sim >= 80 and dur_diff <= 45:
                matched_ym = ym
                break

        if matched_ym:
            # Merge: Attach SoundCloud track as fallback to the Yandex track!
            if not matched_ym.fallback_stream_url:
                matched_ym.fallback_stream_url = sc.stream_url
                matched_ym.fallback_source = "SoundCloud"
                matched_ym.fallback_title = sc.title
            if not matched_ym.cover_url and sc.cover_url:
                matched_ym.cover_url = sc.cover_url
        else:
            # Not found in Yandex: check against already accepted tracks in result to prevent duplicate SC re-uploads
            is_dup_sc = False
            for existing in result:
                if is_duplicate_song(existing.title, existing.duration_sec, parsed_title, sc_duration, existing.artist, parsed_artist):
                    is_dup_sc = True
                    break
            if not is_dup_sc:
                sc.artist = parsed_artist
                sc.title = parsed_title
                result.append(sc)

    return result
