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
    if matches!(s, "lyric" | "lyrics" | "audio" | "visualizer" | "cover" | "reupload" | "re-upload") {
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
    if s.starts_with("remaster") {
        let rest = s
            .trim_start_matches("remastered")
            .trim_start_matches("remaster")
            .trim();
        return rest.is_empty() || (rest.len() == 4 && rest.chars().all(|c| c.is_ascii_digit()));
    }
    if is_square {
        if s == "hq" || (s.starts_with("320") && s.ends_with("kbps") && s[3..s.len() - 4].trim().is_empty()) {
            return true;
        }
    } else {
        if s == "nightcore" || s == "speed up" || s == "sped up" {
            return true;
        }
        if s.starts_with("slowed") && s.ends_with("reverb") {
            let mid = s["slowed".len()..s.len() - "reverb".len()].trim();
            return mid.is_empty() || mid == "+";
        }
        if s.starts_with("bass") && s.ends_with("boosted") && s[4..s.len() - 7].trim().is_empty() {
            return true;
        }
    }
    false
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
                '(' | ')' | '[' | ']' | '{' | '}' | '_' | '-' | '–' | '—' | ':' | ',' | '.' | '?' | '!' | '/' | '\\' | '|'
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
    let stripped = strip_clean_tags(s);
    collapse_spaces_lower(&stripped, false)
}

pub fn normalize_song_title(title: &str) -> String {
    if title.is_empty() {
        return String::new();
    }
    let lower = title.trim().to_lowercase();
    let stripped = strip_clean_tags(&lower);
    collapse_spaces_lower(&stripped, true)
}

pub fn make_acronym(text: &str) -> String {
    let words: Vec<&str> = text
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
    let mut t1: Vec<String> = s1
        .split_whitespace()
        .map(|w| w.to_lowercase())
        .collect();
    let mut t2: Vec<String> = s2
        .split_whitespace()
        .map(|w| w.to_lowercase())
        .collect();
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

#[derive(Clone, Debug)]
pub struct PreppedTrack {
    pub raw_title_clean: String,
    pub norm_title: String,
    pub clean_artist: String,
    pub artist_acr: String,
    pub duration_sec: i64,
}

impl PreppedTrack {
    pub fn new(title: &str, artist: &str, duration_sec: i64) -> Self {
        let raw_title_clean = clean_string(title);
        let norm_title = normalize_song_title(title);
        let clean_artist = clean_string(artist);
        let artist_acr = make_acronym(&clean_artist);
        Self {
            raw_title_clean,
            norm_title,
            clean_artist,
            artist_acr,
            duration_sec,
        }
    }
}

pub fn is_duplicate_prepped(t1: &PreppedTrack, t2: &PreppedTrack) -> bool {
    let nt1 = &t1.norm_title;
    let nt2 = &t2.norm_title;
    if nt1.is_empty() || nt2.is_empty() {
        return false;
    }

    let ca1 = &t1.clean_artist;
    let ca2 = &t2.clean_artist;
    let acr1 = &t1.artist_acr;
    let acr2 = &t2.artist_acr;

    let rem1 = nt2.replace(nt1.as_str(), "");
    let rem2 = nt1.replace(nt2.as_str(), "");
    let acr_rem1 = make_acronym(rem1.trim());
    let acr_rem2 = make_acronym(rem2.trim());

    let artists_match = (!ca1.is_empty() && !ca2.is_empty())
        && (ca1.contains(ca2.as_str())
            || ca2.contains(ca1.as_str())
            || fuzzy_ratio(ca1, ca2) >= 65.0
            || (!acr1.is_empty() && (acr1 == ca2 || ca2.contains(acr1.as_str())))
            || (!acr2.is_empty() && (acr2 == ca1 || ca1.contains(acr2.as_str())))
            || (nt2.contains(ca1.as_str()) || t2.raw_title_clean.contains(ca1.as_str()))
            || (nt1.contains(ca2.as_str()) || t1.raw_title_clean.contains(ca2.as_str()))
            || (!acr1.is_empty()
                && (nt2.contains(acr1.as_str()) || t2.raw_title_clean.contains(acr1.as_str())))
            || (!acr2.is_empty()
                && (nt1.contains(acr2.as_str()) || t1.raw_title_clean.contains(acr2.as_str())))
            || (!acr_rem1.is_empty() && (acr_rem1 == *ca1 || ca1.contains(acr_rem1.as_str())))
            || (!acr_rem2.is_empty() && (acr_rem2 == *ca2 || ca2.contains(acr_rem2.as_str()))));

    let dur1 = t1.duration_sec;
    let dur2 = t2.duration_sec;
    let dur_diff = if dur1 > 0 && dur2 > 0 {
        (dur1 - dur2).abs()
    } else {
        0
    };
    let dur_match_loose = dur_diff <= 45 || dur1 == 0 || dur2 == 0;
    let generic = generic_short_titles();

    // 1. Exact normalized title match
    if nt1 == nt2 {
        if generic.contains(nt1.as_str()) && !ca1.is_empty() && !ca2.is_empty() && !artists_match {
            return false;
        }
        if !ca1.is_empty()
            && !ca2.is_empty()
            && !artists_match
            && dur1 > 0
            && dur2 > 0
            && dur_diff > 45
            && nt1.chars().count() < 8
            && !nt1.contains("рвота")
            && !nt1.contains("remix")
        {
            return false;
        }
        return true;
    }

    // 2. Containment match
    if (nt1.chars().count() >= 4 && nt2.contains(nt1.as_str()))
        || (nt2.chars().count() >= 4 && nt1.contains(nt2.as_str()))
    {
        if dur_match_loose
            && (artists_match
                || (!ca1.is_empty() && nt2.contains(ca1.as_str()))
                || (!ca2.is_empty() && nt1.contains(ca2.as_str())))
        {
            return true;
        }
        if artists_match && dur1 > 0 && dur2 > 0 && dur_diff <= 15 {
            return true;
        }
        if !ca1.is_empty()
            && (nt2.contains(ca1.as_str())
                || ca2.contains(ca1.as_str())
                || (!acr1.is_empty() && (ca2.contains(acr1.as_str()) || nt2.contains(acr1.as_str()))))
        {
            return true;
        }
        if !ca2.is_empty()
            && (nt1.contains(ca2.as_str())
                || ca1.contains(ca2.as_str())
                || (!acr2.is_empty() && (ca1.contains(acr2.as_str()) || nt1.contains(acr2.as_str()))))
        {
            return true;
        }
        if (dur1 == 0 || dur2 == 0)
            && (artists_match || ca1.is_empty() || ca2.is_empty())
        {
            return true;
        }
    }

    // 3. Fuzzy match on normalized title
    let sim = fuzzy_ratio(nt1, nt2);
    if sim >= 80.0 {
        if dur_match_loose && (artists_match || ca1.is_empty() || ca2.is_empty() || sim >= 90.0) {
            if !artists_match
                && !ca1.is_empty()
                && !ca2.is_empty()
                && (generic.contains(nt1.as_str()) || generic.contains(nt2.as_str()))
            {
                return false;
            }
            return true;
        }
        if (artists_match && dur1 > 0 && dur2 > 0 && dur_diff <= 15)
            || (sim >= 90.0 && (artists_match || ca1.is_empty() || ca2.is_empty()))
        {
            return true;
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
                if check_inverted {
                    let dur_diff = if q.duration_sec > 0 && t_raw.duration_sec > 0 {
                        (q.duration_sec - t_raw.duration_sec).abs()
                    } else {
                        0
                    };
                    if dur_diff <= 35
                        && !q.clean_artist.is_empty()
                        && !q.norm_title.is_empty()
                    {
                        let art_in_sc_title = t_parsed.norm_title.contains(q.clean_artist.as_str());
                        let title_in_sc_art = (!t_parsed.clean_artist.is_empty()
                            && t_parsed.clean_artist.contains(q.norm_title.as_str()))
                            || (!t_raw.clean_artist.is_empty()
                                && t_raw.clean_artist.contains(q.norm_title.as_str()));
                        if art_in_sc_title && title_in_sc_art {
                            return Some(idx);
                        }
                        let art_in_raw = t_raw.norm_title.contains(q.clean_artist.as_str())
                            || (!t_raw.clean_artist.is_empty()
                                && t_raw.clean_artist.contains(q.clean_artist.as_str()));
                        let title_in_parsed = t_parsed.norm_title.contains(q.norm_title.as_str());
                        if art_in_raw && title_in_parsed {
                            return Some(idx);
                        }
                    }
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
        let a = PreppedTrack::new("Рвота (Official Audio)", "Автостопом по фазе сна", 180);
        let b = PreppedTrack::new("Автостопом по фазе сна - Рвота", "апфс", 182);
        assert!(is_duplicate_prepped(&a, &b));
    }

    #[test]
    fn generic_title_different_artists_not_duplicate() {
        let a = PreppedTrack::new("Intro", "Alpha", 120);
        let b = PreppedTrack::new("Intro", "Omega", 122);
        assert!(!is_duplicate_prepped(&a, &b));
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
}
