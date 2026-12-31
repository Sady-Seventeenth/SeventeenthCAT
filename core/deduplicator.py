import math
import re
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

try:
    from rapidfuzz import fuzz

    def fuzzy_ratio(s1: str, s2: str) -> float:
        return fuzz.token_sort_ratio(s1, s2)
except ImportError:
    import difflib

    def fuzzy_ratio(s1: str, s2: str) -> float:
        return difflib.SequenceMatcher(None, s1.lower(), s2.lower()).ratio() * 100.0


# Pure non-musical upload noise ONLY.
# Musical variants (slowed, sped up, nightcore, cover, remix, bass boosted, etc.)
# MUST stay intact so originals are never merged with altered versions.
CLEAN_PATTERNS = [
    r"\(official\s*(?:video|audio|music\s*video|lyric\s*video|lyrics|hd|4k)?\)",
    r"\[official\s*(?:video|audio|music\s*video|lyric\s*video|lyrics|hd|4k)?\]",
    r"\(lyrics?\)",
    r"\[lyrics?\]",
    r"\(audio\)",
    r"\[audio\]",
    r"\(visualizer\)",
    r"\[visualizer\]",
    r"\[hq\]",
    r"\[320\s*kbps\]",
    r"\(prod\.?\s*by[^\)]+\)",
    r"\[prod\.?\s*by[^\]]+\]",
    r"\(re-?upload\)",
    r"\[re-?upload\]",
    r"\(free\s*download\)",
    r"\[free\s*download\]",
    r"\(out\s*now\)",
    r"\[out\s*now\]",
    r"\(full\s*(?:version|song|track)?\)",
    r"\[full\s*(?:version|song|track)?\]",
]

COMPILED_CLEAN = [re.compile(p, re.IGNORECASE) for p in CLEAN_PATTERNS]

CENSOR_PATTERNS = [
    r"\b(?:clean(?:\s+version)?|censored|radio\s+edit|радиоверсия|радио-версия|радио\s+версия)\b",
    r"[\(\[\{](?:clean|clean version|censored|радиоверсия|радио версия)[\)\]\}]",
]
COMPILED_CENSOR = [re.compile(p, re.IGNORECASE) for p in CENSOR_PATTERNS]

# Canonical musical variant detectors (applied after fold_yo + lowercase).
_VARIANT_PATTERNS: List[Tuple[str, re.Pattern]] = [
    ("slowed", re.compile(r"\b(?:slowed|slow\s*down|слоуд|слоуед|замедлен\w*)\b", re.IGNORECASE)),
    ("sped_up", re.compile(r"\b(?:sped\s*up|speed\s*up|спидап|спид\s*ап|ускорен\w*)\b", re.IGNORECASE)),
    ("nightcore", re.compile(r"\b(?:nightcore|найткор)\b", re.IGNORECASE)),
    (
        "remix",
        re.compile(
            r"\b(?:remix|rmx|ремикс|bootleg|бутлег|rework|vip\s*mix|club\s*mix|dub\s*mix|extended\s*mix)\b",
            re.IGNORECASE,
        ),
    ),
    ("acoustic", re.compile(r"\b(?:acoustic|акустик\w*|unplugged)\b", re.IGNORECASE)),
    ("instrumental", re.compile(r"\b(?:instrumental|инструментал\w*|минус(?:овка)?)\b", re.IGNORECASE)),
    ("karaoke", re.compile(r"\b(?:karaoke|караоке)\b", re.IGNORECASE)),
    ("bass_boosted", re.compile(r"\b(?:bass\s*boost\w*|басс\s*буст\w*)\b", re.IGNORECASE)),
    ("8d", re.compile(r"\b(?:8d|16d)(?:\s*audio)?\b", re.IGNORECASE)),
    ("mashup", re.compile(r"\b(?:mash-?up|мэшап|мешап)\b", re.IGNORECASE)),
    (
        "radio_edit",
        re.compile(
            r"\b(?:radio\s*edit|clean\s*version|censored|радиоверсия|радио[\s\-]версия)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "live",
        re.compile(
            r"(?:[\(\[\{]\s*live(?:\s+[^\)\]\}]*)?[\)\]\}]"
            r"|\blive\s+(?:at|in|from|version|session|recording|performance)\b"
            r"|\b(?:лайв|концерт\w*)\b"
            r"|[-–—|]\s*live\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "cover",
        re.compile(
            r"(?:[\(\[\{][^\)\]\}]*\bcover\b[^\)\]\}]*[\)\]\}]"
            r"|\b(?:piano|guitar|acoustic|vocal|drum|bass|violin|russian|english|metal|rock|lofi|lo-fi)\s+cover\b"
            r"|[-–—|]\s*cover\b"
            r"|\bкавер\w*\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "reverb",
        re.compile(
            r"(?:[\(\[\{][^\)\]\}]*\b(?:reverb|реверб)\b[^\)\]\}]*[\)\]\}]"
            r"|[+&]\s*(?:reverb|реверб)\b)",
            re.IGNORECASE,
        ),
    ),
]

# Variants stripped during core-title comparison (after variant equality check).
_VARIANT_STRIP_RE = re.compile(
    r"(?:[\(\[\{][^\)\]\}]*\b(?:"
    r"slowed|slow\s*down|reverb|sped\s*up|speed\s*up|nightcore|remix|rmx|bootleg|rework|"
    r"acoustic|unplugged|instrumental|karaoke|bass\s*boost\w*|8d|16d|mash-?up|"
    r"radio\s*edit|clean\s*version|censored|live|cover|remaster(?:ed)?(?:\s*\d{4})?|"
    r"vip\s*mix|club\s*mix|dub\s*mix|extended\s*mix|"
    r"слоуд|замедлен\w*|спидап|спид\s*ап|ускорен\w*|найткор|ремикс|бутлег|"
    r"акустик\w*|инструментал\w*|минус(?:овка)?|караоке|басс\s*буст\w*|мэшап|мешап|"
    r"радиоверсия|радио[\s\-]версия|лайв|концерт\w*|кавер\w*|реверб"
    r")\b[^\)\]\}]*[\)\]\}]"
    r"|\s*[-–—|+&]\s*(?:slowed(?:\s*[+&]\s*reverb)?|sped\s*up|speed\s*up|nightcore|remix|rmx|"
    r"acoustic|instrumental|karaoke|bass\s*boost\w*|8d|16d|mash-?up|radio\s*edit|live|cover|"
    r"reverb|ремикс|кавер\w*|слоуд|спидап|найткор|лайв|реверб)\b.*$)",
    re.IGNORECASE,
)

# Standalone trailing variant tokens (e.g. "track name slowed" without parens).
_TRAILING_VARIANT_RE = re.compile(
    r"\b(?:slowed|reverb|sped\s*up|speed\s*up|nightcore|bass\s*boost\w*|8d|16d|"
    r"remix|rmx|bootleg|rework|instrumental|karaoke|mash-?up|acoustic|"
    r"слоуд|реверб|спидап|найткор|ремикс|кавер\w*|инструментал\w*|караоке)\b",
    re.IGNORECASE,
)

UNWANTED_COMMUNITY_VARIANTS: FrozenSet[str] = frozenset({
    "slowed",
    "sped_up",
    "nightcore",
    "bass_boosted",
    "8d",
    "karaoke",
    "cover",
    "mashup",
    "reverb",
})

SECONDARY_VARIANTS: FrozenSet[str] = frozenset({
    "remix",
    "acoustic",
    "live",
    "instrumental",
    "radio_edit",
})

_FEAT_IN_PARENS_RE = re.compile(
    r"[\(\[\{]\s*(?:feat\.?|ft\.?|featuring|при\s+уч\.?)\s+([^\)\]\}]*?)[\)\]\}]",
    re.IGNORECASE,
)
_FEAT_INLINE_RE = re.compile(
    r"\s+(?:feat\.?|ft\.?|featuring|при\s+уч\.?)\s+([^(\[{]+)$",
    re.IGNORECASE,
)
_ARTIST_SPLIT_RE = re.compile(
    r"(?:\s+(?:feat\.?|ft\.?|featuring|при\s+уч\.?|vs\.?|x)\s+|\s*,\s*|\s+&\s+)",
    re.IGNORECASE,
)

_UNKNOWN_ARTISTS = {
    "",
    "unknown",
    "unknown artist",
    "неизвестный исполнитель",
    "various artists",
    "va",
}

_HYPHEN_PREFIXES = {
    "re", "co", "lo", "hi", "ex", "no", "un", "de", "in", "up", "by", "on", "to",
    "twenty", "semi", "multi", "auto", "self", "non", "anti", "pre", "post", "sub",
    "по", "кто", "что", "где", "как", "не", "пол", "мини", "экс", "кое", "из", "до", "на",
}

_RU_TO_LAT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}

_LAT_TO_RU_LAYOUT = str.maketrans(
    "qwertyuiop[]asdfghjkl;'zxcvbnm,./`QWERTYUIOP{}ASDFGHJKL:\"ZXCVBNM<>?~",
    "йцукенгшщзхъфывапролджэячсмитьбю.ёЙЦУКЕНГШЩЗХЪФЫВАПРОЛДЖЭЯЧСМИТЬБЮ,Ё",
)
_RU_TO_LAT_LAYOUT = str.maketrans(
    "йцукенгшщзхъфывапролджэячсмитьбю.ёЙЦУКЕНГШЩЗХЪФЫВАПРОЛДЖЭЯЧСМИТЬБЮ,Ё",
    "qwertyuiop[]asdfghjkl;'zxcvbnm,./`QWERTYUIOP{}ASDFGHJKL:\"ZXCVBNM<>?~",
)
_EN_VOWELS = set("aeiou")
_RU_VOWELS = set("аеёиоуыэюя")

GENERIC_SHORT_TITLES = {
    "intro", "outro", "skit", "interlude", "prelude", "prologue", "epilogue",
    "track 1", "track 2", "track 3", "bonus track", "untitled", "demo", "instrumental",
    "hello", "time", "stay", "home", "changes", "one", "hero", "angel", "forever",
    "love", "alone", "run", "monster", "ghost", "breath", "alive", "bad", "creep",
    "somewhere", "always", "memories", "sorry", "shine", "stars", "fire", "radio",
    "hold on", "let go", "say yes", "all night", "without you",
    "звезда", "весна", "осень", "дождь", "ночь", "снег", "море", "солнце", "ветер",
    "сердце", "любовь", "память", "свет", "сон", "дом", "голос", "тишина", "город",
    "стена", "время", "песня", "мечта", "мама", "путь", "небо", "птица", "друг",
}


def fold_yo(s: str) -> str:
    return (s or "").replace("ё", "е").replace("Ё", "Е")


def transliterate_ru_to_lat(s: str) -> str:
    if not s:
        return ""
    out: List[str] = []
    for ch in fold_yo(s).lower():
        if ch in _RU_TO_LAT:
            out.append(_RU_TO_LAT[ch])
        else:
            out.append(ch)
    return "".join(out)


def phonetic_key(s: str) -> str:
    """Compact phonetic fingerprint for fuzzy Cyrillic/Latin artist comparisons."""
    if not s:
        return ""
    lat = transliterate_ru_to_lat(s).lower()
    lat = (
        lat.replace("shch", "s")
        .replace("sch", "s")
        .replace("ph", "f")
        .replace("ck", "k")
        .replace("qu", "k")
        .replace("w", "v")
        .replace("c", "k")
        .replace("z", "s")
        .replace("j", "y")
    )
    cleaned = re.sub(r"[^a-z0-9]", "", lat)
    # Collapse consecutive duplicate characters (e.g. "ll" -> "l", "ss" -> "s").
    collapsed: List[str] = []
    for ch in cleaned:
        if not collapsed or collapsed[-1] != ch:
            collapsed.append(ch)
    return "".join(collapsed)


def fix_keyboard_layout(query: str) -> Optional[str]:
    """Convert mistyped QWERTY <-> ЙЦУКЕН query if the swapped text looks more natural."""
    q = (query or "").strip()
    if len(q) < 3:
        return None
    ascii_letters = sum(1 for c in q if "a" <= c.lower() <= "z")
    ru_letters = sum(1 for c in q if "а" <= c.lower() <= "я" or c.lower() == "ё")
    total_letters = ascii_letters + ru_letters
    if total_letters < 3:
        return None

    if ascii_letters >= total_letters * 0.8 and ru_letters == 0:
        mapped = q.translate(_LAT_TO_LAT_FIX := _LAT_TO_RU_LAYOUT)
        if mapped == q:
            return None
        en_vowel_ratio = sum(1 for c in q.lower() if c in _EN_VOWELS) / max(1, ascii_letters)
        ru_chars = [c for c in mapped.lower() if "а" <= c <= "я" or c == "ё"]
        ru_vowel_ratio = sum(1 for c in ru_chars if c in _RU_VOWELS) / max(1, len(ru_chars))
        if en_vowel_ratio < 0.18 and ru_vowel_ratio >= 0.25:
            return mapped
        # Common mistyped brackets/semicolons in Russian words (e.g. "yjxm" -> "ночь", "rfntujhbz")
        if any(ch in q for ch in ";'[],.`") and ru_vowel_ratio >= 0.25:
            return mapped
        return None

    if ru_letters >= total_letters * 0.8 and ascii_letters == 0:
        mapped = q.translate(_RU_TO_LAT_LAYOUT)
        if mapped == q:
            return None
        ru_vowel_ratio = sum(1 for c in q.lower() if c in _RU_VOWELS) / max(1, ru_letters)
        en_chars = [c for c in mapped.lower() if "a" <= c <= "z"]
        en_vowel_ratio = sum(1 for c in en_chars if c in _EN_VOWELS) / max(1, len(en_chars))
        if ru_vowel_ratio < 0.15 and en_vowel_ratio >= 0.25:
            return mapped
        return None

    return None


def extract_track_variants(title: str, version: str = "") -> FrozenSet[str]:
    """Detect canonical musical variant tags (slowed, sped_up, nightcore, remix, live, cover, etc.)."""
    parts = [p for p in (title or "", version or "") if p]
    if not parts:
        return frozenset()
    text = fold_yo(" (".join(parts) + (")" if len(parts) > 1 else "")).lower()
    variants = set()
    for name, pattern in _VARIANT_PATTERNS:
        if pattern.search(text):
            variants.add(name)
    return frozenset(variants)


def extract_featured_artists(title: str) -> Tuple[str, List[str]]:
    """Extract featured artists from a title, returning (clean_title, [artists])."""
    if not title:
        return "", []
    extracted: List[str] = []

    def _collect(match: re.Match) -> str:
        raw = match.group(1) or ""
        for part in _ARTIST_SPLIT_RE.split(raw):
            name = re.sub(r"\s+", " ", part).strip(" ,;-–—")
            if name and name.lower() not in _UNKNOWN_ARTISTS:
                extracted.append(name)
        return " "

    cleaned = _FEAT_IN_PARENS_RE.sub(_collect, title)
    cleaned = _FEAT_INLINE_RE.sub(_collect, cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–—")
    return cleaned, extracted


def strip_variant_suffixes(title: str) -> str:
    """Strip musical variant markers for core-title comparison (after variant equality check)."""
    if not title:
        return ""
    text = _VARIANT_STRIP_RE.sub(" ", title)
    text = _TRAILING_VARIANT_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def is_track_censored(track: "UnifiedTrack") -> bool:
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
    text = fold_yo(s)
    for pattern in COMPILED_CLEAN:
        text = pattern.sub("", text)
    text = re.sub(r"[\(\)\[\]\{\}_]", " ", text)
    text = re.sub(r"\s+", " ", text).strip().lower()
    return text


def normalize_song_title(title: str) -> str:
    cleaned = fold_yo(title or "").lower().strip()
    for pattern in COMPILED_CLEAN:
        cleaned = pattern.sub("", cleaned)
    cleaned = re.sub(r"[\(\)\[\]\{\}_\-\–\—:,\.\?!/\\|•]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def normalize_core_title(title: str) -> str:
    """Normalize a title down to its core song name (no noise, no feat., no variant suffixes)."""
    if not title:
        return ""
    without_feat, _ = extract_featured_artists(title)
    without_variants = strip_variant_suffixes(without_feat)
    norm = normalize_song_title(without_variants)
    return norm if norm else normalize_song_title(without_feat)


def make_acronym(text: str) -> str:
    words = [w for w in re.split(r"[\s\-_\.,]+", fold_yo(text or "")) if w]
    return "".join(w[0] for w in words).lower() if len(words) > 1 else ""


def _tokenize(text: str) -> List[str]:
    return [t for t in re.split(r"[^\w]+", fold_yo(text or "").lower()) if t]


def _artist_list(artist: str, title: str = "") -> List[str]:
    raw_parts: List[str] = []
    if artist:
        for part in _ARTIST_SPLIT_RE.split(artist):
            cleaned = clean_string(part)
            if cleaned and cleaned not in _UNKNOWN_ARTISTS:
                raw_parts.append(cleaned)
    if title:
        _, feat_artists = extract_featured_artists(title)
        for fa in feat_artists:
            cleaned = clean_string(fa)
            if cleaned and cleaned not in _UNKNOWN_ARTISTS:
                raw_parts.append(cleaned)
    seen = set()
    result: List[str] = []
    for a in raw_parts:
        if a not in seen:
            seen.add(a)
            result.append(a)
    return result


def _contains_tokens(haystack_tokens: List[str], needle_tokens: List[str]) -> bool:
    if not needle_tokens or len(needle_tokens) > len(haystack_tokens):
        return False
    n = len(needle_tokens)
    for i in range(len(haystack_tokens) - n + 1):
        if haystack_tokens[i:i + n] == needle_tokens:
            return True
    return False


def _remove_tokens(haystack_tokens: List[str], needle_tokens: List[str]) -> List[str]:
    if not needle_tokens:
        return list(haystack_tokens)
    n = len(needle_tokens)
    for i in range(len(haystack_tokens) - n + 1):
        if haystack_tokens[i:i + n] == needle_tokens:
            return haystack_tokens[:i] + haystack_tokens[i + n:]
    return list(haystack_tokens)


def _single_artist_match(a1: str, a2: str) -> bool:
    if not a1 or not a2:
        return False
    if a1 == a2:
        return True
    if fuzzy_ratio(a1, a2) >= 84.0:
        return True
    tr1 = transliterate_ru_to_lat(a1)
    tr2 = transliterate_ru_to_lat(a2)
    if tr1 == tr2 or fuzzy_ratio(tr1, tr2) >= 85.0:
        return True
    pk1 = phonetic_key(a1)
    pk2 = phonetic_key(a2)
    if len(pk1) >= 4 and len(pk2) >= 4 and pk1 == pk2:
        return True
    acr1 = make_acronym(a1)
    acr2 = make_acronym(a2)
    if acr1 and (acr1 == a2 or acr1 == tr2):
        return True
    if acr2 and (acr2 == a1 or acr2 == tr1):
        return True
    return False


def _artists_match(artist1: str, title1: str, artist2: str, title2: str) -> Tuple[bool, bool, bool]:
    """Return (matched, has_known_a1, has_known_a2)."""
    list1 = _artist_list(artist1, title1)
    list2 = _artist_list(artist2, title2)
    has1 = bool(list1)
    has2 = bool(list2)

    # Direct or fuzzy/translit/phonetic/acronym match between artist lists
    for a1 in list1:
        for a2 in list2:
            if _single_artist_match(a1, a2):
                return True, has1, has2

    # Whole-word artist/acronym containment inside the other track's raw title
    t1_tokens = _tokenize(title1)
    t2_tokens = _tokenize(title2)
    for a1 in list1:
        a1_toks = _tokenize(a1)
        if _contains_tokens(t2_tokens, a1_toks):
            return True, has1, has2
        acr1 = make_acronym(a1)
        if len(acr1) >= 3 and acr1 in t2_tokens:
            return True, has1, has2
    for a2 in list2:
        a2_toks = _tokenize(a2)
        if _contains_tokens(t1_tokens, a2_toks):
            return True, has1, has2
        acr2 = make_acronym(a2)
        if len(acr2) >= 3 and acr2 in t1_tokens:
            return True, has1, has2

    return False, has1, has2


def _duration_within_tolerance(dur1: int, dur2: int, max_cap: int = 35) -> bool:
    if dur1 <= 0 or dur2 <= 0:
        return True
    dur_diff = abs(dur1 - dur2)
    max_tol = min(max_cap, max(15, int(min(dur1, dur2) * 0.15)))
    return dur_diff <= max_tol


def is_duplicate_song(
    title1: str,
    dur1: int,
    title2: str,
    dur2: int,
    artist1: str = "",
    artist2: str = "",
) -> bool:
    if not title1 or not title2:
        return False

    # Step 0: Variant guard — never merge original with slowed/remix/cover/live/etc.
    v1 = extract_track_variants(title1)
    v2 = extract_track_variants(title2)
    if v1 != v2:
        return False

    # Step 1: Duration guard — never merge snippets with full tracks or radio edits with extended mixes.
    if not _duration_within_tolerance(dur1, dur2):
        return False

    core1 = normalize_core_title(title1)
    core2 = normalize_core_title(title2)
    if not core1 or not core2:
        return False

    # Step 2: Artist matching (feat., ё->е, transliteration, phonetic, acronym, whole-word in title)
    artists_match, has_a1, has_a2 = _artists_match(artist1, title1, artist2, title2)

    # Check inverted SoundCloud upload ("Title - Artist" vs "Artist - Title")
    if not artists_match and has_a1 and has_a2 and dur1 > 0 and dur2 > 0 and abs(dur1 - dur2) <= 15:
        ca1 = clean_string(artist1)
        ca2 = clean_string(artist2)
        if _single_artist_match(ca1, core2) and _single_artist_match(core1, ca2):
            return True

    # Step 3: Core title matching
    # 3a. Exact core title match
    if core1 == core2:
        if has_a1 and has_a2 and not artists_match:
            return False
        return True

    # 3b. Whole-word containment after stripping matched artist/acronym tokens from longer title
    if artists_match:
        toks1 = _tokenize(core1)
        toks2 = _tokenize(core2)
        if len(toks1) != len(toks2):
            longer, shorter, shorter_str = (toks1, toks2, core2) if len(toks1) > len(toks2) else (toks2, toks1, core1)
            trimmed = list(longer)
            for a in _artist_list(artist1, title1) + _artist_list(artist2, title2):
                a_toks = _tokenize(a)
                if _contains_tokens(trimmed, a_toks):
                    trimmed = _remove_tokens(trimmed, a_toks)
                acr = make_acronym(a)
                if len(acr) >= 3 and acr in trimmed:
                    trimmed = [t for t in trimmed if t != acr]
            if trimmed:
                trimmed_str = " ".join(trimmed)
                if trimmed_str == shorter_str or fuzzy_ratio(trimmed_str, shorter_str) >= 88.0:
                    return True
                tr_trimmed = transliterate_ru_to_lat(trimmed_str)
                tr_shorter = transliterate_ru_to_lat(shorter_str)
                if tr_trimmed == tr_shorter or fuzzy_ratio(tr_trimmed, tr_shorter) >= 88.0:
                    return True

    # 3c. Fuzzy core title match (direct + transliterated)
    sim = fuzzy_ratio(core1, core2)
    tr_sim = fuzzy_ratio(transliterate_ru_to_lat(core1), transliterate_ru_to_lat(core2))
    best_sim = max(sim, tr_sim)

    if best_sim >= 86.0:
        if artists_match:
            return True
        if not has_a1 or not has_a2:
            if core1 in GENERIC_SHORT_TITLES or core2 in GENERIC_SHORT_TITLES:
                return False
            return best_sim >= 90.0

    return False


def is_duplicate_track(t1: "UnifiedTrack", t2: "UnifiedTrack") -> bool:
    if not t1 or not t2:
        return False
    if str(t1.track_id) == str(t2.track_id) and t1.source == t2.source:
        return True
    e1 = getattr(t1, "extra", None) or {}
    e2 = getattr(t2, "extra", None) or {}
    title1 = t1.title
    title2 = t2.title
    v1 = (e1.get("version") or "").strip()
    v2 = (e2.get("version") or "").strip()
    if v1 and v1.lower() not in (title1 or "").lower():
        title1 = f"{title1} ({v1})"
    if v2 and v2.lower() not in (title2 or "").lower():
        title2 = f"{title2} ({v2})"
    if is_duplicate_song(title1, t1.duration_sec, title2, t2.duration_sec, t1.artist, t2.artist):
        return True
    raw1 = (e1.get("raw_title") or "").strip()
    raw2 = (e2.get("raw_title") or "").strip()
    if raw1 or raw2:
        p1_art, p1_title = parse_sc_title(raw1, e1.get("uploader") or t1.artist) if raw1 else (t1.artist, title1)
        p2_art, p2_title = parse_sc_title(raw2, e2.get("uploader") or t2.artist) if raw2 else (t2.artist, title2)
        if is_duplicate_song(p1_title, t1.duration_sec, p2_title, t2.duration_sec, p1_art, p2_art):
            return True
    return False


def parse_sc_title(raw_title: str, uploader_name: str) -> Tuple[str, str]:
    """Safely parse SoundCloud titles like 'Artist - Song' without breaking hyphenated words."""
    cleaned = (raw_title or "").strip()
    for pattern in COMPILED_CLEAN:
        cleaned = pattern.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    # 1. Preferred: clearly spaced separator ("Artist - Song", "Artist | Song", "Artist : Song")
    sep_match = re.search(r"\s+(?:[-–—|•]|:)\s+", cleaned)
    if sep_match:
        artist_cand = cleaned[:sep_match.start()].strip()
        title_cand = cleaned[sep_match.end():].strip()
        if len(artist_cand) >= 2 and len(title_cand) >= 2:
            return artist_cand, title_cand

    # 2. Fallback: single-side spaced dash ("Artist -Song" or "Artist- Song"),
    #    avoiding hyphenated words like "Кто-то", "По-настоящему", "Lo-Fi".
    one_side = re.search(r"(?:\s+[-–—]|[-–—]\s+)", cleaned)
    if one_side:
        artist_cand = cleaned[:one_side.start()].strip()
        title_cand = cleaned[one_side.end():].strip()
        left_lower = artist_cand.lower()
        if (
            len(artist_cand) >= 2
            and len(title_cand) >= 2
            and left_lower not in _HYPHEN_PREFIXES
        ):
            return artist_cand, title_cand

    return (uploader_name or "Unknown").strip(), cleaned


def arrange_with_artist_spacing(
    tracks: List["UnifiedTrack"],
    last_artists: Optional[List[str]] = None,
    min_distance: int = 3,
) -> List["UnifiedTrack"]:
    """Arrange tracks so the same artist stays at least min_distance tracks apart."""
    if not tracks:
        return []
    recent = [a.strip().lower() for a in (last_artists or []) if a]
    remaining = list(tracks)
    result: List[UnifiedTrack] = []

    while remaining:
        best_idx = None
        for i, t in enumerate(remaining):
            art = t.artist.strip().lower()
            if not any(art == r for r in recent[-min_distance:]):
                best_idx = i
                break

        if best_idx is None:
            for i, t in enumerate(remaining):
                art = t.artist.strip().lower()
                if not recent or art != recent[-1]:
                    best_idx = i
                    break

        if best_idx is None:
            best_idx = 0

        cand = remaining.pop(best_idx)
        result.append(cand)
        recent.append(cand.artist.strip().lower())

    return result


TrackExtra = Dict[str, Any]


class UnifiedTrack:
    def __init__(
        self,
        track_id: str,
        title: str,
        artist: str,
        duration_sec: int,
        source: str,  # 'yandex', 'soundcloud' or 'local'
        cover_url: str = "",
        stream_url: str = "",
        available: bool = True,
        extra: Optional[TrackExtra] = None,
    ):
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


def _sc_intrinsic_quality(sc: UnifiedTrack) -> float:
    """Quick intrinsic quality metric used to choose the best SoundCloud upload."""
    extra = getattr(sc, "extra", None) or {}
    score = 0.0
    plays = int(extra.get("playback_count") or 0)
    likes = int(extra.get("likes_count") or 0)
    if plays > 0:
        score += min(12.0, math.log10(plays + 1) * 2.2)
    if likes > 0:
        score += min(6.0, math.log10(likes + 1) * 1.5)
    if extra.get("verified"):
        score += 5.0
    if extra.get("has_artwork") or sc.cover_url:
        score += 2.0
    if 0 < sc.duration_sec < 35:
        score -= 25.0
    if sc.duration_sec > 1200:
        score -= 15.0
    if extract_track_variants(sc.title) & UNWANTED_COMMUNITY_VARIANTS:
        score -= 15.0
    return score


def _sc_parsed_pair(sc: UnifiedTrack) -> Tuple[str, str]:
    """Return (artist, title) for a SoundCloud track without double-splitting already parsed titles."""
    extra = getattr(sc, "extra", None) or {}
    if extra.get("raw_title"):
        return sc.artist, sc.title
    return parse_sc_title(sc.title, sc.artist)


def deduplicate_and_merge(yandex_tracks: List[UnifiedTrack], sc_tracks: List[UnifiedTrack]) -> List[UnifiedTrack]:
    """Merge Yandex and SoundCloud tracks while keeping variants separate and picking the best SC upload."""
    unique_yandex = list({(track.source, str(track.track_id)): track for track in yandex_tracks}.values())
    result: List[UnifiedTrack] = list(unique_yandex)

    best_ym_fallback_score: Dict[Tuple[str, str], float] = {}
    accepted_sc_indices: List[Tuple[int, float]] = []
    seen_sc = set()

    for sc in sc_tracks:
        key = (sc.source, str(sc.track_id))
        if key in seen_sc:
            continue
        seen_sc.add(key)

        parsed_artist, parsed_title = _sc_parsed_pair(sc)
        extra = getattr(sc, "extra", None) or {}
        raw_title = extra.get("raw_title") or ""
        uploader = extra.get("uploader") or ""
        sc_duration = sc.duration_sec
        sc_quality = _sc_intrinsic_quality(sc)

        matched_ym: Optional[UnifiedTrack] = None
        for ym in unique_yandex:
            if is_duplicate_song(ym.title, ym.duration_sec, parsed_title, sc_duration, ym.artist, parsed_artist):
                matched_ym = ym
                break
            if raw_title and is_duplicate_song(ym.title, ym.duration_sec, raw_title, sc_duration, ym.artist, uploader):
                matched_ym = ym
                break

        if matched_ym:
            ym_key = (matched_ym.source, str(matched_ym.track_id))
            prev_score = best_ym_fallback_score.get(ym_key, -1e9)
            if not matched_ym.fallback_stream_url or sc_quality > prev_score:
                matched_ym.fallback_stream_url = sc.stream_url
                matched_ym.fallback_source = "SoundCloud"
                matched_ym.fallback_title = raw_title or sc.title
                best_ym_fallback_score[ym_key] = sc_quality
            if not matched_ym.cover_url and sc.cover_url:
                matched_ym.cover_url = sc.cover_url
            continue

        # Check against already accepted unmatched SoundCloud tracks (keep highest quality).
        dup_pos: Optional[int] = None
        for list_idx, existing_idx in enumerate(accepted_sc_indices):
            res_idx, existing_q = existing_idx
            existing = result[res_idx]
            if is_duplicate_song(existing.title, existing.duration_sec, parsed_title, sc_duration, existing.artist, parsed_artist):
                dup_pos = list_idx
                break

        if dup_pos is not None:
            res_idx, existing_q = accepted_sc_indices[dup_pos]
            if sc_quality > existing_q:
                sc.artist = parsed_artist
                sc.title = parsed_title
                result[res_idx] = sc
                accepted_sc_indices[dup_pos] = (res_idx, sc_quality)
        else:
            sc.artist = parsed_artist
            sc.title = parsed_title
            accepted_sc_indices.append((len(result), sc_quality))
            result.append(sc)

    return result
