from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .deduplicator import (
    UnifiedTrack,
    clean_string,
    deduplicate_and_merge,
    normalize_song_title,
)
from .search_ranker import deduplicate_within_source

logger = logging.getLogger(__name__)

_FEAT_PARENS_RE = re.compile(
    r"[\(\[\{]\s*((?:feat\.?|ft\.?|featuring)\s+[^\)\]\}]*?)[\)\]\}]",
    re.IGNORECASE,
)
_ARTIST_SPLIT_RE = re.compile(
    r"(?:\s+(?:feat\.?|ft\.?|featuring|vs\.?|x)\s+|\s*,\s*|\s+&\s+)",
    re.IGNORECASE,
)


@dataclass
class ArtistAlbum:
    album_id: str
    title: str
    artist: str
    year: int = 0
    track_count: int = 0
    cover_url: str = ""
    source: str = "yandex"
    permalink_url: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ArtistProfile:
    name: str
    avatar_url: str = ""
    source: str = "yandex"
    ym_artist_id: Optional[str] = None
    sc_user_id: Optional[str] = None
    genres: List[str] = field(default_factory=list)
    albums: List[ArtistAlbum] = field(default_factory=list)
    popular_tracks: List[UnifiedTrack] = field(default_factory=list)
    ym_tracks: List[UnifiedTrack] = field(default_factory=list)
    sc_tracks: List[UnifiedTrack] = field(default_factory=list)
    extra: Dict[str, Any] = field(default_factory=dict)


def _split_artist_string(text: str) -> List[str]:
    if not text or not isinstance(text, str):
        return []
    prepared = _FEAT_PARENS_RE.sub(r" \1 ", text.strip())
    parts = _ARTIST_SPLIT_RE.split(prepared)
    seen = set()
    result: List[str] = []
    for part in parts:
        cleaned = re.sub(r"\s+", " ", part).strip(" ,;-")
        if not cleaned:
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            result.append(cleaned)
    return result


def parse_track_artists(track) -> List[dict]:
    """Extract artist entries [{'name', 'source', 'ym_artist_id', 'sc_user_id'}] from a track."""
    if track is None:
        return []

    if isinstance(track, str):
        return [
            {"name": name, "source": "yandex", "ym_artist_id": None, "sc_user_id": None}
            for name in _split_artist_string(track)
        ]

    source = getattr(track, "source", "") or "yandex"
    extra = getattr(track, "extra", None) or {}

    ym_track = extra.get("yandex_track")
    ym_artists = getattr(ym_track, "artists", None) if ym_track is not None else None
    if ym_artists:
        parsed: List[dict] = []
        seen = set()
        for artist_obj in ym_artists:
            name = (getattr(artist_obj, "name", None) or "").strip()
            if not name:
                continue
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            aid = getattr(artist_obj, "id", None)
            parsed.append(
                {
                    "name": name,
                    "source": "yandex",
                    "ym_artist_id": str(aid) if aid is not None else None,
                    "sc_user_id": None,
                }
            )
        if parsed:
            return parsed

    sc_raw = extra.get("sc_raw")
    sc_user = sc_raw.get("user") if isinstance(sc_raw, dict) else None
    sc_uid = None
    sc_username = ""
    if isinstance(sc_user, dict):
        raw_id = sc_user.get("id")
        sc_uid = str(raw_id) if raw_id is not None else None
        sc_username = (sc_user.get("username") or "").strip()

    raw_artist = (getattr(track, "artist", None) or "").strip()
    if not raw_artist and sc_username:
        return [
            {
                "name": sc_username,
                "source": "soundcloud",
                "ym_artist_id": None,
                "sc_user_id": sc_uid,
            }
        ]

    names = _split_artist_string(raw_artist)
    if not names and sc_username:
        names = [sc_username]

    result: List[dict] = []
    for name in names:
        matched_sc_uid = None
        if sc_uid is not None and source == "soundcloud":
            if sc_username:
                if name.lower() == sc_username.lower():
                    matched_sc_uid = sc_uid
            elif len(names) == 1:
                matched_sc_uid = sc_uid
        result.append(
            {
                "name": name,
                "source": source,
                "ym_artist_id": None,
                "sc_user_id": matched_sc_uid,
            }
        )
    return result


def _norm_name(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def _compact_name(name: str) -> str:
    return re.sub(r"[^a-z0-9а-яё]+", "", (name or "").lower())


def _artist_names_match(candidate: str, target: str) -> bool:
    if not candidate or not target:
        return False
    if _norm_name(candidate) == _norm_name(target):
        return True
    cand_clean = clean_string(candidate)
    targ_clean = clean_string(target)
    if targ_clean and cand_clean == targ_clean:
        return True
    cand_compact = _compact_name(candidate)
    targ_compact = _compact_name(target)
    if not cand_compact or not targ_compact:
        return False
    if cand_compact == targ_compact:
        return True
    if len(cand_compact) >= 6 and len(targ_compact) >= 6:
        if cand_compact.replace("z", "s") == targ_compact.replace("z", "s"):
            return True
    return False


def _extract_ym_cover(cover_obj, og_image: Optional[str] = None, size: str = "400x400") -> str:
    uri = None
    if cover_obj is not None:
        uri = getattr(cover_obj, "uri", None)
        if not uri:
            items_uri = getattr(cover_obj, "items_uri", None)
            if items_uri:
                uri = items_uri[0]
    if not uri:
        uri = og_image
    if not uri:
        return ""
    uri_str = str(uri).replace("%%", size)
    if uri_str.startswith("http://") or uri_str.startswith("https://"):
        return uri_str
    return f"https://{uri_str.lstrip('/')}"


def _upgrade_sc_image(url: str) -> str:
    if not url:
        return ""
    return url.replace("-large.", "-t500x500.") if "-large." in url else url


def _parse_sc_year(item: dict) -> int:
    for key in ("release_date", "display_date", "created_at"):
        val = item.get(key)
        if isinstance(val, str) and len(val) >= 4 and val[:4].isdigit():
            return int(val[:4])
    return 0


class ArtistBackend:
    def __init__(self, ym_backend=None, fb_backend=None):
        self.ym_backend = ym_backend
        self.fb_backend = fb_backend

    @staticmethod
    def _track_belongs_to_artist(
        track: UnifiedTrack,
        artist_name: str,
        ym_artist_id: Optional[str] = None,
        sc_user_id: Optional[str] = None,
    ) -> bool:
        if track is None:
            return False

        target_norm = _norm_name(artist_name)
        target_clean = clean_string(artist_name)
        extra = getattr(track, "extra", None) or {}

        ym_track = extra.get("yandex_track")
        if ym_track is not None:
            ym_artists = getattr(ym_track, "artists", None) or []
            for a in ym_artists:
                aid = getattr(a, "id", None)
                if ym_artist_id and aid is not None and str(aid) == str(ym_artist_id):
                    return True
                aname = getattr(a, "name", None) or ""
                if _artist_names_match(aname, artist_name):
                    return True
            if ym_artists:
                return False

        sc_raw = extra.get("sc_raw")
        if isinstance(sc_raw, dict) and sc_user_id:
            sc_user = sc_raw.get("user") or {}
            if isinstance(sc_user, dict) and sc_user.get("id") is not None:
                if str(sc_user.get("id")) == str(sc_user_id):
                    return True

        for entry in parse_track_artists(track):
            ename = entry.get("name") or ""
            if _artist_names_match(ename, artist_name):
                return True
            if sc_user_id and entry.get("sc_user_id") and str(entry["sc_user_id"]) == str(sc_user_id):
                return True
            if ym_artist_id and entry.get("ym_artist_id") and str(entry["ym_artist_id"]) == str(ym_artist_id):
                return True

        return False

    def _fetch_ym_artist(self, artist_name: str, ym_artist_id: Optional[str] = None) -> dict:
        empty = {
            "ym_artist_id": ym_artist_id,
            "name": "",
            "avatar_url": "",
            "genres": [],
            "albums": [],
            "popular_tracks": [],
        }
        ym = self.ym_backend
        client = getattr(ym, "client", None) if ym is not None else None
        if client is None or getattr(ym, "_closed", False):
            return empty

        try:
            resolved_id = str(ym_artist_id) if ym_artist_id else None
            if not resolved_id and artist_name.strip():
                search_res = client.search(artist_name.strip(), type_="artist")
                artists_block = getattr(search_res, "artists", None) if search_res else None
                results = getattr(artists_block, "results", None) or []
                if results:
                    target_norm = _norm_name(artist_name)
                    best = next(
                        (a for a in results if _norm_name(getattr(a, "name", "") or "") == target_norm),
                        results[0],
                    )
                    if getattr(best, "id", None) is not None:
                        resolved_id = str(best.id)

            if not resolved_id:
                return empty

            brief = client.artists_brief_info(resolved_id)
            if not brief:
                return empty

            artist_obj = getattr(brief, "artist", None)
            name = (getattr(artist_obj, "name", None) or artist_name or "").strip()
            resolved_id = str(getattr(artist_obj, "id", None) or resolved_id)

            avatar_url = _extract_ym_cover(
                getattr(artist_obj, "cover", None),
                getattr(artist_obj, "og_image", None),
            )
            if not avatar_url:
                all_covers = getattr(brief, "all_covers", None) or []
                if all_covers:
                    avatar_url = _extract_ym_cover(all_covers[0])

            genres = [str(g) for g in (getattr(artist_obj, "genres", None) or []) if g]

            popular_tracks: List[UnifiedTrack] = []
            seen_ym_ids = set()
            for t in (getattr(brief, "popular_tracks", None) or []):
                if t is not None:
                    ut = ym.unify_track(t)
                    tid = str(ut.track_id)
                    if tid not in seen_ym_ids:
                        seen_ym_ids.add(tid)
                        popular_tracks.append(ut)

            if hasattr(client, "artists_tracks"):
                try:
                    full_res = client.artists_tracks(resolved_id, page=0, page_size=50)
                    raw_more = getattr(full_res, "tracks", None) if full_res is not None else None
                    if isinstance(raw_more, (list, tuple)):
                        for t in raw_more:
                            if t is None:
                                continue
                            ut = ym.unify_track(t)
                            tid = str(ut.track_id)
                            if tid not in seen_ym_ids:
                                seen_ym_ids.add(tid)
                                popular_tracks.append(ut)
                except Exception as error:
                    logger.debug("Yandex artists_tracks fetch failed for %s: %s", resolved_id, error)

            albums: List[ArtistAlbum] = []
            seen_album_ids = set()
            raw_albums = list(getattr(brief, "albums", None) or []) + list(getattr(brief, "last_releases", None) or [])
            for alb in raw_albums:
                if alb is None or getattr(alb, "id", None) is None:
                    continue
                aid = str(alb.id)
                if aid in seen_album_ids:
                    continue
                seen_album_ids.add(aid)
                alb_artists = ", ".join(
                    a.name for a in (getattr(alb, "artists", None) or []) if getattr(a, "name", None)
                ) or name
                cover_uri = getattr(alb, "cover_uri", None) or getattr(alb, "og_image", None)
                cover_url = _extract_ym_cover(getattr(alb, "cover", None), cover_uri, size="300x300")
                albums.append(
                    ArtistAlbum(
                        album_id=aid,
                        title=getattr(alb, "title", None) or "Без названия",
                        artist=alb_artists,
                        year=int(getattr(alb, "year", None) or 0),
                        track_count=int(getattr(alb, "track_count", None) or 0),
                        cover_url=cover_url,
                        source="yandex",
                        permalink_url=f"https://music.yandex.ru/album/{aid}",
                        extra={"ym_album": alb},
                    )
                )

            return {
                "ym_artist_id": resolved_id,
                "name": name,
                "avatar_url": avatar_url,
                "genres": genres,
                "albums": albums,
                "popular_tracks": popular_tracks,
            }
        except Exception as error:
            logger.debug("Yandex artist fetch failed for %r: %s", artist_name, error)
            return empty

    def _fetch_sc_artist(self, artist_name: str, sc_user_id: Optional[str] = None) -> dict:
        empty = {
            "sc_user_id": sc_user_id,
            "name": "",
            "avatar_url": "",
            "albums": [],
            "popular_tracks": [],
        }
        fb = self.fb_backend
        if fb is None or getattr(fb, "_closed", False) or not hasattr(fb, "_public_api_get"):
            return empty

        try:
            resolved_id = str(sc_user_id) if sc_user_id else None
            user_data: Optional[dict] = None

            if not resolved_id and artist_name.strip():
                r = fb._public_api_get(
                    "https://api-v2.soundcloud.com/search/users",
                    params_builder=lambda cid: {"q": artist_name.strip(), "client_id": cid, "limit": 10},
                    timeout=6,
                )
                if r is not None and r.status_code == 200:
                    users = (r.json() or {}).get("collection") or []
                    if users:
                        def _user_sort_key(u: dict):
                            uname = u.get("username") or ""
                            matched = 1 if _artist_names_match(uname, artist_name) else 0
                            has_tracks = 1 if int(u.get("track_count") or 0) > 0 else 0
                            exact = 1 if _norm_name(uname) == _norm_name(artist_name) else 0
                            followers = int(u.get("followers_count") or 0)
                            return (matched and has_tracks, has_tracks, matched, exact, followers)

                        user_data = max(users, key=_user_sort_key)
                        if user_data.get("id") is not None:
                            resolved_id = str(user_data["id"])

            sc_name = artist_name.strip()
            avatar_url = ""
            popular_tracks: List[UnifiedTrack] = []
            seen_sc_ids = set()
            albums: List[ArtistAlbum] = []

            if resolved_id:
                if user_data is None:
                    r_user = fb._public_api_get(
                        f"https://api-v2.soundcloud.com/users/{resolved_id}",
                        timeout=6,
                    )
                    if r_user is not None and r_user.status_code == 200:
                        user_data = r_user.json() or {}

                user_data = user_data or {}
                sc_name = (user_data.get("username") or artist_name or "").strip()
                avatar_url = _upgrade_sc_image(user_data.get("avatar_url") or "")

                r_top = fb._public_api_get(
                    f"https://api-v2.soundcloud.com/users/{resolved_id}/toptracks",
                    params_builder=lambda cid: {"limit": 40, "client_id": cid},
                    timeout=6,
                )
                if r_top is not None and r_top.status_code == 200:
                    for item in (r_top.json() or {}).get("collection") or []:
                        t = fb._parse_sc_track(item)
                        if t is not None and str(t.track_id) not in seen_sc_ids:
                            seen_sc_ids.add(str(t.track_id))
                            popular_tracks.append(t)

                if len(popular_tracks) < 15:
                    r_tracks = fb._public_api_get(
                        f"https://api-v2.soundcloud.com/users/{resolved_id}/tracks",
                        params_builder=lambda cid: {"limit": 40, "client_id": cid},
                        timeout=6,
                    )
                    if r_tracks is not None and r_tracks.status_code == 200:
                        for item in (r_tracks.json() or {}).get("collection") or []:
                            t = fb._parse_sc_track(item)
                            if t is not None and str(t.track_id) not in seen_sc_ids:
                                seen_sc_ids.add(str(t.track_id))
                                popular_tracks.append(t)

                r_alb = fb._public_api_get(
                    f"https://api-v2.soundcloud.com/users/{resolved_id}/albums",
                    params_builder=lambda cid: {"limit": 25, "client_id": cid},
                    timeout=6,
                )
                if r_alb is not None and r_alb.status_code == 200:
                    for item in (r_alb.json() or {}).get("collection") or []:
                        if not isinstance(item, dict) or not item.get("id"):
                            continue
                        alb_user = item.get("user") or {}
                        cover = item.get("artwork_url") or alb_user.get("avatar_url") or ""
                        albums.append(
                            ArtistAlbum(
                                album_id=str(item["id"]),
                                title=item.get("title") or "Untitled",
                                artist=alb_user.get("username") or sc_name,
                                year=_parse_sc_year(item),
                                track_count=int(item.get("track_count") or len(item.get("tracks") or [])),
                                cover_url=_upgrade_sc_image(cover),
                                source="soundcloud",
                                permalink_url=item.get("permalink_url") or "",
                                extra={"sc_album": item},
                            )
                        )

            # Fallback when official SoundCloud profile is Go+ SNIP-only or missing.
            if len(popular_tracks) < 12 and hasattr(fb, "search_tracks"):
                queries = []
                for q in (artist_name.strip(), sc_name.strip()):
                    if q and q.lower() not in {x.lower() for x in queries}:
                        queries.append(q)
                for q in queries:
                    try:
                        found = fb.search_tracks(q, limit=40) or []
                    except Exception as error:
                        logger.debug("SoundCloud search fallback failed for %r: %s", q, error)
                        found = []
                    for t in found:
                        if t is None or str(t.track_id) in seen_sc_ids:
                            continue
                        if self._track_belongs_to_artist(t, artist_name, None, resolved_id) or (
                            sc_name and self._track_belongs_to_artist(t, sc_name, None, resolved_id)
                        ):
                            seen_sc_ids.add(str(t.track_id))
                            popular_tracks.append(t)

            # Deduplicate SoundCloud tracks by normalized title, preferring full-length (>30s).
            deduped_sc: List[UnifiedTrack] = []
            by_title: Dict[str, int] = {}
            for t in popular_tracks:
                norm_title = normalize_song_title(t.title)
                if not norm_title:
                    deduped_sc.append(t)
                    continue
                if norm_title not in by_title:
                    by_title[norm_title] = len(deduped_sc)
                    deduped_sc.append(t)
                else:
                    existing_idx = by_title[norm_title]
                    existing = deduped_sc[existing_idx]
                    ex_dur = int(existing.duration_sec or 0)
                    new_dur = int(t.duration_sec or 0)
                    if (ex_dur <= 30 < new_dur) or (ex_dur <= 30 and new_dur > ex_dur):
                        deduped_sc[existing_idx] = t

            return {
                "sc_user_id": resolved_id,
                "name": sc_name if (resolved_id or deduped_sc) else "",
                "avatar_url": avatar_url,
                "albums": albums,
                "popular_tracks": deduped_sc,
            }
        except Exception as error:
            logger.debug("SoundCloud artist fetch failed for %r: %s", artist_name, error)
            return empty

    def fetch_artist_profile(
        self,
        artist_name: str,
        preferred_source: str = "yandex",
        ym_artist_id: Optional[str] = None,
        sc_user_id: Optional[str] = None,
    ) -> ArtistProfile:
        with ThreadPoolExecutor(max_workers=2) as pool:
            ym_future = pool.submit(self._fetch_ym_artist, artist_name, ym_artist_id)
            sc_future = pool.submit(self._fetch_sc_artist, artist_name, sc_user_id)
            ym_data = ym_future.result()
            sc_data = sc_future.result()

        resolved_ym_id = ym_data.get("ym_artist_id")
        resolved_sc_id = sc_data.get("sc_user_id")

        if preferred_source == "soundcloud":
            name = sc_data.get("name") or ym_data.get("name") or artist_name
            avatar_url = sc_data.get("avatar_url") or ym_data.get("avatar_url") or ""
            source = "soundcloud" if sc_data.get("name") or resolved_sc_id else "yandex"
        else:
            name = ym_data.get("name") or sc_data.get("name") or artist_name
            avatar_url = ym_data.get("avatar_url") or sc_data.get("avatar_url") or ""
            source = "yandex" if ym_data.get("name") or resolved_ym_id else "soundcloud"

        ym_tracks = [
            t
            for t in ym_data.get("popular_tracks", [])
            if self._track_belongs_to_artist(t, name, resolved_ym_id, resolved_sc_id)
        ]
        sc_filter_name = sc_data.get("name") or name
        sc_tracks = [
            t
            for t in sc_data.get("popular_tracks", [])
            if self._track_belongs_to_artist(t, name, resolved_ym_id, resolved_sc_id)
            or (sc_filter_name and self._track_belongs_to_artist(t, sc_filter_name, resolved_ym_id, resolved_sc_id))
        ]
        sc_tracks = deduplicate_within_source(sc_tracks, query=sc_filter_name or name)
        popular_tracks = deduplicate_and_merge(ym_tracks, sc_tracks)

        primary_albums = sc_data.get("albums", []) if preferred_source == "soundcloud" else ym_data.get("albums", [])
        secondary_albums = ym_data.get("albums", []) if preferred_source == "soundcloud" else sc_data.get("albums", [])

        merged_albums: List[ArtistAlbum] = []
        seen_titles = set()
        for alb in list(primary_albums) + list(secondary_albums):
            norm_title = normalize_song_title(alb.title)
            key = norm_title or alb.album_id
            if key in seen_titles:
                continue
            seen_titles.add(key)
            merged_albums.append(alb)

        merged_albums.sort(key=lambda a: a.year, reverse=True)

        return ArtistProfile(
            name=name,
            avatar_url=avatar_url,
            source=source,
            ym_artist_id=resolved_ym_id,
            sc_user_id=resolved_sc_id,
            genres=ym_data.get("genres", []),
            albums=merged_albums,
            popular_tracks=popular_tracks,
            ym_tracks=ym_tracks,
            sc_tracks=sc_tracks,
            extra={
                "has_yandex": bool(resolved_ym_id),
                "has_soundcloud": bool(resolved_sc_id),
            },
        )

    def fetch_album_tracks(self, album: ArtistAlbum) -> List[UnifiedTrack]:
        if album is None:
            return []

        if album.source == "yandex":
            ym = self.ym_backend
            client = getattr(ym, "client", None) if ym is not None else None
            if client is None or getattr(ym, "_closed", False):
                return []
            try:
                ym_album = client.albums_with_tracks(album.album_id)
                if not ym_album or not getattr(ym_album, "volumes", None):
                    return []
                tracks: List[UnifiedTrack] = []
                for volume in ym_album.volumes:
                    for t in (volume or []):
                        if t is not None:
                            tracks.append(ym.unify_track(t))
                return tracks
            except Exception as error:
                logger.debug("Yandex album tracks fetch failed for %s: %s", album.album_id, error)
                return []

        if album.source == "soundcloud":
            fb = self.fb_backend
            if fb is None or getattr(fb, "_closed", False) or not hasattr(fb, "_public_api_get"):
                return []
            try:
                r = fb._public_api_get(
                    f"https://api-v2.soundcloud.com/playlists/{album.album_id}",
                    timeout=6,
                )
                if r is None or r.status_code != 200:
                    return []
                data = r.json() or {}
                raw_tracks = data.get("tracks") or []
                stub_ids = [
                    str(item["id"])
                    for item in raw_tracks
                    if isinstance(item, dict) and item.get("id") and (not item.get("title") or not item.get("media"))
                ]
                hydrated_by_id: Dict[str, dict] = {}
                for offset in range(0, len(stub_ids), 50):
                    batch = stub_ids[offset:offset + 50]
                    if not batch:
                        continue
                    r_batch = fb._public_api_get(
                        "https://api-v2.soundcloud.com/tracks",
                        params_builder=lambda cid, ids=",".join(batch): {"ids": ids, "client_id": cid},
                        timeout=6,
                    )
                    if r_batch is not None and r_batch.status_code == 200:
                        for item in (r_batch.json() or []):
                            if isinstance(item, dict) and item.get("id") is not None:
                                hydrated_by_id[str(item["id"])] = item

                tracks: List[UnifiedTrack] = []
                for item in raw_tracks:
                    if not isinstance(item, dict) or not item.get("id"):
                        continue
                    full_item = hydrated_by_id.get(str(item["id"]), item)
                    parsed = fb._parse_sc_track(full_item)
                    if parsed is not None:
                        tracks.append(parsed)
                return tracks
            except Exception as error:
                logger.debug("SoundCloud album tracks fetch failed for %s: %s", album.album_id, error)
                return []

        return []

    def fetch_artist_catalog_batch(
        self,
        profile: ArtistProfile,
        ym_page: Optional[int] = 1,
        sc_cursor: Optional[str] = None,
        exclude_keys: Optional[set] = None,
    ) -> Tuple[List[UnifiedTrack], Optional[int], Optional[str]]:
        if profile is None:
            return [], None, None

        ym_tracks: List[UnifiedTrack] = []
        sc_tracks: List[UnifiedTrack] = []
        next_ym_page: Optional[int] = None
        next_sc_cursor: Optional[str] = None

        def _fetch_ym():
            nonlocal next_ym_page
            ym = self.ym_backend
            client = getattr(ym, "client", None) if ym is not None else None
            if (
                not profile.ym_artist_id
                or ym_page is None
                or client is None
                or getattr(ym, "_closed", False)
            ):
                return []
            try:
                res = client.artists_tracks(profile.ym_artist_id, page=ym_page, page_size=25)
                raw = list(getattr(res, "tracks", None) or []) if res else []
                unified = [ym.unify_track(t) for t in raw if t is not None]
                pager = getattr(res, "pager", None) if res else None
                if raw:
                    if pager is not None and getattr(pager, "total", None) is not None:
                        per_page = int(getattr(pager, "per_page", 25) or 25)
                        if (ym_page + 1) * per_page < int(pager.total):
                            next_ym_page = ym_page + 1
                    elif len(raw) >= 25:
                        next_ym_page = ym_page + 1
                return unified
            except Exception as error:
                logger.debug("Yandex artist catalog batch failed: %s", error)
                return []

        def _fetch_sc():
            nonlocal next_sc_cursor
            fb = self.fb_backend
            if (
                not profile.sc_user_id
                or sc_cursor == ""
                or fb is None
                or getattr(fb, "_closed", False)
                or not hasattr(fb, "_public_api_get")
            ):
                return []
            try:
                if sc_cursor:
                    r = fb._public_api_get(sc_cursor, timeout=6)
                else:
                    r = fb._public_api_get(
                        f"https://api-v2.soundcloud.com/users/{profile.sc_user_id}/tracks",
                        params_builder=lambda cid: {"limit": 25, "client_id": cid},
                        timeout=6,
                    )
                if r is None or r.status_code != 200:
                    return []
                data = r.json() or {}
                next_href = data.get("next_href")
                next_sc_cursor = str(next_href) if next_href else None
                parsed_list: List[UnifiedTrack] = []
                for item in data.get("collection") or []:
                    t = fb._parse_sc_track(item)
                    if t is not None:
                        parsed_list.append(t)
                return parsed_list
            except Exception as error:
                logger.debug("SoundCloud artist catalog batch failed: %s", error)
                return []

        with ThreadPoolExecutor(max_workers=2) as pool:
            ym_future = pool.submit(_fetch_ym)
            sc_future = pool.submit(_fetch_sc)
            ym_tracks = ym_future.result()
            sc_tracks = sc_future.result()

        ym_filtered = [
            t
            for t in ym_tracks
            if self._track_belongs_to_artist(t, profile.name, profile.ym_artist_id, profile.sc_user_id)
        ]
        sc_filtered = [
            t
            for t in sc_tracks
            if self._track_belongs_to_artist(t, profile.name, profile.ym_artist_id, profile.sc_user_id)
        ]

        merged = deduplicate_and_merge(ym_filtered, sc_filtered)

        if exclude_keys:
            merged = [
                t
                for t in merged
                if (t.source, str(t.track_id)) not in exclude_keys
                and str(t.track_id) not in exclude_keys
            ]

        return merged, next_ym_page, next_sc_cursor
