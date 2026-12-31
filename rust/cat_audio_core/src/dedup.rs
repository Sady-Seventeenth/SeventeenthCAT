use std::collections::HashSet;
use std::sync::OnceLock;

fn generic_short_titles() -> &'static HashSet<&'static str> {
    static SET: OnceLock<HashSet<&'static str>> = OnceLock::new();
    SET.get_or_init(|| {
        [
            "intro", "outro", "skit", "interlude", "prelude", "prologue", "epilogue",
            "track 1", "track 2", "track 3", "bonus track", "untitled", "demo", "instrumental",
            "hello", "time", "stay", "home", "changes", "one", "hero", "angel", "forever",
            "love", "alone", "run", "monster", "ghost", "breath", "alive", "bad", "creep",
            "somewhere", "always", "memories", "sorry", "shine", "stars", "fire", "radio",
            "hold on", "let go", "say yes", "all night", "without you",
            "звезда", "весна", "осень", "дождь", "ночь", "снег", "море", "солнце", "ветер",
            "сердце", "любовь", "память", "свет", "сон", "дом", "голос", "тишина", "город",
            "стена", "время", "песня", "мечта", "мама", "путь", "небо", "птица", "друг",
        ]
        .into_iter()
        .collect()
    })
}

fn is_unknown_artist(s: &str) -> bool {
    matches!(
        s,
        "" | "unknown" | "unknown artist" | "неизвестный исполнитель" | "various artists" | "va"
    )
}

pub fn fold_yo(s: &str) -> String {
    s.chars()
        .map(|c| match c {
            'ё' => 'е',
            'Ё' => 'Е',
            other => other,
        })
        .collect()
}

pub fn transliterate_ru_to_lat(s: &str) -> String {
    let mut out = String::with_capacity(s.len() * 2);
    for ch in fold_yo(s).to_lowercase().chars() {
        match ch {
            'а' => out.push('a'),
            'б' => out.push('b'),
            'в' => out.push('v'),
            'г' => out.push('g'),
            'д' => out.push('d'),
            'е' | 'ё' => out.push('e'),
            'ж' => out.push_str("zh"),
            'з' => out.push('z'),
            'и' => out.push('i'),
            'й' => out.push('y'),
            'к' => out.push('k'),
            'л' => out.push('l'),
            'м' => out.push('m'),
            'н' => out.push('n'),
            'о' => out.push('o'),
            'п' => out.push('p'),
            'р' => out.push('r'),
            'с' => out.push('s'),
            'т' => out.push('t'),
            'у' => out.push('u'),
            'ф' => out.push('f'),
            'х' => out.push('h'),
            'ц' => out.push_str("ts"),
            'ч' => out.push_str("ch"),
            'ш' => out.push_str("sh"),
            'щ' => out.push_str("shch"),
            'ъ' | 'ь' => {}
            'ы' => out.push('y'),
            'э' => out.push('e'),
            'ю' => out.push_str("yu"),
            'я' => out.push_str("ya"),
            other => out.push(other),
        }
    }
    out
}

pub fn phonetic_key(s: &str) -> String {
    let mut lat = transliterate_ru_to_lat(s);
    lat = lat
        .replace("shch", "s")
        .replace("sch", "s")
        .replace("ph", "f")
        .replace("ck", "k")
        .replace("qu", "k")
        .replace('w', "v")
        .replace('c', "k")
        .replace('z', "s")
        .replace('j', "y");
    let mut out = String::with_capacity(lat.len());
    let mut prev: Option<char> = None;
    for ch in lat.chars() {
        if ch.is_ascii_alphanumeric() && Some(ch) != prev {
            out.push(ch);
            prev = Some(ch);
        }
    }
    out
}

/// Pure non-musical upload noise only.
/// Musical variants (slowed, sped up, nightcore, cover, bass boosted, remix)
/// are intentionally preserved so different versions are never conflated.
fn is_junk_tag_content(inner_lower: &str, is_square: bool) -> bool {
    let s = inner_lower.trim();
    if s.is_empty() {
        return false;
    }
    if let Some(after) = s.strip_prefix("official") {
        let rest = after.trim();
        return rest.is_empty()
            || matches!(
                rest,
                "video" | "audio" | "music video" | "lyric video" | "lyrics" | "hd" | "4k"
            );
    }
    if matches!(
        s,
        "lyric"
            | "lyrics"
            | "audio"
            | "visualizer"
            | "reupload"
            | "re-upload"
            | "free download"
            | "out now"
            | "full"
            | "full version"
            | "full song"
            | "full track"
    ) {
        return true;
    }
    let prod_rest = if let Some(r) = s.strip_prefix("prod.") {
        Some(r)
    } else if s.starts_with("prod") && s[4..].starts_with(char::is_whitespace) {
        Some(&s[4..])
    } else {
        None
    };
    if let Some(r) = prod_rest
        && let Some(after_by) = r.trim_start().strip_prefix("by")
        && !after_by.is_empty()
        && (after_by.starts_with(char::is_whitespace) || after_by.starts_with(':'))
    {
        return !after_by.trim().is_empty();
    }
    is_square
        && (s == "hq"
            || (s.starts_with("320") && s.ends_with("kbps") && s[3..s.len() - 4].trim().is_empty()))
}

/// Strips CLEAN_PATTERNS tags like `(Official Video)`, `[HQ]`, `(prod. by X)`, etc.
fn strip_clean_tags(input: &str) -> String {
    let chars: Vec<char> = input.chars().collect();
    let mut out = String::with_capacity(input.len());
    let mut i = 0;
    while i < chars.len() {
        let ch = chars[i];
        if ch == '(' || ch == '[' {
            let close = if ch == '(' { ')' } else { ']' };
            let mut j = i + 1;
            while j < chars.len() && chars[j] != close {
                j += 1;
            }
            if j < chars.len() {
                let inner: String = chars[i + 1..j].iter().collect();
                let inner_lower = inner.to_lowercase();
                if is_junk_tag_content(&inner_lower, ch == '[') {
                    i = j + 1;
                    continue;
                }
            }
        }
        out.push(ch);
        i += 1;
    }
    out
}

fn collapse_spaces_lower(s: &str, replace_punct: bool) -> String {
    let mut out = String::with_capacity(s.len());
    let mut prev_space = true;
    for ch in s.chars() {
        let is_sep = if replace_punct {
            matches!(
                ch,
                '(' | ')' | '[' | ']' | '{' | '}' | '_' | '-' | '–' | '—' | ':' | ',' | '.' | '?' | '!' | '/' | '\\' | '|' | '•'
            ) || ch.is_whitespace()
        } else {
            matches!(ch, '(' | ')' | '[' | ']' | '{' | '}' | '_') || ch.is_whitespace()
        };
        if is_sep {
            if !prev_space {
                out.push(' ');
                prev_space = true;
            }
        } else {
            for lc in ch.to_lowercase() {
                out.push(lc);
            }
            prev_space = false;
        }
    }
    if out.ends_with(' ') {
        out.pop();
    }
    out
}

pub fn clean_string(s: &str) -> String {
    if s.is_empty() {
        return String::new();
    }
    let folded = fold_yo(s);
    let stripped = strip_clean_tags(&folded);
    collapse_spaces_lower(&stripped, false)
}

pub fn normalize_song_title(title: &str) -> String {
    if title.is_empty() {
        return String::new();
    }
    let lower = fold_yo(title.trim()).to_lowercase();
    let stripped = strip_clean_tags(&lower);
    collapse_spaces_lower(&stripped, true)
}

fn tokenize(text: &str) -> Vec<String> {
    fold_yo(text)
        .to_lowercase()
        .split(|c: char| !c.is_alphanumeric())
        .filter(|w| !w.is_empty())
        .map(|w| w.to_string())
        .collect()
}

fn contains_tokens(haystack: &[String], needle: &[String]) -> bool {
    if needle.is_empty() || needle.len() > haystack.len() {
        return false;
    }
    haystack.windows(needle.len()).any(|w| w == needle)
}

fn remove_tokens(haystack: &[String], needle: &[String]) -> Vec<String> {
    if needle.is_empty() || needle.len() > haystack.len() {
        return haystack.to_vec();
    }
    if let Some(pos) = haystack.windows(needle.len()).position(|w| w == needle) {
        let mut out = Vec::with_capacity(haystack.len() - needle.len());
        out.extend_from_slice(&haystack[..pos]);
        out.extend_from_slice(&haystack[pos + needle.len()..]);
        return out;
    }
    haystack.to_vec()
}

fn is_variant_word(tok: &str) -> bool {
    matches!(
        tok,
        "slowed"
            | "reverb"
            | "nightcore"
            | "remix"
            | "rmx"
            | "bootleg"
            | "rework"
            | "acoustic"
            | "unplugged"
            | "instrumental"
            | "karaoke"
            | "mashup"
            | "8d"
            | "16d"
            | "слоуд"
            | "слоуед"
            | "реверб"
            | "спидап"
            | "найткор"
            | "ремикс"
            | "бутлег"
            | "инструментал"
            | "инструментальная"
            | "минус"
            | "минусовка"
            | "караоке"
            | "мэшап"
            | "мешап"
            | "радиоверсия"
            | "лайв"
    ) || tok.starts_with("замедлен")
        || tok.starts_with("ускорен")
        || tok.starts_with("акустик")
        || tok.starts_with("концерт")
        || tok.starts_with("кавер")
}

/// Extract canonical musical variant bitmask for fast equality checks.
pub fn extract_track_variants(title: &str) -> u32 {
    let lower = fold_yo(title).to_lowercase();
    let tokens = tokenize(&lower);
    let mut mask: u32 = 0;

    // Bit flags:
    // 0: slowed, 1: sped_up, 2: nightcore, 3: remix, 4: acoustic,
    // 5: instrumental, 6: karaoke, 7: bass_boosted, 8: 8d, 9: mashup,
    // 10: radio_edit, 11: live, 12: cover, 13: reverb
    for (i, t) in tokens.iter().enumerate() {
        let next = tokens.get(i + 1).map(|s| s.as_str()).unwrap_or("");
        let next2 = tokens.get(i + 2).map(|s| s.as_str()).unwrap_or("");
        if matches!(t.as_str(), "slowed" | "слоуд" | "слоуед")
            || t.starts_with("замедлен")
            || (t == "slow" && next == "down")
        {
            mask |= 1 << 0;
        }
        if matches!(t.as_str(), "спидап")
            || t.starts_with("ускорен")
            || (matches!(t.as_str(), "sped" | "speed") && next == "up")
            || (t == "спид" && next == "ап")
        {
            mask |= 1 << 1;
        }
        if matches!(t.as_str(), "nightcore" | "найткор") {
            mask |= 1 << 2;
        }
        if matches!(t.as_str(), "remix" | "rmx" | "ремикс" | "bootleg" | "бутлег" | "rework")
            || (matches!(t.as_str(), "vip" | "club" | "dub" | "extended") && next == "mix")
        {
            mask |= 1 << 3;
        }
        if matches!(t.as_str(), "acoustic" | "unplugged") || t.starts_with("акустик") {
            mask |= 1 << 4;
        }
        if matches!(t.as_str(), "instrumental" | "минус" | "минусовка")
            || t.starts_with("инструментал")
        {
            mask |= 1 << 5;
        }
        if matches!(t.as_str(), "karaoke" | "караоке") {
            mask |= 1 << 6;
        }
        if matches!(t.as_str(), "bassboosted" | "бассбуст")
            || (t == "bass" && next.starts_with("boost"))
            || (t == "басс" && next.starts_with("буст"))
        {
            mask |= 1 << 7;
        }
        if matches!(t.as_str(), "8d" | "16d") {
            mask |= 1 << 8;
        }
        if matches!(t.as_str(), "mashup" | "мэшап" | "мешап")
            || (t == "mash" && next == "up")
        {
            mask |= 1 << 9;
        }
        if (t == "radio" && next == "edit")
            || (t == "clean" && next == "version")
            || matches!(t.as_str(), "censored" | "радиоверсия")
            || (t == "радио" && next == "версия")
        {
            mask |= 1 << 10;
        }
        if t == "лайв"
            || t.starts_with("концерт")
            || (t == "live" && matches!(next, "at" | "in" | "from" | "version" | "session" | "recording" | "performance"))
        {
            mask |= 1 << 11;
        }
        if t.starts_with("кавер")
            || (t == "lo" && next == "fi" && next2 == "cover")
            || (matches!(
                t.as_str(),
                "piano" | "guitar" | "acoustic" | "vocal" | "drum" | "bass" | "violin" | "russian" | "english" | "metal" | "rock" | "lofi"
            ) && next == "cover")
        {
            mask |= 1 << 12;
        }
    }

    // Check parenthesized/bracketed live, cover, and reverb markers unambiguously.
    let chars: Vec<char> = lower.chars().collect();
    let mut i = 0;
    while i < chars.len() {
        if matches!(chars[i], '(' | '[' | '{') {
            let close = match chars[i] {
                '(' => ')',
                '[' => ']',
                _ => '}',
            };
            let mut j = i + 1;
            while j < chars.len() && chars[j] != close {
                j += 1;
            }
            if j < chars.len() {
                let inner: String = chars[i + 1..j].iter().collect();
                let itoks = tokenize(&inner);
                if itoks.first().map(|s| s.as_str()) == Some("live") {
                    mask |= 1 << 11;
                }
                if itoks.iter().any(|s| s == "cover") {
                    mask |= 1 << 12;
                }
                if itoks.iter().any(|s| s == "reverb" || s == "реверб") {
                    mask |= 1 << 13;
                }
                i = j + 1;
                continue;
            }
        }
        i += 1;
    }

    if lower.contains("+ reverb") || lower.contains("& reverb") || lower.contains("+ реверб") || lower.contains("& реверб") {
        mask |= 1 << 13;
    }

    // Trailing "- live" / "- cover"
    if let Some((_, tail)) = lower.rsplit_once(['-', '–', '—', '|']) {
        let first = tokenize(tail).into_iter().next().unwrap_or_default();
        if first == "live" {
            mask |= 1 << 11;
        } else if first == "cover" {
            mask |= 1 << 12;
        }
    }

    mask
}

/// Find ``marker`` inside a yo-folded, lowercased view of ``s`` and return
/// the matching ``(start_byte, end_byte)`` span strictly on char boundaries
/// of the original string ``s``.
fn find_folded_marker_span(s: &str, marker: &str) -> Option<(usize, usize)> {
    let mut folded = String::with_capacity(s.len());
    let mut byte_map: Vec<(usize, usize)> = Vec::with_capacity(s.len());
    for (orig_start, ch) in s.char_indices() {
        let orig_end = orig_start + ch.len_utf8();
        let ch_folded = match ch {
            'ё' | 'Ё' => 'е',
            _ => ch,
        };
        for lc in ch_folded.to_lowercase() {
            let mut tmp = [0u8; 4];
            let encoded = lc.encode_utf8(&mut tmp);
            folded.push_str(encoded);
            for _ in 0..encoded.len() {
                byte_map.push((orig_start, orig_end));
            }
        }
    }
    let pos = folded.find(marker)?;
    let end_pos = pos + marker.len();
    if pos >= byte_map.len() || end_pos == 0 || end_pos > byte_map.len() {
        return None;
    }
    let orig_start = byte_map[pos].0;
    let orig_end = byte_map[end_pos - 1].1;
    if s.is_char_boundary(orig_start) && s.is_char_boundary(orig_end) && orig_start <= orig_end {
        Some((orig_start, orig_end))
    } else {
        None
    }
}

/// Extract featured artists from `(feat. X)`, `[ft. X]`, or inline `feat. X`.
pub fn extract_featured_artists(title: &str) -> (String, Vec<String>) {
    if title.is_empty() {
        return (String::new(), Vec::new());
    }
    let mut extracted: Vec<String> = Vec::new();
    let chars: Vec<char> = title.chars().collect();
    let mut buf = String::with_capacity(title.len());
    let mut i = 0;
    while i < chars.len() {
        if matches!(chars[i], '(' | '[' | '{') {
            let close = match chars[i] {
                '(' => ')',
                '[' => ']',
                _ => '}',
            };
            let mut j = i + 1;
            while j < chars.len() && chars[j] != close {
                j += 1;
            }
            if j < chars.len() {
                let inner: String = chars[i + 1..j].iter().collect();
                let inner_trim = inner.trim();
                let inner_l = fold_yo(inner_trim).to_lowercase();
                let rest = ["featuring ", "feat. ", "feat ", "ft. ", "ft ", "при уч. "]
                    .iter()
                    .find_map(|prefix| inner_l.strip_prefix(prefix))
                    .map(|r| r.to_string());
                if let Some(feat_str) = rest {
                    for part in split_artists(&feat_str) {
                        let c = clean_string(&part);
                        if !is_unknown_artist(&c) {
                            extracted.push(c);
                        }
                    }
                    buf.push(' ');
                    i = j + 1;
                    continue;
                }
            }
        }
        buf.push(chars[i]);
        i += 1;
    }

    // Inline trailing feat. / ft. / featuring using original char boundaries.
    for marker in [" featuring ", " feat. ", " feat ", " ft. ", " ft ", " при уч. "] {
        if let Some((orig_start, orig_end)) = find_folded_marker_span(&buf, marker) {
            let after = &buf[orig_end..];
            if !after.contains('(') && !after.contains('[') {
                for part in split_artists(after) {
                    let c = clean_string(&part);
                    if !is_unknown_artist(&c) {
                        extracted.push(c);
                    }
                }
                buf.truncate(orig_start);
                break;
            }
        }
    }

    let cleaned = buf.split_whitespace().collect::<Vec<_>>().join(" ");
    (cleaned, extracted)
}

fn split_artists(artist: &str) -> Vec<String> {
    let mut parts: Vec<String> = Vec::new();
    let mut cur = String::new();
    for token in artist.split([',', '&']) {
        let words: Vec<&str> = token.split_whitespace().collect();
        cur.clear();
        let mut wi = 0;
        while wi < words.len() {
            let w = words[wi];
            let wl = w.to_lowercase();
            let next_wl = words.get(wi + 1).map(|s| s.to_lowercase()).unwrap_or_default();
            if wl == "при" && matches!(next_wl.as_str(), "уч." | "уч") {
                if !cur.trim().is_empty() {
                    parts.push(cur.trim().to_string());
                    cur.clear();
                }
                wi += 2;
                continue;
            }
            if matches!(wl.as_str(), "feat." | "feat" | "ft." | "ft" | "featuring" | "vs." | "vs" | "x") {
                if !cur.trim().is_empty() {
                    parts.push(cur.trim().to_string());
                    cur.clear();
                }
            } else {
                if !cur.is_empty() {
                    cur.push(' ');
                }
                cur.push_str(w);
            }
            wi += 1;
        }
        if !cur.trim().is_empty() {
            parts.push(cur.trim().to_string());
        }
    }
    parts
}

fn is_variant_block_text(text: &str) -> bool {
    tokenize(text).iter().any(|tok| {
        is_variant_word(tok)
            || matches!(
                tok.as_str(),
                "sped" | "speed" | "slow" | "down" | "bass" | "boosted" | "bassboosted"
                    | "radio" | "edit" | "clean" | "version" | "cover" | "live"
                    | "remaster" | "remastered" | "reverb" | "реверб"
            )
    })
}

fn strip_variant_blocks(title: &str) -> String {
    let chars: Vec<char> = title.chars().collect();
    let mut out = String::with_capacity(title.len());
    let mut i = 0;
    while i < chars.len() {
        if matches!(chars[i], '(' | '[' | '{') {
            let close = match chars[i] {
                '(' => ')',
                '[' => ']',
                _ => '}',
            };
            let mut j = i + 1;
            while j < chars.len() && chars[j] != close {
                j += 1;
            }
            if j < chars.len() {
                let inner: String = chars[i + 1..j].iter().collect();
                if is_variant_block_text(&inner) {
                    out.push(' ');
                    i = j + 1;
                    continue;
                }
            }
        }
        out.push(chars[i]);
        i += 1;
    }
    if let Some((head, tail)) = out.rsplit_once(['-', '–', '—'])
        && !head.trim().is_empty()
        && is_variant_block_text(tail)
    {
        return head.trim().to_string();
    }
    out
}

fn normalize_core_title(title: &str) -> String {
    let (no_feat, _) = extract_featured_artists(title);
    let stripped = strip_variant_blocks(&no_feat);
    let norm = normalize_song_title(&stripped);
    let filtered: Vec<&str> = norm
        .split_whitespace()
        .filter(|tok| !is_variant_word(tok))
        .filter(|tok| !matches!(*tok, "sped" | "speed" | "slow" | "down" | "bass" | "boosted" | "bassboosted" | "radio" | "edit" | "clean" | "version" | "cover" | "live" | "remaster" | "remastered" | "reverb" | "реверб"))
        .collect();
    if filtered.is_empty() {
        norm
    } else {
        filtered.join(" ")
    }
}

pub fn make_acronym(text: &str) -> String {
    let folded = fold_yo(text);
    let words: Vec<&str> = folded
        .split(|c: char| c.is_whitespace() || matches!(c, '-' | '_' | '.' | ','))
        .filter(|w| !w.is_empty())
        .collect();
    if words.len() <= 1 {
        return String::new();
    }
    let mut acr = String::with_capacity(words.len());
    for w in words {
        if let Some(ch) = w.chars().next() {
            for lc in ch.to_lowercase() {
                acr.push(lc);
            }
        }
    }
    acr
}

fn indel_distance_chars(a: &[char], b: &[char]) -> usize {
    let m = a.len();
    let n = b.len();
    if m == 0 {
        return n;
    }
    if n == 0 {
        return m;
    }
    if m < n {
        return indel_distance_chars(b, a);
    }
    let mut prev: Vec<usize> = (0..=n).collect();
    let mut curr = vec![0usize; n + 1];
    for (i, &ca) in a.iter().enumerate() {
        curr[0] = i + 1;
        for (j, &cb) in b.iter().enumerate() {
            let cost = if ca == cb { 0 } else { 2 };
            curr[j + 1] = (curr[j] + 1).min(prev[j + 1] + 1).min(prev[j] + cost);
        }
        std::mem::swap(&mut prev, &mut curr);
    }
    prev[n]
}

/// Token-sort fuzzy similarity ratio in [0.0, 100.0].
pub fn fuzzy_ratio(s1: &str, s2: &str) -> f64 {
    if s1 == s2 {
        return 100.0;
    }
    let mut t1: Vec<String> = s1.split_whitespace().map(|w| w.to_lowercase()).collect();
    let mut t2: Vec<String> = s2.split_whitespace().map(|w| w.to_lowercase()).collect();
    t1.sort_unstable();
    t2.sort_unstable();
    let j1 = t1.join(" ");
    let j2 = t2.join(" ");
    if j1 == j2 {
        return 100.0;
    }
    let c1: Vec<char> = j1.chars().collect();
    let c2: Vec<char> = j2.chars().collect();
    let total = c1.len() + c2.len();
    if total == 0 {
        return 100.0;
    }
    let dist = indel_distance_chars(&c1, &c2);
    let matches = total.saturating_sub(dist);
    (matches as f64) * 100.0 / (total as f64)
}

fn single_artist_match(a1: &str, a2: &str) -> bool {
    if a1.is_empty() || a2.is_empty() {
        return false;
    }
    if a1 == a2 {
        return true;
    }
    if fuzzy_ratio(a1, a2) >= 84.0 {
        return true;
    }
    let tr1 = transliterate_ru_to_lat(a1);
    let tr2 = transliterate_ru_to_lat(a2);
    if tr1 == tr2 || fuzzy_ratio(&tr1, &tr2) >= 85.0 {
        return true;
    }
    let pk1 = phonetic_key(a1);
    let pk2 = phonetic_key(a2);
    if pk1.len() >= 4 && pk2.len() >= 4 && pk1 == pk2 {
        return true;
    }
    let acr1 = make_acronym(a1);
    let acr2 = make_acronym(a2);
    if !acr1.is_empty() && (acr1 == a2 || acr1 == tr2) {
        return true;
    }
    if !acr2.is_empty() && (acr2 == a1 || acr2 == tr1) {
        return true;
    }
    false
}

#[derive(Clone, Debug)]
pub struct PreppedTrack {
    pub core_title: String,
    pub core_translit: String,
    pub title_tokens: Vec<String>,
    pub clean_artist: String,
    pub artists: Vec<String>,
    pub variants: u32,
    pub duration_sec: i64,
}

impl PreppedTrack {
    pub fn new(title: &str, artist: &str, duration_sec: i64) -> Self {
        let core_title = normalize_core_title(title);
        let core_translit = transliterate_ru_to_lat(&core_title);
        let title_tokens = tokenize(title);
        let clean_artist = clean_string(artist);
        let variants = extract_track_variants(title);

        let mut artists: Vec<String> = Vec::new();
        for p in split_artists(artist) {
            let c = clean_string(&p);
            if !is_unknown_artist(&c) && !artists.contains(&c) {
                artists.push(c);
            }
        }
        let (_, feat) = extract_featured_artists(title);
        for fa in feat {
            if !is_unknown_artist(&fa) && !artists.contains(&fa) {
                artists.push(fa);
            }
        }

        Self {
            core_title,
            core_translit,
            title_tokens,
            clean_artist,
            artists,
            variants,
            duration_sec,
        }
    }
}

fn duration_within_tolerance(dur1: i64, dur2: i64, max_cap: i64) -> bool {
    if dur1 <= 0 || dur2 <= 0 {
        return true;
    }
    let min_d = dur1.min(dur2);
    let max_tol = max_cap.min(15.max(min_d * 15 / 100));
    (dur1 - dur2).abs() <= max_tol
}

fn artists_match(t1: &PreppedTrack, t2: &PreppedTrack) -> bool {
    for a1 in &t1.artists {
        for a2 in &t2.artists {
            if single_artist_match(a1, a2) {
                return true;
            }
        }
    }
    for a1 in &t1.artists {
        let a1_toks = tokenize(a1);
        if contains_tokens(&t2.title_tokens, &a1_toks) {
            return true;
        }
        let acr = make_acronym(a1);
        if acr.chars().count() >= 3 && t2.title_tokens.iter().any(|tok| tok == &acr) {
            return true;
        }
    }
    for a2 in &t2.artists {
        let a2_toks = tokenize(a2);
        if contains_tokens(&t1.title_tokens, &a2_toks) {
            return true;
        }
        let acr = make_acronym(a2);
        if acr.chars().count() >= 3 && t1.title_tokens.iter().any(|tok| tok == &acr) {
            return true;
        }
    }
    false
}

pub fn is_duplicate_prepped(t1: &PreppedTrack, t2: &PreppedTrack) -> bool {
    if t1.core_title.is_empty() || t2.core_title.is_empty() {
        return false;
    }

    // Step 0: Variant guard
    if t1.variants != t2.variants {
        return false;
    }

    // Step 1: Duration guard
    if !duration_within_tolerance(t1.duration_sec, t2.duration_sec, 35) {
        return false;
    }

    let has1 = !t1.artists.is_empty();
    let has2 = !t2.artists.is_empty();
    let a_match = artists_match(t1, t2);

    // Inverted "Title - Artist" vs "Artist - Title" check
    if !a_match && has1 && has2 && t1.duration_sec > 0 && t2.duration_sec > 0 && (t1.duration_sec - t2.duration_sec).abs() <= 15
        && single_artist_match(&t1.clean_artist, &t2.core_title)
        && single_artist_match(&t1.core_title, &t2.clean_artist)
    {
        return true;
    }

    let generic = generic_short_titles();

    // 3a. Exact core title match
    if t1.core_title == t2.core_title {
        if has1 && has2 && !a_match {
            return false;
        }
        return true;
    }

    // 3b. Whole-word containment after stripping matched artist/acronym tokens
    if a_match {
        let toks1 = tokenize(&t1.core_title);
        let toks2 = tokenize(&t2.core_title);
        if toks1.len() != toks2.len() {
            let (longer, shorter_str) = if toks1.len() > toks2.len() {
                (toks1, &t2.core_title)
            } else {
                (toks2, &t1.core_title)
            };
            let mut trimmed = longer;
            for a in t1.artists.iter().chain(t2.artists.iter()) {
                let a_toks = tokenize(a);
                if contains_tokens(&trimmed, &a_toks) {
                    trimmed = remove_tokens(&trimmed, &a_toks);
                }
                let acr = make_acronym(a);
                if acr.chars().count() >= 3 {
                    trimmed.retain(|tok| tok != &acr);
                }
            }
            if !trimmed.is_empty() {
                let trimmed_str = trimmed.join(" ");
                if &trimmed_str == shorter_str || fuzzy_ratio(&trimmed_str, shorter_str) >= 88.0 {
                    return true;
                }
                let tr_trimmed = transliterate_ru_to_lat(&trimmed_str);
                let tr_shorter = transliterate_ru_to_lat(shorter_str);
                if tr_trimmed == tr_shorter || fuzzy_ratio(&tr_trimmed, &tr_shorter) >= 88.0 {
                    return true;
                }
            }
        }
    }

    // 3c. Fuzzy core title match (direct + transliterated)
    let sim = fuzzy_ratio(&t1.core_title, &t2.core_title);
    let tr_sim = fuzzy_ratio(&t1.core_translit, &t2.core_translit);
    let best_sim = sim.max(tr_sim);

    if best_sim >= 86.0 {
        if a_match {
            return true;
        }
        if !has1 || !has2 {
            if generic.contains(t1.core_title.as_str()) || generic.contains(t2.core_title.as_str()) {
                return false;
            }
            return best_sim >= 90.0;
        }
    }

    false
}

/// Match each `(title, artist, duration)` query against targets `(raw_title, raw_artist, parsed_title, parsed_artist, duration)`.
pub fn match_tracks_batch(
    queries: &[(String, String, i64)],
    targets: &[(String, String, String, String, i64)],
    check_inverted: bool,
) -> Vec<Option<usize>> {
    let prepped_q: Vec<PreppedTrack> = queries
        .iter()
        .map(|(t, a, d)| PreppedTrack::new(t, a, *d))
        .collect();
    let prepped_t: Vec<(PreppedTrack, PreppedTrack)> = targets
        .iter()
        .map(|(rt, ra, pt, pa, d)| (PreppedTrack::new(rt, ra, *d), PreppedTrack::new(pt, pa, *d)))
        .collect();

    prepped_q
        .iter()
        .map(|q| {
            for (idx, (t_raw, t_parsed)) in prepped_t.iter().enumerate() {
                if is_duplicate_prepped(q, t_raw) || is_duplicate_prepped(q, t_parsed) {
                    return Some(idx);
                }
                if check_inverted
                    && q.variants == t_parsed.variants
                    && duration_within_tolerance(q.duration_sec, t_raw.duration_sec, 35)
                    && !q.clean_artist.is_empty()
                    && !q.core_title.is_empty()
                    && single_artist_match(&q.clean_artist, &t_parsed.core_title)
                    && (single_artist_match(&q.core_title, &t_parsed.clean_artist)
                        || single_artist_match(&q.core_title, &t_raw.clean_artist))
                {
                    return Some(idx);
                }
            }
            None
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strips_official_tags_and_matches_unicode() {
        let a = PreppedTrack::new("Песня (Official Audio)", "Автостопом по фазе сна", 180);
        let b = PreppedTrack::new("Автостопом по фазе сна - Песня", "апфс", 182);
        assert!(is_duplicate_prepped(&a, &b));
    }

    #[test]
    fn generic_title_different_artists_not_duplicate() {
        let a = PreppedTrack::new("Intro", "Alpha", 120);
        let b = PreppedTrack::new("Intro", "Omega", 122);
        assert!(!is_duplicate_prepped(&a, &b));
    }

    #[test]
    fn same_non_generic_title_different_artists_not_duplicate() {
        let a = PreppedTrack::new("Сахарная пудра", "Artist One", 150);
        let b = PreppedTrack::new("Сахарная пудра", "Artist Two", 151);
        assert!(!is_duplicate_prepped(&a, &b));
    }

    #[test]
    fn variants_are_never_merged_with_original() {
        let orig = PreppedTrack::new("Ночь", "KSB muzic", 180);
        let slowed = PreppedTrack::new("Ночь (Slowed + Reverb)", "KSB muzic", 185);
        let remix = PreppedTrack::new("Ночь (Remix)", "KSB muzic", 180);
        let cover = PreppedTrack::new("Ночь (Cover)", "KSB muzic", 180);
        let nightcore = PreppedTrack::new("Ночь (Nightcore)", "KSB muzic", 180);
        assert!(!is_duplicate_prepped(&orig, &slowed));
        assert!(!is_duplicate_prepped(&orig, &remix));
        assert!(!is_duplicate_prepped(&orig, &cover));
        assert!(!is_duplicate_prepped(&orig, &nightcore));
    }

    #[test]
    fn handles_yo_translit_feat_and_acronyms() {
        let a = PreppedTrack::new("Чёрный снег", "Кишлак", 200);
        let b = PreppedTrack::new("Черный снег (feat. Friend)", "Kishlak", 204);
        assert!(is_duplicate_prepped(&a, &b));

        let c = PreppedTrack::new("Ночь", "КСБ музик", 190);
        let d = PreppedTrack::new("Ночь", "KSB muzic", 192);
        assert!(is_duplicate_prepped(&c, &d));
    }

    #[test]
    fn rejects_snippet_vs_full_track() {
        let full = PreppedTrack::new("Ночь", "KSB muzic", 200);
        let snip = PreppedTrack::new("Ночь", "KSB muzic", 30);
        assert!(!is_duplicate_prepped(&full, &snip));
    }

    #[test]
    fn batch_matcher_finds_expected_indices() {
        let queries = vec![
            ("Song A".to_string(), "Band X".to_string(), 200),
            ("Unmatched".to_string(), "Nobody".to_string(), 150),
        ];
        let targets = vec![(
            "Band X - Song A [HQ]".to_string(),
            "uploader".to_string(),
            "Song A".to_string(),
            "Band X".to_string(),
            202,
        )];
        let res = match_tracks_batch(&queries, &targets, false);
        assert_eq!(res, vec![Some(0), None]);
    }

    #[test]
    fn batch_matcher_handles_inverted_titles_and_acronyms() {
        assert_eq!(make_acronym("Автостопом По Фазе Сна"), "апфс");
        assert_eq!(make_acronym("SingleWord"), "");
        assert_eq!(clean_string("Track (Official Video) [HQ]"), "track");

        let queries = vec![("Sunset".to_string(), "Midnight".to_string(), 210)];
        let targets = vec![(
            "Sunset - Midnight".to_string(),
            "Random Uploader".to_string(),
            "Midnight".to_string(),
            "Sunset".to_string(),
            215,
        )];
        assert_eq!(match_tracks_batch(&queries, &targets, true), vec![Some(0)]);
    }

    #[test]
    fn extract_featured_artists_unicode_length_changing_case_no_panic() {
        let (clean1, feats1) = extract_featured_artists("İstanbül (feat. İrem)");
        assert!(!clean1.is_empty());
        assert!(!feats1.is_empty());

        let (clean2, feats2) = extract_featured_artists("ẞong feat. İrem");
        assert_eq!(clean2, "ẞong");
        assert_eq!(feats2.len(), 1);
    }

    #[test]
    fn dedup_parity_variants_core_title_and_pri_uch() {
        assert_eq!(normalize_core_title("Song (Slowed by DJ X)"), "song");
        assert_eq!(normalize_core_title("Song - slowed + reverb"), "song");
        assert_ne!(extract_track_variants("Track (Lo-Fi Cover)"), 0);
        assert_ne!(extract_track_variants("Track (bassboosted)"), 0);
        assert_ne!(extract_track_variants("Track (радио-версия)"), 0);
        assert_ne!(extract_track_variants("Track (mash-up)"), 0);
        assert_eq!(split_artists("Артист1 при уч. Артист2"), vec!["Артист1", "Артист2"]);
    }
}
